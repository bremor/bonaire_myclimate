"""Tests for the Installation and ZoneInfo models."""

import unittest

from myclimate import messages
from myclimate.models import ApplianceType, Installation, ZoneInfo

from tests.fixtures import load_fixture


def installation(name: str) -> Installation:
    return Installation.from_xml(messages.decode(load_fixture(name)))


def zone_info(name: str) -> ZoneInfo:
    return ZoneInfo.from_xml(messages.decode(load_fixture(name)))


class TestApplianceType(unittest.TestCase):
    def test_parse(self):
        self.assertIs(ApplianceType.parse("heat"), ApplianceType.HEAT)
        self.assertEqual(ApplianceType.parse("hybrid"), "hybrid")
        self.assertIsNone(ApplianceType.parse(None))


class TestInstallation(unittest.TestCase):
    def test_zones(self):
        inst = installation("installation.xml")
        self.assertEqual(
            inst.zones,
            {
                ApplianceType.HEAT: ("1", "2"),
                ApplianceType.COOL: ("1", "2"),
                ApplianceType.EVAP: (),
            },
        )
        self.assertEqual(inst.zone_names, {"1": "Living Rooms", "2": "Bedrooms"})
        self.assertTrue(inst.has(ApplianceType.HEAT))
        self.assertFalse(inst.has(ApplianceType.EVAP))
        self.assertEqual(inst.zones_for(ApplianceType.HEAT), ("1", "2"))
        self.assertEqual(inst.zones_for(ApplianceType.EVAP), ())

    def test_offered_zones_follow_the_type_in_use(self):
        inst = installation("installation.xml")
        heating = zone_info("zoneinfo_heat.xml")
        self.assertEqual(inst.offered_zones(heating), ("1", "2"))
        evap = ZoneInfo(**{**vars(heating), "type": ApplianceType.EVAP})
        self.assertEqual(inst.offered_zones(evap), ())
        unknown = ZoneInfo(**{**vars(heating), "type": "hybrid"})
        self.assertEqual(inst.offered_zones(unknown), ())
        self.assertEqual(inst.offered_zones(None), ())

    def test_zone_name_falls_back_to_id(self):
        inst = installation("installation.xml")
        self.assertEqual(inst.zone_name("1"), "Living Rooms")
        self.assertEqual(inst.zone_name("9"), "9")

    def test_common_only(self):
        inst = installation("installation_common.xml")
        self.assertEqual(inst.zones[ApplianceType.HEAT], ("Common",))
        self.assertEqual(inst.zones_for(ApplianceType.HEAT), ())
        self.assertTrue(inst.has(ApplianceType.HEAT))
        self.assertEqual(inst.zone_names, {"Common": "Common"})

    def test_common_is_not_switchable(self):
        # Common is the system as a whole, not a zone, also beside
        # numbered zones.
        def heat_zones(zone_list: str) -> Installation:
            return Installation.from_xml(
                messages.decode(
                    b"<myclimate><response>installation</response>"
                    b"<appliance><type>heat</type><zoneList>"
                    + zone_list.encode()
                    + b"</zoneList></appliance></myclimate>"
                )
            )

        inst = heat_zones("Common,1,2")
        self.assertEqual(inst.zones[ApplianceType.HEAT], ("Common", "1", "2"))
        self.assertEqual(inst.zones_for(ApplianceType.HEAT), ("1", "2"))
        self.assertEqual(inst.zone_name("Common"), "Common")
        # Beside Common, even one zone can be switched: Common stays on.
        self.assertEqual(heat_zones("Common,1").zones_for(ApplianceType.HEAT), ("1",))

    def test_evap_only(self):
        inst = installation("installation_evap.xml")
        self.assertEqual(inst.zones[ApplianceType.HEAT], ())
        self.assertEqual(inst.zones[ApplianceType.EVAP], ("Common",))

    def test_missing_appliance(self):
        root = messages.decode(
            b"<myclimate><response>installation</response></myclimate>"
        )
        inst = Installation.from_xml(root)
        self.assertEqual(inst.zones, {appliance: () for appliance in ApplianceType})

    def test_empty_zone_ids_dropped(self):
        root = messages.decode(
            b"<myclimate><response>installation</response>"
            b"<appliance><type>heat</type><zoneList>1,2,</zoneList></appliance>"
            b"</myclimate>"
        )
        inst = Installation.from_xml(root)
        self.assertEqual(inst.zones[ApplianceType.HEAT], ("1", "2"))


class TestZoneInfo(unittest.TestCase):
    def test_heat(self):
        info = zone_info("zoneinfo_heat.xml")
        self.assertEqual(info.system, "on")
        self.assertEqual(info.type, ApplianceType.HEAT)
        self.assertEqual(info.mode, "thermo")
        self.assertIsNone(info.fan_speed)
        self.assertEqual(info.set_point, 22)
        self.assertEqual(info.zone_list, ("1", "2"))
        self.assertEqual(info.raw["setPoint"], "22")
        self.assertEqual(info.field("setPoint"), "22")
        self.assertIsNone(info.field("fanSpeed"))

    def test_fan_speed(self):
        self.assertEqual(zone_info("zoneinfo_heat_fan.xml").fan_speed, "4")
        info = zone_info("zoneinfo_cool_fan.xml")
        self.assertEqual(info.fan_speed, "5")
        self.assertIsNone(info.set_point)
        self.assertEqual(info.zone_list, ("2",))

    def test_program(self):
        info = zone_info("zoneinfo_heat_program.xml")
        self.assertEqual(info.type, ApplianceType.HEAT)
        self.assertEqual(info.mode, "program")
        self.assertEqual(info.set_point, 10)

    def test_on_and_off(self):
        self.assertTrue(zone_info("zoneinfo_heat.xml").is_on)
        off = zone_info("zoneinfo_off.xml")
        self.assertEqual(off.system, "off")
        self.assertFalse(off.is_on)

    def test_push_form_parses(self):
        info = zone_info("push_cool.xml")
        self.assertEqual(info.type, ApplianceType.COOL)
        self.assertEqual(info.set_point, 24)

    def test_room_temp_is_the_last_reading(self):
        info = zone_info("zoneinfo_heat.xml")
        self.assertEqual(info.room_temp, 21)
        self.assertEqual(info.room_temps, {"1": 21, "2": 21})

        differing = messages.decode(
            b"<myclimate><response>getzoneinfo</response>"
            b'<roomTemp id="1">21</roomTemp><roomTemp id="2">20</roomTemp>'
            b"</myclimate>"
        )
        info = ZoneInfo.from_xml(differing)
        self.assertEqual(info.room_temp, 20)
        self.assertEqual(info.room_temps, {"1": 21, "2": 20})

    def test_room_temp_prefers_common(self):
        # Common's reading is the room's.
        root = messages.decode(
            b"<myclimate><response>getzoneinfo</response>"
            b'<roomTemp id="Common">19</roomTemp><roomTemp id="1">20</roomTemp>'
            b'<roomTemp id="2">20</roomTemp></myclimate>'
        )
        info = ZoneInfo.from_xml(root)
        self.assertEqual(info.room_temp, 19)
        self.assertEqual(info.room_temps, {"Common": 19, "1": 20, "2": 20})

        # Wherever it comes.
        root = messages.decode(
            b"<myclimate><response>getzoneinfo</response>"
            b'<roomTemp id="1">20</roomTemp><roomTemp id="Common">19</roomTemp>'
            b'<roomTemp id="2">21</roomTemp></myclimate>'
        )
        self.assertEqual(ZoneInfo.from_xml(root).room_temp, 19)

    def test_room_temps_without_id(self):
        root = messages.decode(
            b"<myclimate><response>getzoneinfo</response>"
            b"<roomTemp>21</roomTemp><roomTemp>abc</roomTemp><roomTemp>19</roomTemp>"
            b"</myclimate>"
        )
        info = ZoneInfo.from_xml(root)
        self.assertEqual(info.room_temp, 19)
        self.assertEqual(info.room_temps, {"1": 21, "3": 19})

        # Keyed by position, a reading without id can share a zone's key:
        # the room temperature is still the last reading.
        root = messages.decode(
            b"<myclimate><response>getzoneinfo</response>"
            b'<roomTemp id="2">21</roomTemp><roomTemp>20</roomTemp>'
            b'<roomTemp id="3">18</roomTemp><roomTemp id="1">22</roomTemp>'
            b"</myclimate>"
        )
        info = ZoneInfo.from_xml(root)
        self.assertEqual(info.room_temp, 22)
        self.assertEqual(info.room_temps, {"2": 20, "3": 18, "1": 22})

    def test_evap_zone_infos(self):
        cases = {
            "thermo": ("thermo", None, 1),
            "manual": ("manual", "2", None),
            "fan": ("fan", "2", None),
            "boost": ("boost", "8", None),
        }
        for name, (mode, speed, set_point) in cases.items():
            with self.subTest(fixture=name):
                info = zone_info(f"zoneinfo_evap_{name}.xml")
                self.assertEqual(info.type, ApplianceType.EVAP)
                self.assertEqual(info.mode, mode)
                self.assertEqual(info.fan_speed, speed)
                self.assertEqual(info.set_point, set_point)
                self.assertEqual(info.zone_list, ("Common",))
                self.assertEqual(info.room_temp, 20)
                self.assertEqual(info.room_temps, {"Common": 20})

    def test_unknown_type_kept(self):
        root = messages.decode(
            b"<myclimate><response>getzoneinfo</response>"
            b"<type>hybrid</type></myclimate>"
        )
        self.assertEqual(ZoneInfo.from_xml(root).type, "hybrid")

    def test_missing_and_bad_fields(self):
        root = messages.decode(
            b"<myclimate><response>getzoneinfo</response>"
            b"<roomTemp>abc</roomTemp></myclimate>"
        )
        bad = ZoneInfo.from_xml(root)
        self.assertIsNone(bad.room_temp)
        self.assertEqual(bad.room_temps, {})
        self.assertIsNone(bad.type)
        self.assertIsNone(bad.system)
        self.assertEqual(bad.zone_list, ())

    def test_with_fields_parses_like_a_report(self):
        info = zone_info("zoneinfo_heat.xml")
        changed = info.with_fields(
            {"setPoint": "25", "zoneList": "2", "type": "cool", "mode": "fan"}
        )
        self.assertEqual(changed.set_point, 25)
        self.assertEqual(changed.zone_list, ("2",))
        self.assertIs(changed.type, ApplianceType.COOL)
        self.assertEqual(changed.mode, "fan")
        self.assertEqual(changed.field("setPoint"), "25")
        # Untouched: other fields, the room temperatures and the original.
        self.assertEqual(changed.system, "on")
        self.assertEqual(changed.room_temp, info.room_temp)
        self.assertEqual(changed.room_temps, info.room_temps)
        self.assertEqual(info.set_point, 22)
        self.assertIsNone(info.with_fields({"setPoint": "x"}).set_point)
        self.assertIs(info.with_fields({}), info)

    def test_with_fields_new_type_without_a_mode_has_no_mode(self):
        # The unit restores the new type's own mode, unknown until reported.
        info = zone_info("zoneinfo_heat.xml")
        switched = info.with_fields({"system": "on", "type": "evap"})
        self.assertIs(switched.type, ApplianceType.EVAP)
        self.assertIsNone(switched.mode)
        self.assertIsNone(switched.field("mode"))
        # Same type, or a mode given: the mode stands.
        self.assertEqual(info.with_fields({"type": "heat"}).mode, "thermo")
        self.assertEqual(
            info.with_fields({"type": "evap", "mode": "boost"}).mode, "boost"
        )

    def test_with_fields_new_type_has_no_old_set_point(self):
        # The unit restores the new type's own, unknown until reported; the
        # zones stay as reported meanwhile.
        info = zone_info("zoneinfo_heat.xml")
        switched = info.with_fields({"system": "on", "type": "cool"})
        self.assertIsNone(switched.set_point)
        self.assertEqual(switched.zone_list, info.zone_list)
        # Given with the switch, or no switch: they stand.
        given = info.with_fields({"type": "cool", "setPoint": "24", "zoneList": "2"})
        self.assertEqual(given.set_point, 24)
        self.assertEqual(given.zone_list, ("2",))
        same = info.with_fields({"system": "on", "type": "heat"})
        self.assertEqual(same.set_point, 22)
        self.assertEqual(same.zone_list, info.zone_list)

    def test_with_fields_new_type_keeps_only_zones_it_has(self):
        installation = Installation(
            zones={
                ApplianceType.HEAT: ("1", "2"),
                ApplianceType.EVAP: ("Common",),
            },
            zone_names={},
        )
        heat = zone_info("zoneinfo_heat.xml")
        evap = {"system": "on", "type": "evap"}
        self.assertEqual(heat.with_fields(evap, installation).zone_list, ())
        common = zone_info("zoneinfo_evap_manual.xml")
        switched = common.with_fields({"type": "heat"}, installation)
        self.assertEqual(switched.zone_list, ())
        # Zones chosen after the switch stand, as do those of the same type.
        chosen = common.with_fields({"type": "heat", "zoneList": "2"}, installation)
        self.assertEqual(chosen.zone_list, ("2",))
        same = common.with_fields({"mode": "boost"}, installation)
        self.assertEqual(same.zone_list, ("Common",))


if __name__ == "__main__":
    unittest.main()
