"""Build and validate the field dicts for postzoneinfo commands, and
confirm them against what the unit reports."""

import logging
from collections.abc import Iterable, Mapping
from types import MappingProxyType

from .const import FAN_SPEEDS
from .errors import CommandNotAppliedError, InvalidCommandError, InvalidCommandReason
from .models import COMMON_ZONE, ApplianceType, Installation, ZoneInfo

_LOGGER = logging.getLogger(__name__)

TEMPERATURE_MIN = 10
TEMPERATURE_MAX = 32

# The modes that can be chosen for each appliance type (program is the
# unit's schedule and fan has its own command).
_MODES = {
    ApplianceType.HEAT: frozenset({"thermo", "econ", "boost"}),
    ApplianceType.COOL: frozenset({"thermo"}),
    ApplianceType.EVAP: frozenset({"manual", "boost", "thermo"}),
}
# The mode sent to a type whose last mode is not known.
_DEFAULT_MODES = {
    ApplianceType.HEAT: "thermo",
    ApplianceType.COOL: "thermo",
    ApplianceType.EVAP: "manual",
}
# (type, mode) pairs whose set point is a target temperature.
_SETTABLE = {
    ("heat", "thermo"),
    ("heat", "econ"),
    ("heat", "boost"),
    ("heat", "program"),
    ("cool", "thermo"),
    ("cool", "program"),
}
_SET_POINT_TYPES = {type_ for type_, _ in _SETTABLE}
# The heat and cool mode without a target temperature.
_NO_TARGET_MODE = "fan"
_NO_LAST_MODES: Mapping[str, str] = MappingProxyType({})


def turn_on() -> dict[str, str]:
    """The unit resumes its last appliance and mode."""
    return {"system": "on"}


def turn_off() -> dict[str, str]:
    return {"system": "off"}


def _unsupported_appliance(appliance: str) -> InvalidCommandError:
    return InvalidCommandError(
        InvalidCommandReason.UNSUPPORTED, f"This unit has no {appliance}"
    )


def fan_only(installation: Installation, zone: ZoneInfo) -> dict[str, str]:
    """Fan only on the current appliance, else the first one present."""
    if isinstance(zone.type, ApplianceType) and installation.has(zone.type):
        return {"system": "on", "mode": "fan"}
    for appliance in (ApplianceType.COOL, ApplianceType.EVAP, ApplianceType.HEAT):
        if installation.has(appliance):
            return {"system": "on", "type": appliance.value, "mode": "fan"}
    raise InvalidCommandError(
        InvalidCommandReason.UNSUPPORTED, "This unit has no appliance"
    )


def is_resumable(type_: ApplianceType | str | None, mode: str | None) -> bool:
    """Whether `mode` is one to come back to when `type_` is chosen again:
    not fan only, nor a mode not known here."""
    type_ = ApplianceType.parse(type_)
    if not isinstance(type_, ApplianceType):
        return False
    if mode == "program":
        return type_ != ApplianceType.EVAP
    return mode in _MODES[type_]


def _choose(
    zone: ZoneInfo, appliance: ApplianceType, last_modes: Mapping[str, str]
) -> dict[str, str]:
    """Turn on with `appliance`.

    A switch names the type's last mode: the unit would restore its own,
    which may be fan only. So does leaving fan only, a mode of the current
    type: naming that type alone would keep it.
    """
    fields = {"system": "on", "type": appliance.value}
    if zone.type != appliance or zone.mode == "fan":
        fields["mode"] = last_modes.get(appliance.value, _DEFAULT_MODES[appliance])
    return fields


def heat(
    installation: Installation,
    zone: ZoneInfo,
    last_modes: Mapping[str, str] = _NO_LAST_MODES,
) -> dict[str, str]:
    """Heat, in its last mode (`last_modes`, by type) after another type or
    fan only."""
    if not installation.has(ApplianceType.HEAT):
        raise _unsupported_appliance("heating")
    return _choose(zone, ApplianceType.HEAT, last_modes)


def cool(
    installation: Installation,
    zone: ZoneInfo,
    last_modes: Mapping[str, str] = _NO_LAST_MODES,
) -> dict[str, str]:
    """Refrigerated cooling, else evaporative; its mode as for `heat`."""
    if installation.has(ApplianceType.COOL):
        return _choose(zone, ApplianceType.COOL, last_modes)
    if installation.has(ApplianceType.EVAP):
        return _choose(zone, ApplianceType.EVAP, last_modes)
    raise _unsupported_appliance("cooling")


def preset(zone: ZoneInfo, mode: str) -> dict[str, str]:
    """Choose the unit's `mode` for the current appliance type."""
    if not isinstance(zone.type, ApplianceType):
        raise InvalidCommandError(
            InvalidCommandReason.UNSUPPORTED, "Presets need heat, cool or evap"
        )
    if mode not in _MODES[zone.type]:
        raise InvalidCommandError(
            InvalidCommandReason.UNSUPPORTED,
            f"Mode {mode!r} cannot be chosen for {zone.type.value}",
        )
    return {"mode": mode}


def fan_speed(zone: ZoneInfo, speed: str) -> dict[str, str]:
    if zone.mode == "fan":
        _check_speed(speed)
        return {"fanSpeed": speed}
    if zone.type == ApplianceType.EVAP:
        if zone.mode == "thermo":
            # Thermo mode carries the fan speed in the set point.
            _check_speed(speed)
            return {"setPoint": speed, "mode": "thermo"}
        if zone.mode == "manual":
            _check_speed(speed)
            return {"fanSpeed": speed}
    raise InvalidCommandError(
        InvalidCommandReason.UNSUPPORTED, "Fan speed is not settable in this mode"
    )


def _check_speed(speed: str) -> None:
    if speed not in FAN_SPEEDS:
        raise InvalidCommandError(
            InvalidCommandReason.OUT_OF_RANGE, f"Invalid fan speed {speed!r}"
        )


def temperature(value: int) -> dict[str, str]:
    if not TEMPERATURE_MIN <= value <= TEMPERATURE_MAX:
        raise InvalidCommandError(
            InvalidCommandReason.OUT_OF_RANGE,
            f"Temperature must be {TEMPERATURE_MIN}-{TEMPERATURE_MAX}, got {value}",
        )
    return {"setPoint": str(value)}


def with_temperature(
    fields: Mapping[str, str], zone: ZoneInfo, value: int
) -> dict[str, str]:
    """A mode's fields plus a set point, posted together.

    Allowed only when the resulting state has a set point. A switch to heat
    or cool without a mode lets the unit restore that type's own mode, not
    known here, so it is allowed. Refused while the system would stay off,
    whose type and mode are only its last ones. With no fields only the set
    point is posted, for the current mode, unless that mode has no target
    temperature (evap, fan); a mode not known here is allowed. In program
    the set point overrides the schedule's.
    """
    system = fields.get("system", zone.system)
    if system == "off":
        raise InvalidCommandError(
            InvalidCommandReason.TEMPERATURE_NEEDS_MODE,
            "A temperature needs a mode while the system is off",
        )
    type_ = fields.get("type", zone.type)
    restored = "mode" not in fields and type_ != zone.type
    mode = None if restored else fields.get("mode", zone.mode)
    if not fields:
        settable = type_ != ApplianceType.EVAP and mode != _NO_TARGET_MODE
    elif restored and type_ in _SET_POINT_TYPES:
        settable = system == "on"
    else:
        settable = system == "on" and (type_, mode) in _SETTABLE
    if not settable:
        raise InvalidCommandError(
            InvalidCommandReason.TEMPERATURE_NOT_SETTABLE,
            f"No set point with type {type_!r} in mode {mode!r}",
        )
    return {**fields, **temperature(value)}


def join_zones(zone_ids: set[str]) -> str:
    """A zoneList value, in a stable order."""
    return ",".join(sorted(zone_ids))


def _check_zone_change(zone: ZoneInfo, zone_ids: Iterable[str]) -> set[str]:
    """The zone ids as a set, refused if invalid, or while off."""
    wanted = set(zone_ids)
    if any(not zone_id or "," in zone_id for zone_id in wanted):
        raise InvalidCommandError(
            InvalidCommandReason.UNSUPPORTED, f"Invalid zone ids {sorted(wanted)!r}"
        )
    if not zone.is_on:
        raise InvalidCommandError(
            InvalidCommandReason.SYSTEM_OFF, "Zones cannot change while off"
        )
    return wanted


def zone_on(zone: ZoneInfo, zone_id: str) -> dict[str, str]:
    _check_zone_change(zone, [zone_id])
    return {"zoneList": join_zones({*zone.zone_list, zone_id})}


def zone_off(zone: ZoneInfo, zone_id: str) -> dict[str, str]:
    _check_zone_change(zone, [zone_id])
    remaining = set(zone.zone_list) - {zone_id}
    if not remaining:
        raise InvalidCommandError(
            InvalidCommandReason.LAST_ZONE, "The last active zone cannot be off"
        )
    return {"zoneList": join_zones(remaining)}


def set_zones(
    installation: Installation, zone: ZoneInfo, zone_ids: Iterable[str]
) -> dict[str, str]:
    """Exactly these zones on, the others off, as one change.

    Common is no zone to switch: it is always on, so it stays in the list,
    and no zones at all leaves only Common on.
    """
    wanted = _check_zone_change(zone, zone_ids)
    offered = installation.offered_zones(zone)
    if not wanted <= set(offered):
        raise InvalidCommandError(
            InvalidCommandReason.ZONE_UNAVAILABLE,
            f"Zones {sorted(wanted - set(offered))!r} are not offered for {zone.type}",
        )
    if COMMON_ZONE in zone.zone_list:
        wanted.add(COMMON_ZONE)
    if not wanted:
        raise InvalidCommandError(
            InvalidCommandReason.LAST_ZONE, "The last active zone cannot be off"
        )
    return {"zoneList": join_zones(wanted)}


def same_field(name: str, reported: str | None, wanted: str | None) -> bool:
    """Whether two values of a field match; zone lists in any order."""
    if name == "zoneList" and reported is not None and wanted is not None:
        return set(reported.split(",")) == set(wanted.split(","))
    return reported == wanted


def confirm(fields: Mapping[str, str], before: ZoneInfo, after: ZoneInfo) -> None:
    """Check an acknowledged command against the zone info that followed it.

    `before` is the zone info from before the command, `after` the one asked
    for after its ack. An ack is no proof: a field still at its value from
    `before` was not applied, and raises CommandNotAppliedError. A field at
    a third value was changed by someone else meanwhile, which counts as
    done.
    """
    not_applied: dict[str, tuple[str | None, str]] = {}
    for name, wanted in fields.items():
        value = after.field(name)
        if same_field(name, value, wanted):
            continue
        if same_field(name, value, before.field(name)):
            not_applied[name] = (value, wanted)
        else:
            _LOGGER.debug(
                "%s changed elsewhere to %r while %r was asked for", name, value, wanted
            )
    if not_applied:
        raise CommandNotAppliedError(not_applied)
