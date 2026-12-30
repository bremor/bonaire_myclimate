"""The simulated unit, driven through the real server and discovery code."""

import asyncio
import unittest
import xml.etree.ElementTree as ET

from myclimate import messages
from myclimate.discovery import DiscoveryTarget, send_discovery
from myclimate.messages import MessageType
from myclimate.server import DeviceServer

from tests.protocol.fakes import until
from tests.sim.unit import SimulatedUnit

INSTALLATION = b"<myclimate><get>installation</get></myclimate>"
ZONE_INFO = b"<myclimate><get>getzoneinfo</get></myclimate>"
DELETE = b"<myclimate><delete>connection</delete></myclimate>"


class TestSimulatedUnit(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.received: list[tuple[int, ET.Element]] = []
        self.disconnects: list[int] = []
        self.server = DeviceServer(
            lambda generation, root: self.received.append((generation, root)),
            self.disconnects.append,
            host="127.0.0.1",
            port=0,
        )
        await self.server.start()
        self.unit = SimulatedUnit()
        await self.unit.start()
        self.unit.tcp_port = self.server.port
        self.target = DiscoveryTarget(
            "127.0.0.1", "127.0.0.1", self.unit.discovery_port
        )

    async def asyncTearDown(self):
        await self.unit.stop()
        await self.server.stop()

    def kinds(self):
        return [messages.classify(root) for _, root in self.received]

    async def test_sim_handshake(self):
        await send_discovery(self.target)
        await until(lambda: self.kinds() == [MessageType.DISCOVERY])

        reply = messages.DiscoveryReply.from_xml(self.received[0][1])
        self.assertEqual(reply.ip, "127.0.0.1")
        self.assertEqual(reply.serial, "000-0000-000001")
        self.assertEqual(self.server.peer_ip, "127.0.0.1")

        self.server.send(INSTALLATION)
        await until(lambda: len(self.received) == 2)
        self.server.send(ZONE_INFO)
        await until(lambda: len(self.received) == 3)

        self.assertEqual(
            self.kinds(),
            [MessageType.DISCOVERY, MessageType.INSTALLATION, MessageType.ZONE_INFO],
        )
        self.assertEqual(self.received[2][1].findtext("setPoint"), "22")

    async def test_pushes_zone_info(self):
        self.unit.push_cycle = 2.0  # every 0.02 s
        await send_discovery(self.target)
        await until(lambda: len(self.received) >= 3)
        pushes = [root for _, root in self.received[1:]]
        self.assertTrue(all(root.findtext("post") == "postzoneinfo" for root in pushes))

    async def test_idle_session_goes_silent_then_resets(self):
        self.unit.push_cycle = 2.0  # every 0.02 s
        self.unit.idle_limit = 10.0  # 0.1 s
        await send_discovery(self.target)
        await until(lambda: self.received)
        await asyncio.sleep(0.2)
        pushes = len(self.received)
        self.assertGreater(pushes, 1)
        await asyncio.sleep(0.1)
        self.assertEqual(len(self.received), pushes)  # silent, still open
        self.assertTrue(self.server.connected)
        self.assertEqual(self.disconnects, [])

        self.server.send(ZONE_INFO)
        await until(lambda: self.disconnects)
        self.assertEqual(len(self.received), pushes)  # no answer
        self.assertEqual(self.unit.idle_resets, 1)

    async def test_requests_keep_the_session(self):
        self.unit.push_cycle = None  # only replies are received
        self.unit.idle_limit = 30.0  # 0.3 s; the requests span twice that
        await send_discovery(self.target)
        await until(lambda: self.received)
        for count in range(2, 8):
            await asyncio.sleep(0.1)
            self.server.send(ZONE_INFO)
            await until(lambda count=count: len(self.received) == count)
        self.assertEqual(self.unit.idle_resets, 0)

    async def test_delete_pushes_once_then_closes(self):
        self.unit.push_cycle = None
        await send_discovery(self.target)
        await until(lambda: self.received)

        self.server.send(DELETE)
        await until(lambda: self.disconnects)
        self.assertEqual(self.kinds(), [MessageType.DISCOVERY, MessageType.ZONE_INFO])
        self.assertEqual(self.received[1][1].findtext("post"), "postzoneinfo")

    async def test_close_after(self):
        self.unit.close_after = 10.0  # 0.1 s
        await send_discovery(self.target)
        await until(lambda: self.received)
        await until(lambda: self.disconnects)
        self.assertFalse(self.unit.connected)

    async def test_unknown_tcp_port_means_no_connection(self):
        self.unit.tcp_port = 0
        await send_discovery(self.target)
        await until(lambda: self.unit.discovery_datagrams)
        self.assertFalse(self.server.connected)


if __name__ == "__main__":
    unittest.main()
