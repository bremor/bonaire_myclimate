"""The MyClimate client: the one class callers of this package use.

A thin facade over the session (finding the unit and keeping a session
with it) and the command queue (running and confirming commands). State is
reported through one callback with an immutable snapshot.
"""

import asyncio
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Any

from . import commands
from .const import IP_MASK, IPV4_PATTERN, PORT_LOCAL
from .messages import DiscoveryReply
from .models import Installation, ZoneInfo
from .queue import CommandQueue
from .server import DeviceServer
from .session import Session, TargetsLookup
from .tasks import TaskFactory
from .timings import Timings

_LOGGER = logging.getLogger(__name__)

_SERIAL = re.compile(r"(<serial>)[^<]*(</serial>)")
_MASK = "***"


@dataclass(frozen=True)
class MyClimateState:
    """What is known about the unit.

    `reconnect_failures` counts failed attempts to reconnect in a row, and
    `failing_since` is when the first of them started (`time.monotonic()`),
    or None. A session lost before it has lasted `Timings.stable_after`
    counts as a failed attempt; both reset only once a session has lasted
    that long. `pending` holds the requested fields of the commands not yet
    finished (later values win), to show over `zone_info` until the unit
    confirms or refuses them.
    """

    installation: Installation | None = None
    zone_info: ZoneInfo | None = None
    discovery: DiscoveryReply | None = None
    connected: bool = False
    reconnect_failures: int = 0
    failing_since: float | None = None
    pending: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))


class MyClimateClient:
    """Keep a session with the unit, run commands and report its state."""

    def __init__(
        self,
        *,
        targets: TargetsLookup,
        on_state: Callable[[MyClimateState], None],
        create_task: TaskFactory,
        timings: Timings | None = None,
        server_factory: Callable[..., DeviceServer] = DeviceServer,
        local_port: int = PORT_LOCAL,
    ) -> None:
        self._on_state = on_state
        self._state = MyClimateState()
        # The mode each type was last reported in, fan only aside.
        self._reported_modes: dict[str, str] = {}
        self._ready = asyncio.Event()
        self._started = False
        self._stopped = False
        self._receiving = False
        # Serialises start() and stop() against each other.
        self._lifecycle_lock = asyncio.Lock()
        self._session = Session(
            targets=targets,
            create_task=create_task,
            on_zone_info=self._zone_info_received,
            on_change=self._session_changed,
            on_raw=self._log_message,
            timings=timings,
            server_factory=server_factory,
            local_port=local_port,
        )
        self._queue = CommandQueue(
            channel=self._session.channel,
            zone_info=lambda: self._state.zone_info,
            create_task=create_task,
            on_pending=self._pending_changed,
            timings=timings,
        )

    @property
    def state(self) -> MyClimateState:
        return self._state

    @property
    def last_modes(self) -> Mapping[str, str]:
        """The mode to come back to for each appliance type, fan only aside:
        the last one asked for and not yet confirmed, else the last reported.
        """
        return {**self._reported_modes, **self._queue.modes_queued()}

    @property
    def local_port(self) -> int:
        """The TCP port the unit connects back to."""
        return self._session.port

    async def start(self) -> None:
        """Listen for the unit and start finding it; OSError if the port is busy.

        A failed start may be retried; a start after stop() does nothing.
        """
        async with self._lifecycle_lock:
            if self._started or self._stopped:
                return
            await self._session.start()
            self._queue.start()
            self._started = True

    async def stop(self, *, wait_for_close: bool = False) -> None:
        """Stop everything; safe to call more than once, also concurrently.

        Commands waiting or in flight fail at once with CommandError(STOPPED).
        A stop during start() waits for it, then undoes it. With
        `wait_for_close`, it waits for the unit to close the session (see
        `Session.stop`).
        """
        async with self._lifecycle_lock:
            if self._stopped:
                return
            self._stopped = True
            try:
                await self._queue.stop()
            finally:
                # Also when cancelled: a second stop() returns early, so this
                # is the only chance to release the port, clear ready and
                # publish the disconnect.
                try:
                    await self._session.stop(wait_for_close=wait_for_close)
                finally:
                    self._ready.clear()
                    self._publish(
                        force=True, connected=False, pending=MappingProxyType({})
                    )

    @property
    def started(self) -> bool:
        """Listening on the local port and not stopped."""
        return self._started and not self._stopped

    async def wait_ready(self) -> MyClimateState:
        """Wait for a live session; the caller bounds it with a timeout."""
        await self._ready.wait()
        return self._state

    async def send(self, fields: Mapping[str, str]) -> None:
        """Send state fields; merged, then verified against the unit's report.

        Raises CommandError (CommandNotAppliedError if the unit ignored it)
        or InvalidCommandError for invalid keys.
        """
        await self._queue.post(fields)

    async def send_raw(self, fields: Mapping[str, str]) -> None:
        """Send fields as given: never merged or verified, not pending."""
        await self._queue.post_raw(fields)

    async def refresh(self) -> None:
        """Ask the unit for zone info, waiting for a session if needed."""
        await self._queue.refresh()

    # Wiring

    def _session_changed(self) -> None:
        if self._stopped:
            return
        session = self._session
        if session.connected:
            self._ready.set()
        else:
            self._ready.clear()
        self._publish(
            installation=session.installation,
            discovery=session.discovery,
            connected=session.connected,
            reconnect_failures=session.reconnect_failures,
            failing_since=session.failing_since,
        )

    def _pending_changed(self, pending: Mapping[str, str]) -> None:
        if self._stopped:
            return
        if self._receiving:
            # Published with the zone info that changed it.
            self._state = replace(self._state, pending=pending)
        else:
            self._publish(pending=pending)

    def _zone_info_received(self, zone_info: ZoneInfo) -> None:
        if self._stopped:
            return
        # The queue first drops pending fields changed elsewhere, so a
        # change at the wall is never shown under an old pending value.
        self._state = replace(self._state, zone_info=zone_info)
        type_, mode = zone_info.type, zone_info.mode
        if type_ and mode and commands.is_resumable(type_, mode):
            self._reported_modes[str(type_)] = mode
        self._receiving = True
        try:
            self._queue.zone_info_changed()
        finally:
            self._receiving = False
        # Published even if unchanged: every report shows the unit is there.
        # Not during the handshake: its zone info is published with the
        # installation, once the session is live.
        if self._session.connected:
            self._publish(force=True)

    def _log_message(self, direction: str, data: bytes) -> None:
        if _LOGGER.isEnabledFor(logging.DEBUG):
            text = self._mask(data.decode(errors="replace"))
            _LOGGER.debug("%s: %s", direction, text)

    def _mask(self, text: str) -> str:
        text = _SERIAL.sub(rf"\g<1>{_MASK}\g<2>", text)
        text = IPV4_PATTERN.sub(IP_MASK, text)
        discovery = self._session.discovery
        if discovery is not None and discovery.serial:
            text = text.replace(discovery.serial, _MASK)
        return text

    def _publish(self, *, force: bool = False, **changes: Any) -> None:
        state = replace(self._state, **changes)
        if state == self._state and not force:
            return
        self._state = state
        try:
            self._on_state(state)
        except Exception:
            _LOGGER.exception("Error in MyClimate state callback")
