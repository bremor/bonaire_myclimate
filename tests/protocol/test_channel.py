"""The channel: pairing requests with replies on the live session."""

import asyncio
import unittest
import xml.etree.ElementTree as ET
from dataclasses import replace

from myclimate import messages
from myclimate.channel import Channel, ConnectionLost
from myclimate.errors import NotConnectedError
from myclimate.models import ZoneInfo

from tests.protocol.fakes import FAST, until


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

    async def asked(self, channel: Channel) -> asyncio.Task:
        """Ask for zone info and return once the request has been sent."""
        count = len(self.sent)
        task = asyncio.ensure_future(channel.get_zone_info())
        await until(lambda: len(self.sent) > count or task.done())
        return task


class TestPairing(ChannelTestCase):
    async def test_returns_the_reply_not_a_push(self):
        self.channel.open(1)
        task = await self.asked(self.channel)
        self.assertEqual(self.sent, [(1, messages.ZONE_INFO_REQUEST)])
        self.channel.zone_info_received(1, zone_info("20"), reply=False)
        self.assertFalse(task.done())
        self.channel.zone_info_received(1, zone_info("24"), reply=True)
        self.assertEqual((await task).set_point, 24)

    async def test_reply_on_another_connection_ignored(self):
        channel = self.make(replace(FAST, response_timeout=0.05))
        channel.open(2)
        task = await self.asked(channel)
        channel.zone_info_received(1, zone_info("24"), reply=True)
        with self.assertRaises(ConnectionLost):
            await task
        self.assertEqual(self.silences, [2])


class TestSilence(ChannelTestCase):
    """A request with no reply in time ends the session."""

    async def test_no_reply_names_what_is_missing_and_ends_the_session(self):
        channel = self.make(replace(FAST, response_timeout=0.02))
        channel.open(1)
        with self.assertRaisesRegex(ConnectionLost, "no zone info"):
            await channel.get_zone_info()
        self.assertEqual(self.silences, [1])
        self.assertIsNone(channel.generation)

    async def test_late_reply_is_not_taken_by_the_next_request(self):
        channel = self.make(replace(FAST, response_timeout=0.02))
        channel.open(1)
        with self.assertRaises(ConnectionLost):
            await channel.get_zone_info()
        channel.open(2)
        task = await self.asked(channel)
        channel.zone_info_received(1, zone_info("20"), reply=True)  # too late
        self.assertFalse(task.done())
        channel.zone_info_received(2, zone_info("24"), reply=True)
        self.assertEqual((await task).set_point, 24)

    async def test_cancelled_request_is_not_silence(self):
        self.channel.open(1)
        task = await self.asked(self.channel)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.silences, [])
        self.assertEqual(self.channel.generation, 1)


class TestAskAgain(ChannelTestCase):
    """The unit occasionally ignores a request on a session it still
    serves, so a request with no reply is sent again."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.channel = self.make(replace(FAST, response_timeout=0.05))
        self.channel.open(1)

    async def test_asked_again_keeps_the_session(self):
        task = await self.asked(self.channel)
        await until(lambda: len(self.sent) == 2)
        self.channel.zone_info_received(1, zone_info("24"), reply=True)
        self.assertEqual((await task).set_point, 24)
        self.assertEqual(self.sent, [(1, messages.ZONE_INFO_REQUEST)] * 2)
        self.assertEqual(self.silences, [])
        self.assertEqual(self.channel.generation, 1)

    async def test_answered_at_the_last_attempt_keeps_the_session(self):
        task = await self.asked(self.channel)
        await until(lambda: len(self.sent) == 3)
        self.channel.zone_info_received(1, zone_info("24"), reply=True)
        await task
        self.assertEqual(self.silences, [])
        self.assertEqual(self.channel.generation, 1)

    async def test_no_reply_to_any_ends_the_session(self):
        with self.assertRaisesRegex(ConnectionLost, "no zone info"):
            await self.channel.get_zone_info()
        self.assertEqual(self.sent, [(1, messages.ZONE_INFO_REQUEST)] * 3)
        self.assertEqual(self.silences, [1])
        self.assertIsNone(self.channel.generation)

    async def test_logs_the_retry_and_the_pushes_meanwhile(self):
        with self.assertLogs("myclimate.channel", "INFO") as logs:
            task = await self.asked(self.channel)
            self.channel.zone_info_received(1, zone_info("20"), reply=False)
            await until(lambda: len(self.sent) == 2)
            self.channel.zone_info_received(1, zone_info("24"), reply=True)
            await task
        self.assertEqual(len(logs.records), 2)
        self.assertIn("asking again", logs.records[0].getMessage())
        self.assertIn("1 push", logs.records[0].getMessage())
        self.assertRegex(
            logs.records[1].getMessage(), r"answered \d+\.\d s after being asked again"
        )


class TestConnection(ChannelTestCase):
    async def test_not_live_sends_nothing(self):
        with self.assertRaisesRegex(ConnectionLost, "not connected"):
            await self.channel.get_zone_info()
        self.assertEqual(self.sent, [])

    async def test_failed_send_closes_the_channel(self):
        self.channel.open(1)
        self.fail_sends = True
        with self.assertRaisesRegex(ConnectionLost, "not connected"):
            await self.channel.get_zone_info()
        self.assertIsNone(self.channel.generation)

    async def test_loss_fails_the_request_in_flight(self):
        self.channel.open(1)
        task = await self.asked(self.channel)
        self.channel.close()
        with self.assertRaisesRegex(ConnectionLost, "connection lost"):
            await task
        self.assertEqual(self.silences, [])
        self.channel.open(2)
        task = await self.asked(self.channel)
        self.channel.zone_info_received(2, zone_info("24"), reply=True)
        await task


class TestQuiet(ChannelTestCase):
    async def test_counted_from_open_and_from_each_request_end(self):
        self.channel.open(1)
        self.assertLess(self.channel.quiet_for(), 0.05)
        await asyncio.sleep(0.06)
        self.assertGreaterEqual(self.channel.quiet_for(), 0.05)
        task = await self.asked(self.channel)
        self.channel.zone_info_received(1, zone_info("24"), reply=True)
        await task
        self.assertLess(self.channel.quiet_for(), 0.05)


if __name__ == "__main__":
    unittest.main()
