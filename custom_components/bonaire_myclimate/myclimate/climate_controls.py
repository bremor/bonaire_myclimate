"""The climate entity's zones, operations and levels, as commands for the unit.

They are its presets, swing modes and fan modes. While off the lists are
offered but nothing is selected: a scene saved then would otherwise set the
zones, which fails.
"""

from . import commands
from .const import FAN_SPEEDS
from .errors import InvalidCommandError, InvalidCommandReason
from .models import COMMON_ZONE, ApplianceType, Installation, ZoneInfo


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


def operations(zone: ZoneInfo) -> list[str]:
    """The unit's modes, for the type in use: none in fan only."""
    if zone.mode == "fan" or not isinstance(zone.type, ApplianceType):
        return []
    modes = list(commands.MODES[zone.type])
    if zone.mode == "program":
        # The unit's schedule: shown while the unit runs it, never set.
        modes.append("program")
    return modes


def operation(zone: ZoneInfo) -> str | None:
    return zone.mode if zone.is_on and zone.mode in operations(zone) else None


def set_operation(zone: ZoneInfo, value: str) -> dict[str, str]:
    if zone.mode == "fan":
        raise InvalidCommandError(
            InvalidCommandReason.UNSUPPORTED, "Fan only has no operations"
        )
    return commands.preset(zone, value)


def _level_setting(zone: ZoneInfo) -> commands.Setting | None:
    """What the level is in the mode in use; None where there is none."""
    if not zone.is_on:
        return None
    if zone.mode == "fan":
        return commands.Setting.FAN_SPEED
    if zone.type != ApplianceType.EVAP or zone.mode is None:
        return None
    return commands.MODES[ApplianceType.EVAP].get(zone.mode)


def levels(zone: ZoneInfo) -> list[str]:
    return [] if _level_setting(zone) is None else list(FAN_SPEEDS)


def level(zone: ZoneInfo) -> str | None:
    setting = _level_setting(zone)
    if setting is commands.Setting.LEVEL:
        value = zone.field("setPoint")
    elif setting is commands.Setting.FAN_SPEED:
        value = zone.fan_speed
    else:
        return None
    return value if value in FAN_SPEEDS else None


def set_level(zone: ZoneInfo, value: str) -> dict[str, str]:
    if _level_setting(zone) is None:
        raise InvalidCommandError(
            InvalidCommandReason.UNSUPPORTED, "This mode has no level"
        )
    return commands.fan_speed(zone, value)
