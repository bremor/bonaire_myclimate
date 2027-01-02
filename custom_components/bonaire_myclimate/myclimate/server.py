"""TCP listener that frames the device stream into XML documents."""

import asyncio
import logging
import xml.etree.ElementTree as ET
from collections.abc import Callable

from .const import PORT_LOCAL
from .errors import NotConnectedError
from .messages import MessageFramer, decode

_LOGGER = logging.getLogger(__name__)

# How long stop waits for open connections to close before aborting them.
CLOSE_TIMEOUT = 2.0

MessageHandler = Callable[[int, ET.Element], None]
RawHandler = Callable[[str, bytes], None]


class DeviceServer:
    """Accept the device's TCP connection and deliver its decoded messages.

    Only one connection is live at a time: a new one closes the previous
    one. Each accepted connection gets the next generation number, which is
    passed to both callbacks so the caller can tell sessions apart. Anything
    a replaced connection still produces is dropped, and each connection's
    end is reported exactly once.

    Peer rule: by default any host may connect. After `allow_any_peer(False)`
    only the address given to `set_device_address` may; a connection from
    anywhere else is closed at once, without a generation or callbacks, and
    does not disturb the live connection. The caller allows any peer only
    while it is discovering, since the unit connects from the address it
    reports in its discovery reply.

    `on_raw("in" | "out", data)` sees every framed message received (before
    decoding, so malformed ones too) and every `send`.
    """

    def __init__(
        self,
        on_message: MessageHandler,
        on_disconnect: Callable[[int], None],
        *,
        host: str | None = None,
        port: int = PORT_LOCAL,
        on_raw: RawHandler | None = None,
    ) -> None:
        self._on_message = on_message
        self._on_disconnect = on_disconnect
        self._on_raw = on_raw
        self._host = host
        self._port = port
        self._listener: asyncio.Server | None = None
        self._current: _Connection | None = None
        # Every open transport, rejected peers too, for `stop` to abort.
        self._transports: set[asyncio.Transport] = set()
        self._generation = 0
        self._allow_any_peer = True
        self._device_address: str | None = None

    @property
    def generation(self) -> int:
        return self._generation

    @property
    def connected(self) -> bool:
        return self._current is not None

    @property
    def port(self) -> int:
        if self._listener is not None and self._listener.sockets:
            port: int = self._listener.sockets[0].getsockname()[1]
            return port
        return self._port

    @property
    def peer_ip(self) -> str | None:
        """The live connection's remote address, or None."""
        if self._current is None:
            return None
        return self._current.peer_ip

    def allow_any_peer(self, allowed: bool) -> None:
        """Allow connections from any host (True) or only the device's."""
        self._allow_any_peer = allowed

    def set_device_address(self, ip: str | None) -> None:
        """Set the only address accepted while any peer is not allowed."""
        self._device_address = ip

    def _peer_allowed(self, peer_ip: str | None) -> bool:
        return self._allow_any_peer or (
            peer_ip is not None and peer_ip == self._device_address
        )

    async def start(self) -> None:
        """Start listening; raises OSError if the port is unavailable.

        Safe to cancel: `create_server` binds the port just before it
        returns, so a cancelled start closes the listener once it exists.
        """
        loop = asyncio.get_running_loop()
        creating = asyncio.ensure_future(
            loop.create_server(
                lambda: _Connection(self), host=self._host, port=self._port
            )
        )
        try:
            # Not shield, which logs an error if the bind then fails.
            await asyncio.wait({creating})
        except asyncio.CancelledError:
            creating.add_done_callback(_close_created)
            raise
        self._listener = creating.result()

    async def stop(self) -> None:
        """Close the live connection and the listener."""
        self.close_connection()
        listener, self._listener = self._listener, None
        if listener is not None:
            listener.close()
            try:
                async with asyncio.timeout(CLOSE_TIMEOUT):
                    await listener.wait_closed()
            except TimeoutError:
                # A peer that never finishes closing would hold the port.
                _LOGGER.debug("Aborting a MyClimate connection that did not close")
                for transport in list(self._transports):
                    transport.abort()

    def send(self, data: bytes) -> None:
        connection = self._current
        if connection is None or connection.transport.is_closing():
            raise NotConnectedError
        connection.transport.write(data)
        self._raw("out", data)

    def _raw(self, direction: str, data: bytes) -> None:
        if self._on_raw is None:
            return
        try:
            self._on_raw(direction, data)
        except Exception:
            _LOGGER.exception("Error logging a MyClimate message")

    def close_connection(self) -> None:
        """Close the live connection, if any."""
        if self._current is not None:
            self._end(self._current)

    def _accepted(self, connection: "_Connection") -> int:
        if self._current is not None:
            _LOGGER.info("New device connection replaces the existing one")
            self._end(self._current)
        self._generation += 1
        self._current = connection
        return self._generation

    def _received(self, connection: "_Connection", data: bytes) -> None:
        for message in connection.framer.feed(data):
            if connection is not self._current:
                return
            self._raw("in", message)
            root = decode(message)
            if root is None:
                continue
            try:
                self._on_message(connection.generation, root)
            except Exception:
                _LOGGER.exception("Error handling MyClimate message")

    def _lost(self, connection: "_Connection") -> None:
        if connection is self._current:
            self._end(connection)

    def _end(self, connection: "_Connection") -> None:
        self._current = None
        connection.transport.close()
        try:
            self._on_disconnect(connection.generation)
        except Exception:
            _LOGGER.exception("Error handling MyClimate disconnect")


def _close_created(creating: "asyncio.Future[asyncio.Server]") -> None:
    """Close the listener that a cancelled start left behind."""
    # exception() also marks a failed bind as handled.
    if not creating.cancelled() and creating.exception() is None:
        creating.result().close()


class _Connection(asyncio.Protocol):
    """One accepted TCP connection; forwards events to its DeviceServer."""

    def __init__(self, server: DeviceServer) -> None:
        self._server = server
        self.framer = MessageFramer()
        self.generation = 0
        self.peer_ip: str | None = None
        self.transport: asyncio.Transport

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]
        self._server._transports.add(self.transport)
        peer = transport.get_extra_info("peername")
        self.peer_ip = peer[0] if peer else None
        if not self._server._peer_allowed(self.peer_ip):
            _LOGGER.debug("Closing connection from an unexpected host")
            transport.close()
            return
        self.generation = self._server._accepted(self)

    def data_received(self, data: bytes) -> None:
        if self._server._current is self:
            self._server._received(self, data)

    def connection_lost(self, exc: Exception | None) -> None:
        self._server._transports.discard(self.transport)
        self._server._lost(self)
