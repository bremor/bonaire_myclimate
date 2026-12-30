"""Tests for MyClimate message decoding, classification and building."""

import unittest

from myclimate import messages
from myclimate.errors import InvalidCommandError, InvalidCommandReason
from myclimate.messages import DiscoveryReply, MessageType

from tests.fixtures import load_fixture

CLASSIFICATIONS = {
    "discovery.xml": MessageType.DISCOVERY,
    "installation.xml": MessageType.INSTALLATION,
    "installation_common.xml": MessageType.INSTALLATION,
    "installation_evap.xml": MessageType.INSTALLATION,
    "zoneinfo_heat.xml": MessageType.ZONE_INFO,
    "zoneinfo_heat_econ.xml": MessageType.ZONE_INFO,
    "zoneinfo_heat_boost.xml": MessageType.ZONE_INFO,
    "zoneinfo_heat_program.xml": MessageType.ZONE_INFO,
    "zoneinfo_heat_fan.xml": MessageType.ZONE_INFO,
    "zoneinfo_cool.xml": MessageType.ZONE_INFO,
    "zoneinfo_cool_fan.xml": MessageType.ZONE_INFO,
    "zoneinfo_off.xml": MessageType.ZONE_INFO,
    "zoneinfo_evap_manual.xml": MessageType.ZONE_INFO,
    "zoneinfo_evap_thermo.xml": MessageType.ZONE_INFO,
    "zoneinfo_evap_fan.xml": MessageType.ZONE_INFO,
    "zoneinfo_evap_boost.xml": MessageType.ZONE_INFO,
    "push_cool.xml": MessageType.ZONE_INFO,
    "ack_ok.xml": MessageType.COMMAND_RESULT,
}


class TestClassify(unittest.TestCase):
    def test_every_fixture(self):
        for name, expected in CLASSIFICATIONS.items():
            with self.subTest(fixture=name):
                root = messages.decode(load_fixture(name))
                self.assertIsNotNone(root)
                self.assertEqual(messages.classify(root), expected)

    def test_command_ok(self):
        ok = messages.decode(load_fixture("ack_ok.xml"))
        failed = messages.decode(
            b"<myclimate><response>postzoneinfo</response>"
            b"<result>error</result></myclimate>"
        )
        self.assertTrue(messages.command_ok(ok))
        self.assertFalse(messages.command_ok(failed))

    def test_unknown(self):
        root = messages.decode(b"<myclimate><response>other</response></myclimate>")
        self.assertEqual(messages.classify(root), MessageType.UNKNOWN)


class TestDecode(unittest.TestCase):
    def test_stray_byte_in_a_zone_name_keeps_the_message(self):
        root = messages.decode(
            b"<myclimate><response>installation</response>"
            b'<zoneName id="1">Living\xffRoom</zoneName></myclimate>'
        )
        self.assertIsNotNone(root)
        self.assertEqual(root.findtext("zoneName"), "Living\ufffdRoom")

    def test_bad_xml(self):
        with self.assertLogs("myclimate.messages", level="WARNING"):
            self.assertIsNone(messages.decode(b"<myclimate>"))


class TestDiscoveryReply(unittest.TestCase):
    def test_discovery_reply_fields(self):
        reply = DiscoveryReply.from_xml(messages.decode(load_fixture("discovery.xml")))
        self.assertEqual(reply.ip, "192.0.2.34")
        self.assertEqual(reply.serial, "000-0000-000001")
        self.assertEqual(reply.version, "1.2.3")

    def test_missing_fields_empty(self):
        root = messages.decode(b"<myclimate><response>discovery</response></myclimate>")
        self.assertEqual(DiscoveryReply.from_xml(root), DiscoveryReply("", "", ""))


class TestBuild(unittest.TestCase):
    def test_discovery(self):
        self.assertEqual(
            messages.build_discovery("192.0.2.30"),
            b"<myclimate><get>discovery</get><ip>192.0.2.30</ip>"
            b"<platform>android</platform><version>1.0.0</version></myclimate>",
        )

    def test_post_order(self):
        self.assertEqual(
            messages.build_post({"setPoint": "21", "zoneList": "1,2"}),
            b"<myclimate><post>postzoneinfo</post><setPoint>21</setPoint>"
            b"<zoneList>1,2</zoneList></myclimate>",
        )

    def test_post_escapes_values(self):
        self.assertIn(b"&lt;&amp;&gt;", messages.build_post({"x": "<&>"}))

    def test_post_rejects_invalid_key(self):
        for key in ("fan speed", "a<b", "", "1a", "x/y"):
            with self.subTest(key=key):
                with self.assertRaises(InvalidCommandError) as ctx:
                    messages.build_post({key: "1"})
                self.assertEqual(ctx.exception.reason, InvalidCommandReason.INVALID_KEY)


if __name__ == "__main__":
    unittest.main()
