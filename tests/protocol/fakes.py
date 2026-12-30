"""Shared helpers for protocol tests."""

import asyncio
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping

from myclimate import messages
from myclimate.channel import ConnectionLost
from myclimate.errors import CommandError, CommandFailure
from myclimate.models import ZoneInfo
from myclimate.queue import CommandQueue
from myclimate.timings import Timings

from tests.sim.unit import SimulatedUnit

# The simulator runs at 1/100 of real time; these keep the same proportions
# where it matters and stay generous where Windows timers are coarse.
FAST = Timings(
    discovery_timeout=0.3,
    response_timeout=0.2,
    command_ack_timeout=0.2,
    # As the real 30 s against the simulator's 240 s idle limit.
    keepalive_interval=0.3,
    # Shorter than any session a test means to keep.
    stable_after=0.05,
)


async def until(predicate: Callable[[], bool], limit: float = 2.0) -> None:
    """Yield to the loop until `predicate()` holds; fail if it takes too long."""
    deadline = time.monotonic() + limit
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.001)


class FakeChannel:
    """A session's channel in memory, for tests of the queue's own logic.

    Requests are answered at once from a simulated unit's state (its
    sockets are never started): no timers, no network. Each zone info is
    published as a client would: `zone_info` is set, then the queue told.
    The real channel and session are tested over loopback.

    - `acks`: what the next posts get, in order: "ok"; "error" (rejected);
      "timeout" (no ack in time, which ends the session); "hang" (no
      answer until the session is lost); "closing" (the connection is gone
      before the post is sent, and the session lost). An empty list
      answers "ok".
    - `after_post(fields)`: called once a post is applied, before its ack.
    - `gate`: while set to an unset event, posts wait for it before they
      are applied, so a test can keep a command in flight.
    """

    def __init__(self, unit: SimulatedUnit) -> None:
        self.unit = unit
        self.queue: CommandQueue | None = None
        self.zone_info: ZoneInfo | None = None
        self.acks: list[str] = []
        self.after_post: Callable[[dict[str, str]], None] | None = None
        self.gate: asyncio.Event | None = None
        self._live = asyncio.Event()
        self._hanging: asyncio.Future[None] | None = None

    def connect(self) -> None:
        """A new session: the handshake's zone info, then live."""
        self.publish(self.unit.zone_info_xml())
        self._live.set()

    def lose(self) -> None:
        self._live.clear()
        if self._hanging is not None and not self._hanging.done():
            self._hanging.set_exception(ConnectionLost(sent=True))

    def push(self, data: bytes | None = None) -> None:
        """A push of the unit's state, or of `data`."""
        self.publish(data if data is not None else self.unit.zone_info_xml(push=True))

    def publish(self, data: bytes) -> None:
        self.zone_info = ZoneInfo.from_xml(ET.fromstring(data.decode()))
        if self.queue is not None:
            self.queue.zone_info_changed()

    # The channel

    async def wait_live(self) -> None:
        await self._live.wait()

    async def post(self, fields: Mapping[str, str]) -> ET.Element:
        result = self.acks.pop(0) if self.acks else "ok"
        if result == "closing":
            self.lose()
        self._send(messages.build_post(fields))
        self.unit.posts.append(dict(fields))
        if result == "hang":
            self._hanging = asyncio.get_running_loop().create_future()
            await self._hanging
        if result == "timeout":
            self.lose()
            raise ConnectionLost(sent=True, missing="no acknowledgement")
        if self.gate is not None:
            await self.gate.wait()
        if result == "error":
            raise CommandError(CommandFailure.REJECTED)
        self.unit.apply_post(dict(fields))
        if self.after_post is not None:
            self.after_post(dict(fields))
        return ET.fromstring(
            "<myclimate><response>postzoneinfo</response>"
            "<result>ok</result></myclimate>"
        )

    async def get_zone_info(self) -> ZoneInfo:
        self._send(messages.ZONE_INFO_REQUEST)
        self.publish(self.unit.zone_info_xml())
        assert self.zone_info is not None
        return self.zone_info

    def _send(self, data: bytes) -> None:
        if not self._live.is_set():
            raise ConnectionLost(sent=False)
        self.unit.received.append(data)
