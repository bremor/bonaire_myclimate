"""Tests for MyClimate message decoding and classification."""

import unittest

from myclimate import messages
from myclimate.messages import MessageType

from tests.fixtures import load_fixture

CLASSIFICATIONS = {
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
}


class TestClassify(unittest.TestCase):
    def test_every_fixture(self):
        for name, expected in CLASSIFICATIONS.items():
            with self.subTest(fixture=name):
                root = messages.decode(load_fixture(name))
                self.assertIsNotNone(root)
                self.assertEqual(messages.classify(root), expected)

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


if __name__ == "__main__":
    unittest.main()
