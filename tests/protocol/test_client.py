"""The client facade against the simulated unit over loopback."""

import asyncio
import functools
import socket
import time
import unittest
import xml.etree.ElementTree as ET
from dataclasses import replace

from myclimate import commands
from myclimate.client import MyClimateClient, MyClimateState
from myclimate.discovery import DiscoveryTarget
from myclimate.errors import (
    CommandError,
    CommandFailure,
    CommandNotAppliedError,
    InvalidCommandError,
)
from myclimate.models import ZoneInfo
from myclimate.server import DeviceServer
from myclimate.timings import Timings

from tests.protocol.fakes import FAST, until
from tests.protocol.test_session import HOST
from tests.sim.unit import SimulatedUnit

SERIAL = "000-0000-000001"


class ClientTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.unit = SimulatedUnit(push_cycle=None)
        await self.unit.start()
        self.states: list[MyClimateState] = []
        self.tasks: list[asyncio.Task] = []
        self.client: MyClimateClient | None = None

    async def asyncTearDown(self):
        if self.client is not None:
            await self.client.stop()
        await self.unit.stop()
        for task in self.tasks:
            self.assertTrue(task.done(), task)

    def create_task(self, coro, name):
        task = asyncio.get_running_loop().create_task(coro, name=name)
        self.tasks.append(task)
        return task

    async def targets(self):
        return [DiscoveryTarget(HOST, HOST, self.unit.discovery_port)]

    def make_client(
        self, timings: Timings = FAST, local_port: int = 0, on_state=None
    ) -> MyClimateClient:
        self.client = MyClimateClient(
            targets=self.targets,
            on_state=on_state or self.states.append,
            create_task=self.create_task,
            timings=timings,
            server_factory=functools.partial(DeviceServer, host=HOST),
            local_port=local_port,
        )
        return self.client

    async def start(self, timings: Timings = FAST, on_state=None) -> MyClimateClient:
        client = self.make_client(timings, on_state=on_state)
        await client.start()
        self.unit.tcp_port = client.local_port
        async with asyncio.timeout(2):
            await client.wait_ready()
        return client


class TestLifecycle(ClientTestCase):
    async def test_ready_state(self):
        client = await self.start()
        state = client.state
        self.assertTrue(state.connected)
        self.assertEqual(state.reconnect_failures, 0)
        self.assertEqual(state.discovery.serial, SERIAL)
        self.assertEqual(state.installation.zone_names["1"], "Living Rooms")
        self.assertEqual(state.zone_info.set_point, 22)
        self.assertEqual(dict(state.pending), {})
        self.assertIs(self.states[-1], state)

    async def test_first_state_is_complete(self):
        """The handshake's zone info is published with the installation."""
        await self.start()
        first = self.states[0]
        self.assertTrue(first.connected)
        self.assertIsNotNone(first.zone_info)
        self.assertIsNotNone(first.installation)
        self.assertIsNotNone(first.discovery)

    async def test_lost_session_reported(self):
        client = await self.start()
        self.unit.tcp_port = 0  # the unit stops connecting back
        self.unit.close_session()
        await until(lambda: not client.state.connected)
        self.assertFalse(self.states[-1].connected)
        await until(lambda: client.state.reconnect_failures > 0)

    async def test_wait_ready_times_out(self):
        client = self.make_client()
        await client.start()  # the unit is never told the port
        with self.assertRaises(TimeoutError):
            async with asyncio.timeout(0.05):
                await client.wait_ready()

    async def test_start_raises_if_port_busy(self):
        with socket.socket() as busy:
            busy.bind((HOST, 0))
            busy.listen()
            client = self.make_client(local_port=busy.getsockname()[1])
            with self.assertRaises(OSError):
                await client.start()
        self.assertEqual(self.tasks, [])

    def free_port(self) -> int:
        with socket.socket() as probe:
            probe.bind((HOST, 0))
            return probe.getsockname()[1]

    async def assert_port_free(self, port: int):
        server = DeviceServer(lambda *_: None, lambda _: None, host=HOST, port=port)
        await server.start()
        await server.stop()

    async def test_stop_during_start_releases_port(self):
        port = self.free_port()
        client = self.make_client(local_port=port)
        await asyncio.gather(client.start(), client.stop())
        for task in self.tasks:
            self.assertTrue(task.done(), task)
        await self.assert_port_free(port)
        await client.start()  # a stopped client stays stopped
        await self.assert_port_free(port)

    async def test_stop_cancelled_in_queue_stop_still_releases_port(self):
        client = await self.start()
        port = client.local_port
        stop_queue = client._queue.stop
        entered = asyncio.Event()

        async def slow_queue_stop():
            await stop_queue()
            entered.set()
            await asyncio.Event().wait()

        client._queue.stop = slow_queue_stop
        stopping = asyncio.ensure_future(client.stop())
        await entered.wait()
        stopping.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await stopping
        for task in self.tasks:
            self.assertTrue(task.done(), task)
        await self.assert_port_free(port)
        # A cancelled stop still leaves the client not ready and disconnected.
        with self.assertRaises(TimeoutError):
            async with asyncio.timeout(0.1):
                await client.wait_ready()
        self.assertFalse(self.states[-1].connected)

    async def test_failed_start_can_be_retried(self):
        with socket.socket() as busy:
            busy.bind((HOST, 0))
            busy.listen()
            client = self.make_client(local_port=busy.getsockname()[1])
            with self.assertRaises(OSError):
                await client.start()
        await client.start()
        self.unit.tcp_port = client.local_port
        async with asyncio.timeout(2):
            await client.wait_ready()

    async def test_started_while_listening(self):
        client = self.make_client()
        self.assertFalse(client.started)
        await client.start()
        self.assertTrue(client.started)
        await client.stop()
        self.assertFalse(client.started)

    async def test_stop_before_session_reports_disconnected(self):
        client = self.make_client()
        await client.start()
        await client.stop()
        self.assertEqual(len(self.states), 1)
        self.assertFalse(self.states[-1].connected)

    async def test_stop_can_wait_for_the_unit_to_close(self):
        self.unit.close_after_delete = False
        client = await self.start(replace(FAST, quiet_period=0.3))
        started = time.monotonic()
        await client.stop(wait_for_close=True)
        self.assertGreaterEqual(time.monotonic() - started, 0.25)
        self.assertFalse(self.states[-1].connected)

    async def test_messages_ignored_once_stopping(self):
        client = await self.start()
        zone_info = ZoneInfo.from_xml(ET.fromstring(self.unit.zone_info_xml(push=True)))
        await client.stop()
        count = len(self.states)
        client._zone_info_received(zone_info)
        self.assertEqual(len(self.states), count)

    async def test_stop_fails_waiting_commands(self):
        client = await self.start(replace(FAST, command_deadline=5.0))
        self.unit.answer_posts = False
        loop = asyncio.get_running_loop()
        requests = [
            asyncio.ensure_future(client.send({"setPoint": "24"})),
            asyncio.ensure_future(client.send_raw({"setPoint": "25"})),
            asyncio.ensure_future(client.refresh()),
        ]
        await until(lambda: self.unit.posts)
        started = loop.time()
        await asyncio.gather(client.stop(), client.stop())
        results = await asyncio.gather(*requests, return_exceptions=True)

        self.assertLess(loop.time() - started, 1.0)
        for result in results:
            self.assertIsInstance(result, CommandError)
            self.assertEqual(result.reason, CommandFailure.STOPPED)
        self.assertFalse(self.states[-1].connected)
        self.assertEqual(dict(self.states[-1].pending), {})
        count = len(self.states)
        await client.stop()
        self.assertEqual(len(self.states), count)
        with self.assertRaises(CommandError):
            await client.send({"setPoint": "26"})

    async def test_every_zone_info_reported(self):
        # No keep-alive during the test: only the two pushes arrive.
        await self.start(replace(FAST, keepalive_interval=60.0))
        count = len(self.states)
        self.unit.push_now()
        self.unit.push_now()
        await until(lambda: len(self.states) >= count + 2)
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.states), count + 2)
        # The second push changes nothing, and is reported all the same.
        self.assertEqual(self.states[-1], self.states[-2])


class TestTraffic(ClientTestCase):
    async def test_traffic_logged_masked(self):
        with self.assertLogs("myclimate.client", "DEBUG") as logs:
            await self.start()
        traffic = [line for line in logs.output if "myclimate.client:out: " in line]
        self.assertTrue(traffic)
        self.assertTrue(any("<serial>***</serial>" in line for line in logs.output))
        self.assertFalse(any(SERIAL in line or HOST in line for line in logs.output))


class TestFailingSince(ClientTestCase):
    async def test_failing_since_while_reconnecting(self):
        before = time.monotonic()
        client = await self.start()
        self.assertIsNone(client.state.failing_since)
        self.unit.tcp_port = 0  # never connects back again
        self.unit.close_session()
        await until(lambda: client.state.reconnect_failures >= 1)
        self.assertGreaterEqual(client.state.failing_since, before)


class TestCommands(ClientTestCase):
    async def test_send_updates_state(self):
        client = await self.start()
        await client.send({"setPoint": "24"})
        self.assertEqual(client.state.zone_info.set_point, 24)

    async def test_send_validates_keys(self):
        client = await self.start()
        with self.assertRaises(InvalidCommandError):
            await client.send_raw({"bad key": "1"})
        with self.assertRaises(InvalidCommandError):
            await client.send({"<x>": "1"})
        self.assertEqual(self.unit.posts, [])

    async def test_refresh_reads_state(self):
        client = await self.start()
        self.unit.state["setPoint"] = "26"  # changed at the wall, not pushed
        await client.refresh()
        self.assertEqual(client.state.zone_info.set_point, 26)

    async def test_last_modes_follow_the_unit(self):
        client = await self.start()
        self.assertEqual(dict(client.last_modes), {"heat": "thermo"})

        def at_the_wall(**fields):
            self.unit.state.update(fields)
            self.unit.push_now()

        at_the_wall(mode="econ")
        await until(lambda: client.state.zone_info.mode == "econ")
        at_the_wall(mode="fan", fanSpeed="3")
        await until(lambda: client.state.zone_info.mode == "fan")
        # Fan only is no mode to come back to.
        self.assertEqual(dict(client.last_modes), {"heat": "econ"})

        at_the_wall(type="cool", mode="program")
        await until(lambda: client.state.zone_info.mode == "program")
        self.assertEqual(dict(client.last_modes), {"heat": "econ", "cool": "program"})

    async def test_cool_after_fan_only_and_heat_is_not_fan_only(self):
        client = await self.start()

        async def choose(command):
            state = client.state
            await client.send(
                command(state.installation, state.zone_info, client.last_modes)
            )

        await choose(commands.cool)
        await client.send({"mode": "fan"})
        await choose(commands.heat)
        self.assertEqual(self.unit._remembered["cool"]["mode"], "fan")
        await choose(commands.cool)
        self.assertEqual(client.state.zone_info.mode, "thermo")

    async def test_last_modes_count_a_mode_not_confirmed_yet(self):
        client = await self.start(replace(FAST, merge_window=0.05))
        requests = [asyncio.ensure_future(client.send({"mode": "econ"}))]
        await asyncio.sleep(0)
        self.assertEqual(dict(client.last_modes), {"heat": "econ"})
        for fields in (
            {"system": "on", "type": "cool", "mode": "program"},
            {"mode": "fan"},
        ):
            requests.append(asyncio.ensure_future(client.send(fields)))
            await asyncio.sleep(0)
        # Each mode counts for the type it was chosen in; fan only for none.
        self.assertEqual(client.last_modes["heat"], "econ")
        self.assertNotEqual(client.last_modes.get("cool"), "fan")
        await asyncio.gather(*requests)

    async def test_last_modes_forget_a_mode_the_unit_refused(self):
        client = await self.start()
        self.unit.ack_script = [(1.0, "error")]
        with self.assertRaises(CommandError):
            await client.send({"mode": "econ"})
        self.assertEqual(dict(client.last_modes), {"heat": "thermo"})

    async def test_pending_shown_until_confirmed(self):
        client = await self.start()
        await client.send({"setPoint": "24"})

        shown = [
            (dict(state.pending), state.zone_info.set_point) for state in self.states
        ]
        # Pending at once over the old state, dropped once confirmed.
        self.assertIn(({"setPoint": "24"}, 22), shown)
        self.assertEqual(shown[-1], ({}, 24))

    async def test_pending_dropped_when_not_applied(self):
        self.unit.state["system"] = "off"
        client = await self.start()
        with (
            self.assertLogs("myclimate.queue", "WARNING") as logs,
            self.assertRaises(CommandNotAppliedError),
        ):
            await client.send({"zoneList": "1"})
        self.assertIn("unit acknowledged but did not apply", logs.output[0])
        self.assertIn({"zoneList": "1"}, [dict(s.pending) for s in self.states])
        self.assertEqual(dict(client.state.pending), {})
        self.assertEqual(client.state.zone_info.zone_list, ("1", "2"))

    async def test_wall_change_never_shown_under_the_old_pending(self):
        client = await self.start(replace(FAST, keepalive_interval=60.0))
        self.unit.ack_script = [(10.0, "ok")]  # 0.1 s
        sent = asyncio.ensure_future(client.send({"setPoint": "24"}))
        await until(lambda: self.unit.posts)
        self.unit.state["setPoint"] = "20"  # set at the wall meanwhile
        self.unit.push_now()
        await sent
        self.assertEqual(client.state.zone_info.set_point, 20)
        shown = [(dict(s.pending), s.zone_info.set_point) for s in self.states]
        self.assertNotIn(({"setPoint": "24"}, 20), shown)
        self.assertEqual(shown[-1], ({}, 20))

    async def test_failing_listener_is_logged_and_the_client_works(self):
        def fail(state):
            raise RuntimeError("listener failed")

        with self.assertLogs("myclimate.client", "ERROR") as logs:
            client = await self.start(on_state=fail)
            await client.send({"setPoint": "24"})
        self.assertEqual(client.state.zone_info.set_point, 24)
        self.assertIn("Error in MyClimate state callback", logs.output[0])

    async def test_raw_command_never_pending(self):
        client = await self.start()
        await client.send_raw({"setPoint": "24"})
        # Not waited for: the refresh that follows brings the state.
        await until(lambda: client.state.zone_info.set_point == 24)
        self.assertTrue(all(not state.pending for state in self.states))
