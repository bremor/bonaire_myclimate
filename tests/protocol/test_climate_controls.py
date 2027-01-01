"""The climate entity's presets and fan modes."""

import unittest

from myclimate import climate_controls, messages
from myclimate.errors import InvalidCommandError, InvalidCommandReason
from myclimate.models import ApplianceType, Installation, ZoneInfo

from tests.fixtures import load_fixture


def reported(name: str, **fields: str) -> ZoneInfo:
    root = messages.decode(load_fixture(f"{name}.xml"))
    assert root is not None
    return ZoneInfo.from_xml(root).with_fields(fields)


def installed(*zones: str, appliance: str = "heat") -> Installation:
    return Installation(zones={ApplianceType(appliance): zones}, zone_names={})


TWO = installed("1", "2")
WITH_COMMON = installed("Common", "1", "2")


class TestClimateControls(unittest.TestCase):
    def assert_refused(self, reason, call, *args):
        with self.assertRaises(InvalidCommandError) as raised:
            call(*args)
        self.assertIs(raised.exception.reason, reason)

    def test_a_preset_per_zone_combination(self):
        heat = reported("zoneinfo_heat", zoneList="1,2")
        self.assertEqual(climate_controls.zone_presets(TWO, heat), ["1", "2", "1,2"])
        self.assertEqual(
            climate_controls.zone_presets(installed("1", "2", "3"), heat),
            ["1", "2", "1,2", "3", "1,3", "2,3", "1,2,3"],
        )

    def test_the_preset_shown_is_offered(self):
        cases = {
            "any order": (TWO, "2,1", "1,2"),
            "with Common": (WITH_COMMON, "1,Common", "Common,1"),
            "a zone not installed": (TWO, "1,3", "1,3"),
            "no installation": (None, "1,2", "1,2"),
        }
        for name, (installation, zones, shown) in cases.items():
            with self.subTest(name):
                heat = reported("zoneinfo_heat", zoneList=zones)
                self.assertEqual(
                    climate_controls.zone_preset(installation, heat), shown
                )
                self.assertIn(shown, climate_controls.zone_presets(installation, heat))

    def test_no_zones_reported(self):
        heat = reported("zoneinfo_heat", zoneList="")
        self.assertIsNone(climate_controls.zone_preset(TWO, heat))
        self.assertEqual(climate_controls.zone_presets(None, heat), [])

    def test_choosing_a_zone_preset(self):
        heat = reported("zoneinfo_heat", zoneList="1")
        for preset in ("1", "2", "1,2"):
            with self.subTest(preset):
                self.assertEqual(
                    climate_controls.set_zone_preset(TWO, heat, preset),
                    {"zoneList": preset},
                )

    def test_common_stays_on(self):
        heat = reported("zoneinfo_heat", zoneList="Common,1")
        self.assertEqual(
            climate_controls.set_zone_preset(WITH_COMMON, heat, "2"),
            {"zoneList": "2,Common"},
        )

    def test_zone_preset_refused(self):
        heat = reported("zoneinfo_heat")
        for preset in ("", "3", "1,3", "eco"):
            with self.subTest(preset):
                self.assert_refused(
                    InvalidCommandReason.UNSUPPORTED,
                    climate_controls.set_zone_preset,
                    TWO,
                    heat,
                    preset,
                )
        self.assert_refused(
            InvalidCommandReason.SYSTEM_OFF,
            climate_controls.set_zone_preset,
            TWO,
            reported("zoneinfo_off"),
            "1",
        )

    def test_modes_are_fan_modes(self):
        speeds = [str(speed) for speed in range(1, 9)]
        evap_speeds = ["0", *speeds]
        heat = ["econ", "thermo", "boost"]
        cases = {
            "zoneinfo_heat": (heat, "thermo"),
            "zoneinfo_heat_econ": (heat, "econ"),
            "zoneinfo_heat_program": ([*heat, "program"], "program"),
            "zoneinfo_heat_fan": (speeds, "4"),
            "zoneinfo_cool": (["thermo"], "thermo"),
            "zoneinfo_evap_fan": (speeds, "2"),
            "zoneinfo_evap_boost": (evap_speeds, "8"),
            # Thermo reports no fan speed.
            "zoneinfo_evap_thermo": (evap_speeds, None),
        }
        for name, (modes, shown) in cases.items():
            with self.subTest(name):
                self.assertEqual(climate_controls.fan_modes(reported(name)), modes)
                self.assertEqual(climate_controls.fan_mode(reported(name)), shown)

    def test_off_offers_presets_and_fan_modes_but_selects_none(self):
        off = reported("zoneinfo_off")
        self.assertEqual(climate_controls.zone_presets(TWO, off), ["1", "2", "1,2"])
        self.assertIsNone(climate_controls.zone_preset(TWO, off))
        self.assertEqual(climate_controls.fan_modes(off), ["econ", "thermo", "boost"])
        self.assertIsNone(climate_controls.fan_mode(off))

    def test_unknown_mode_or_type_shows_no_fan_mode(self):
        self.assertIsNone(
            climate_controls.fan_mode(reported("zoneinfo_heat", mode="turbo"))
        )
        ducted = reported("zoneinfo_heat", type="ducted", mode="thermo")
        self.assertEqual(climate_controls.fan_modes(ducted), [])
        self.assertIsNone(climate_controls.fan_mode(ducted))

    def test_choosing_a_fan_mode(self):
        cases = [
            ("zoneinfo_heat", "econ", {"mode": "econ"}),
            ("zoneinfo_heat_program", "thermo", {"mode": "thermo"}),
            ("zoneinfo_cool", "thermo", {"mode": "thermo"}),
            ("zoneinfo_heat_fan", "8", {"fanSpeed": "8"}),
            ("zoneinfo_evap_fan", "8", {"fanSpeed": "8"}),
            ("zoneinfo_evap_boost", "3", {"fanSpeed": "3", "mode": "manual"}),
            ("zoneinfo_evap_thermo", "3", {"fanSpeed": "3", "mode": "manual"}),
            ("zoneinfo_evap_manual", "8", {"fanSpeed": "8", "mode": "boost"}),
            ("zoneinfo_evap_manual", "0", {"fanSpeed": "0", "mode": "manual"}),
        ]
        for name, value, fields in cases:
            with self.subTest(name, value=value):
                self.assertEqual(
                    climate_controls.set_fan_mode(reported(name), value), fields
                )

    def test_fan_mode_refused(self):
        unsupported = InvalidCommandReason.UNSUPPORTED
        out_of_range = InvalidCommandReason.OUT_OF_RANGE
        for name, value, reason in (
            ("zoneinfo_heat", "program", unsupported),
            ("zoneinfo_heat", "3", unsupported),
            ("zoneinfo_cool", "econ", unsupported),
            ("zoneinfo_heat_fan", "0", out_of_range),
            ("zoneinfo_evap_fan", "0", out_of_range),
            ("zoneinfo_evap_manual", "9", out_of_range),
            ("zoneinfo_evap_manual", "thermo", out_of_range),
        ):
            with self.subTest(name, value=value):
                self.assert_refused(
                    reason, climate_controls.set_fan_mode, reported(name), value
                )
