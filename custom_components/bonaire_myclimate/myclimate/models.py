"""Typed views of the installation and zone info messages."""

import xml.etree.ElementTree as ET
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

# Post fields the unit remembers per type: a type switch restores the new
# type's own values for those it does not set. Their old values are not shown
# meanwhile. The zones are per type too, but the old ones stay shown until
# the unit reports, so a zone switch always has zones to start from.
PER_TYPE_FIELDS = ("mode", "setPoint")

# The system as a whole, not a zone the user switches; its roomTemp is the
# room's. The unit lists it alone where there are no zones, and may list it
# beside numbered zones.
COMMON_ZONE = "Common"


class ApplianceType(StrEnum):
    """The kinds of appliance a unit can drive."""

    HEAT = "heat"
    COOL = "cool"
    EVAP = "evap"

    @classmethod
    def parse(cls, value: str | None) -> "ApplianceType | str | None":
        """Return the enum member, keeping unknown strings as they are."""
        if value is None:
            return None
        try:
            return cls(value)
        except ValueError:
            return value


def _to_int(value: str | None) -> int | None:
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def _zones(value: str | None) -> tuple[str, ...]:
    return tuple(zone for zone in (value or "").split(",") if zone)


@dataclass(frozen=True)
class Installation:
    """Which appliances exist and the zones each controls."""

    zones: dict[ApplianceType, tuple[str, ...]]
    zone_names: dict[str, str]

    @classmethod
    def from_xml(cls, root: ET.Element) -> "Installation":
        zones: dict[ApplianceType, tuple[str, ...]] = {
            appliance: () for appliance in ApplianceType
        }
        for element in root.findall("appliance"):
            appliance = ApplianceType.parse(element.findtext("type"))
            if not isinstance(appliance, ApplianceType):
                continue
            zones[appliance] = _zones(element.findtext("zoneList"))

        zone_names = {
            zone_id: element.text or ""
            for element in root.findall("zoneName")
            if (zone_id := element.get("id")) is not None
        }
        return cls(zones=zones, zone_names=zone_names)

    def has(self, appliance: ApplianceType) -> bool:
        return bool(self.zones.get(appliance))

    def zones_for(self, appliance: ApplianceType) -> tuple[str, ...]:
        """The zones the user can switch: never Common itself.

        None when there is only one zone, unless Common is beside it: Common
        is always on, so that zone can still be turned off.
        """
        listed = self.zones.get(appliance, ())
        zones = tuple(z for z in listed if z != COMMON_ZONE)
        return zones if len(zones) > 1 or COMMON_ZONE in listed else ()

    def offered_zones(self, zone: "ZoneInfo | None") -> tuple[str, ...]:
        """The zones the user can switch now, for the type the unit is in."""
        if zone is None or not isinstance(zone.type, ApplianceType):
            return ()
        return self.zones_for(zone.type)

    def zone_name(self, zone_id: str) -> str:
        return self.zone_names.get(zone_id) or zone_id


@dataclass(frozen=True)
class ZoneInfo:
    """Current state of the system; absent or invalid fields are None."""

    system: str | None
    type: ApplianceType | str | None
    mode: str | None
    fan_speed: str | None
    set_point: int | None
    room_temp: int | None
    room_temps: dict[str, int]
    zone_list: tuple[str, ...]
    raw: dict[str, str]

    @classmethod
    def from_xml(cls, root: ET.Element) -> "ZoneInfo":
        raw = {item.tag: item.text for item in root if item.text is not None}

        # The unit repeats roomTemp once per zone, even with a single sensor.
        # Common's reading is the one shown; without one, the last reading.
        room_temps: dict[str, int] = {}
        room_temp: int | None = None
        for index, element in enumerate(root.findall("roomTemp"), start=1):
            value = _to_int(element.text)
            if value is not None:
                room_temps[element.get("id") or str(index)] = value
                room_temp = value
        room_temp = room_temps.get(COMMON_ZONE, room_temp)
        return cls._parse(raw, room_temps, room_temp)

    @classmethod
    def _parse(
        cls, raw: dict[str, str], room_temps: dict[str, int], room_temp: int | None
    ) -> "ZoneInfo":
        return cls(
            system=raw.get("system"),
            type=ApplianceType.parse(raw.get("type")),
            mode=raw.get("mode"),
            fan_speed=raw.get("fanSpeed"),
            set_point=_to_int(raw.get("setPoint")),
            room_temp=room_temp,
            room_temps=room_temps,
            zone_list=_zones(raw.get("zoneList")),
            raw=raw,
        )

    def with_fields(
        self, fields: Mapping[str, str], installation: Installation | None = None
    ) -> "ZoneInfo":
        """This zone info with post fields applied, as if the unit took them.

        A new type brings back that type's own mode and set point, unknown
        until the unit reports them: those the fields do not set are None
        meanwhile. The zones stay as they were, except those `installation`
        does not list for the new type: a command built from them would
        otherwise send it a zone it does not have.
        """
        if not fields:
            return self
        raw = {**self.raw, **fields}
        if raw.get("type") != self.raw.get("type"):
            for name in PER_TYPE_FIELDS:
                if name not in fields:
                    raw.pop(name, None)
            type_ = ApplianceType.parse(raw.get("type"))
            if installation is not None and isinstance(type_, ApplianceType):
                listed = installation.zones.get(type_, ())
                raw["zoneList"] = ",".join(
                    zone for zone in _zones(raw.get("zoneList")) if zone in listed
                )
        return self._parse(raw, dict(self.room_temps), self.room_temp)

    @property
    def is_on(self) -> bool:
        return self.system == "on"

    def field(self, name: str) -> str | None:
        """Raw protocol value of a post field."""
        return self.raw.get(name)
