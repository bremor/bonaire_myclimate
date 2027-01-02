"""The command queue.

Its own logic runs against an in-memory channel that answers at once, so
no test depends on timing; a few tests run it on a real session against
the simulated unit, for what the two do together.
"""

import asyncio
import functools
import unittest
from dataclasses import replace

from myclimate.discovery import DiscoveryTarget
from myclimate.errors import CommandError, CommandFailure, CommandNotAppliedError
from myclimate.models import ZoneInfo
from myclimate.queue import CommandQueue
from myclimate.server import DeviceServer
from myclimate.session import Session
from myclimate.timings import Timings

from tests.protocol.fakes import FAST, FakeChannel, until
from tests.sim.unit import SimulatedUnit

HOST = "127.0.0.1"


class Rig:
    """A session and a command queue wired together."""

    def __init__(self, unit: SimulatedUnit, timings: Timings, create_task) -> None:
        self.unit = unit
        self.zone_info: ZoneInfo | None = None
        self.pending: list[dict[str, str]] = []
        self.session = Session(
            targets=self.targets,
            create_task=create_task,
            on_zone_info=self.on_zone_info,
            on_change=lambda: None,
            timings=timings,
            server_factory=functools.partial(DeviceServer, host=HOST),
            local_port=0,
        )
        self.queue = CommandQueue(
            channel=self.session.channel,
            zone_info=lambda: self.zone_info,
            create_task=create_task,
            on_pending=lambda pending: self.pending.append(dict(pending)),
            timings=timings,
        )

    async def targets(self):
        return [DiscoveryTarget(HOST, HOST, self.unit.discovery_port)]

    def on_zone_info(self, zone_info):
        self.zone_info = zone_info
        self.queue.zone_info_changed()

    async def start(self):
        await self.session.start()
        self.unit.tcp_port = self.session.port
        self.queue.start()

    async def stop(self):
        await self.queue.stop()
        await self.session.stop()


class SessionQueueTestCase(unittest.IsolatedAsyncioTestCase):
    zone_info_fixture = "zoneinfo_heat.xml"

    async def asyncSetUp(self):
        self.unit = SimulatedUnit(zone_info=self.zone_info_fixture, push_cycle=None)
        await self.unit.start()
        self.tasks: list[asyncio.Task] = []
        self.rig: Rig | None = None

    async def asyncTearDown(self):
        if self.rig is not None:
            await self.rig.stop()
        await self.unit.stop()
        for task in self.tasks:
            self.assertTrue(task.done(), task)

    def create_task(self, coro, name):
        task = asyncio.get_running_loop().create_task(coro, name=name)
        self.tasks.append(task)
        return task

    async def start(self, timings: Timings = FAST, *, wait: bool = True) -> Rig:
        self.rig = Rig(self.unit, timings, self.create_task)
        await self.rig.start()
        if wait:
            await until(lambda: self.rig.session.connected)
        return self.rig


class MemoryTestCase(unittest.IsolatedAsyncioTestCase):
    """A queue on a FakeChannel, live from the start unless told otherwise."""

    zone_info_fixture = "zoneinfo_heat.xml"

    async def asyncSetUp(self):
        self.unit = SimulatedUnit(zone_info=self.zone_info_fixture)
        self.link = FakeChannel(self.unit)
        self.pending: list[dict[str, str]] = []
        self.tasks: list[asyncio.Task] = []
        self.queue: CommandQueue | None = None

    async def asyncTearDown(self):
        if self.queue is not None:
            await self.queue.stop()
        for task in self.tasks:
            self.assertTrue(task.done(), task)

    def create_task(self, coro, name):
        task = asyncio.get_running_loop().create_task(coro, name=name)
        self.tasks.append(task)
        return task

    def start(self, timings: Timings = FAST, *, connect: bool = True) -> CommandQueue:
        self.queue = CommandQueue(
            channel=self.link,
            zone_info=lambda: self.link.zone_info,
            create_task=self.create_task,
            on_pending=lambda pending: self.pending.append(dict(pending)),
            timings=timings,
        )
        self.link.queue = self.queue
        self.queue.start()
        if connect:
            self.link.connect()
        return self.queue


class TestOrder(MemoryTestCase):
    async def test_one_command_at_a_time_in_order(self):
        queue = self.start()
        self.link.gate = asyncio.Event()
        first = asyncio.ensure_future(queue.post({"setPoint": "24"}))
        await until(lambda: self.unit.posts)
        second = asyncio.ensure_future(queue.post({"mode": "econ"}))
        await asyncio.sleep(0.01)
        self.assertEqual(self.unit.posts, [{"setPoint": "24"}])
        self.link.gate.set()
        await asyncio.gather(first, second)
        self.assertEqual(self.unit.posts, [{"setPoint": "24"}, {"mode": "econ"}])

    async def test_refresh_asks_for_zone_info(self):
        queue = self.start()
        self.unit.state["setPoint"] = "20"
        await queue.refresh()
        self.assertEqual(self.link.zone_info.set_point, 20)
        self.assertEqual(self.unit.posts, [])


class TestMerging(MemoryTestCase):
    async def test_waiting_command_absorbs_newer_ones(self):
        queue = self.start()
        first = asyncio.ensure_future(queue.post({"setPoint": "24"}))
        await until(lambda: self.unit.posts)
        later = [
            asyncio.ensure_future(queue.post(fields))
            for fields in ({"setPoint": "25"}, {"mode": "econ"}, {"setPoint": "26"})
        ]
        await asyncio.gather(first, *later)
        self.assertEqual(
            self.unit.posts, [{"setPoint": "24"}, {"setPoint": "26", "mode": "econ"}]
        )

    async def test_noop_not_sent(self):
        queue = self.start()
        await queue.post({"system": "on", "setPoint": "22", "zoneList": "2,1"})
        self.assertEqual(self.unit.posts, [])

    async def test_raw_commands_not_merged(self):
        queue = self.start()
        await asyncio.gather(
            queue.post_raw({"setPoint": "24"}),
            queue.post_raw({"setPoint": "25"}),
        )
        self.assertEqual(self.unit.posts, [{"setPoint": "24"}, {"setPoint": "25"}])


# A window long enough to arrive in, short enough for a test.
WINDOW = replace(FAST, merge_window=0.2)
# A window no test waits out.
LONG_WINDOW = replace(FAST, merge_window=5.0)


class TestMergeWindow(MemoryTestCase):
    async def test_commands_within_the_window_go_out_as_one(self):
        queue = self.start(WINDOW)
        first = asyncio.ensure_future(queue.post({"setPoint": "24"}))
        await asyncio.sleep(0.05)
        self.assertEqual(self.unit.posts, [])
        # Shown at once, while waiting.
        self.assertEqual(queue.pending, {"setPoint": "24"})
        second = asyncio.ensure_future(queue.post({"mode": "econ"}))
        await asyncio.gather(first, second)
        self.assertEqual(self.unit.posts, [{"setPoint": "24", "mode": "econ"}])

    async def test_window_is_fixed_from_the_first_command(self):
        loop = asyncio.get_running_loop()
        sent: list[float] = []
        queue = self.start(replace(FAST, merge_window=0.5))
        self.link.after_post = lambda fields: sent.append(loop.time())
        started = loop.time()
        requests = [asyncio.ensure_future(queue.post({"setPoint": "24"}))]
        for delay, fields in ((0.2, {"mode": "econ"}), (0.2, {"setPoint": "25"})):
            await asyncio.sleep(delay)
            requests.append(asyncio.ensure_future(queue.post(fields)))
        await asyncio.gather(*requests)
        self.assertEqual(self.unit.posts, [{"setPoint": "25", "mode": "econ"}])
        # Not restarted by each arrival, which would send it after ~0.9 s.
        self.assertGreaterEqual(sent[0] - started, 0.49)
        self.assertLess(sent[0] - started, 0.8)

    async def test_no_window_behind_a_command_in_flight(self):
        loop = asyncio.get_running_loop()
        queue = self.start(LONG_WINDOW)
        self.link.gate = asyncio.Event()
        # Raw, so it neither waits nor merges.
        busy = asyncio.ensure_future(queue.post_raw({"setPoint": "21"}))
        await until(lambda: self.unit.posts)
        behind = asyncio.ensure_future(queue.post({"setPoint": "24"}))
        await asyncio.sleep(0.01)
        started = loop.time()
        self.link.gate.set()
        await asyncio.gather(busy, behind)
        self.assertLess(loop.time() - started, 1.0)
        self.assertEqual(self.unit.posts, [{"setPoint": "21"}, {"setPoint": "24"}])

    async def test_refresh_does_not_wait(self):
        loop = asyncio.get_running_loop()
        queue = self.start(LONG_WINDOW)
        started = loop.time()
        await queue.refresh()
        self.assertLess(loop.time() - started, 1.0)

    async def test_refresh_in_between_does_not_split_the_posts(self):
        queue = self.start(WINDOW)
        await asyncio.gather(
            queue.post({"setPoint": "24"}),
            queue.refresh(),
            queue.post({"mode": "econ"}),
        )
        self.assertEqual(self.unit.posts, [{"setPoint": "24", "mode": "econ"}])

    async def test_stop_during_the_window(self):
        loop = asyncio.get_running_loop()
        queue = self.start(LONG_WINDOW)
        request = asyncio.ensure_future(queue.post({"setPoint": "24"}))
        await asyncio.sleep(0.01)
        started = loop.time()
        await queue.stop()
        with self.assertRaises(CommandError) as raised:
            await request
        self.assertEqual(raised.exception.reason, CommandFailure.STOPPED)
        self.assertLess(loop.time() - started, 1.0)
        self.assertEqual(self.unit.posts, [])

    async def test_deadline_counts_during_the_window(self):
        loop = asyncio.get_running_loop()
        queue = self.start(replace(FAST, merge_window=0.4, command_deadline=0.15))
        started = loop.time()
        with self.assertRaises(CommandError) as raised:
            await queue.post({"setPoint": "24"})
        self.assertEqual(raised.exception.reason, CommandFailure.TIMEOUT)
        self.assertLess(loop.time() - started, 0.35)
        # Expired by the window's end: not sent.
        await asyncio.sleep(0.4)
        self.assertEqual(self.unit.posts, [])
        self.assertEqual(queue.pending, {})


class TestTypeSwitchMerging(MemoryTestCase):
    """A type switch lets the unit restore that type's mode and set point."""

    async def test_switch_does_not_merge_into_a_waiting_mode(self):
        # The mode is for the old type: it goes first, then the switch.
        queue = self.start(WINDOW)
        preset = asyncio.ensure_future(queue.post({"mode": "econ"}))
        await asyncio.sleep(0.05)
        await asyncio.gather(preset, queue.post({"system": "on", "type": "cool"}))
        self.assertEqual(
            self.unit.posts, [{"mode": "econ"}, {"system": "on", "type": "cool"}]
        )
        # The unit restored cool's own mode; heat kept econ.
        self.assertEqual(self.link.zone_info.mode, "thermo")
        self.assertEqual(self.unit._remembered["heat"]["mode"], "econ")

    async def test_switch_with_temperature_does_not_merge_into_a_waiting_mode(self):
        queue = self.start(WINDOW)
        preset = asyncio.ensure_future(queue.post({"mode": "econ"}))
        await asyncio.sleep(0.05)
        switch = {"system": "on", "type": "cool", "setPoint": "20"}
        await asyncio.gather(preset, queue.post(switch))
        self.assertEqual(self.unit.posts, [{"mode": "econ"}, switch])

    async def test_switch_with_a_mode_does_not_merge_into_a_waiting_mode(self):
        # Both set a mode, but econ is heat's: merged, heat would lose it.
        queue = self.start(WINDOW)
        preset = asyncio.ensure_future(queue.post({"mode": "econ"}))
        await asyncio.sleep(0.05)
        switch = {"system": "on", "type": "cool", "mode": "thermo"}
        await asyncio.gather(preset, queue.post(switch))
        self.assertEqual(self.unit.posts, [{"mode": "econ"}, switch])
        self.assertEqual(self.unit._remembered["heat"]["mode"], "econ")

    async def test_switch_does_not_merge_into_a_mode_sent_with_its_type(self):
        # Heat chosen again while heating is no switch: econ stays heat's.
        queue = self.start(WINDOW)
        heat = {"system": "on", "type": "heat", "mode": "econ"}
        first = asyncio.ensure_future(queue.post(heat))
        await asyncio.sleep(0.05)
        switch = {"system": "on", "type": "cool", "mode": "thermo"}
        await asyncio.gather(first, queue.post(switch))
        self.assertEqual(self.unit.posts, [heat, switch])

    async def test_switch_replaces_a_waiting_switch(self):
        # Cool, then heat after all: cool is never started.
        queue = self.start(WINDOW)
        cool = {"system": "on", "type": "cool", "mode": "thermo"}
        first = asyncio.ensure_future(queue.post(cool))
        await asyncio.sleep(0.05)
        heat = {"system": "on", "type": "heat", "mode": "econ"}
        await asyncio.gather(first, queue.post(heat))
        self.assertEqual(self.unit.posts, [heat])

    async def test_mode_merges_into_a_waiting_switch(self):
        # A mode chosen after the switch is meant for the new type.
        queue = self.start(WINDOW)
        switch = asyncio.ensure_future(queue.post({"system": "on", "type": "cool"}))
        await asyncio.sleep(0.05)
        await asyncio.gather(switch, queue.post({"mode": "fan"}))
        self.assertEqual(
            self.unit.posts, [{"system": "on", "type": "cool", "mode": "fan"}]
        )

    async def test_overlay_drops_the_old_types_mode(self):
        queue = self.start(LONG_WINDOW)
        requests = [
            asyncio.ensure_future(queue.post({"mode": "econ"})),
            asyncio.ensure_future(queue.post({"system": "on", "type": "cool"})),
        ]
        await until(lambda: queue.pending.get("type") == "cool")
        self.assertEqual(dict(queue.pending), {"system": "on", "type": "cool"})
        await queue.stop()
        await asyncio.gather(*requests, return_exceptions=True)

    async def test_overlay_drops_the_old_set_point_and_keeps_the_zones(self):
        # The zones stay as shown, so a zone change is built from the zones
        # the user sees.
        queue = self.start(LONG_WINDOW)
        requests = [
            asyncio.ensure_future(queue.post({"setPoint": "20", "zoneList": "1"})),
            asyncio.ensure_future(queue.post({"system": "on", "type": "cool"})),
        ]
        await until(lambda: queue.pending.get("type") == "cool")
        self.assertEqual(
            dict(queue.pending), {"zoneList": "1", "system": "on", "type": "cool"}
        )
        await queue.stop()
        await asyncio.gather(*requests, return_exceptions=True)

    async def test_overlay_drops_the_old_set_point_for_a_switch_with_a_mode(self):
        queue = self.start(LONG_WINDOW)
        switch = {"system": "on", "type": "cool", "mode": "fan"}
        requests = [
            asyncio.ensure_future(queue.post({"setPoint": "20"})),
            asyncio.ensure_future(queue.post(switch)),
        ]
        await until(lambda: queue.pending.get("type") == "cool")
        self.assertEqual(dict(queue.pending), switch)
        await queue.stop()
        await asyncio.gather(*requests, return_exceptions=True)

    async def test_overlay_keeps_a_set_point_sent_with_the_switch(self):
        queue = self.start(LONG_WINDOW)
        switch = {"system": "on", "type": "cool", "setPoint": "24"}
        requests = [
            asyncio.ensure_future(queue.post({"mode": "econ", "zoneList": "1"})),
            asyncio.ensure_future(queue.post(switch)),
        ]
        await until(lambda: queue.pending.get("type") == "cool")
        self.assertEqual(dict(queue.pending), {"zoneList": "1", **switch})
        await queue.stop()
        await asyncio.gather(*requests, return_exceptions=True)

    async def test_switch_does_not_merge_into_a_waiting_set_point(self):
        # The set point is per type: it goes first, for heat.
        queue = self.start(WINDOW)
        first = asyncio.ensure_future(queue.post({"setPoint": "20"}))
        await asyncio.sleep(0.05)
        switch = {"system": "on", "type": "cool"}
        await asyncio.gather(first, queue.post(switch))
        self.assertEqual(self.unit.posts, [{"setPoint": "20"}, switch])
        self.assertEqual(self.unit._remembered["heat"]["setPoint"], "20")

    async def test_switch_with_a_mode_does_not_merge_into_a_waiting_set_point(self):
        # Heat's set point goes first; cool keeps its own.
        queue = self.start(WINDOW)
        first = asyncio.ensure_future(queue.post({"setPoint": "20"}))
        await asyncio.sleep(0.05)
        switch = {"system": "on", "type": "cool", "mode": "fan"}
        await asyncio.gather(first, queue.post(switch))
        self.assertEqual(self.unit.posts, [{"setPoint": "20"}, switch])
        self.assertEqual(self.unit._remembered["heat"]["setPoint"], "20")

    async def test_mode_does_not_merge_into_a_setting_it_lacks(self):
        fan_only = {"system": "on", "mode": "fan"}
        heat = {"system": "on", "type": "heat", "mode": "thermo"}
        for setting, mode in (
            ({"setPoint": "24"}, fan_only),
            ({"mode": "econ", "setPoint": "24"}, fan_only),
            ({"fanSpeed": "5"}, heat),
        ):
            with self.subTest(setting=setting):
                queue = self.start(LONG_WINDOW)
                requests = [
                    asyncio.ensure_future(queue.post(fields))
                    for fields in (setting, mode)
                ]
                await asyncio.sleep(0)
                self.assertEqual([i.fields for i in queue._waiting], [setting, mode])
                await queue.stop()
                await asyncio.gather(*requests, return_exceptions=True)

    async def test_heat_mode_merges_into_a_waiting_set_point(self):
        queue = self.start(LONG_WINDOW)
        requests = [
            asyncio.ensure_future(queue.post(fields))
            for fields in ({"setPoint": "24"}, {"mode": "econ"})
        ]
        await asyncio.sleep(0)
        self.assertEqual(
            [i.fields for i in queue._waiting], [{"setPoint": "24", "mode": "econ"}]
        )
        await queue.stop()
        await asyncio.gather(*requests, return_exceptions=True)

    async def test_switch_does_not_merge_into_waiting_zones(self):
        # The zones are heat's: they go first, and cool keeps its own.
        queue = self.start(WINDOW)
        first = asyncio.ensure_future(queue.post({"zoneList": "1"}))
        await asyncio.sleep(0.05)
        switch = {"system": "on", "type": "cool"}
        await asyncio.gather(first, queue.post(switch))
        self.assertEqual(self.unit.posts, [{"zoneList": "1"}, switch])
        self.assertEqual(self.unit._remembered["heat"]["zoneList"], "1")
        self.assertEqual(self.unit.state["zoneList"], "1,2")

    async def test_zones_merge_into_a_waiting_switch(self):
        # Chosen after the switch, so they are cool's: one post. No bridge
        # through heat's zones, which a switch does not need.
        self.unit.state["zoneList"] = "1"
        queue = self.start(WINDOW)
        switch = {"system": "on", "type": "cool", "mode": "thermo"}
        first = asyncio.ensure_future(queue.post(switch))
        await asyncio.sleep(0.05)
        await asyncio.gather(first, queue.post({"zoneList": "2"}))
        self.assertEqual(self.unit.posts, [{**switch, "zoneList": "2"}])
        self.assertEqual(self.unit.state["zoneList"], "2")
        self.assertEqual(self.unit._remembered["heat"]["zoneList"], "1")
        self.assertFalse(self.unit.fan_off_bug_triggered)

    async def test_waiting_switch_with_its_own_settings_is_not_replaced(self):
        # Cool's zones or fan speed would otherwise go to heat.
        queue = self.start(WINDOW)
        heat = {"system": "on", "type": "heat", "mode": "thermo"}
        for mode, own in (("thermo", {"zoneList": "1"}), ("fan", {"fanSpeed": "5"})):
            with self.subTest(own=own):
                self.unit.posts.clear()
                cool = {"system": "on", "type": "cool", "mode": mode}
                requests = []
                for fields in (cool, own, heat):
                    requests.append(asyncio.ensure_future(queue.post(fields)))
                    await asyncio.sleep(0)
                await asyncio.gather(*requests)
                self.assertEqual(self.unit.posts, [{**cool, **own}, heat])

    async def test_switch_with_its_own_set_point_does_not_merge_into_one(self):
        # Each set point is for its own type: heat keeps 20, cool gets 25.
        queue = self.start(WINDOW)
        first = asyncio.ensure_future(queue.post({"setPoint": "20"}))
        await asyncio.sleep(0.05)
        switch = {"system": "on", "type": "cool", "setPoint": "25"}
        await asyncio.gather(first, queue.post(switch))
        self.assertEqual(self.unit.posts, [{"setPoint": "20"}, switch])
        self.assertEqual(self.unit._remembered["heat"]["setPoint"], "20")
        self.assertEqual(self.link.zone_info.set_point, 25)

    async def test_same_type_is_not_a_switch(self):
        # Heat chosen while heating changes no type: the mode stands, in
        # the overlay and merged.
        queue = self.start(WINDOW)
        preset = asyncio.ensure_future(queue.post({"mode": "econ"}))
        await asyncio.sleep(0.05)
        heat = asyncio.ensure_future(queue.post({"system": "on", "type": "heat"}))
        await until(lambda: queue.pending.get("type") == "heat")
        self.assertEqual(
            dict(queue.pending), {"mode": "econ", "system": "on", "type": "heat"}
        )
        await asyncio.gather(preset, heat)
        self.assertEqual(
            self.unit.posts, [{"mode": "econ", "system": "on", "type": "heat"}]
        )

    async def test_switch_after_a_waiting_switch_compares_with_its_type(self):
        # Cool with fan only waiting, then heat: heat is a switch from cool.
        queue = self.start(WINDOW)
        cool = {"system": "on", "type": "cool", "mode": "fan"}
        first = asyncio.ensure_future(queue.post(cool))
        await asyncio.sleep(0.05)
        await asyncio.gather(first, queue.post({"system": "on", "type": "heat"}))
        self.assertEqual(self.unit.posts, [cool, {"system": "on", "type": "heat"}])

    async def test_switch_compares_with_the_type_in_flight(self):
        # Cool in flight, a set point for cool waiting, then heat: heat is a
        # switch from cool, so cool's set point goes first.
        queue = self.start()
        self.link.gate = asyncio.Event()
        cool = {"system": "on", "type": "cool"}
        sent = asyncio.ensure_future(queue.post(cool))
        await until(lambda: self.unit.posts)
        set_point = asyncio.ensure_future(queue.post({"setPoint": "20"}))
        heat = asyncio.ensure_future(queue.post({"system": "on", "type": "heat"}))
        await asyncio.sleep(0.01)
        self.link.gate.set()
        await asyncio.gather(sent, set_point, heat)
        self.assertEqual(
            self.unit.posts,
            [cool, {"setPoint": "20"}, {"system": "on", "type": "heat"}],
        )
        self.assertEqual(self.unit._remembered["cool"]["setPoint"], "20")
        self.assertEqual(self.unit.state["setPoint"], "22")


class TestOffNeverMerges(MemoryTestCase):
    """A post with system off never merges with another."""

    async def on_then_20_and_off(self, acks: list[str]) -> list[object]:
        # Off, then: on (in flight), and 20 and off while it is.
        self.unit.state["system"] = "off"
        queue = self.start()
        self.link.acks = acks
        self.link.gate = asyncio.Event()
        on = asyncio.ensure_future(queue.post({"system": "on"}))
        await until(lambda: self.unit.posts)
        twenty = asyncio.ensure_future(queue.post({"setPoint": "20"}))
        off = asyncio.ensure_future(queue.post({"system": "off"}))
        await until(lambda: queue.pending.get("system") == "off")
        self.link.gate.set()
        results = await asyncio.gather(on, twenty, off, return_exceptions=True)
        # 20 is sent while on, then off: not one post turning it off.
        self.assertEqual(
            self.unit.posts,
            [{"system": "on"}, {"setPoint": "20"}, {"system": "off"}],
        )
        return results

    async def test_on_then_20_and_off(self):
        results = await self.on_then_20_and_off([])
        self.assertEqual(results, [None, None, None])
        self.assertEqual(self.link.zone_info.system, "off")
        self.assertEqual(self.link.zone_info.set_point, 20)

    async def test_failed_20_does_not_fail_off(self):
        on, twenty, off = await self.on_then_20_and_off(["ok", "error"])
        self.assertIsNone(on)
        self.assertIsInstance(twenty, CommandError)
        self.assertEqual(twenty.reason, CommandFailure.REJECTED)
        self.assertIsNone(off)

    async def test_failed_off_does_not_fail_20(self):
        on, twenty, off = await self.on_then_20_and_off(["ok", "ok", "error"])
        self.assertIsNone(on)
        self.assertIsNone(twenty)
        self.assertIsInstance(off, CommandError)
        self.assertEqual(off.reason, CommandFailure.REJECTED)

    async def test_waiting_off_absorbs_nothing_after_it(self):
        queue = self.start()
        self.link.gate = asyncio.Event()
        busy = asyncio.ensure_future(queue.post_raw({"setPoint": "21"}))
        await until(lambda: self.unit.posts)
        off = asyncio.ensure_future(queue.post({"system": "off"}))
        econ = asyncio.ensure_future(queue.post({"mode": "econ"}))
        await until(lambda: queue.pending.get("mode") == "econ")
        self.link.gate.set()
        await asyncio.gather(busy, off, econ)
        self.assertEqual(
            self.unit.posts,
            [{"setPoint": "21"}, {"system": "off"}, {"mode": "econ"}],
        )

    async def test_off_reaching_an_idle_queue_does_not_wait(self):
        loop = asyncio.get_running_loop()
        queue = self.start(LONG_WINDOW)
        started = loop.time()
        await queue.post({"system": "off"})
        self.assertLess(loop.time() - started, 1.0)
        self.assertEqual(self.unit.posts, [{"system": "off"}])

    async def test_off_within_the_window_goes_out_on_its_own(self):
        queue = self.start(WINDOW)
        await asyncio.gather(
            queue.post({"setPoint": "24"}),
            queue.post({"mode": "econ"}),
            queue.post({"system": "off"}),
        )
        self.assertEqual(
            self.unit.posts,
            [{"setPoint": "24", "mode": "econ"}, {"system": "off"}],
        )


class TestZoneBridge(MemoryTestCase):
    zone_info_fixture = "zoneinfo_cool.xml"  # cool, zone 1

    async def test_overlay_keeps_target_zones_while_bridging(self):
        queue = self.start()
        overlays = []
        self.link.after_post = lambda fields: overlays.append(dict(queue.pending))
        await queue.post({"zoneList": "2"})
        self.assertEqual(self.unit.posts, [{"zoneList": "1,2"}, {"zoneList": "2"}])
        self.assertFalse(self.unit.fan_off_bug_triggered)
        # Also while the second step is sent, after the union was reported.
        self.assertEqual(overlays, [{"zoneList": "2"}, {"zoneList": "2"}])
        self.assertEqual(self.pending[-1], {})

    async def test_overlapping_zone_change_sent_directly(self):
        queue = self.start()
        await queue.post({"zoneList": "1,2"})
        self.assertEqual(self.unit.posts, [{"zoneList": "1,2"}])

    async def test_raw_zone_change_sent_as_given(self):
        queue = self.start()
        await queue.post_raw({"zoneList": "2"})
        self.assertEqual(self.unit.posts, [{"zoneList": "2"}])
        self.assertTrue(self.unit.fan_off_bug_triggered)

    async def test_swap_down_sent_directly(self):
        self.unit.state["zoneList"] = "2"
        queue = self.start()
        await queue.post({"zoneList": "1"})
        self.assertEqual(self.unit.posts, [{"zoneList": "1"}])
        self.assertFalse(self.unit.fan_off_bug_triggered)

    async def test_interleaved_zones_sent_directly(self):
        # 1 off, 2 on, 3 off: zone 3 is still on when zone 1 goes off.
        self.unit.state["zoneList"] = "1,3"
        queue = self.start()
        await queue.post({"zoneList": "2"})
        self.assertEqual(self.unit.posts, [{"zoneList": "2"}])
        self.assertFalse(self.unit.fan_off_bug_triggered)

    async def test_every_zone_up_goes_through_union(self):
        self.unit.state["zoneList"] = "1"
        queue = self.start()
        await queue.post({"zoneList": "2,3"})
        self.assertEqual(self.unit.posts, [{"zoneList": "1,2,3"}, {"zoneList": "2,3"}])
        self.assertFalse(self.unit.fan_off_bug_triggered)

    async def test_zones_that_are_not_numbers_are_bridged(self):
        self.unit.state["zoneList"] = "A"
        queue = self.start()
        await queue.post({"zoneList": "1"})
        self.assertEqual(self.unit.posts, [{"zoneList": "1,A"}, {"zoneList": "1"}])

    async def test_swap_beside_common_goes_through_union(self):
        # Common stays on in both, so only the numbered zones swap entirely.
        self.unit.state["zoneList"] = "Common,1"
        queue = self.start()
        await queue.post({"zoneList": "2,Common"})
        self.assertEqual(
            self.unit.posts, [{"zoneList": "1,2,Common"}, {"zoneList": "2,Common"}]
        )
        self.assertFalse(self.unit.fan_off_bug_triggered)

    async def test_swap_down_beside_common_sent_directly(self):
        self.unit.state["zoneList"] = "Common,2"
        queue = self.start()
        await queue.post({"zoneList": "1,Common"})
        self.assertEqual(self.unit.posts, [{"zoneList": "1,Common"}])

    async def test_not_bridged_with_a_type_switch(self):
        # Cool's zone 1 says nothing about heat's zones.
        queue = self.start()
        switch = {"system": "on", "type": "heat", "zoneList": "2"}
        await queue.post(switch)
        self.assertEqual(self.unit.posts, [switch])
        self.assertFalse(self.unit.fan_off_bug_triggered)
        self.assertEqual(self.unit.state["type"], "heat")

    async def test_zones_changed_elsewhere_on_the_way_stand(self):
        queue = self.start()

        def wall_change(fields):
            self.link.after_post = None
            self.unit.state["zoneList"] = "3"

        self.link.after_post = wall_change
        await queue.post({"zoneList": "2"})
        self.assertEqual(self.unit.posts, [{"zoneList": "1,2"}])
        self.assertEqual(self.unit.state["zoneList"], "3")
        self.assertEqual(self.pending[-1], {})

    async def test_zones_changed_while_reconnecting_stand(self):
        queue = self.start()
        self.link.acks = ["hang"]
        sent = asyncio.ensure_future(queue.post({"zoneList": "2"}))
        await until(lambda: self.unit.posts)
        self.link.lose()
        self.unit.state["zoneList"] = "3"  # set at the wall meanwhile
        self.link.connect()
        # The new session's zone info shows the wall's zones at once.
        self.assertEqual(dict(queue.pending), {})
        await sent
        self.assertEqual(self.unit.posts, [{"zoneList": "1,2"}])
        self.assertEqual(self.unit.state["zoneList"], "3")

    async def test_bridge_planned_again_after_reconnecting(self):
        queue = self.start()
        self.link.acks = ["ok", "hang"]
        sent = asyncio.ensure_future(queue.post({"zoneList": "2"}))
        await until(lambda: len(self.unit.posts) == 2)
        self.link.lose()
        self.unit.state["zoneList"] = "1"  # back to zone 1 meanwhile
        self.link.connect()
        await sent
        self.assertEqual(
            self.unit.posts,
            [{"zoneList": "1,2"}, {"zoneList": "2"}] * 2,
        )
        self.assertEqual(self.unit.state["zoneList"], "2")
        self.assertFalse(self.unit.fan_off_bug_triggered)

    async def test_first_step_failing_leaves_the_zones(self):
        queue = self.start()
        self.link.acks = ["error"]
        with self.assertRaises(CommandError) as raised:
            await queue.post({"zoneList": "2"})
        self.assertEqual(raised.exception.reason, CommandFailure.REJECTED)
        self.assertEqual(self.unit.posts, [{"zoneList": "1,2"}])
        self.assertEqual(self.unit.state["zoneList"], "1")

    async def test_second_step_failing_leaves_the_union(self):
        # Both zones on: the fan keeps running, and the caller is told.
        queue = self.start()
        self.link.acks = ["ok", "error"]
        with self.assertRaises(CommandError) as raised:
            await queue.post({"zoneList": "2"})
        self.assertEqual(raised.exception.reason, CommandFailure.REJECTED)
        self.assertEqual(self.unit.posts, [{"zoneList": "1,2"}, {"zoneList": "2"}])
        self.assertEqual(self.unit.state["zoneList"], "1,2")
        self.assertFalse(self.unit.fan_off_bug_triggered)


class TestVerification(MemoryTestCase):
    zone_info_fixture = "zoneinfo_cool.xml"  # cool, set point 23

    async def test_concurrent_wall_change_wins(self):
        queue = self.start()

        def wall_change(fields):
            self.link.after_post = None
            self.unit.state["setPoint"] = "20"

        self.link.after_post = wall_change
        await queue.post({"setPoint": "22"})
        self.assertEqual(self.link.zone_info.set_point, 20)

    async def test_stale_push_before_ack_is_not_confirmation(self):
        queue = self.start()
        stale = self.unit.zone_info_xml(push=True)

        def push_stale_state(fields):
            self.link.after_post = None
            self.link.publish(stale)

        self.link.after_post = push_stale_state
        await queue.post({"setPoint": "22"})
        self.assertEqual(self.unit.posts, [{"setPoint": "22"}])
        self.assertEqual(self.link.zone_info.set_point, 22)

    async def test_wall_change_while_pending_replaces_overlay(self):
        queue = self.start()

        def wall_change(fields):
            self.link.after_post = None
            self.unit.state["setPoint"] = "20"
            self.link.push()

        self.link.after_post = wall_change
        await queue.post({"setPoint": "22", "mode": "fan"})
        # The wall's set point shows; the mode stays requested.
        self.assertEqual(
            self.pending, [{"setPoint": "22", "mode": "fan"}, {"mode": "fan"}, {}]
        )

    async def test_wall_change_while_reconnecting_is_not_undone(self):
        queue = self.start()
        self.link.acks = ["timeout"]
        command = asyncio.ensure_future(queue.post({"setPoint": "22", "mode": "econ"}))
        await until(lambda: self.unit.posts)
        self.unit.state["setPoint"] = "20"
        self.link.connect()
        await command
        # The wall's set point stands; the mode is still wanted.
        self.assertEqual(
            self.unit.posts, [{"setPoint": "22", "mode": "econ"}, {"mode": "econ"}]
        )
        self.assertEqual(self.unit.state["setPoint"], "20")

    async def test_rejected_command(self):
        queue = self.start()
        self.link.acks = ["error"]
        with self.assertRaises(CommandError) as raised:
            await queue.post({"setPoint": "22"})
        self.assertEqual(raised.exception.reason, CommandFailure.REJECTED)

    async def test_raw_command_not_verified(self):
        self.unit.state["system"] = "off"
        queue = self.start()
        await queue.post_raw({"zoneList": "1,2"})
        self.assertEqual(self.unit.state["zoneList"], "1")

    async def test_raw_command_is_followed_by_a_refresh(self):
        queue = self.start()
        await queue.post_raw({"setPoint": "24"})
        # Done at the ack; the state follows without a keep-alive or push.
        await until(lambda: self.link.zone_info.set_point == 24)

    async def test_command_after_a_raw_one_sees_its_effect(self):
        # Also with a refresh already waiting, behind the command.
        for refresh in (False, True):
            with self.subTest(refresh=refresh):
                self.unit.state["setPoint"] = "23"
                self.unit.posts.clear()
                queue = self.start()
                self.link.gate = asyncio.Event()
                raw = asyncio.ensure_future(queue.post_raw({"setPoint": "25"}))
                await until(lambda: self.unit.posts)
                waiting = [asyncio.ensure_future(queue.post({"setPoint": "23"}))]
                if refresh:
                    waiting.append(asyncio.ensure_future(queue.refresh()))
                await asyncio.sleep(0)
                self.link.gate.set()
                await asyncio.gather(raw, *waiting)
                # 23 was the state before the raw command, not after it.
                self.assertEqual(
                    self.unit.posts, [{"setPoint": "25"}, {"setPoint": "23"}]
                )
                await queue.stop()

    async def test_raw_command_done_when_the_refresh_cannot_run(self):
        # The ack came and the session ended: the command is done and is
        # not sent again; the refresh waits for the next session.
        queue = self.start()
        before = self.link.zone_info.set_point
        self.link.after_post = lambda fields: self.link.lose()
        await queue.post_raw({"setPoint": "24"})
        self.assertEqual(self.link.zone_info.set_point, before)
        self.link.connect()
        await queue.refresh()
        self.assertEqual(self.unit.posts, [{"setPoint": "24"}])


class TestDeadlines(MemoryTestCase):
    async def test_deadline_counts_from_request(self):
        queue = self.start(replace(FAST, command_deadline=0.4))
        # Both hang: the second's deadline is a moment after the first's, so
        # its turn may come just before its deadline, and it must time out
        # either way.
        self.link.acks = ["hang", "hang"]
        loop = asyncio.get_running_loop()
        started = loop.time()
        first = asyncio.ensure_future(queue.post({"setPoint": "24"}))
        # Raw, so it queues behind the first instead of merging into it.
        second = asyncio.ensure_future(queue.post_raw({"setPoint": "25"}))
        results = await asyncio.gather(first, second, return_exceptions=True)
        for result in results:
            self.assertIsInstance(result, CommandError)
            self.assertEqual(result.reason, CommandFailure.TIMEOUT)

        # Callers time out on their own; a refresh runs only once the queue
        # is free, so this shows the second did not get a deadline of its
        # own once the first gave up.
        try:
            await queue.refresh()
        except CommandError:
            self.fail("the queue was still busy with the second command")
        self.assertLess(loop.time() - started, 0.4 + 0.3)

    async def test_caller_that_gave_up_hears_nothing_later(self):
        errors = []
        loop = asyncio.get_running_loop()
        loop.set_exception_handler(lambda _, context: errors.append(context))
        queue = self.start(replace(FAST, command_deadline=0.2))
        self.link.acks = ["hang", "hang"]
        busy = asyncio.ensure_future(queue.post_raw({"setPoint": "21"}))
        await until(lambda: self.unit.posts)
        first = asyncio.ensure_future(queue.post({"setPoint": "24"}))
        await asyncio.sleep(0.1)
        # Merged into the first: the command now runs past its deadline.
        second = asyncio.ensure_future(queue.post({"setPoint": "25"}))
        results = await asyncio.gather(busy, first, second, return_exceptions=True)
        await asyncio.sleep(0)

        for result in results:
            self.assertIsInstance(result, CommandError)
            self.assertEqual(result.reason, CommandFailure.TIMEOUT)
        self.assertEqual(errors, [])

    async def test_never_answered_fails_after_its_attempts(self):
        queue = self.start(replace(FAST, command_attempts=3))
        self.link.acks = ["timeout"] * 100
        request = asyncio.ensure_future(queue.post({"setPoint": "24"}))
        for count in (1, 2):
            await until(lambda count=count: len(self.unit.posts) == count)
            self.link.connect()
        with self.assertRaises(CommandError) as raised:
            await request
        self.assertEqual(raised.exception.reason, CommandFailure.TIMEOUT)
        self.assertIn("after 3 attempts", str(raised.exception))
        self.assertEqual(len(self.unit.posts), 3)


class TestQueueLifecycle(MemoryTestCase):
    async def test_command_waits_for_first_session(self):
        queue = self.start(connect=False)
        request = asyncio.ensure_future(queue.post({"setPoint": "24"}))
        await asyncio.sleep(0)
        self.assertEqual(self.unit.posts, [])
        self.link.connect()
        await request
        self.assertEqual(self.unit.posts, [{"setPoint": "24"}])

    async def test_post_without_answer_resends_on_the_next_session(self):
        queue = self.start()
        self.link.acks = ["timeout"]
        request = asyncio.ensure_future(queue.post({"setPoint": "24"}))
        await until(lambda: self.unit.posts)
        await asyncio.sleep(0)
        self.assertEqual(len(self.unit.posts), 1)  # waits for a new session
        self.link.connect()
        await request
        self.assertEqual(self.unit.posts, [{"setPoint": "24"}, {"setPoint": "24"}])

    async def test_lost_session_resends_on_the_next(self):
        queue = self.start()
        self.link.acks = ["hang"]  # the first post is never answered
        request = asyncio.ensure_future(queue.post({"setPoint": "24"}))
        await until(lambda: self.unit.posts)
        self.link.lose()
        self.link.connect()
        await request
        self.assertEqual(self.unit.posts, [{"setPoint": "24"}, {"setPoint": "24"}])
        self.assertEqual(self.link.zone_info.set_point, 24)

    async def test_send_on_closed_connection_keeps_the_attempt(self):
        queue = self.start(replace(FAST, command_attempts=1))
        self.link.acks = ["closing"]
        request = asyncio.ensure_future(queue.post({"setPoint": "24"}))
        await until(lambda: not self.link.acks)
        self.assertEqual(self.unit.posts, [])
        self.link.connect()
        await request
        self.assertEqual(self.unit.posts, [{"setPoint": "24"}])

    async def test_pending_follows_queue(self):
        queue = self.start()
        await asyncio.gather(
            queue.post({"setPoint": "24"}), queue.post({"mode": "econ"})
        )
        self.assertEqual(
            self.pending,
            [{"setPoint": "24"}, {"setPoint": "24", "mode": "econ"}, {}],
        )

    async def test_stop_fails_queued_commands(self):
        queue = self.start()
        self.link.acks = ["hang"]
        first = asyncio.ensure_future(queue.post({"setPoint": "24"}))
        second = asyncio.ensure_future(queue.post_raw({"setPoint": "25"}))
        await until(lambda: self.unit.posts)
        await queue.stop()
        for task in (first, second):
            with self.assertRaises(CommandError) as raised:
                await task
            self.assertEqual(raised.exception.reason, CommandFailure.STOPPED)
        with self.assertRaises(CommandError):
            await queue.post({"setPoint": "26"})


class TestWithSession(SessionQueueTestCase):
    """The queue and a real session against the simulated unit."""

    async def test_six_setpoints_merge_into_one_post(self):
        rig = await self.start()
        await asyncio.gather(
            *(rig.queue.post({"setPoint": str(value)}) for value in range(20, 26))
        )
        self.assertEqual(self.unit.posts, [{"setPoint": "25"}])
        self.assertEqual(rig.zone_info.set_point, 25)

    async def test_send_on_closing_connection_does_not_burn_attempts(self):
        rig = await self.start(replace(FAST, command_attempts=1))
        server = rig.session.server
        # Our side starts closing; the server hears of it only later.
        server._current.transport.close()
        await rig.queue.post({"setPoint": "24"})
        self.assertEqual(self.unit.posts, [{"setPoint": "24"}])
        self.assertEqual(self.unit.connections, 2)

    async def test_command_on_a_dead_session_goes_out_on_the_next(self):
        # Keep-alive off: the session dies idle, unknown to us until the
        # unit resets the connection at the post.
        self.unit.idle_limit = 10.0  # 0.1 s
        rig = await self.start(replace(FAST, keepalive_interval=30.0))
        await asyncio.sleep(0.2)
        await rig.queue.post({"setPoint": "24"})
        self.assertEqual(self.unit.idle_resets, 1)
        self.assertEqual(self.unit.posts, [{"setPoint": "24"}])
        self.assertEqual(self.unit.connections, 2)
        self.assertEqual(rig.zone_info.set_point, 24)

    async def test_never_acked_post_fails_after_its_attempts_and_session_recovers(
        self,
    ):
        rig = await self.start()
        self.unit.answer_posts = False
        with self.assertRaises(CommandError) as raised:
            await rig.queue.post({"setPoint": "24"})
        self.assertEqual(raised.exception.reason, CommandFailure.TIMEOUT)
        self.assertEqual(len(self.unit.posts), 3)
        # Each unanswered attempt ended its session; the next one is live.
        self.unit.answer_posts = True
        await until(lambda: rig.session.connected)
        await rig.queue.post({"setPoint": "25"})
        self.assertEqual(rig.zone_info.set_point, 25)
        self.assertEqual(self.unit.connections, 4)

    async def test_command_queued_while_the_session_is_down_goes_out(self):
        rig = await self.start(replace(FAST, command_attempts=1))
        self.unit.close_session()
        await until(lambda: not rig.session.connected)
        await rig.queue.post({"setPoint": "24"})
        self.assertEqual(self.unit.posts, [{"setPoint": "24"}])
        self.assertEqual(rig.zone_info.set_point, 24)

    async def test_command_without_ack_goes_out_on_the_next_session(self):
        rig = await self.start()
        self.unit.ack_script = [(0.0, None)]  # the first post gets no ack
        await rig.queue.post({"setPoint": "24"})
        self.assertEqual(self.unit.posts, [{"setPoint": "24"}] * 2)
        self.assertEqual(self.unit.connections, 2)
        self.assertEqual(rig.zone_info.set_point, 24)

    async def test_keepalive_never_comes_between_a_post_and_its_check(self):
        rig = await self.start(
            replace(FAST, keepalive_interval=0.1, command_ack_timeout=0.5)
        )
        # The ack comes 0.2 s after the post, past the keep-alive interval.
        self.unit.ack_script = [(20.0, "ok")]
        await rig.queue.post({"setPoint": "24"})

        received = self.unit.received
        post = next(i for i, r in enumerate(received) if b"<post>" in r)
        # Only the command's own zone info request since the post.
        self.assertEqual(len(received), post + 2)
        self.assertIn(b"getzoneinfo", received[post + 1])

    async def test_refresh_waits_for_session_and_merges(self):
        rig = await self.start(wait=False)
        await asyncio.gather(rig.queue.refresh(), rig.queue.refresh())
        requests = [r for r in self.unit.received if b"getzoneinfo" in r]
        # One for the handshake, one for the merged refresh.
        self.assertEqual(len(requests), 2)


class TestWithSessionCool(SessionQueueTestCase):
    zone_info_fixture = "zoneinfo_cool.xml"  # cool, zone 1, set point 23

    async def test_disjoint_zone_change_goes_through_union(self):
        rig = await self.start()
        await rig.queue.post({"zoneList": "2"})
        self.assertEqual(self.unit.posts, [{"zoneList": "1,2"}, {"zoneList": "2"}])
        self.assertFalse(self.unit.fan_off_bug_triggered)
        self.assertEqual(rig.zone_info.zone_list, ("2",))

    async def test_zone_change_while_off_not_applied(self):
        self.unit.state["system"] = "off"
        rig = await self.start()
        with (
            self.assertLogs("myclimate.queue", "WARNING"),
            self.assertRaises(CommandNotAppliedError) as raised,
        ):
            await rig.queue.post({"zoneList": "1,2"})
        self.assertEqual(raised.exception.reason, CommandFailure.NOT_APPLIED)
        self.assertEqual(raised.exception.fields, {"zoneList": ("1", "1,2")})
        self.assertEqual(self.unit.posts, [{"zoneList": "1,2"}])  # not retried


if __name__ == "__main__":
    unittest.main()
