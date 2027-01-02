"""The climate entity's zones, operations and levels."""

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

    def test_operations_are_the_modes_to_choose_from(self):
        evap = ["manual", "boost", "thermo"]
        heat = ["econ", "thermo", "boost"]
        cases = {
            "zoneinfo_heat": (heat, "thermo"),
            "zoneinfo_heat_econ": (heat, "econ"),
            "zoneinfo_heat_program": ([*heat, "program"], "program"),
            "zoneinfo_heat_fan": ([], None),
            "zoneinfo_cool": (["thermo"], "thermo"),
            "zoneinfo_evap_fan": ([], None),
            "zoneinfo_evap_manual": (evap, "manual"),
            "zoneinfo_evap_boost": (evap, "boost"),
            "zoneinfo_evap_thermo": (evap, "thermo"),
        }
        for name, (modes, shown) in cases.items():
            with self.subTest(name):
                self.assertEqual(climate_controls.operations(reported(name)), modes)
                self.assertEqual(climate_controls.operation(reported(name)), shown)

    def test_cool_can_leave_program(self):
        program = reported("zoneinfo_cool", mode="program")
        self.assertEqual(climate_controls.operations(program), ["thermo", "program"])
        self.assertEqual(climate_controls.operation(program), "program")
        self.assertEqual(
            climate_controls.set_operation(program, "thermo"), {"mode": "thermo"}
        )

    def test_unknown_mode_or_type_shows_no_operation(self):
        self.assertIsNone(
            climate_controls.operation(reported("zoneinfo_heat", mode="turbo"))
        )
        ducted = reported("zoneinfo_heat", type="ducted", mode="thermo")
        self.assertEqual(climate_controls.operations(ducted), [])
        self.assertIsNone(climate_controls.operation(ducted))

    def test_choosing_an_operation(self):
        cases = [
            ("zoneinfo_heat", "econ", {"mode": "econ"}),
            ("zoneinfo_heat_program", "thermo", {"mode": "thermo"}),
            ("zoneinfo_evap_boost", "manual", {"mode": "manual"}),
            ("zoneinfo_evap_manual", "thermo", {"mode": "thermo"}),
            ("zoneinfo_evap_thermo", "boost", {"mode": "boost", "fanSpeed": "8"}),
        ]
        for name, value, fields in cases:
            with self.subTest(name, value=value):
                self.assertEqual(
                    climate_controls.set_operation(reported(name), value), fields
                )

    def test_operation_refused(self):
        for name, value in (
            ("zoneinfo_heat", "program"),
            ("zoneinfo_heat", "3"),
            ("zoneinfo_cool", "econ"),
            ("zoneinfo_heat_fan", "econ"),
            ("zoneinfo_evap_thermo", "econ"),
        ):
            with self.subTest(name, value=value):
                self.assert_refused(
                    InvalidCommandReason.UNSUPPORTED,
                    climate_controls.set_operation,
                    reported(name),
                    value,
                )

    def test_level_is_the_fan_speed_or_the_comfort_level(self):
        offered = [str(level) for level in range(1, 9)]
        cases = {
            "zoneinfo_heat_fan": (offered, "4"),
            "zoneinfo_evap_fan": (offered, "2"),
            "zoneinfo_evap_manual": (offered, "2"),
            "zoneinfo_evap_thermo": (offered, "1"),
            "zoneinfo_evap_boost": ([], None),
            "zoneinfo_heat": ([], None),
            "zoneinfo_cool": ([], None),
        }
        for name, (levels, shown) in cases.items():
            with self.subTest(name):
                self.assertEqual(climate_controls.levels(reported(name)), levels)
                self.assertEqual(climate_controls.level(reported(name)), shown)

    def test_off_offers_zones_and_operations_but_selects_none(self):
        off = reported("zoneinfo_off")
        self.assertEqual(climate_controls.zone_presets(TWO, off), ["1", "2", "1,2"])
        self.assertIsNone(climate_controls.zone_preset(TWO, off))
        self.assertEqual(climate_controls.operations(off), ["econ", "thermo", "boost"])
        self.assertIsNone(climate_controls.operation(off))

    def test_level_shown_only_when_known_and_on(self):
        odd = reported("zoneinfo_evap_thermo", setPoint="236")
        self.assertIsNone(climate_controls.level(odd))
        for name in ("zoneinfo_evap_manual", "zoneinfo_heat_fan"):
            with self.subTest(name):
                off = reported(name, system="off")
                self.assertEqual(climate_controls.levels(off), [])
                self.assertIsNone(climate_controls.level(off))

    def test_choosing_a_level(self):
        self.assertEqual(
            climate_controls.set_level(reported("zoneinfo_evap_manual"), "8"),
            {"fanSpeed": "8"},
        )
        self.assertEqual(
            climate_controls.set_level(reported("zoneinfo_heat_fan"), "8"),
            {"fanSpeed": "8"},
        )
        self.assertEqual(
            climate_controls.set_level(reported("zoneinfo_evap_thermo"), "5"),
            {"setPoint": "5", "mode": "thermo"},
        )

    def test_level_refused(self):
        unsupported = InvalidCommandReason.UNSUPPORTED
        out_of_range = InvalidCommandReason.OUT_OF_RANGE
        for name, value, reason in (
            ("zoneinfo_evap_boost", "3", unsupported),
            ("zoneinfo_evap_fan", "0", out_of_range),
            ("zoneinfo_heat", "3", unsupported),
            ("zoneinfo_evap_manual", "0", out_of_range),
            ("zoneinfo_evap_thermo", "9", out_of_range),
        ):
            with self.subTest(name, value=value):
                self.assert_refused(
                    reason, climate_controls.set_level, reported(name), value
                )
