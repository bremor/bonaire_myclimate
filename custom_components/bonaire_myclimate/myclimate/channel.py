"""Requests and their replies on the live session.

A zone info reply carries no request id: it names only `getzoneinfo`, which
tells it from a push. So the channel has one request out at a time and
takes the next reply on the same connection as the answer. It serves the
live session only: the session opens it once the handshake is done and
closes it when the session is lost, which fails the request in flight. A
request is sent again on the same connection, up to `zone_info_attempts`
times in all, as the unit occasionally ignores one on a session it still
serves; it answers in order, so a late reply to one is a fine answer to the
next. No reply to any means the session is dead (the unit goes silent on a
session it no longer serves): the channel tells the session, which ends it.
"""

import asyncio
import logging
from collections.abc import Callable

from . import messages
from .errors import MyClimateError, NotConnectedError
from .models import ZoneInfo
from .timings import Timings

_LOGGER = logging.getLogger(__name__)

# Sends on the connection with the given generation; raises
# NotConnectedError, after closing the connection, if it cannot.
Transmit = Callable[[int, bytes], None]


class ConnectionLost(MyClimateError):
    """There is no live session, or it ended before the reply."""


def _pushes(count: int) -> str:
    return "1 push" if count == 1 else f"{count} pushes"


class Channel:
    """Send requests on the live session and pair them with their replies.

    The caller waits for each request to end before sending the next.
    `on_silence(generation)` is called when a request on the session
    `generation` got no reply in time at its last attempt; the session then
    ends.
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
        # The request in flight: its connection and the future for its reply.
        self._request: tuple[int, asyncio.Future[ZoneInfo]] | None = None
        # Loop time the latest request ended, or the channel opened.
        self._last_request = 0.0
        # Pushes received while the request in flight waited: logged when it
        # is asked again.
        self._pushes = 0

    @property
    def generation(self) -> int | None:
        """The live session's connection; None while there is none."""
        return self._generation

    def quiet_for(self) -> float:
        """Seconds since the latest request ended, or the channel opened."""
        return asyncio.get_running_loop().time() - self._last_request

    def open(self, generation: int) -> None:
        """The session on connection `generation` is live."""
        self._generation = generation
        self._last_request = asyncio.get_running_loop().time()

    def close(self) -> None:
        """The live session is lost or being ended."""
        self._generation = None
        if self._request is not None and not self._request[1].done():
            self._request[1].set_exception(ConnectionLost("connection lost"))

    def zone_info_received(
        self, generation: int, zone_info: ZoneInfo, *, reply: bool
    ) -> None:
        """Every zone info on the session; `reply` if it answers a request."""
        request = self._request
        if request is None or request[0] != generation:
            return
        if not reply:
            self._pushes += 1
        elif not request[1].done():
            request[1].set_result(zone_info)

    async def get_zone_info(self) -> ZoneInfo:
        """Ask for zone info and return the reply, never a push.

        Raises ConnectionLost, also when there is no reply even when asked
        again (which ends the session).
        """
        generation = self._generation
        if generation is None:
            raise ConnectionLost("not connected")
        loop = asyncio.get_running_loop()
        wait = self._timings.response_timeout
        attempts = self._timings.zone_info_attempts
        for attempt in range(attempts):
            if attempt and self._generation != generation:
                raise ConnectionLost("connection lost")
            try:
                self._transmit(generation, messages.ZONE_INFO_REQUEST)
            except NotConnectedError:
                # Transmit closed the connection, and the session this
                # channel. Closing here too only makes sure a retry cannot
                # spin.
                if self._generation == generation:
                    self.close()
                raise ConnectionLost("not connected") from None
            sent_at = loop.time()
            future: asyncio.Future[ZoneInfo] = loop.create_future()
            self._request = (generation, future)
            self._pushes = 0
            try:
                async with asyncio.timeout(wait):
                    zone_info = await future
            except TimeoutError:
                if attempt + 1 < attempts:
                    _LOGGER.info(
                        "MyClimate unit: no zone info in %.0f s, %s meanwhile; "
                        "asking again",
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
            return zone_info
        # Silence: the unit no longer serves this session. A late reply
        # would be taken as the next request's, so the session ends here.
        if self._generation == generation:
            self._on_silence(generation)
            if self._generation == generation:
                self.close()
        raise ConnectionLost("no zone info")
