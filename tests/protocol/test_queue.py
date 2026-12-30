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
            timings=timings,
        )

    async def targets(self):
        return [DiscoveryTarget(HOST, HOST, self.unit.discovery_port)]

    def on_zone_info(self, zone_info):
        self.zone_info = zone_info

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
            timings=timings,
        )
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
        second = asyncio.ensure_future(queue.post({"setPoint": "25"}))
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
        waiting = asyncio.ensure_future(queue.post({"setPoint": "24"}))
        results = await asyncio.gather(busy, waiting, return_exceptions=True)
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

    async def test_refresh_waits_for_the_session(self):
        rig = await self.start(wait=False)
        await rig.queue.refresh()
        requests = [r for r in self.unit.received if b"getzoneinfo" in r]
        # One for the handshake, one for the refresh.
        self.assertEqual(len(requests), 2)


class TestWithSessionCool(SessionQueueTestCase):
    zone_info_fixture = "zoneinfo_cool.xml"  # cool, zone 1, set point 23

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
