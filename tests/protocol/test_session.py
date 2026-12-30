"""Session lifecycle against the simulated unit over loopback."""

import asyncio
import functools
import itertools
import logging
import time
import unittest
from dataclasses import replace
from typing import Any, ClassVar

from myclimate import commands
from myclimate.channel import ConnectionLost
from myclimate.const import IPV4_PATTERN
from myclimate.discovery import DiscoveryTarget
from myclimate.errors import CommandNotAppliedError
from myclimate.models import ApplianceType
from myclimate.server import DeviceServer
from myclimate.session import Session
from myclimate.timings import Timings

from tests.protocol.fakes import FAST, until
from tests.sim.unit import SimulatedUnit

HOST = "127.0.0.1"


class SessionTestCase(unittest.IsolatedAsyncioTestCase):
    unit_options: ClassVar[dict[str, Any]] = {}

    async def asyncSetUp(self):
        self.unit = SimulatedUnit(**self.unit_options)
        await self.unit.start()
        self.events: list[tuple] = []
        self.live: list[int] = []
        self.target_calls = 0
        self.targets = [DiscoveryTarget(HOST, HOST, self.unit.discovery_port)]
        self.tasks: list[asyncio.Task] = []
        self.session: Session | None = None

    async def asyncTearDown(self):
        if self.session is not None:
            await self.session.stop()
        await self.unit.stop()
        for task in self.tasks:
            self.assertTrue(task.done(), task)

    def create_task(self, coro, name):
        task = asyncio.get_running_loop().create_task(coro, name=name)
        self.tasks.append(task)
        return task

    async def lookup_targets(self):
        self.target_calls += 1
        return list(self.targets)

    async def start_session(self, timings: Timings = FAST, *, connect: bool = True):
        session = Session(
            targets=self.lookup_targets,
            create_task=self.create_task,
            on_zone_info=lambda zone_info: self.events.append(("zone info", zone_info)),
            on_change=self.on_change,
            timings=timings,
            server_factory=functools.partial(DeviceServer, host=HOST),
            local_port=0,
        )
        self.session = session
        await session.start()
        if connect:
            # Set before the session loop first runs.
            self.unit.tcp_port = session.port
        return session

    def on_change(self):
        session = self.session
        self.events.append(("change", session.connected, session.reconnect_failures))
        if session.connected and session.server is not None:
            # A session reports this way when it becomes live, and again when
            # it has lasted and earlier failures are forgotten.
            generation = session.server.generation
            if not self.live or self.live[-1] != generation:
                self.live.append(generation)

    def changes(self):
        return [event[1:] for event in self.events if event[0] == "change"]

    def zone_info_requests(self) -> int:
        return sum(b"getzoneinfo" in request for request in self.unit.received)

    def gate_answers(self) -> None:
        """While `self.silent`, the unit records requests but answers none."""
        self.silent = False
        answer = self.unit._answer

        async def maybe_answer(request, writer):
            if self.silent:
                self.unit.received.append(request)
            else:
                await answer(request, writer)

        self.unit._answer = maybe_answer


class TestHandshake(SessionTestCase):
    async def test_handshake_makes_session_live(self):
        session = await self.start_session()
        await until(lambda: self.live)

        self.assertTrue(session.connected)
        self.assertEqual(session.reconnect_failures, 0)
        self.assertEqual(session.discovery.serial, "000-0000-000001")
        self.assertEqual(session.discovery.ip, HOST)
        self.assertEqual(session.installation.zones[ApplianceType.HEAT], ("1", "2"))
        self.assertIn("zone info", [event[0] for event in self.events])
        self.assertEqual(session.server.generation, self.live[0])

    async def test_pushes_are_reported(self):
        self.unit.push_cycle = 2.0  # every 0.02 s
        await self.start_session()
        await until(lambda: self.live)
        # The handshake's zone info, then pushes before any keep-alive.
        await until(lambda: [event[0] for event in self.events].count("zone info") >= 3)
        self.assertEqual(self.zone_info_requests(), 1)

    async def test_handshake_without_reply_counts_as_failure(self):
        self.gate_answers()
        self.silent = True
        with self.assertLogs("myclimate.session", "DEBUG") as logs:
            session = await self.start_session()
            await until(lambda: session.reconnect_failures >= 2, limit=5.0)
            await session.stop()
        # One request per connection: silence is not answered by resending.
        installs = [r for r in self.unit.received if b"installation" in r]
        self.assertGreaterEqual(self.unit.connections, 2)
        self.assertLessEqual(len(installs), self.unit.connections)
        self.assertEqual(self.live, [])
        warnings = [r for r in logs.records if r.levelno >= logging.WARNING]
        self.assertEqual(
            [r.getMessage() for r in warnings],
            ["MyClimate handshake failed, reconnecting"],
        )

    async def test_unanswered_handshake_request_reconnects(self):
        answer = self.unit._answer
        dropped = []

        async def drop_first_installation(request, writer):
            if b"installation" in request and not dropped:
                dropped.append(request)
                self.unit.received.append(request)
                return
            await answer(request, writer)

        self.unit._answer = drop_first_installation
        with self.assertLogs("myclimate.session", "WARNING"):
            session = await self.start_session()
            await until(lambda: self.live)
        # Not resent on the first connection: the next one completes it.
        self.assertEqual(self.unit.connections, 2)
        installs = [r for r in self.unit.received if b"installation" in r]
        self.assertEqual(len(installs), 2)
        self.assertIn((False, 1), self.changes())
        await until(lambda: session.reconnect_failures == 0)

    async def test_unexpected_error_counts_as_failure_and_reconnects(self):
        session = await self.start_session()
        discover = session._discover
        raised = []

        async def fail_once(target):
            if not raised:
                raised.append(target)
                raise RuntimeError("bug")
            await discover(target)

        session._discover = fail_once
        with self.assertLogs("myclimate.session", "ERROR") as logs:
            await until(lambda: self.live)
        self.assertIn((False, 1), self.changes())
        self.assertEqual(
            [r.getMessage() for r in logs.records if r.levelno >= logging.ERROR],
            ["Unexpected error in the MyClimate session, reconnecting"],
        )
        self.assertIsNotNone(logs.records[0].exc_info)
        await until(lambda: session.reconnect_failures == 0)

    async def test_connect_back_announced_meanwhile_is_used(self):
        session = await self.start_session()
        await until(lambda: self.live)
        calls, datagrams = self.target_calls, len(self.unit.discovery_datagrams)

        # A connect-back arriving late, after the session had moved on: it
        # ends this young session, and its announcement arrives while the
        # loop waits to retry, so it is used without a new broadcast.
        self.unit._spawn(self.unit._connect(HOST))
        await until(lambda: len(self.live) == 2)

        self.assertTrue(session.connected)
        self.assertEqual(session.server.generation, self.live[1])
        self.assertEqual(self.target_calls, calls)
        self.assertEqual(len(self.unit.discovery_datagrams), datagrams)

    async def test_targets_called_each_attempt(self):
        # Two targets, and a unit that never connects back.
        self.targets.append(DiscoveryTarget(HOST, HOST, self.unit.discovery_port))
        await self.start_session(replace(FAST, discovery_timeout=0.05), connect=False)
        # Stop between attempts, when every lookup so far has been sent.
        await until(
            lambda: (
                self.target_calls >= 3
                and len(self.unit.discovery_datagrams) == 2 * self.target_calls
            )
        )
        await self.session.stop()
        self.assertEqual(len(self.unit.discovery_datagrams), 2 * self.target_calls)

    async def test_hanging_target_lookup_counts_as_failure(self):
        hang = asyncio.Event()

        async def never():
            await hang.wait()
            return list(self.targets)

        self.lookup_targets = never
        with self.assertLogs("myclimate.session", "WARNING") as logs:
            session = await self.start_session(replace(FAST, discovery_timeout=0.05))
            await until(lambda: session.reconnect_failures >= 2)
            # Stopped here so no later attempt logs outside the check.
            await session.stop()
        self.assertEqual(self.unit.discovery_datagrams, [])
        self.assertIn("MyClimate discovery target lookup timed out", logs.output[0])

    async def test_repeated_failures_log_once_per_streak(self):
        broken = True

        async def lookup():
            if broken:
                raise RuntimeError("no resolver")
            return list(self.targets)

        self.lookup_targets = lookup
        with self.assertLogs("myclimate.session", "DEBUG") as logs:
            session = await self.start_session(connect=False)
            await until(lambda: session.reconnect_failures >= 3)
            first = [r for r in logs.records if r.levelno >= logging.WARNING]
            self.assertEqual(len(first), 1)
            self.assertIsNotNone(first[0].exc_info)
            # The rest are kept at debug, without the traceback.
            later = [
                r
                for r in logs.records
                if r.levelno == logging.DEBUG and "look up" in r.getMessage()
            ]
            self.assertGreaterEqual(len(later), 2)
            self.assertTrue(all(r.exc_info is None for r in later))

            # Reachable and stable again: the next streak logs afresh.
            broken = False
            self.unit.tcp_port = session.port
            await until(lambda: session.reconnect_failures == 0 and self.live)
            broken = True
            self.unit.close_session()
            await until(lambda: session.reconnect_failures >= 1)
            await until(
                lambda: (
                    len([r for r in logs.records if r.levelno >= logging.WARNING]) == 2
                )
            )
            await session.stop()

    async def test_no_response_logs_once_per_streak(self):
        with self.assertLogs("myclimate.session", "DEBUG") as logs:
            session = await self.start_session(
                replace(FAST, discovery_timeout=0.03), connect=False
            )
            await until(lambda: session.reconnect_failures >= 3)
            await session.stop()
        infos = [r for r in logs.records if r.levelno == logging.INFO]
        self.assertEqual(
            [r.getMessage() for r in infos], ["No response to MyClimate discovery"]
        )

    async def test_flapping_connection_logs_closed_once_per_streak(self):
        closed = "MyClimate connection closed"
        with self.assertLogs("myclimate.session", "DEBUG") as logs:
            # Never stable, so every loss is part of one failing streak.
            session = await self.start_session(replace(FAST, stable_after=5.0))
            await until(lambda: len(self.live) == 1)
            self.unit.close_session()
            await until(lambda: len(self.live) == 2)
            self.unit.close_session()
            await until(lambda: len(self.live) == 3)
            await session.stop()
        levels = [r.levelno for r in logs.records if r.getMessage() == closed]
        self.assertEqual(levels, [logging.INFO, logging.DEBUG])

    async def test_hanging_discovery_send_counts_as_failure(self):
        session = await self.start_session(
            replace(FAST, discovery_timeout=0.05), connect=False
        )

        async def never(target):
            await asyncio.Event().wait()

        with self.assertLogs("myclimate.session", "WARNING") as logs:
            session._discover = never
            await until(lambda: session.reconnect_failures >= 2)
            # Stopped here so no later attempt logs outside the check.
            await session.stop()
        self.assertIn("discovery failed on one network interface", logs.output[0])
        self.assertIsNone(IPV4_PATTERN.search(logs.output[0]))

    async def test_failures_counted_and_reset(self):
        await self.start_session(replace(FAST, discovery_timeout=0.05), connect=False)
        await until(lambda: self.session.reconnect_failures >= 3)
        self.unit.tcp_port = self.session.port
        await until(lambda: self.live)

        # Live at once; the failures are forgotten once the session lasted.
        live_at = [connected for connected, _ in self.changes()].index(True)
        await until(lambda: self.session.reconnect_failures == 0)
        changes = self.changes()
        failures = [count for connected, count in changes[:live_at]]
        self.assertEqual(failures[:3], [1, 2, 3])
        self.assertFalse(any(connected for connected, _ in changes[:live_at]))
        self.assertEqual(changes[live_at:], [(True, failures[-1]), (True, 0)])

    async def test_failing_since_first_failure_until_stable(self):
        before = time.monotonic()
        session = await self.start_session(
            replace(FAST, discovery_timeout=0.05), connect=False
        )
        await until(lambda: session.reconnect_failures >= 1)
        first = session.failing_since
        self.assertIsNotNone(first)
        self.assertGreaterEqual(first, before)
        await until(lambda: session.reconnect_failures >= 3)
        self.assertEqual(session.failing_since, first)
        self.unit.tcp_port = session.port
        await until(lambda: self.live)
        self.assertEqual(session.failing_since, first)
        await until(lambda: session.failing_since is None)
        self.assertEqual(session.reconnect_failures, 0)

    async def test_retries_slow_down_with_time_failing(self):
        # At once (one discovery timeout apart) while failing for under
        # 0.2 s, then at most every 0.15 s.
        starts: list[float] = []

        async def lookup():
            starts.append(time.monotonic())
            return list(self.targets)

        self.lookup_targets = lookup
        await self.start_session(
            replace(FAST, discovery_timeout=0.03, reconnect_intervals=((0.2, 0.15),)),
            connect=False,
        )
        await until(lambda: len(starts) >= 10, limit=5)
        for start, next_start in itertools.pairwise(starts):
            failing_for = start - starts[0]
            if failing_for < 0.18:
                self.assertLess(next_start - start, 0.12)
            elif failing_for > 0.22:
                self.assertGreaterEqual(next_start - start, 0.14)

    async def test_attempt_failing_at_once_does_not_spin(self):
        # Nothing to discover on: each attempt fails at once. The lookup
        # yields, as a real one does, so a spin shows as a count below
        # instead of starving the loop and hanging the test.
        async def no_targets():
            await asyncio.sleep(0)
            return []

        self.lookup_targets = no_targets
        with self.assertLogs("myclimate.session", "WARNING"):
            session = await self.start_session(replace(FAST, discovery_timeout=0.1))
            await asyncio.sleep(0.25)
        # Attempts start a discovery timeout apart, not back to back.
        self.assertLessEqual(session.reconnect_failures, 3)
        self.assertGreaterEqual(session.reconnect_failures, 2)


class TestStop(SessionTestCase):
    unit_options: ClassVar[dict[str, Any]] = {"push_cycle": None}

    async def assert_port_free(self, port: int) -> None:
        server = DeviceServer(lambda *_: None, lambda _: None, host=HOST, port=port)
        await server.start()
        await server.stop()

    async def test_stop_sends_delete_and_releases_port(self):
        session = await self.start_session()
        await until(lambda: self.live)
        port = session.port
        await session.stop()
        await session.stop()
        self.assertFalse(session.connected)
        await until(lambda: b"<delete>connection</delete>" in self.unit.received[-1])
        await self.assert_port_free(port)

    async def test_stop_during_start_releases_port(self):
        session = await self.start_session(connect=False)
        port = session.port
        self.assertNotEqual(port, 0)
        await session.stop()
        self.session = None
        session = Session(
            targets=self.lookup_targets,
            create_task=self.create_task,
            on_zone_info=lambda _: None,
            on_change=lambda: None,
            timings=FAST,
            server_factory=functools.partial(DeviceServer, host=HOST),
            local_port=port,
        )
        await asyncio.gather(session.start(), session.stop())
        self.assertIsNone(session.server)
        self.assertEqual(len(self.tasks), 1)  # only the first session's loop
        await self.assert_port_free(port)

    async def test_cancelled_while_awaiting_the_loop_propagates(self):
        session = await self.start_session()
        await until(lambda: self.live)
        port = session.port
        # A loop that is slow to wind up keeps stop waiting for it.

        async def slow_to_cancel():
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                await asyncio.sleep(0.2)
                raise

        task = session._task
        task.cancel()
        session._task = self.create_task(slow_to_cancel(), "slow")
        await asyncio.sleep(0)
        stopping = asyncio.ensure_future(session.stop())
        await asyncio.sleep(0.05)
        self.assertFalse(stopping.done())
        stopping.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await stopping
        self.assertFalse(session.connected)
        self.assertIsNone(session.server)
        await self.assert_port_free(port)

    async def stop_live_session(self, quiet_period: float, **options: Any) -> float:
        """Stop a live session; how long the stop took, in seconds."""
        session = await self.start_session(replace(FAST, quiet_period=quiet_period))
        await until(lambda: self.live)
        started = time.monotonic()
        await session.stop(**options)
        return time.monotonic() - started

    async def test_stop_can_wait_until_the_unit_closes(self):
        # The unit closes 2.4 s (scaled 0.024 s) after the delete; the quiet
        # period only bounds the wait.
        took = await self.stop_live_session(5.0, wait_for_close=True)
        self.assertGreaterEqual(took, 0.02)
        self.assertLess(took, 2.0)
        self.assertFalse(self.unit.connected)

    async def test_wait_for_close_bounded_by_quiet_period(self):
        self.unit.close_after_delete = False
        took = await self.stop_live_session(0.3, wait_for_close=True)
        self.assertGreaterEqual(took, 0.25)
        self.assertLess(took, 2.0)

    async def test_plain_stop_does_not_wait_for_close(self):
        self.unit.close_after_delete = False
        took = await self.stop_live_session(5.0)
        self.assertLess(took, 1.0)

    async def test_cancelled_wait_for_close_still_releases_port(self):
        self.unit.close_after_delete = False
        session = await self.start_session(replace(FAST, quiet_period=5.0))
        await until(lambda: self.live)
        port = session.port
        stopping = asyncio.ensure_future(session.stop(wait_for_close=True))
        await until(lambda: b"<delete>" in self.unit.received[-1])
        stopping.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await stopping
        self.assertIsNone(session.server)
        await self.assert_port_free(port)


class TestPeerRule(SessionTestCase):
    async def test_other_host_refused_once_live(self):
        session = await self.start_session()
        await until(lambda: self.live)
        generation = session.server.generation

        # A second host is simulated by moving the accepted address away
        # from the one that connects, so no second loopback address is bound.
        session.server.set_device_address("192.0.2.1")
        reader, writer = await asyncio.open_connection(HOST, session.port)
        try:
            self.assertEqual(await asyncio.wait_for(reader.read(), 2), b"")
        finally:
            writer.close()
        self.assertEqual(session.server.generation, generation)
        self.assertEqual(session.server.peer_ip, HOST)
        self.assertTrue(session.connected)


class TestPosts(SessionTestCase):
    unit_options: ClassVar[dict[str, Any]] = {"push_cycle": None}

    async def test_post_is_acknowledged(self):
        session = await self.start_session()
        await until(lambda: self.live)
        ack = await session.channel.post({"setPoint": "24"})
        self.assertEqual(ack.findtext("result"), "ok")
        self.assertEqual(self.unit.posts, [{"setPoint": "24"}])
        self.assertEqual((await session.channel.get_zone_info()).set_point, 24)

    async def test_zone_change_while_off_is_acked_but_not_applied(self):
        self.unit.state["system"] = "off"
        session = await self.start_session()
        await until(lambda: self.live)
        before = await session.channel.get_zone_info()
        fields = {"zoneList": "2"}
        await session.channel.post(fields)
        after = await session.channel.get_zone_info()
        with self.assertRaises(CommandNotAppliedError) as ctx:
            commands.confirm(fields, before, after)
        self.assertEqual(ctx.exception.fields, {"zoneList": ("1,2", "2")})

    async def test_type_switch_restores_that_types_own_set_point(self):
        session = await self.start_session()
        await until(lambda: self.live)
        installation = session.installation
        heat = await session.channel.get_zone_info()
        fields = commands.cool(installation, heat)
        await session.channel.post(fields)
        cool = await session.channel.get_zone_info()
        commands.confirm(fields, heat, cool)
        self.assertEqual((cool.type, cool.set_point), (ApplianceType.COOL, 24))

        # Back to heat at a new temperature, in one post.
        fields = commands.with_temperature(commands.heat(installation, cool), cool, 20)
        await session.channel.post(fields)
        final = await session.channel.get_zone_info()
        commands.confirm(fields, cool, final)
        self.assertEqual(
            (final.type, final.mode, final.set_point),
            (ApplianceType.HEAT, "thermo", 20),
        )

    async def test_post_without_ack_ends_the_session(self):
        self.unit.answer_posts = False
        session = await self.start_session()
        await until(lambda: self.live)
        with self.assertRaisesRegex(ConnectionLost, "no acknowledgement"):
            await session.channel.post({"setPoint": "24"})
        self.assertFalse(session.connected)
        await until(lambda: len(self.live) == 2)


class TestKeepAlive(SessionTestCase):
    unit_options: ClassVar[dict[str, Any]] = {"push_cycle": None}

    async def test_sent_after_a_quiet_interval_without_spinning(self):
        await self.start_session(replace(FAST, keepalive_interval=0.1))
        await until(lambda: self.live)
        started = asyncio.get_running_loop().time()
        await until(lambda: self.zone_info_requests() >= 4)  # the handshake's, +3
        # At most one per interval (each also waits for its reply).
        self.assertGreaterEqual(asyncio.get_running_loop().time() - started, 0.25)
        await asyncio.sleep(0.2)
        self.assertLessEqual(self.zone_info_requests(), 8)

    async def test_not_sent_while_requests_flow(self):
        session = await self.start_session(replace(FAST, keepalive_interval=0.15))
        await until(lambda: self.live)
        for _ in range(8):
            await session.channel.get_zone_info()
            await asyncio.sleep(0.05)
        self.assertEqual(self.zone_info_requests(), 1 + 8)

    async def test_keeps_the_session_past_the_idle_limit(self):
        self.unit.idle_limit = 20.0  # 0.2 s
        session = await self.start_session(replace(FAST, keepalive_interval=0.1))
        await until(lambda: self.live)
        await asyncio.sleep(0.8)
        self.assertEqual(self.unit.connections, 1)
        self.assertEqual(self.unit.idle_resets, 0)
        self.assertTrue(session.connected)
        self.assertEqual(self.changes(), [(True, 0)])

    async def test_idle_session_found_dead_at_the_next_request(self):
        # The keep-alive comes too late: the unit has stopped serving the
        # session and resets the connection when asked.
        self.unit.idle_limit = 10.0  # 0.1 s
        session = await self.start_session(replace(FAST, keepalive_interval=0.3))
        await until(lambda: self.live)
        await asyncio.sleep(0.2)
        self.assertTrue(session.connected)  # nothing tells us yet
        await until(lambda: len(self.live) == 2)
        self.assertEqual(self.unit.idle_resets, 1)
        # It lasted: a lost session, no failed reconnect.
        self.assertNotIn((False, 1), self.changes())

    async def test_keepalive_without_reply_ends_the_session(self):
        # The unit goes silent without closing; the keep-alive finds it
        # within one interval plus three response timeouts (asked three
        # times).
        self.gate_answers()
        loop = asyncio.get_running_loop()
        timings = replace(FAST, keepalive_interval=0.1, response_timeout=0.1)
        with self.assertLogs("myclimate.session", "INFO") as logs:
            session = await self.start_session(timings)
            await until(lambda: self.live)
            self.silent = True
            went_silent = loop.time()
            await until(lambda: not session.connected)
            found = loop.time() - went_silent
            self.silent = False
            await until(lambda: len(self.live) == 2)
        self.assertLess(found, 0.1 + 3 * 0.1 + 0.15)
        self.assertEqual(self.unit.connections, 2)
        self.assertEqual(
            [r.getMessage() for r in logs.records if r.levelno == logging.INFO],
            ["No reply from the MyClimate unit, reconnecting"],
        )
        self.assertNotIn((False, 1), self.changes())

    async def test_stop_during_a_keepalive(self):
        self.gate_answers()
        timings = replace(FAST, keepalive_interval=0.05, response_timeout=5.0)
        session = await self.start_session(timings)
        await until(lambda: self.live)
        self.silent = True
        await until(lambda: self.zone_info_requests() == 2)
        await asyncio.wait_for(session.stop(), 1.0)
        self.assertFalse(session.connected)


class TestUnitClosesSession(SessionTestCase):
    unit_options: ClassVar[dict[str, Any]] = {
        "push_cycle": None,
        "close_after": 20.0,
    }

    async def test_unit_closing_session_triggers_reconnect(self):
        session = await self.start_session()
        await until(lambda: len(self.live) == 2, limit=3)

        self.assertEqual(self.unit.connections, 2)
        self.assertIn((False, 0), self.changes())
        # The first session lasted: its loss counts as no failure.
        self.assertNotIn((False, 1), self.changes())
        self.assertEqual(self.changes()[-1], (True, 0))
        self.assertTrue(session.connected)


class TestShortSessions(SessionTestCase):
    # The unit closes every session 0.1 s after it connects: after the
    # handshake (about 0.04 s), before `stable_after`.
    unit_options: ClassVar[dict[str, Any]] = {
        "push_cycle": None,
        "close_after": 10.0,
    }
    timings = replace(FAST, stable_after=0.3)

    async def test_short_sessions_count_as_failures(self):
        session = await self.start_session(self.timings)
        await until(lambda: session.reconnect_failures >= 1)
        first = session.failing_since
        self.assertIsNotNone(first)
        await until(lambda: session.reconnect_failures >= 3)

        self.assertEqual(session.failing_since, first)
        # Each failure was a session that went live, then dropped.
        self.assertGreaterEqual(len(self.live), 3)
        self.assertNotIn((True, 0), self.changes()[1:])

    async def test_session_that_lasts_resets_failures(self):
        session = await self.start_session(self.timings)
        await until(lambda: session.reconnect_failures >= 2)
        self.unit.close_after = None
        await until(lambda: session.failing_since is None)

        self.assertEqual(session.reconnect_failures, 0)
        self.assertTrue(session.connected)
        self.assertEqual(self.changes()[-1], (True, 0))

    async def test_young_session_without_reply_counts(self):
        self.unit.close_after = None
        self.gate_answers()
        timings = replace(self.timings, keepalive_interval=0.05, response_timeout=0.05)
        session = await self.start_session(timings)
        await until(lambda: self.live)
        self.silent = True
        await until(lambda: session.reconnect_failures == 1)

    async def test_stop_during_young_session_does_not_count(self):
        self.unit.close_after = None
        session = await self.start_session(replace(self.timings, stable_after=5.0))
        await until(lambda: self.live)
        await session.stop()

        self.assertEqual(session.reconnect_failures, 0)
        self.assertIsNone(session.failing_since)
        self.assertTrue(all(count == 0 for _, count in self.changes()))


if __name__ == "__main__":
    unittest.main()
