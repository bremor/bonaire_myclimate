"""The climate entity's presets and fan modes, as commands for the unit.

Zones are presets, one per combination (`1`, `2`, `1,2`). Heat and cool
modes are fan modes, and so are evap's fan speeds, where 8 is boost. Evap
also offers speed 0; what a unit does with it is not known.

While off the presets and fan modes are offered, ready for turning on, but
none is selected: a scene saved then would otherwise set them, which fails.
"""

from . import commands
from .const import FAN_SPEEDS
from .errors import InvalidCommandError, InvalidCommandReason
from .models import COMMON_ZONE, ApplianceType, Installation, ZoneInfo

_MODES = {
    ApplianceType.HEAT: ("econ", "thermo", "boost"),
    ApplianceType.COOL: ("thermo",),
}
_EVAP_SPEEDS = ("0", *FAN_SPEEDS)


def _zones(installation: Installation | None, zone: ZoneInfo) -> tuple[str, ...]:
    if installation is None or not isinstance(zone.type, ApplianceType):
        return ()
    return installation.zones.get(zone.type, ())


def _reported_preset(installation: Installation | None, zone: ZoneInfo) -> str | None:
    """The reported zones, in the order the installation lists them."""
    listed = _zones(installation, zone)
    order = [zone_id for zone_id in listed if zone_id in zone.zone_list]
    order += [zone_id for zone_id in zone.zone_list if zone_id not in listed]
    return ",".join(order) or None


def zone_preset(installation: Installation | None, zone: ZoneInfo) -> str | None:
    """The zones that are on: none while off."""
    return _reported_preset(installation, zone) if zone.is_on else None


def zone_presets(installation: Installation | None, zone: ZoneInfo) -> list[str]:
    """Every combination of the current appliance's zones."""
    zones = _zones(installation, zone)
    presets = [
        ",".join(zone_id for index, zone_id in enumerate(zones) if chosen & 1 << index)
        for chosen in range(1, 1 << len(zones))
    ]
    current = _reported_preset(installation, zone)
    if current is not None and current not in presets:
        presets.append(current)
    return presets


def set_zone_preset(
    installation: Installation | None, zone: ZoneInfo, preset: str
) -> dict[str, str]:
    if not zone.is_on:
        raise InvalidCommandError(
            InvalidCommandReason.SYSTEM_OFF, "Zones cannot change while off"
        )
    wanted = set(preset.split(","))
    if not wanted <= set(_zones(installation, zone)):
        raise InvalidCommandError(
            InvalidCommandReason.UNSUPPORTED, f"Preset {preset!r} cannot be set"
        )
    # Common is always on, whether or not the preset names it.
    wanted |= {COMMON_ZONE} & set(zone.zone_list)
    return {"zoneList": commands.join_zones(wanted)}


def fan_modes(zone: ZoneInfo) -> list[str]:
    if zone.mode == "fan":
        return list(FAN_SPEEDS)
    if zone.type == ApplianceType.EVAP:
        return list(_EVAP_SPEEDS)
    if not isinstance(zone.type, ApplianceType):
        return []
    modes = list(_MODES[zone.type])
    # The unit's schedule: shown while the unit runs it, never set.
    return [*modes, "program"] if zone.mode == "program" else modes


def fan_mode(zone: ZoneInfo) -> str | None:
    if not zone.is_on:
        return None
    if zone.mode == "fan" or zone.type == ApplianceType.EVAP:
        return zone.fan_speed
    return zone.mode if zone.mode in fan_modes(zone) else None


def set_fan_mode(zone: ZoneInfo, value: str) -> dict[str, str]:
    if zone.mode == "fan":
        return commands.fan_speed(zone, value)
    if zone.type != ApplianceType.EVAP:
        return commands.preset(zone, value)
    if value not in _EVAP_SPEEDS:
        raise InvalidCommandError(
            InvalidCommandReason.OUT_OF_RANGE, f"Invalid fan speed {value!r}"
        )
    return {"fanSpeed": value, "mode": "boost" if value == "8" else "manual"}
