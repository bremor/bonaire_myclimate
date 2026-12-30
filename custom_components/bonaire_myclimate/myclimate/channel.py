"""Requests and their replies on the live session.

The unit's replies carry no request id: an ack is a `<result>` naming no
post, and a zone info reply names only `getzoneinfo`. So the channel has
one request out at a time and takes the next reply of its kind on the same
connection as the answer. It serves the live session only: the session
opens it once the handshake is done and closes it when the session is lost,
which fails the request in flight. A request that gets no reply in time
means the session is dead (the unit goes silent on a session it no longer
serves): the channel tells the session, which ends it. A zone info request
is first sent again on the same connection, up to `zone_info_attempts`
times in all, as the unit occasionally ignores one on a session it still
serves; it answers in order, so a late reply to one is a fine answer to
the next.
"""

import asyncio
import logging
import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from . import messages
from .errors import CommandError, CommandFailure, MyClimateError, NotConnectedError
from .messages import MessageType
from .models import ZoneInfo
from .timings import Timings

_LOGGER = logging.getLogger(__name__)

# Sends on the connection with the given generation; raises
# NotConnectedError, after closing the connection, if it cannot.
Transmit = Callable[[int, bytes], None]


class ConnectionLost(MyClimateError):
    """There is no live session, or it ended before the reply; retryable.

    `sent` tells whether the request went out. The session may have ended
    because this very request got no reply; `str()` then says what was
    missing.
    """

    def __init__(self, *, sent: bool, missing: str | None = None) -> None:
        if missing is not None:
            message = missing
        else:
            message = "connection lost" if sent else "not connected"
        super().__init__(message)
        self.sent = sent


def _pushes(count: int) -> str:
    return "1 push" if count == 1 else f"{count} pushes"


@dataclass(eq=False)
class _Request:
    generation: int
    reply: MessageType
    future: "asyncio.Future[Any]"


class Channel:
    """Send requests on the live session and pair them with their replies.

    Callers take turns: a request waits until the one before it is answered
    or has failed, as a second request out could take the first one's
    reply. `on_silence(generation)` is called when a request on the session
    `generation` got no reply in time (a zone info request: at its last
    attempt); the session then ends.
    """

    def __init__(
        self,
        transmit: Transmit,
        timings: Timings,
        on_silence: Callable[[int], None],
    ) -> None:
        self._transmit = transmit
        self._timings = timings
        self._on_silence = on_silence
        self._generation: int | None = None
        self._live = asyncio.Event()
        self._request: _Request | None = None
        self._turn = asyncio.Lock()
        # Loop time the latest request ended, or the channel opened.
        self._last_request = 0.0
        # Pushes received while the request in flight waited: logged when
        # a zone info request is asked again.
        self._pushes = 0

    @property
    def generation(self) -> int | None:
        """The live session's connection; None while there is none."""
        return self._generation

    def quiet_for(self) -> float:
        """Seconds since the latest request ended, or the channel opened."""
        return asyncio.get_running_loop().time() - self._last_request

    # The session's side

    def open(self, generation: int) -> None:
        """The session on connection `generation` is live."""
        self._generation = generation
        self._last_request = asyncio.get_running_loop().time()
        self._live.set()

    def close(self) -> None:
        """The live session is lost or being ended."""
        self._generation = None
        self._live.clear()
        request = self._request
        if request is not None and not request.future.done():
            request.future.set_exception(ConnectionLost(sent=True))

    def ack_received(self, generation: int, root: ET.Element) -> None:
        request = self._request
        if (
            request is not None
            and request.reply is MessageType.COMMAND_RESULT
            and request.generation == generation
            and not request.future.done()
        ):
            request.future.set_result(root)
        else:
            _LOGGER.debug("Ignoring an unexpected acknowledgement")

    def zone_info_received(
        self, generation: int, zone_info: ZoneInfo, *, reply: bool
    ) -> None:
        """Every zone info on the session; `reply` if it answers a request."""
        request = self._request
        if request is None or request.generation != generation:
            return
        if (
            reply
            and request.reply is MessageType.ZONE_INFO
            and not request.future.done()
        ):
            request.future.set_result(zone_info)
        elif not reply:
            self._pushes += 1

    async def keep_alive(self) -> None:
        """Ask for zone info if the channel has been quiet for
        `keepalive_interval`, checked once it is this request's turn.

        Raises ConnectionLost, as `get_zone_info` does.
        """
        async with self._turn:
            if self.quiet_for() < self._timings.keepalive_interval:
                return
            _LOGGER.debug("Keeping the MyClimate session alive")
            await self._exchange(
                messages.ZONE_INFO_REQUEST,
                MessageType.ZONE_INFO,
                self._timings.response_timeout,
                "no zone info",
                attempts=self._timings.zone_info_attempts,
            )

    # Requests

    async def wait_live(self) -> None:
        """Wait for a live session; the caller bounds it with a timeout."""
        await self._live.wait()

    async def post(self, fields: Mapping[str, str]) -> ET.Element:
        """Send a post and return its ack.

        Raises ConnectionLost (also when there is no ack in time, which
        ends the session), or CommandError(REJECTED) if the ack is not `ok`.
        """
        async with self._turn:
            ack: ET.Element = await self._exchange(
                messages.build_post(fields),
                MessageType.COMMAND_RESULT,
                self._timings.command_ack_timeout,
                "no acknowledgement",
            )
        if not messages.command_ok(ack):
            raise CommandError(
                CommandFailure.REJECTED,
                f"Rejected by the unit: {ack.findtext('result')!r}",
            )
        return ack

    async def get_zone_info(self) -> ZoneInfo:
        """Ask for zone info and return the reply, never a push.

        Raises ConnectionLost, also when there is no reply even when asked
        again (which ends the session).
        """
        async with self._turn:
            zone_info: ZoneInfo = await self._exchange(
                messages.ZONE_INFO_REQUEST,
                MessageType.ZONE_INFO,
                self._timings.response_timeout,
                "no zone info",
                attempts=self._timings.zone_info_attempts,
            )
        return zone_info

    async def _exchange(
        self,
        payload: bytes,
        reply: MessageType,
        wait: float,
        missing: str,
        *,
        attempts: int = 1,
    ) -> Any:
        """Send `payload` and wait for its reply, up to `attempts` times on
        the same connection; the caller has the turn."""
        generation = self._generation
        if generation is None:
            raise ConnectionLost(sent=False)
        loop = asyncio.get_running_loop()
        for attempt in range(attempts):
            if attempt and self._generation != generation:
                raise ConnectionLost(sent=True)
            try:
                self._transmit(generation, payload)
            except NotConnectedError:
                # Transmit closed the connection, and the session this
                # channel. Closing here too only makes sure a retry cannot
                # spin.
                if self._generation == generation:
                    self.close()
                raise ConnectionLost(sent=attempt > 0) from None
            sent_at = loop.time()
            request = _Request(generation, reply, loop.create_future())
            self._request = request
            self._pushes = 0
            try:
                async with asyncio.timeout(wait):
                    result = await request.future
            except TimeoutError:
                if attempt + 1 < attempts:
                    _LOGGER.info(
                        "MyClimate unit: %s in %.0f s, %s meanwhile; asking again",
                        missing,
                        wait,
                        _pushes(self._pushes),
                    )
                continue
            finally:
                self._request = None
                self._last_request = loop.time()
            if attempt:
                # A very quick answer is probably a late reply to the first
                # request.
                _LOGGER.info(
                    "MyClimate unit answered %.1f s after being asked again",
                    loop.time() - sent_at,
                )
            return result
        # Silence: the unit no longer serves this session. A late reply
        # would be taken as the next request's, so the session ends here.
        if self._generation == generation:
            self._on_silence(generation)
            if self._generation == generation:
                self.close()
        raise ConnectionLost(sent=True, missing=missing)
