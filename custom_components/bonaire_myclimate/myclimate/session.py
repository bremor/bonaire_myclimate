"""Find the unit, hold a session with it, keep it alive and reconnect.

The unit is found by UDP discovery and connects back to our TCP server. A
session is the discovery reply, the installation and the zone info
handshake on that connection; it is live until it is lost. Requests on the
live session go through its `channel`.

The unit stops serving a session that has had no request for about 4
minutes: it goes silent and resets the connection at the next request, but
never closes it itself. So the session asks for zone info once it has
been without a request for `keepalive_interval`, and a request that gets
no reply in time (a zone info request: when asked three times) ends the
session as lost, as a closed or reset connection does. Reconnecting starts
at once after a session that lasted, otherwise after the reconnect
interval.
"""

import asyncio
import contextlib
import logging
import sys
import time
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable

from . import messages
from .channel import Channel, ConnectionLost
from .const import IP_MASK, IPV4_PATTERN, PORT_LOCAL
from .discovery import DiscoveryTarget, send_discovery
from .errors import NotConnectedError
from .messages import DiscoveryReply, MessageType
from .models import Installation, ZoneInfo
from .server import DeviceServer, RawHandler
from .tasks import TaskFactory
from .timings import Timings

_LOGGER = logging.getLogger(__name__)

TargetsLookup = Callable[[], Awaitable[list[DiscoveryTarget]]]


class Session:
    """Own the TCP server and keep a live session with the unit.

    Requests go through `channel`, open while a session is live. Reports
    through callbacks: `on_zone_info(zone_info)` for every zone info on the
    session's connection (handshake, replies and pushes), and `on_change()`
    when a property below changes.

    `connected` is True while a session is live. `reconnect_failures`
    counts consecutive failed attempts to establish a session, and
    `failing_since` is when the first of them started (`time.monotonic()`),
    or None. A session lost before it has lasted `stable_after` counts as a
    failed attempt (a stop never counts); both reset once a session has
    lasted that long.
    """

    def __init__(
        self,
        *,
        targets: TargetsLookup,
        create_task: TaskFactory,
        on_zone_info: Callable[[ZoneInfo], None],
        on_change: Callable[[], None],
        on_raw: RawHandler | None = None,
        timings: Timings | None = None,
        server_factory: Callable[..., DeviceServer] = DeviceServer,
        local_port: int = PORT_LOCAL,
        discover: Callable[[DiscoveryTarget], Awaitable[None]] = send_discovery,
    ) -> None:
        self._targets = targets
        self._create_task = create_task
        self._on_zone_info = on_zone_info
        self._on_change = on_change
        self._on_raw = on_raw
        self._timings = timings or Timings()
        self._server_factory = server_factory
        self._local_port = local_port
        self._discover = discover

        self._server: DeviceServer | None = None
        self._task: asyncio.Task[None] | None = None
        self._stopped = False

        self.connected = False
        self.reconnect_failures = 0
        self.failing_since: float | None = None
        self.installation: Installation | None = None
        self.discovery: DiscoveryReply | None = None

        self._channel = Channel(self._transmit, self._timings, self._silent)
        # Generation of the connection being handshaken or live; the
        # channel's is that of the live session only.
        self._session_generation: int | None = None
        # Set when the session's connection closes.
        self._lost = asyncio.Event()
        # Generation of the last session that lasted `stable_after`.
        self._stable_generation: int | None = None

        # A discovery reply not yet used: its connection and contents.
        self._discovered: tuple[int, DiscoveryReply] | None = None
        self._discovered_event = asyncio.Event()
        self._discovering = False
        # Failure messages already logged at their level in this failing
        # streak; see `_log_failure`.
        self._logged_failures: set[str] = set()
        # The handshake response being awaited; resolved with None on loss.
        self._waiter: tuple[MessageType, asyncio.Future[ET.Element | None]] | None
        self._waiter = None

    @property
    def port(self) -> int:
        """The TCP port the server listens on."""
        if self._server is not None:
            return self._server.port
        return self._local_port

    @property
    def channel(self) -> Channel:
        """Requests and replies on the live session."""
        return self._channel

    @property
    def server(self) -> DeviceServer | None:
        return self._server

    async def start(self) -> None:
        """Start the TCP server (OSError propagates) and the session loop."""
        if self._server is not None or self._stopped:
            return
        server = self._server_factory(
            self._handle_message,
            self._handle_disconnect,
            port=self._local_port,
            on_raw=self._on_raw,
        )
        # Nobody may connect until we are discovering.
        server.allow_any_peer(False)
        await server.start()
        if self._stopped:
            # stop() ran while the server was starting: release the port.
            await server.stop()
            return
        self._server = server
        self._task = self._create_task(self._run(), "myclimate session")

    async def stop(self, *, wait_for_close: bool = False) -> None:
        """End the session with a delete, cancel the loop and release the port.

        With `wait_for_close`, it then waits until the unit closes the
        connection, at most `quiet_period`, so the unit is ready for the
        next client at once.
        """
        self._stopped = True
        task, self._task = self._task, None
        server, self._server = self._server, None
        # Before any await, so a cancelled caller still leaves the channel
        # closed (nothing else would: disconnects are ignored once stopped).
        self._channel.close()
        self.connected = False
        self._resolve_waiter()
        try:
            if task is not None:
                task.cancel()
                # Not suppressing CancelledError: the caller's own
                # cancellation must propagate; the task's is collected.
                await asyncio.gather(task, return_exceptions=True)
            if server is not None and server.connected:
                _LOGGER.debug("Ending the MyClimate session")
                lost = self._lost
                try:
                    server.send(messages.DELETE_REQUEST)
                except NotConnectedError:
                    pass
                else:
                    if wait_for_close:
                        with contextlib.suppress(TimeoutError):
                            async with asyncio.timeout(self._timings.quiet_period):
                                await lost.wait()
        finally:
            # Also when the caller is cancelled while waiting: a second stop
            # returns early, so this is the only chance to release the port.
            if server is not None:
                await server.stop()

    def _transmit(self, generation: int, data: bytes) -> None:
        """Send on the live session `generation`; raises NotConnectedError.

        A failed send means the connection is closing: it is treated as lost
        at once, so the next session starts without waiting for the close.
        """
        server = self._server
        if server is None or generation != self._channel.generation:
            raise NotConnectedError
        try:
            server.send(data)
        except NotConnectedError:
            if server.connected and server.generation == generation:
                server.close_connection()
            raise

    # Server callbacks

    def _handle_message(self, generation: int, root: ET.Element) -> None:
        server = self._server
        if self._stopped or server is None or generation != server.generation:
            return
        kind = messages.classify(root)
        if kind is MessageType.DISCOVERY:
            if self._discovering or generation != self._session_generation:
                self._discovered = (generation, DiscoveryReply.from_xml(root))
                self._discovered_event.set()
            return

        if generation != self._session_generation:
            return
        if kind is MessageType.ZONE_INFO:
            zone_info = ZoneInfo.from_xml(root)
            self._on_zone_info(zone_info)
            self._channel.zone_info_received(
                generation, zone_info, reply=root.findtext("response") == "getzoneinfo"
            )
        elif kind is MessageType.COMMAND_RESULT:
            self._channel.ack_received(generation, root)
        waiter = self._waiter
        if waiter is not None and waiter[0] is kind and not waiter[1].done():
            waiter[1].set_result(root)

    def _handle_disconnect(self, generation: int) -> None:
        if generation != self._session_generation:
            return
        # Also once stopped: a stop may wait for it.
        self._lost.set()
        if self._stopped:
            return
        self._resolve_waiter()
        if self._channel.generation == generation:
            self._log_failure("closed", logging.INFO, "MyClimate connection closed")
            self._drop_live()

    def _silent(self, generation: int) -> None:
        """The channel's request on session `generation` got no reply."""
        server = self._server
        if self._stopped or server is None or generation != self._channel.generation:
            return
        self._log_failure(
            "silent", logging.INFO, "No reply from the MyClimate unit, reconnecting"
        )
        self._drop_live()
        if server.connected and server.generation == generation:
            server.close_connection()
        # Ends `_serve`, also when the connection was already gone.
        self._lost.set()

    def _drop_live(self) -> None:
        """The live session is lost: close the channel and report it."""
        self._channel.close()
        self.connected = False
        self._on_change()

    def _resolve_waiter(self) -> None:
        if self._waiter is not None and not self._waiter[1].done():
            self._waiter[1].set_result(None)

    # Session loop

    async def _run(self) -> None:
        while True:
            started = time.monotonic()
            try:
                if await self._attempt():
                    # It lasted: reconnect at once, as no failure.
                    continue
            except Exception:
                # A bug must not end reconnecting for good: the attempt
                # counts as failed, so availability and backoff still apply.
                self._log_failure(
                    "unexpected",
                    logging.ERROR,
                    "Unexpected error in the MyClimate session, reconnecting",
                    exc_info=True,
                )
                self._abandon()

            self.reconnect_failures += 1
            if self.failing_since is None:
                self.failing_since = started
            self.connected = False
            self._on_change()
            interval = self._timings.reconnect_interval(started - self.failing_since)
            delay = started + interval - time.monotonic()
            if delay > 0:
                _LOGGER.debug(
                    "MyClimate: %s failed reconnects in a row, retrying in %.0fs",
                    self.reconnect_failures,
                    delay,
                )
                await asyncio.sleep(delay)

    async def _attempt(self) -> bool:
        """Establish and serve one session; True if it lasted."""
        generation = await self._establish()
        if generation is None:
            return False
        self.connected = True
        self._channel.open(generation)
        self._on_change()
        stable = asyncio.get_running_loop().call_later(
            self._timings.stable_after, self._settle, generation
        )
        try:
            await self._serve(generation)
        finally:
            stable.cancel()
        if generation == self._stable_generation:
            return True
        _LOGGER.debug("MyClimate session lost soon after it started")
        return False

    def _abandon(self) -> None:
        """End whatever an attempt that raised left open."""
        server = self._server
        if server is not None:
            # Reports the loss of a live session through _handle_disconnect.
            server.close_connection()
        if self._channel.generation is not None:
            self._drop_live()

    def _settle(self, generation: int) -> None:
        """Forget earlier failures once session `generation` has lasted."""
        if (
            self._stopped
            or self._lost.is_set()
            or self._channel.generation != generation
        ):
            return
        self._stable_generation = generation
        self._logged_failures.clear()
        if self.reconnect_failures or self.failing_since is not None:
            self.reconnect_failures = 0
            self.failing_since = None
            self._on_change()

    def _log_failure(
        self,
        key: str,
        level: int,
        message: str,
        *args: object,
        exc_info: bool = False,
    ) -> None:
        """Log a per-attempt failure at `level` once per failing streak.

        Retrying every 10 s would otherwise repeat it for as long as the
        unit is away. Later ones go to debug (without the traceback) until
        `_settle` forgets the failures: a session that keeps being lost
        soon after it starts is still failing, so it stays quiet too.
        """
        if key in self._logged_failures:
            if exc_info:
                _LOGGER.debug("%s: %r", message, sys.exc_info()[1])
            else:
                _LOGGER.debug(message, *args)
            return
        self._logged_failures.add(key)
        _LOGGER.log(level, message, *args, exc_info=exc_info)

    async def _serve(self, generation: int) -> None:
        """Keep session `generation` alive until it is lost.

        Each request on the channel restarts the wait; the keep-alive takes
        its turn on the channel like any request, never alongside another.
        """
        channel = self._channel
        lost = self._lost
        interval = self._timings.keepalive_interval
        while not lost.is_set() and channel.generation == generation:
            wait = interval - channel.quiet_for()
            if wait > 0:
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(wait):
                        await lost.wait()
                continue
            # No reply, even when asked again, ends the session: the loop
            # then sees it lost.
            with contextlib.suppress(ConnectionLost):
                await channel.keep_alive()

    async def _establish(self) -> int | None:
        """Discover the unit and complete the handshake; None if that fails."""
        generation = await self._wait_for_discovery()
        server = self._server
        if generation is None or server is None:
            return None

        self._session_generation = generation
        self._lost = asyncio.Event()
        if not server.connected or server.generation != generation:
            return None

        root = await self._request(
            messages.INSTALLATION_REQUEST, MessageType.INSTALLATION
        )
        if root is not None:
            self.installation = Installation.from_xml(root)
            root = await self._request(
                messages.ZONE_INFO_REQUEST, MessageType.ZONE_INFO
            )
        if root is not None and not self._lost.is_set():
            return generation

        # Reconnect rather than wait: a stalled session may not recover
        # (PR #48).
        self._log_failure(
            "handshake", logging.WARNING, "MyClimate handshake failed, reconnecting"
        )
        if server.connected and server.generation == generation:
            server.close_connection()
        return None

    async def _wait_for_discovery(self) -> int | None:
        """Return the generation of the connection the unit announced on."""
        server = self._server
        assert server is not None
        # The unit may already have reconnected and announced itself.
        if (generation := self._take_discovered()) is not None:
            return generation

        self._discovered_event.clear()
        self._discovering = True
        server.allow_any_peer(True)
        try:
            if not await self._send_discovery():
                return None
            async with asyncio.timeout(self._timings.discovery_timeout):
                while True:
                    await self._discovered_event.wait()
                    if (generation := self._take_discovered()) is not None:
                        return generation
                    self._discovered_event.clear()
        except TimeoutError:
            self._log_failure(
                "no response", logging.INFO, "No response to MyClimate discovery"
            )
            return None
        finally:
            self._discovering = False
            server.allow_any_peer(False)

    async def _send_discovery(self) -> bool:
        """Send discovery to every target; False if none could be sent.

        The lookup and each send are bounded by `discovery_timeout`, so a
        hanging network lookup cannot stall the session loop.
        """
        timeout = self._timings.discovery_timeout
        try:
            async with asyncio.timeout(timeout):
                targets = await self._targets()
        except TimeoutError:
            self._log_failure(
                "lookup timeout",
                logging.WARNING,
                "MyClimate discovery target lookup timed out",
            )
            return False
        except Exception:
            self._log_failure(
                "lookup error",
                logging.ERROR,
                "Could not look up MyClimate discovery targets",
                exc_info=True,
            )
            return False
        if not targets:
            self._log_failure(
                "no interface",
                logging.WARNING,
                "No network interface to discover MyClimate on",
            )
            return False
        sent = False
        for target in targets:
            try:
                async with asyncio.timeout(timeout):
                    await self._discover(target)
            except (OSError, TimeoutError) as error:
                self._log_failure(
                    "send",
                    logging.WARNING,
                    "MyClimate discovery failed on one network interface: %s",
                    IPV4_PATTERN.sub(IP_MASK, str(error)),
                )
                continue
            sent = True
        return sent

    def _take_discovered(self) -> int | None:
        """Use a pending discovery reply if its connection is still live."""
        server = self._server
        discovered, self._discovered = self._discovered, None
        if server is None or discovered is None:
            return None
        generation, reply = discovered
        if not server.connected or generation != server.generation:
            return None
        self.discovery = reply
        # The peer rule: from now on only the unit may connect.
        server.set_device_address(reply.ip or server.peer_ip)
        return generation

    async def _request(
        self, payload: bytes, expected: MessageType
    ) -> ET.Element | None:
        """Send a handshake request once; its reply, or None if none came.

        Not resent: a unit silent on a new connection does not serve it, so
        the next attempt starts on a fresh connection.
        """
        server = self._server
        assert server is not None
        if self._lost.is_set():
            return None
        future: asyncio.Future[ET.Element | None]
        future = asyncio.get_running_loop().create_future()
        self._waiter = (expected, future)
        try:
            _LOGGER.debug("Sending %s request", expected)
            server.send(payload)
            async with asyncio.timeout(self._timings.response_timeout):
                return await future
        except (NotConnectedError, TimeoutError):
            return None
        finally:
            self._waiter = None
