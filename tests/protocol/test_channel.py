"""The channel: pairing requests with replies on the live session."""

import asyncio
import unittest
import xml.etree.ElementTree as ET
from dataclasses import replace

from myclimate import messages
from myclimate.channel import Channel, ConnectionLost
from myclimate.errors import CommandError, CommandFailure, NotConnectedError
from myclimate.models import ZoneInfo

from tests.protocol.fakes import FAST, until


def ack(result: str = "ok") -> ET.Element:
    return ET.fromstring(
        "<myclimate><response>postzoneinfo</response>"
        f"<result>{result}</result></myclimate>"
    )


def zone_info(set_point: str) -> ZoneInfo:
    return ZoneInfo.from_xml(
        ET.fromstring(
            "<myclimate><response>getzoneinfo</response>"
            f"<setPoint>{set_point}</setPoint></myclimate>"
        )
    )


class ChannelTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.sent: list[tuple[int, bytes]] = []
        self.fail_sends = False
        self.silences: list[int] = []
        self.channel = self.make(FAST)

    def make(self, timings) -> Channel:
        return Channel(self.transmit, timings, self.silences.append)

    def transmit(self, generation: int, data: bytes) -> None:
        if self.fail_sends:
            raise NotConnectedError
        self.sent.append((generation, data))

    async def asked(self, coro) -> asyncio.Task:
        """Start a request and return once it has been sent."""
        count = len(self.sent)
        task = asyncio.ensure_future(coro)
        await until(lambda: len(self.sent) > count or task.done())
        return task


class TestPairing(ChannelTestCase):
    async def test_post_returns_its_ack(self):
        self.channel.open(1)
        task = await self.asked(self.channel.post({"setPoint": "24"}))
        reply = ack()
        self.channel.ack_received(1, reply)
        self.assertIs(await task, reply)
        self.assertEqual(self.sent, [(1, messages.build_post({"setPoint": "24"}))])

    async def test_get_returns_the_reply_not_a_push(self):
        self.channel.open(1)
        task = await self.asked(self.channel.get_zone_info())
        self.assertEqual(self.sent, [(1, messages.ZONE_INFO_REQUEST)])
        self.channel.zone_info_received(1, zone_info("20"), reply=False)
        self.channel.ack_received(1, ack())  # not a zone info
        self.assertFalse(task.done())
        self.channel.zone_info_received(1, zone_info("24"), reply=True)
        self.assertEqual((await task).set_point, 24)

    async def test_reply_on_another_connection_ignored(self):
        channel = self.make(replace(FAST, command_ack_timeout=0.05))
        channel.open(2)
        task = await self.asked(channel.post({"setPoint": "24"}))
        channel.ack_received(1, ack())
        with self.assertRaises(ConnectionLost):
            await task
        self.assertEqual(self.silences, [2])

    async def test_stray_ack_ignored(self):
        self.channel.open(1)
        self.channel.ack_received(1, ack("error"))
        task = await self.asked(self.channel.post({"setPoint": "24"}))
        self.channel.ack_received(1, ack())
        await task

    async def test_rejected(self):
        self.channel.open(1)
        task = await self.asked(self.channel.post({"setPoint": "24"}))
        self.channel.ack_received(1, ack("error"))
        with self.assertRaises(CommandError) as raised:
            await task
        self.assertEqual(raised.exception.reason, CommandFailure.REJECTED)

    async def test_one_request_at_a_time(self):
        self.channel.open(1)
        first = await self.asked(self.channel.post({"setPoint": "24"}))
        second = asyncio.ensure_future(self.channel.get_zone_info())
        await asyncio.sleep(0.01)
        # The second waits for its turn: it could take the first's reply.
        self.assertEqual(len(self.sent), 1)
        self.channel.ack_received(1, ack())
        await first
        await until(lambda: len(self.sent) == 2)
        self.channel.zone_info_received(1, zone_info("24"), reply=True)
        self.assertEqual((await second).set_point, 24)


class TestSilence(ChannelTestCase):
    """A request with no reply in time ends the session."""

    async def test_no_reply_names_what_is_missing_and_ends_the_session(self):
        channel = self.make(
            replace(FAST, command_ack_timeout=0.02, response_timeout=0.02)
        )
        channel.open(1)
        with self.assertRaisesRegex(ConnectionLost, "no acknowledgement") as raised:
            await channel.post({"setPoint": "24"})
        self.assertTrue(raised.exception.sent)
        self.assertEqual(self.silences, [1])
        self.assertIsNone(channel.generation)
        channel.open(2)
        with self.assertRaisesRegex(ConnectionLost, "no zone info"):
            await channel.get_zone_info()
        self.assertEqual(self.silences, [1, 2])

    async def test_late_ack_is_not_taken_by_the_next_post(self):
        channel = self.make(replace(FAST, command_ack_timeout=0.02))
        channel.open(1)
        with self.assertRaises(ConnectionLost):
            await channel.post({"setPoint": "24"})
        channel.open(2)
        task = await self.asked(channel.post({"setPoint": "24"}))
        channel.ack_received(1, ack("error"))  # the first post's, too late
        self.assertFalse(task.done())
        channel.ack_received(2, ack())
        await task

    async def test_waiting_for_the_turn_is_not_silence(self):
        channel = self.make(replace(FAST, response_timeout=0.15))
        channel.open(1)
        first = await self.asked(channel.post({"setPoint": "24"}))
        second = asyncio.ensure_future(channel.get_zone_info())
        await asyncio.sleep(0.1)
        channel.ack_received(1, ack())
        await first
        await asyncio.sleep(0.08)  # past its timeout counted from the start
        channel.zone_info_received(1, zone_info("24"), reply=True)
        await second
        self.assertEqual(self.silences, [])

    async def test_cancelled_request_is_not_silence(self):
        self.channel.open(1)
        task = await self.asked(self.channel.post({"setPoint": "24"}))
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.silences, [])
        self.assertEqual(self.channel.generation, 1)


class TestAskAgain(ChannelTestCase):
    """The unit occasionally ignores a request on a session it still
    serves, so a zone info request with no reply is sent again."""

    def setUp(self):
        self.timings = replace(FAST, response_timeout=0.05, keepalive_interval=0.0)

    async def test_keep_alive_asked_again_keeps_the_session(self):
        channel = self.make(self.timings)
        channel.open(1)
        task = await self.asked(channel.keep_alive())
        await until(lambda: len(self.sent) == 2)
        channel.zone_info_received(1, zone_info("24"), reply=True)
        await task
        self.assertEqual(self.sent, [(1, messages.ZONE_INFO_REQUEST)] * 2)
        self.assertEqual(self.silences, [])
        self.assertEqual(channel.generation, 1)

    async def test_get_zone_info_asked_again(self):
        channel = self.make(self.timings)
        channel.open(1)
        task = await self.asked(channel.get_zone_info())
        await until(lambda: len(self.sent) == 2)
        channel.zone_info_received(1, zone_info("24"), reply=True)
        self.assertEqual((await task).set_point, 24)
        self.assertEqual(self.silences, [])

    async def test_answered_at_the_last_attempt_keeps_the_session(self):
        channel = self.make(self.timings)
        channel.open(1)
        task = await self.asked(channel.keep_alive())
        await until(lambda: len(self.sent) == 3)
        channel.zone_info_received(1, zone_info("24"), reply=True)
        await task
        self.assertEqual(self.silences, [])
        self.assertEqual(channel.generation, 1)

    async def test_no_reply_to_any_ends_the_session(self):
        channel = self.make(self.timings)
        channel.open(1)
        with self.assertRaisesRegex(ConnectionLost, "no zone info"):
            await channel.keep_alive()
        self.assertEqual(self.sent, [(1, messages.ZONE_INFO_REQUEST)] * 3)
        self.assertEqual(self.silences, [1])
        self.assertIsNone(channel.generation)

    async def test_post_not_sent_again(self):
        channel = self.make(replace(self.timings, command_ack_timeout=0.05))
        channel.open(1)
        with self.assertRaisesRegex(ConnectionLost, "no acknowledgement"):
            await channel.post({"setPoint": "24"})
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.silences, [1])

    async def test_logs_the_retry_and_the_pushes_meanwhile(self):
        channel = self.make(self.timings)
        channel.open(1)
        with self.assertLogs("myclimate.channel", "INFO") as logs:
            task = await self.asked(channel.keep_alive())
            channel.zone_info_received(1, zone_info("20"), reply=False)
            await until(lambda: len(self.sent) == 2)
            channel.zone_info_received(1, zone_info("24"), reply=True)
            await task
        self.assertEqual(len(logs.records), 2)
        self.assertIn("asking again", logs.records[0].getMessage())
        self.assertIn("1 push", logs.records[0].getMessage())
        self.assertRegex(
            logs.records[1].getMessage(), r"answered \d+\.\d s after being asked again"
        )


class TestConnection(ChannelTestCase):
    async def test_not_live_sends_nothing(self):
        with self.assertRaisesRegex(ConnectionLost, "not connected") as raised:
            await self.channel.post({"setPoint": "24"})
        self.assertFalse(raised.exception.sent)
        self.assertEqual(self.sent, [])

    async def test_failed_send_closes_the_channel(self):
        self.channel.open(1)
        self.fail_sends = True
        with self.assertRaisesRegex(ConnectionLost, "not connected") as raised:
            await self.channel.get_zone_info()
        self.assertFalse(raised.exception.sent)
        self.assertIsNone(self.channel.generation)

    async def test_loss_fails_the_request_in_flight(self):
        self.channel.open(1)
        task = await self.asked(self.channel.post({"setPoint": "24"}))
        self.channel.close()
        with self.assertRaisesRegex(ConnectionLost, "connection lost") as raised:
            await task
        self.assertTrue(raised.exception.sent)
        self.assertEqual(self.silences, [])
        self.channel.open(2)
        task = await self.asked(self.channel.post({"setPoint": "24"}))
        self.channel.ack_received(2, ack())
        await task

    async def test_wait_live(self):
        waiter = asyncio.ensure_future(self.channel.wait_live())
        await asyncio.sleep(0)
        self.assertFalse(waiter.done())
        self.channel.open(1)
        await waiter
        self.channel.close()
        waiter = asyncio.ensure_future(self.channel.wait_live())
        await asyncio.sleep(0)
        self.assertFalse(waiter.done())
        waiter.cancel()


class TestKeepAlive(ChannelTestCase):
    def setUp(self):
        self.timings = replace(FAST, keepalive_interval=0.05)

    async def test_asks_for_zone_info_once_quiet_long_enough(self):
        channel = self.make(self.timings)
        channel.open(1)
        await channel.keep_alive()  # just opened: not due
        self.assertEqual(self.sent, [])
        await asyncio.sleep(0.06)
        self.assertGreaterEqual(channel.quiet_for(), 0.05)
        task = await self.asked(channel.keep_alive())
        self.assertEqual(self.sent, [(1, messages.ZONE_INFO_REQUEST)])
        channel.zone_info_received(1, zone_info("24"), reply=True)
        await task
        self.assertLess(channel.quiet_for(), 0.05)

    async def test_request_behind_which_it_waited_counts(self):
        channel = self.make(self.timings)
        channel.open(1)
        await asyncio.sleep(0.06)
        post = await self.asked(channel.post({"setPoint": "24"}))
        await asyncio.sleep(0.06)  # the post is out longer than the interval
        keep_alive = asyncio.ensure_future(channel.keep_alive())
        await asyncio.sleep(0)
        channel.ack_received(1, ack())
        await post
        await keep_alive
        # The post just ended: the keep-alive was no longer due.
        self.assertEqual(len(self.sent), 1)

    async def test_not_live_sends_nothing(self):
        channel = self.make(replace(self.timings, keepalive_interval=0.0))
        with self.assertRaises(ConnectionLost):
            await channel.keep_alive()
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main()
