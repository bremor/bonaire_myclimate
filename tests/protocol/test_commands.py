"""Tests for command builders."""

import unittest
from dataclasses import replace

from myclimate import commands, messages
from myclimate.errors import (
    CommandFailure,
    CommandNotAppliedError,
    InvalidCommandError,
    InvalidCommandReason,
)
from myclimate.models import ApplianceType, Installation, ZoneInfo

from tests.fixtures import load_fixture


def zone(type_, mode, *, system="on", zone_list=("1", "2")) -> ZoneInfo:
    return ZoneInfo(
        system=system,
        type=type_,
        mode=mode,
        fan_speed=None,
        set_point=None,
        room_temp=None,
        room_temps={},
        zone_list=zone_list,
        raw={},
    )


def installation(*present: ApplianceType) -> Installation:
    return Installation({appliance: ("1",) for appliance in present}, {})


HEAT_COOL = installation(ApplianceType.HEAT, ApplianceType.COOL)
EVAP_ONLY = installation(ApplianceType.EVAP)
HEATING = zone(ApplianceType.HEAT, "econ")
COOLING = zone(ApplianceType.COOL, "program")


class TestCommands(unittest.TestCase):
    def test_turn_on(self):
        self.assertEqual(commands.turn_on(), {"system": "on"})

    def test_turn_off(self):
        self.assertEqual(commands.turn_off(), {"system": "off"})

    def test_staying_on_the_type_sends_the_type_only(self):
        self.assertEqual(
            commands.heat(HEAT_COOL, HEATING, {"heat": "boost"}),
            {"system": "on", "type": "heat"},
        )
        self.assertEqual(
            commands.cool(HEAT_COOL, COOLING, {"cool": "thermo"}),
            {"system": "on", "type": "cool"},
        )

    def test_switching_type_names_that_types_last_mode(self):
        # The type alone could bring back fan only.
        last = {"heat": "econ", "cool": "program", "evap": "boost"}
        for system in ("on", "off"):
            with self.subTest(system=system):
                self.assertEqual(
                    commands.heat(HEAT_COOL, replace(COOLING, system=system), last),
                    {"system": "on", "type": "heat", "mode": "econ"},
                )
                self.assertEqual(
                    commands.cool(HEAT_COOL, replace(HEATING, system=system), last),
                    {"system": "on", "type": "cool", "mode": "program"},
                )
                self.assertEqual(
                    commands.cool(EVAP_ONLY, replace(HEATING, system=system), last),
                    {"system": "on", "type": "evap", "mode": "boost"},
                )

    def test_switching_type_without_a_last_mode_names_the_default(self):
        cases = [
            (commands.heat, HEAT_COOL, COOLING, "heat", "thermo"),
            (commands.cool, HEAT_COOL, HEATING, "cool", "thermo"),
            (commands.cool, EVAP_ONLY, HEATING, "evap", "manual"),
            (commands.heat, HEAT_COOL, zone(None, None), "heat", "thermo"),
        ]
        for command, inst, current, sent, mode in cases:
            with self.subTest(type=sent, current=current.type):
                self.assertEqual(
                    command(inst, current),
                    {"system": "on", "type": sent, "mode": mode},
                )

    def test_modes_to_come_back_to(self):
        for type_, mode, expected in (
            (ApplianceType.HEAT, "econ", True),
            (ApplianceType.HEAT, "program", True),
            (ApplianceType.COOL, "program", True),
            (ApplianceType.EVAP, "manual", True),
            (ApplianceType.HEAT, "fan", False),
            (ApplianceType.EVAP, "fan", False),
            (ApplianceType.EVAP, "a mode not known here", False),
            (ApplianceType.HEAT, None, False),
            ("hybrid", "thermo", False),
        ):
            with self.subTest(type=type_, mode=mode):
                self.assertIs(commands.is_resumable(type_, mode), expected)

    def test_leaving_fan_only_of_the_same_type_names_a_mode(self):
        # The type alone would keep fan only, the type's current mode.
        cases = [
            (commands.heat, HEAT_COOL, ApplianceType.HEAT, "heat", "thermo"),
            (commands.cool, HEAT_COOL, ApplianceType.COOL, "cool", "thermo"),
            (commands.cool, EVAP_ONLY, ApplianceType.EVAP, "evap", "manual"),
        ]
        for command, inst, type_, sent, mode in cases:
            for system in ("on", "off"):
                with self.subTest(type=sent, system=system):
                    self.assertEqual(
                        command(inst, zone(type_, "fan", system=system)),
                        {"system": "on", "type": sent, "mode": mode},
                    )

    def test_leaving_fan_only_names_the_last_mode(self):
        last = {"heat": "econ", "cool": "program"}
        for system in ("on", "off"):
            with self.subTest(system=system):
                heat = zone(ApplianceType.HEAT, "fan", system=system)
                self.assertEqual(
                    commands.heat(HEAT_COOL, heat, last),
                    {"system": "on", "type": "heat", "mode": "econ"},
                )
                cool = zone(ApplianceType.COOL, "fan", system=system)
                self.assertEqual(
                    commands.cool(HEAT_COOL, cool, last),
                    {"system": "on", "type": "cool", "mode": "program"},
                )

    def test_cool_prefers_refrigerated(self):
        both = Installation(
            {ApplianceType.COOL: ("1",), ApplianceType.EVAP: ("1",)}, {}
        )
        self.assertEqual(commands.cool(both, HEATING)["type"], "cool")

    def test_cool_evap_only_installation_fixture(self):
        inst = Installation.from_xml(
            messages.decode(load_fixture("installation_evap.xml"))
        )
        self.assertEqual(
            commands.cool(inst, zone(ApplianceType.EVAP, "boost", system="off")),
            {"system": "on", "type": "evap"},
        )

    def test_preset_takes_the_unit_mode(self):
        heat = zone(ApplianceType.HEAT, "program")
        cool = zone(ApplianceType.COOL, "program")
        for mode in ("thermo", "econ", "boost"):
            with self.subTest(mode=mode):
                self.assertEqual(commands.preset(heat, mode), {"mode": mode})
        self.assertEqual(commands.preset(cool, "thermo"), {"mode": "thermo"})

    def test_preset_program_refused(self):
        for type_ in (ApplianceType.HEAT, ApplianceType.COOL):
            with self.subTest(type=type_):
                with self.assertRaises(InvalidCommandError) as ctx:
                    commands.preset(zone(type_, "thermo"), "program")
                self.assertEqual(ctx.exception.reason, InvalidCommandReason.UNSUPPORTED)

    def test_preset_mode_of_another_type_refused(self):
        cases = [
            (ApplianceType.COOL, "boost"),
            (ApplianceType.COOL, "econ"),
            (ApplianceType.HEAT, "manual"),
            (ApplianceType.EVAP, "econ"),
            (ApplianceType.HEAT, "fan"),
            # Names that are not unit modes.
            (ApplianceType.HEAT, "eco"),
            (ApplianceType.HEAT, "none"),
        ]
        for type_, mode in cases:
            with self.subTest(type=type_, mode=mode):
                with self.assertRaises(InvalidCommandError) as ctx:
                    commands.preset(zone(type_, "thermo"), mode)
                self.assertEqual(ctx.exception.reason, InvalidCommandReason.UNSUPPORTED)

    def test_fan_speed(self):
        self.assertEqual(
            commands.fan_speed(zone(ApplianceType.HEAT, "fan"), "4"),
            {"fanSpeed": "4"},
        )
        # Manual keeps its mode, even at 8 (no switch to boost).
        for speed in ("1", "3", "8"):
            with self.subTest(speed=speed):
                self.assertEqual(
                    commands.fan_speed(zone(ApplianceType.EVAP, "manual"), speed),
                    {"fanSpeed": speed},
                )
        self.assertEqual(
            commands.fan_speed(zone(ApplianceType.EVAP, "fan"), "2"),
            {"fanSpeed": "2"},
        )

    def test_evap_manual_speed_range(self):
        evap = zone(ApplianceType.EVAP, "manual")
        for speed in ("0", "9", "fast"):
            with self.subTest(speed=speed):
                with self.assertRaises(InvalidCommandError) as ctx:
                    commands.fan_speed(evap, speed)
                self.assertEqual(
                    ctx.exception.reason,
                    InvalidCommandReason.OUT_OF_RANGE,
                )

    def test_evap_boost_speed_refused(self):
        with self.assertRaises(InvalidCommandError) as ctx:
            commands.fan_speed(zone(ApplianceType.EVAP, "boost"), "5")
        self.assertEqual(ctx.exception.reason, InvalidCommandReason.UNSUPPORTED)

    def test_evap_presets(self):
        evap = zone(ApplianceType.EVAP, "manual")
        for mode in ("manual", "thermo"):
            with self.subTest(mode=mode):
                self.assertEqual(commands.preset(evap, mode), {"mode": mode})
        # Boost is full speed.
        self.assertEqual(
            commands.preset(evap, "boost"), {"mode": "boost", "fanSpeed": "8"}
        )
        with self.assertRaises(InvalidCommandError) as ctx:
            commands.preset(evap, "comfort")
        self.assertEqual(ctx.exception.reason, InvalidCommandReason.UNSUPPORTED)

    def test_absent_appliance_refused(self):
        heat_only = installation(ApplianceType.HEAT)
        with self.assertRaises(InvalidCommandError) as ctx:
            commands.cool(heat_only, HEATING)
        self.assertEqual(ctx.exception.reason, InvalidCommandReason.UNSUPPORTED)
        with self.assertRaises(InvalidCommandError) as ctx:
            commands.heat(EVAP_ONLY, HEATING)
        self.assertEqual(ctx.exception.reason, InvalidCommandReason.UNSUPPORTED)
        with self.assertRaises(InvalidCommandError):
            commands.cool(Installation({}, {}), HEATING)

    def test_fan_only_type(self):
        # Current type present: no explicit type.
        self.assertEqual(
            commands.fan_only(HEAT_COOL, zone(ApplianceType.HEAT, "thermo")),
            {"system": "on", "mode": "fan"},
        )
        # Current type absent or unknown: first present of cool, evap, heat.
        self.assertEqual(
            commands.fan_only(HEAT_COOL, zone(ApplianceType.EVAP, "manual")),
            {"system": "on", "type": "cool", "mode": "fan"},
        )
        self.assertEqual(
            commands.fan_only(EVAP_ONLY, zone(None, None)),
            {"system": "on", "type": "evap", "mode": "fan"},
        )
        self.assertEqual(
            commands.fan_only(
                installation(ApplianceType.HEAT), zone(ApplianceType.COOL, "fan")
            ),
            {"system": "on", "type": "heat", "mode": "fan"},
        )
        with self.assertRaises(InvalidCommandError) as ctx:
            commands.fan_only(Installation({}, {}), zone(ApplianceType.HEAT, "fan"))
        self.assertEqual(ctx.exception.reason, InvalidCommandReason.UNSUPPORTED)

    def test_evap_thermo_speed_is_the_set_point(self):
        evap = zone(ApplianceType.EVAP, "thermo")
        self.assertEqual(
            commands.fan_speed(evap, "3"), {"setPoint": "3", "mode": "thermo"}
        )
        for speed in ("0", "9", "fast"):
            with self.subTest(speed=speed):
                with self.assertRaises(InvalidCommandError) as ctx:
                    commands.fan_speed(evap, speed)
                self.assertEqual(
                    ctx.exception.reason, InvalidCommandReason.OUT_OF_RANGE
                )

    def test_fan_speed_invalid(self):
        with self.assertRaises(InvalidCommandError):
            commands.fan_speed(zone(ApplianceType.HEAT, "fan"), "fast")
        with self.assertRaises(InvalidCommandError):
            commands.fan_speed(zone(ApplianceType.HEAT, "fan"), "9")
        with self.assertRaises(InvalidCommandError) as ctx:
            commands.fan_speed(zone(ApplianceType.HEAT, "thermo"), "3")
        self.assertEqual(ctx.exception.reason, InvalidCommandReason.UNSUPPORTED)

    def test_temperature_range(self):
        self.assertEqual(commands.temperature(10), {"setPoint": "10"})
        self.assertEqual(commands.temperature(32), {"setPoint": "32"})
        for value in (9, 33):
            with self.subTest(value=value):
                with self.assertRaises(InvalidCommandError) as ctx:
                    commands.temperature(value)
                self.assertEqual(
                    ctx.exception.reason,
                    InvalidCommandReason.OUT_OF_RANGE,
                )

    def test_with_temperature_each_mode(self):
        current = zone(ApplianceType.HEAT, "thermo")
        cases = [
            {"system": "on", "type": "heat", "mode": "thermo"},
            {"system": "on", "type": "heat", "mode": "econ"},
            {"system": "on", "type": "heat", "mode": "boost"},
            {"system": "on", "type": "cool", "mode": "thermo"},
        ]
        for fields in cases:
            with self.subTest(fields=fields):
                self.assertEqual(
                    commands.with_temperature(fields, current, 21),
                    {**fields, "setPoint": "21"},
                )

    def test_with_temperature_when_the_unit_restores_the_mode(self):
        # Switching to heat or cool without a mode: whatever mode the unit
        # restores, the temperature goes with it.
        cases = [
            (commands.heat(HEAT_COOL, COOLING), COOLING),
            (commands.cool(HEAT_COOL, HEATING), HEATING),
            ({"system": "on", "type": "cool"}, zone("heat", "econ")),
            (commands.heat(HEAT_COOL, COOLING), replace(COOLING, system="off")),
            (commands.heat(HEAT_COOL, COOLING), zone(None, None)),
        ]
        for fields, current in cases:
            with self.subTest(fields=fields, current=current):
                self.assertEqual(
                    commands.with_temperature(fields, current, 21),
                    {**fields, "setPoint": "21"},
                )

    def test_with_temperature_back_to_program(self):
        # The set point overrides the schedule's.
        for current in (COOLING, zone(ApplianceType.HEAT, "fan")):
            with self.subTest(type=current.type):
                fields = commands.heat(HEAT_COOL, current, {"heat": "program"})
                self.assertEqual(
                    commands.with_temperature(fields, current, 21),
                    {
                        "system": "on",
                        "type": "heat",
                        "mode": "program",
                        "setPoint": "21",
                    },
                )

    def test_with_temperature_staying_on_the_type_checks_its_mode(self):
        # Heat chosen while heating keeps the current mode: one not known
        # here may have no target; econ does.
        unknown = zone(ApplianceType.HEAT, "turbo")
        with self.assertRaises(InvalidCommandError) as ctx:
            commands.with_temperature(commands.heat(HEAT_COOL, unknown), unknown, 21)
        self.assertEqual(
            ctx.exception.reason, InvalidCommandReason.TEMPERATURE_NOT_SETTABLE
        )
        self.assertEqual(
            commands.with_temperature(commands.heat(HEAT_COOL, HEATING), HEATING, 21),
            {"system": "on", "type": "heat", "setPoint": "21"},
        )
        # Off: the last mode is what the unit resumes.
        off = zone(ApplianceType.HEAT, "thermo", system="off")
        self.assertEqual(
            commands.with_temperature(commands.heat(HEAT_COOL, off), off, 21),
            {"system": "on", "type": "heat", "setPoint": "21"},
        )

    def test_with_temperature_falls_back_to_current_zone(self):
        cool = zone(ApplianceType.COOL, "thermo")
        self.assertEqual(
            commands.with_temperature({"system": "on"}, cool, 24),
            {"system": "on", "setPoint": "24"},
        )

    def test_with_temperature_without_set_point_refused(self):
        heat = zone(ApplianceType.HEAT, "thermo")
        cases = {
            "fan": (commands.fan_only(HEAT_COOL, heat), heat),
            "evap": (
                commands.cool(EVAP_ONLY, HEATING),
                zone(ApplianceType.EVAP, "manual"),
            ),
            "evap kept": (
                commands.cool(EVAP_ONLY, zone(ApplianceType.EVAP, "manual")),
                zone(ApplianceType.EVAP, "manual"),
            ),
            "cool econ": ({"system": "on", "mode": "econ"}, zone("cool", "thermo")),
            "unknown type": ({"system": "on"}, zone("hybrid", "thermo")),
        }
        for name, (fields, current) in cases.items():
            with self.subTest(name):
                with self.assertRaises(InvalidCommandError) as ctx:
                    commands.with_temperature(fields, current, 21)
                self.assertEqual(
                    ctx.exception.reason,
                    InvalidCommandReason.TEMPERATURE_NOT_SETTABLE,
                )

    def test_with_temperature_while_off_needs_a_mode(self):
        off = zone(ApplianceType.HEAT, "thermo", system="off")
        for fields in ({}, {"mode": "econ"}, commands.turn_off()):
            with self.subTest(fields=fields):
                with self.assertRaises(InvalidCommandError) as ctx:
                    commands.with_temperature(fields, off, 21)
                self.assertEqual(
                    ctx.exception.reason,
                    InvalidCommandReason.TEMPERATURE_NEEDS_MODE,
                )
        on = zone(ApplianceType.HEAT, "thermo")
        with self.assertRaises(InvalidCommandError) as ctx:
            commands.with_temperature(commands.turn_off(), on, 21)
        self.assertEqual(
            ctx.exception.reason, InvalidCommandReason.TEMPERATURE_NEEDS_MODE
        )

    def test_with_temperature_from_off_with_a_mode(self):
        off = zone(ApplianceType.EVAP, "manual", system="off")
        for fields in (
            {"system": "on", "type": "heat", "mode": "econ"},
            commands.heat(HEAT_COOL, off),
            commands.cool(HEAT_COOL, off),
        ):
            with self.subTest(fields=fields):
                self.assertEqual(
                    commands.with_temperature(fields, off, 21),
                    {**fields, "setPoint": "21"},
                )

    def test_with_temperature_without_fields_is_the_set_point_only(self):
        for current in (
            zone(ApplianceType.HEAT, "thermo"),
            zone(ApplianceType.COOL, "thermo"),
            zone(ApplianceType.HEAT, "program"),
            zone(ApplianceType.COOL, "program"),
            zone(ApplianceType.HEAT, "turbo"),
        ):
            with self.subTest(mode=current.mode):
                self.assertEqual(
                    commands.with_temperature({}, current, 21), {"setPoint": "21"}
                )
        with self.assertRaises(InvalidCommandError) as ctx:
            commands.with_temperature({}, zone(ApplianceType.HEAT, "thermo"), 33)
        self.assertEqual(ctx.exception.reason, InvalidCommandReason.OUT_OF_RANGE)

    def test_with_temperature_without_fields_refused_without_a_target(self):
        for current in (
            zone(ApplianceType.EVAP, "thermo"),
            zone(ApplianceType.EVAP, "manual"),
            zone(ApplianceType.HEAT, "fan"),
            zone(ApplianceType.COOL, "fan"),
        ):
            with self.subTest(type=current.type, mode=current.mode):
                with self.assertRaises(InvalidCommandError) as ctx:
                    commands.with_temperature({}, current, 21)
                self.assertEqual(
                    ctx.exception.reason, InvalidCommandReason.TEMPERATURE_NOT_SETTABLE
                )

    def test_zone_on_and_off(self):
        info = zone(ApplianceType.HEAT, "thermo", zone_list=("1",))
        self.assertEqual(commands.zone_on(info, "2"), {"zoneList": "1,2"})
        both = zone(ApplianceType.HEAT, "thermo", zone_list=("1", "2"))
        self.assertEqual(commands.zone_off(both, "1"), {"zoneList": "2"})

    def test_zone_list_sorted(self):
        info = zone(ApplianceType.HEAT, "thermo", zone_list=("2",))
        self.assertEqual(commands.zone_on(info, "1"), {"zoneList": "1,2"})

    def test_zone_off_last_zone_refused(self):
        info = zone(ApplianceType.HEAT, "thermo", zone_list=("2",))
        with self.assertRaises(InvalidCommandError) as ctx:
            commands.zone_off(info, "2")
        self.assertEqual(ctx.exception.reason, InvalidCommandReason.LAST_ZONE)

    def test_zone_off_may_leave_only_common(self):
        # Common is still on, so the last numbered zone is not the last zone.
        info = zone(ApplianceType.HEAT, "thermo", zone_list=("Common", "2"))
        self.assertEqual(commands.zone_off(info, "2"), {"zoneList": "Common"})

    def test_zone_off_keeps_common(self):
        info = zone(ApplianceType.HEAT, "thermo", zone_list=("Common", "1", "2"))
        self.assertEqual(commands.zone_off(info, "1"), {"zoneList": "2,Common"})

    def test_zone_change_while_off_refused(self):
        info = zone(ApplianceType.HEAT, "thermo", system="off", zone_list=("1",))
        for call in (commands.zone_on, commands.zone_off):
            with self.subTest(call=call.__name__):
                with self.assertRaises(InvalidCommandError) as ctx:
                    call(info, "2")
                self.assertEqual(ctx.exception.reason, InvalidCommandReason.SYSTEM_OFF)

    def test_preset_needs_known_type(self):
        for type_ in ("hybrid", None):
            with self.subTest(type=type_):
                with self.assertRaises(InvalidCommandError) as ctx:
                    commands.preset(zone(type_, "thermo"), "econ")
                self.assertEqual(ctx.exception.reason, InvalidCommandReason.UNSUPPORTED)

    def test_zone_id_validated(self):
        info = zone(ApplianceType.HEAT, "thermo")
        for call in (commands.zone_on, commands.zone_off):
            for bad in ("", "1,2"):
                with self.subTest(call=call.__name__, zone_id=bad):
                    with self.assertRaises(InvalidCommandError) as ctx:
                        call(info, bad)
                    self.assertEqual(
                        ctx.exception.reason,
                        InvalidCommandReason.UNSUPPORTED,
                    )


ZONED = Installation(
    {ApplianceType.HEAT: ("1", "2"), ApplianceType.EVAP: ("Common",)}, {}
)


class TestSetZones(unittest.TestCase):
    def assertRefused(self, reason, info, zone_ids):
        with self.assertRaises(InvalidCommandError) as ctx:
            commands.set_zones(ZONED, info, zone_ids)
        self.assertEqual(ctx.exception.reason, reason)

    def test_builds_sorted_list(self):
        info = zone(ApplianceType.HEAT, "thermo", zone_list=("1",))
        self.assertEqual(
            commands.set_zones(ZONED, info, ["2", "1"]), {"zoneList": "1,2"}
        )

    def test_collapses_duplicates(self):
        info = zone(ApplianceType.HEAT, "thermo", zone_list=("1",))
        self.assertEqual(commands.set_zones(ZONED, info, ["2", "2"]), {"zoneList": "2"})

    def test_refuses_zone_not_offered(self):
        unavailable = InvalidCommandReason.ZONE_UNAVAILABLE
        self.assertRefused(unavailable, zone(ApplianceType.HEAT, "thermo"), ["3"])
        # A single-zone appliance offers no zones to switch.
        evap = zone(ApplianceType.EVAP, "manual", zone_list=("Common",))
        self.assertRefused(unavailable, evap, ["Common"])
        self.assertRefused(unavailable, zone("hybrid", "thermo"), ["1"])

    def test_keeps_common_as_reported(self):
        # Common has no switch, but stays in the list as the unit reports
        # it: only the switchable zones change.
        mixed = Installation({ApplianceType.HEAT: ("Common", "1", "2")}, {})
        info = zone(ApplianceType.HEAT, "thermo", zone_list=("Common", "1"))
        self.assertEqual(
            commands.set_zones(mixed, info, ["2"]), {"zoneList": "2,Common"}
        )
        without = zone(ApplianceType.HEAT, "thermo", zone_list=("1",))
        self.assertEqual(commands.set_zones(mixed, without, ["2"]), {"zoneList": "2"})
        with self.assertRaises(InvalidCommandError) as ctx:
            commands.set_zones(mixed, info, ["Common"])
        self.assertEqual(ctx.exception.reason, InvalidCommandReason.ZONE_UNAVAILABLE)

    def test_refused_while_off(self):
        info = zone(ApplianceType.HEAT, "thermo", system="off")
        self.assertRefused(InvalidCommandReason.SYSTEM_OFF, info, ["1"])
        self.assertRefused(InvalidCommandReason.SYSTEM_OFF, info, [])

    def test_no_zones_leaves_only_common(self):
        mixed = Installation({ApplianceType.HEAT: ("Common", "1", "2")}, {})
        info = zone(ApplianceType.HEAT, "thermo", zone_list=("Common", "1"))
        self.assertEqual(commands.set_zones(mixed, info, []), {"zoneList": "Common"})

    def test_no_zones_without_common_refused(self):
        info = zone(ApplianceType.HEAT, "thermo", zone_list=("1",))
        self.assertRefused(InvalidCommandReason.LAST_ZONE, info, [])

    def test_zone_ids_validated(self):
        info = zone(ApplianceType.HEAT, "thermo")
        for bad in ([""], ["1,2"]):
            with self.subTest(zone_ids=bad):
                self.assertRefused(InvalidCommandReason.UNSUPPORTED, info, bad)


EVERY = Installation(
    {
        ApplianceType.HEAT: ("1", "2"),
        ApplianceType.COOL: ("Common", "1", "2"),
        ApplianceType.EVAP: ("Common",),
    },
    {},
)


class TestSetClimate(unittest.TestCase):
    """One post that turns on with a type, a mode and what it takes."""

    def build(self, type_, mode, current=HEATING, **settings):
        return commands.set_climate(
            EVERY, current, ApplianceType(type_), mode, **settings
        )

    def assertRefused(self, reason, *args, **settings):
        with self.assertRaises(InvalidCommandError) as ctx:
            self.build(*args, **settings)
        self.assertEqual(ctx.exception.reason, reason)

    def test_every_mode_and_its_setting(self):
        degrees = ({"set_point": 21}, {"setPoint": "21"})
        speed = ({"speed": "3"}, {"fanSpeed": "3"})
        level = ({"level": "5"}, {"setPoint": "5"})
        cases = [
            ("heat", "econ", *degrees),
            ("heat", "thermo", *degrees),
            ("heat", "boost", *degrees),
            ("heat", "fan", *speed),
            ("cool", "thermo", *degrees),
            ("cool", "fan", *speed),
            ("evap", "manual", *speed),
            ("evap", "thermo", *level),
            ("evap", "fan", *speed),
        ]
        for type_, mode, setting, field in cases:
            for current in (HEATING, replace(COOLING, system="off")):
                with self.subTest(type=type_, mode=mode, current=current.type):
                    fields = {"system": "on", "type": type_, "mode": mode}
                    self.assertEqual(self.build(type_, mode, current), fields)
                    self.assertEqual(
                        self.build(type_, mode, current, **setting),
                        {**fields, **field},
                    )

    def test_evap_boost_is_full_speed(self):
        self.assertEqual(
            self.build("evap", "boost"),
            {"system": "on", "type": "evap", "mode": "boost", "fanSpeed": "8"},
        )

    def test_setting_the_mode_does_not_take_refused(self):
        refused = InvalidCommandReason.SETTING_NOT_IN_MODE
        for type_, mode, setting in (
            ("heat", "thermo", {"speed": "3"}),
            ("heat", "thermo", {"level": "3"}),
            ("heat", "fan", {"set_point": 21}),
            ("cool", "thermo", {"level": "3"}),
            ("evap", "manual", {"level": "3"}),
            ("evap", "manual", {"set_point": 21}),
            ("evap", "boost", {"speed": "8"}),
            ("evap", "thermo", {"speed": "3"}),
        ):
            with self.subTest(type=type_, mode=mode, setting=setting):
                self.assertRefused(refused, type_, mode, **setting)

    def test_the_only_zone_of_a_type(self):
        installation = Installation(
            {ApplianceType.HEAT: ("1", "2"), ApplianceType.COOL: ("1",)}, {}
        )

        def build(zone_ids):
            return commands.set_climate(
                installation, HEATING, ApplianceType.COOL, "thermo", zone_ids=zone_ids
            )

        self.assertEqual(build(["1"])["zoneList"], "1")
        for zone_ids, reason in (
            (["2"], InvalidCommandReason.ZONE_UNAVAILABLE),
            ([], InvalidCommandReason.LAST_ZONE),
        ):
            with (
                self.subTest(zone_ids=zone_ids),
                self.assertRaises(InvalidCommandError) as ctx,
            ):
                build(zone_ids)
            self.assertEqual(ctx.exception.reason, reason)

    def test_mode_the_type_lacks_refused(self):
        unavailable = InvalidCommandReason.MODE_UNAVAILABLE
        for type_, mode in (
            ("cool", "econ"),
            ("heat", "manual"),
            ("evap", "econ"),
            ("heat", "program"),
            ("cool", "program"),
            ("heat", ""),
        ):
            with self.subTest(type=type_, mode=mode):
                self.assertRefused(unavailable, type_, mode)

    def test_out_of_range_refused(self):
        out_of_range = InvalidCommandReason.OUT_OF_RANGE
        self.assertRefused(out_of_range, "heat", "thermo", set_point=33)
        self.assertRefused(out_of_range, "heat", "fan", speed="0")
        self.assertRefused(out_of_range, "evap", "thermo", level="9")

    def test_appliance_the_unit_lacks_refused(self):
        with self.assertRaises(InvalidCommandError) as ctx:
            commands.set_climate(HEAT_COOL, HEATING, ApplianceType.EVAP, "manual")
        self.assertEqual(ctx.exception.reason, InvalidCommandReason.UNSUPPORTED)

    def test_zones_are_the_new_types(self):
        heat = {"system": "on", "type": "heat", "mode": "thermo"}
        # Off, on evap, whose Common heat does not have.
        evap = reported(system="off", type="evap", mode="manual", zoneList="Common")
        self.assertEqual(
            self.build("heat", "thermo", evap, zone_ids=["2"]),
            {**heat, "zoneList": "2"},
        )
        self.assertRefused(
            InvalidCommandReason.ZONE_UNAVAILABLE,
            "heat",
            "thermo",
            evap,
            zone_ids=["3"],
        )
        self.assertRefused(
            InvalidCommandReason.LAST_ZONE, "heat", "thermo", evap, zone_ids=[]
        )

    def test_common_stays_on_in_the_new_type(self):
        # Heat has no Common, so what heat reports does not show it.
        heating = reported(system="on", type="heat", mode="thermo", zoneList="1")
        for zones, sent in ((["2"], "2,Common"), ([], "Common")):
            with self.subTest(zones=zones):
                self.assertEqual(
                    self.build("cool", "thermo", heating, zone_ids=zones)["zoneList"],
                    sent,
                )


def reported(**fields: str) -> ZoneInfo:
    body = "".join(f"<{key}>{value}</{key}>" for key, value in fields.items())
    return ZoneInfo.from_xml(
        messages.decode(
            f"<myclimate><response>getzoneinfo</response>{body}</myclimate>".encode()
        )
    )


class TestConfirm(unittest.TestCase):
    def test_applied(self):
        before = reported(setPoint="20", zoneList="1")
        after = reported(setPoint="22", zoneList="1,2")
        commands.confirm({"setPoint": "22", "zoneList": "1,2"}, before, after)

    def test_zone_list_order_does_not_matter(self):
        commands.confirm({"zoneList": "1,2"}, reported(), reported(zoneList="2,1"))

    def test_field_at_its_old_value_was_not_applied(self):
        before = reported(system="off", zoneList="1", setPoint="20")
        after = reported(system="off", zoneList="1", setPoint="22")
        with self.assertRaises(CommandNotAppliedError) as ctx:
            commands.confirm({"zoneList": "1,2", "setPoint": "22"}, before, after)
        self.assertEqual(ctx.exception.reason, CommandFailure.NOT_APPLIED)
        self.assertEqual(ctx.exception.fields, {"zoneList": ("1", "1,2")})
        self.assertIn("zoneList", str(ctx.exception))

    def test_third_value_was_changed_elsewhere(self):
        before = reported(setPoint="21")
        after = reported(setPoint="20")
        with self.assertLogs("myclimate.commands", "DEBUG"):
            commands.confirm({"setPoint": "22"}, before, after)


if __name__ == "__main__":
    unittest.main()
