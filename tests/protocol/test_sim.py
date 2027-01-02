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

    async def test_post_is_acknowledged_and_changes_state(self):
        self.unit.push_cycle = None
        await send_discovery(self.target)
        await until(lambda: self.received)

        self.server.send(messages.build_post({"setPoint": "24"}))
        await until(lambda: len(self.received) == 2)
        self.assertEqual(self.kinds()[1], MessageType.COMMAND_RESULT)
        self.assertTrue(messages.command_ok(self.received[1][1]))

        self.server.send(ZONE_INFO)
        await until(lambda: len(self.received) == 3)
        self.assertEqual(self.received[2][1].findtext("setPoint"), "24")

    async def test_unknown_tcp_port_means_no_connection(self):
        self.unit.tcp_port = 0
        await send_discovery(self.target)
        await until(lambda: self.unit.discovery_datagrams)
        self.assertFalse(self.server.connected)


class TestPosts(unittest.TestCase):
    """Each type remembers its own set point, mode and zones."""

    def test_switching_type_restores_each_types_values(self):
        unit = SimulatedUnit()  # heat: zones 1,2, thermo, 22
        unit.apply_post({"zoneList": "2"})
        unit.apply_post({"setPoint": "20", "mode": "econ"})
        unit.apply_post({"system": "on", "type": "cool"})
        self.assertEqual(unit.state["type"], "cool")
        self.assertEqual(unit.state["zoneList"], "1,2")
        self.assertEqual(unit.state["mode"], "thermo")
        self.assertEqual(unit.state["setPoint"], "24")
        unit.apply_post({"setPoint": "26"})
        unit.apply_post({"zoneList": "1"})
        unit.apply_post({"system": "on", "type": "heat"})
        self.assertEqual(unit.state["zoneList"], "2")
        self.assertEqual(unit.state["mode"], "econ")
        self.assertEqual(unit.state["setPoint"], "20")
        unit.apply_post({"system": "on", "type": "cool"})
        self.assertEqual(unit.state["setPoint"], "26")
        self.assertEqual(unit.state["zoneList"], "1")

    def test_a_post_that_sets_values_wins_over_memory(self):
        unit = SimulatedUnit(zone_info="zoneinfo_cool.xml")
        unit.apply_post({"type": "heat", "mode": "econ", "setPoint": "27"})
        self.assertEqual(unit.state["mode"], "econ")
        self.assertEqual(unit.state["setPoint"], "27")
        self.assertEqual(unit.state["zoneList"], "1,2")

    def test_fan_only_loses_a_set_point_and_gives_the_old_one_back(self):
        unit = SimulatedUnit()
        set_point = unit.state["setPoint"]
        unit.apply_post({"mode": "fan", "setPoint": "27"})
        self.assertNotIn("setPoint", unit.state)
        unit.apply_post({"mode": "thermo"})
        self.assertEqual(unit.state["setPoint"], set_point)

    def test_zone_change_while_off_is_not_applied(self):
        unit = SimulatedUnit(zone_info="zoneinfo_off.xml")
        zones = unit.state["zoneList"]
        unit.apply_post({"zoneList": "2"})
        self.assertEqual(unit.state["zoneList"], zones)
        unit.apply_post({"system": "on", "zoneList": "2"})
        self.assertEqual(unit.state["zoneList"], "2")

    def test_swap_from_lower_to_higher_zones_trips_the_flag(self):
        unit = SimulatedUnit()  # heat, zones 1,2
        unit.apply_post({"zoneList": "2"})
        unit.apply_post({"zoneList": "1"})
        self.assertFalse(unit.fan_off_bug_triggered)
        unit.apply_post({"zoneList": "2"})
        self.assertTrue(unit.fan_off_bug_triggered)

    def test_zones_sent_with_a_type_switch_are_the_new_types(self):
        unit = SimulatedUnit()  # heat, zones 1,2
        unit.apply_post({"zoneList": "1"})
        unit.apply_post({"system": "on", "type": "cool", "zoneList": "2"})
        self.assertEqual(unit.state["zoneList"], "2")
        self.assertEqual(unit._remembered["heat"]["zoneList"], "1")
        self.assertFalse(unit.fan_off_bug_triggered)


if __name__ == "__main__":
    unittest.main()
