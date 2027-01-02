"""A simulated MyClimate unit that behaves as captured from a real one.

It listens for discovery datagrams on loopback, connects back to the sender
over TCP and answers requests with the captured timings (scaled by
`time_scale`). It pushes its state on a cycle and stops serving a session
left without requests for `idle_limit`: no more pushes, and a reset at the
next request, as a real unit does. Posts are taken as a real unit takes
them: each type keeps its own mode, set point and zones, and zone changes
while off are acknowledged but not applied. It records when a zone change
would turn the fan off, as a direct swap from lower zones to higher ones
does.
It uses only the standard library, so it does not depend on the code under
test.
"""

import asyncio
import contextlib
import logging
import xml.etree.ElementTree as ET
from collections.abc import Callable

from tests.fixtures import load_fixture

_LOGGER = logging.getLogger(__name__)

_END = b"</myclimate>"
# What a unit remembers for each appliance type.
_PER_TYPE = ("setPoint", "mode", "zoneList")

# Captured timings, in seconds, before `time_scale`.
DISCOVERY_REPLY_DELAY = 1.3
INSTALLATION_DELAY = 1.4
ZONE_INFO_DELAY = 1.3
# About a second on a real unit.
ACK_DELAY = 1.0
PUSH_CYCLE = 22.5
# The unit drops a session left without requests for about four minutes
# (issue #24).
IDLE_LIMIT = 240.0
# After a delete: one more push, then the connection is closed.
DELETE_PUSH_DELAY = 1.4
DELETE_CLOSE_DELAY = 1.0


class SimulatedUnit:
    """One unit: UDP discovery listener plus a connect-back TCP client.

    Test hooks:
    - `tcp_port`: where to connect back; 0 never connects.
    - `received`: every request on the TCP connection, in order.
    - `posts`: every posted command's fields, in order.
    - `answer_posts = False`: posts are recorded but neither applied nor
      acknowledged.
    - `ack_script`: (delay before `time_scale`, result) for the next acks;
      a result of None sends no ack at all.
    - `fan_off_bug_triggered`: a zone change went straight from lower
      zones to higher ones, with none in common.
    - `close_session()`: drop the connection now.
    - `close_after_delete = False`: the connection stays open after a
      delete.
    - `push_now()`: push the current state now, as the cycle does.
    - `external_change(**fields)`: a change made at the wall, pushed unless
      `push=False`.
    - `after_post(fields)`: called once a post is applied, before its ack.
    - `close_after`: close each connection this long after it is made
      (before `time_scale`); None never does.
    - `idle_limit`: see the module docstring; None keeps every session.
      `idle_resets` counts the connections reset for it.
    """

    def __init__(
        self,
        *,
        installation: str = "installation.xml",
        zone_info: str = "zoneinfo_heat.xml",
        serial: str = "000-0000-000001",
        time_scale: float = 0.01,
        push_cycle: float | None = PUSH_CYCLE,
        idle_limit: float | None = IDLE_LIMIT,
        close_after: float | None = None,
    ) -> None:
        self.serial = serial
        self.time_scale = time_scale
        self.push_cycle = push_cycle
        self.idle_limit = idle_limit
        self.close_after = close_after
        self.idle_resets = 0
        self.tcp_port = 0
        self.installation = load_fixture(installation)
        self.state: dict[str, str] = {}
        self.room_temps: dict[str, str] = {}
        self._load_state(load_fixture(zone_info))
        self._remembered = self._seed_memory()
        # Heat's and cool's set points while in fan only, which has none.
        self.held_set_points: dict[str, str] = {}
        # Evap's last fan speed and level, back with a mode that has one.
        self._evap = {"fanSpeed": "2", "setPoint": "1"}
        self.discovery_datagrams: list[bytes] = []
        self.received: list[bytes] = []
        self.posts: list[dict[str, str]] = []
        self.answer_posts = True
        self.ack_script: list[tuple[float, str | None]] = []
        self.after_post: Callable[[dict[str, str]], None] | None = None
        self.fan_off_bug_triggered = False
        self.close_after_delete = True
        self.connections = 0
        self._transport: asyncio.DatagramTransport | None = None
        self._writer: asyncio.StreamWriter | None = None
        # The live connection's latest request (loop time), and whether it
        # went idle too long and is dead.
        self._last_request = 0.0
        self._dead = False
        self._tasks: set[asyncio.Task] = set()

    @property
    def discovery_port(self) -> int:
        assert self._transport is not None, "start() the unit first"
        return self._transport.get_extra_info("sockname")[1]

    @property
    def connected(self) -> bool:
        return self._writer is not None and not self._writer.is_closing()

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        self._transport, _ = await loop.create_datagram_endpoint(
            lambda: _DiscoveryListener(self), local_addr=("127.0.0.1", 0)
        )

    async def stop(self) -> None:
        if self._transport is not None:
            self._transport.close()
            self._transport = None
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self._close_writer()

    async def _close_writer(self) -> None:
        writer, self._writer = self._writer, None
        if writer is not None:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()

    def close_session(self) -> None:
        """Close the TCP connection now, as after a delete or on a drop."""
        writer, self._writer = self._writer, None
        if writer is not None:
            writer.close()

    def push_now(self) -> None:
        """Push the current state now, unless the session is dead."""
        if not self._is_dead():
            self._write(self.zone_info_xml(push=True))

    def external_change(self, *, push: bool = True, **fields: str) -> None:
        """A change made at the wall; pushed unless told not to."""
        self.state.update(fields)
        if push:
            self.push_now()

    def _load_state(self, data: bytes) -> None:
        root = ET.fromstring(data.decode())
        for child in root:
            if child.tag == "response":
                continue
            if child.tag == "roomTemp":
                self.room_temps[child.get("id", "")] = child.text or ""
            else:
                self.state[child.tag] = child.text or ""

    def zone_info_xml(self, *, push: bool = False) -> bytes:
        """The current state as a zone info message (ends with a newline)."""
        if push:
            head = "<post>postzoneinfo</post>"
        else:
            head = "<response>getzoneinfo</response>"
        parts = [head]
        parts += [f"<{key}>{value}</{key}>" for key, value in self.state.items()]
        parts += [
            f'<roomTemp id="{zone}">{value}</roomTemp>'
            for zone, value in self.room_temps.items()
        ]
        return f"<myclimate>{''.join(parts)}</myclimate>\n".encode()

    def discovery_reply_xml(self, ip: str) -> bytes:
        return (
            f"<myclimate><response>discovery</response><ip>{ip}</ip>"
            f"<serial>{self.serial}</serial><version>1.2.3</version>"
            "<port>10002</port><status>router</status></myclimate>"
        ).encode()

    # -- posts ---------------------------------------------------------

    def _seed_memory(self) -> dict[str, dict[str, str]]:
        """What each type starts with: thermostat mode and a sensible set
        point (evap: manual, without one) and all its zones."""
        defaults = {"heat": "22", "cool": "24", "evap": None}
        memory: dict[str, dict[str, str]] = {}
        for appliance in ET.fromstring(self.installation.decode()).iter("appliance"):
            kind = appliance.findtext("type", "")
            if kind in defaults:
                set_point = defaults[kind]
                memory[kind] = {"mode": "manual"}
                if set_point is not None:
                    memory[kind] = {"mode": "thermo", "setPoint": set_point}
                memory[kind]["zoneList"] = appliance.findtext("zoneList", "")
        return memory

    def _switch_type(self, new: str) -> None:
        """Remember the current type's values, restore the new one's."""
        current = self.state.get("type")
        if current:
            self._remembered[current] = {
                key: self.state[key] for key in _PER_TYPE if key in self.state
            }
        for key in _PER_TYPE:
            self.state.pop(key, None)
        if current == "evap":
            self.state.pop("fanSpeed", None)
        self.state.update(self._remembered.get(new, {}))

    def apply_post(self, fields: dict[str, str]) -> None:
        """Take posted fields as the unit does (no connection needed).

        A post that switches type restores that type's own values, except
        those it sets itself. Zones set with a switch are the new type's,
        and do not turn the fan off.
        """
        mode_before = self.state.get("mode")
        new_type = fields.get("type")
        switched = bool(new_type) and new_type != self.state.get("type")
        if new_type and switched:
            self._switch_type(new_type)
        set_point = self.state.get("setPoint")
        for key, value in fields.items():
            if key != "zoneList":
                self.state[key] = value
        self._settle_set_point(set_point)
        if self.state.get("type") == "evap":
            self._settle_evap(
                left_boost=mode_before == "boost" and "fanSpeed" not in fields
            )
        if "zoneList" not in fields or self.state.get("system") == "off":
            return
        current = _numbered(self.state.get("zoneList", ""))
        wanted = _numbered(fields["zoneList"])
        # Zones change in number order, so going up leaves none on for a
        # moment.
        if not switched and current and wanted and max(current) < min(wanted):
            self.fan_off_bug_triggered = True
        self.state["zoneList"] = fields["zoneList"]

    def _settle_evap(self, *, left_boost: bool) -> None:
        """Report only what evap's mode has: a level in thermo, else a fan
        speed, which is 8 in boost."""
        mode = self.state.get("mode")
        if left_boost:
            self.state.pop("fanSpeed", None)
        has, lacks = "fanSpeed", "setPoint"
        if mode == "thermo":
            has, lacks = lacks, has
        self.state.pop(lacks, None)
        if mode == "boost":
            self.state["fanSpeed"] = "8"
        else:
            self._evap[has] = self.state.setdefault(has, self._evap[has])

    def _settle_set_point(self, before: str | None) -> None:
        """Fan only has no set point: one sent with it is lost, and the one
        from `before` comes back with the next mode."""
        kind = self.state.get("type")
        if kind not in ("heat", "cool"):
            return
        if self.state.get("mode") == "fan":
            self.state.pop("setPoint", None)
            if before is not None:
                self.held_set_points[kind] = before
        elif kind in self.held_set_points:
            self.state.setdefault("setPoint", self.held_set_points.pop(kind))

    # -- discovery and connection -------------------------------------

    def _discovered(self, data: bytes) -> None:
        self.discovery_datagrams.append(data)
        try:
            root = ET.fromstring(data.decode())
        except (UnicodeDecodeError, ET.ParseError):
            return
        if root.findtext("get") != "discovery":
            return
        ip = root.findtext("ip")
        if not ip or not self.tcp_port:
            return
        self._spawn(self._connect(ip))

    def _spawn(self, coro) -> asyncio.Task:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _connect(self, ip: str) -> None:
        await self._close_writer()
        try:
            reader, writer = await asyncio.open_connection(ip, self.tcp_port)
        except OSError as error:
            _LOGGER.debug("Simulated unit could not connect back: %s", error)
            return
        self._writer = writer
        self._last_request = asyncio.get_running_loop().time()
        self._dead = False
        self.connections += 1
        timers = [self._spawn(self._push_cycle(writer))]
        if self.close_after is not None:
            timers.append(self._spawn(self._close_after(writer)))
        try:
            await self._send(self.discovery_reply_xml(ip), DISCOVERY_REPLY_DELAY)
            buffer = b""
            while data := await reader.read(4096):
                buffer += data
                while (end := buffer.find(_END)) != -1:
                    end += len(_END)
                    request, buffer = buffer[:end], buffer[end:]
                    if self._is_dead():
                        # As a real unit: a reset, and nothing more.
                        self.idle_resets += 1
                        if self._writer is writer:
                            self._writer = None
                        writer.transport.abort()
                        return
                    self._last_request = asyncio.get_running_loop().time()
                    await self._answer(request, writer)
        except (OSError, asyncio.IncompleteReadError):
            pass
        finally:
            for timer in timers:
                timer.cancel()
            if self._writer is writer:
                self._writer = None
            writer.close()

    async def _push_cycle(self, writer: asyncio.StreamWriter) -> None:
        if self.push_cycle is None:
            return
        while True:
            await asyncio.sleep(self.push_cycle * self.time_scale)
            if self._writer is not writer:
                return
            self.push_now()

    async def _close_after(self, writer: asyncio.StreamWriter) -> None:
        assert self.close_after is not None
        await asyncio.sleep(self.close_after * self.time_scale)
        if self._writer is writer:
            self.close_session()

    def _is_dead(self) -> bool:
        """Whether the live session went without requests for too long."""
        if self._writer is None:
            return False
        if not self._dead and self.idle_limit is not None:
            idle = asyncio.get_running_loop().time() - self._last_request
            self._dead = idle > self.idle_limit * self.time_scale
        return self._dead

    def _write(self, data: bytes) -> None:
        writer = self._writer
        if writer is not None and not writer.is_closing():
            writer.write(data)

    async def _send(self, data: bytes, delay: float) -> None:
        await asyncio.sleep(delay * self.time_scale)
        self._write(data)

    # -- requests ------------------------------------------------------

    async def _answer(self, request: bytes, writer: asyncio.StreamWriter) -> None:
        self.received.append(request)
        try:
            root = ET.fromstring(request.decode())
        except (UnicodeDecodeError, ET.ParseError):
            return
        get = root.findtext("get")
        if get == "installation":
            await self._send(self.installation, INSTALLATION_DELAY)
        elif get == "getzoneinfo":
            await self._send(self.zone_info_xml(), ZONE_INFO_DELAY)
        elif root.findtext("delete") == "connection":
            await self._send(self.zone_info_xml(push=True), DELETE_PUSH_DELAY)
            await asyncio.sleep(DELETE_CLOSE_DELAY * self.time_scale)
            if self.close_after_delete and self._writer is writer:
                self.close_session()
        elif root.findtext("post") == "postzoneinfo":
            fields = {
                child.tag: child.text or "" for child in root if child.tag != "post"
            }
            self.posts.append(fields)
            if not self.answer_posts:
                return
            if self.ack_script:
                delay, result = self.ack_script.pop(0)
            else:
                delay, result = ACK_DELAY, "ok"
            if result == "ok":
                self.apply_post(fields)
                if self.after_post is not None:
                    self.after_post(fields)
            if result is None:
                return
            ack = (
                "<myclimate><response>postzoneinfo</response>"
                f"<result>{result}</result></myclimate>"
            ).encode()
            await self._send(ack, delay)


def _numbered(zone_list: str) -> set[int]:
    return {int(zone) for zone in zone_list.split(",") if zone.isdigit()}


class _DiscoveryListener(asyncio.DatagramProtocol):
    def __init__(self, unit: SimulatedUnit) -> None:
        self._unit = unit

    def datagram_received(self, data: bytes, addr) -> None:
        self._unit._discovered(data)
