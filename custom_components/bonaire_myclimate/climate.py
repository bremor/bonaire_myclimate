"""Climate entity: the MyClimate system as the unit reports it.

HVAC modes follow the appliances the installation lists. Presets are zone
combinations, labelled as zones. Swing modes are the unit's modes, labelled
as operations, and fan modes the fan speeds and levels. Scenes restore the
swing mode before the fan mode, so a level goes to the mode it was saved in.
`climate_controls` maps them. Requests show at once (the coordinator's
pending overlay) until the unit confirms or refuses them.
"""

import functools
import logging
import math
from collections.abc import Callable, Mapping
from typing import Any

from homeassistant.components.climate import ClimateEntity
from homeassistant.components.climate.const import (
    ATTR_HVAC_MODE,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, PRECISION_WHOLE, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback

from .compat import AddConfigEntryEntitiesCallback
from .coordinator import BonaireConfigEntry, BonaireCoordinator
from .entity import BonaireEntity, not_ready
from .myclimate import (
    ApplianceType,
    Installation,
    InvalidCommandError,
    InvalidCommandReason,
    ZoneInfo,
    climate_controls,
    commands,
)

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0

_BASE_FEATURES = ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF
_NO_FEATURES = ClimateEntityFeature(0)

# Home Assistant 2026.11 renamed these to `native_*`: writing the old
# `_attr_*` names logs a deprecation there and stops working in 2027.11,
# while older releases know only the old names. Chosen per name, once.
# compat(2026.11): set the _attr_native_* names, drop _TEMPERATURE_ATTRS
_TEMPERATURE_ATTRS = {
    name: (
        f"_attr_native_{name}"
        if hasattr(ClimateEntity, f"native_{name}")
        else f"_attr_{name}"
    )
    for name in ("current_temperature", "target_temperature", "temperature_unit")
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BonaireConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    added = False

    @callback
    def add_once_reported() -> None:
        """Add the entity once the unit has reported what it has.

        Not before: Home Assistant saves the entity's HVAC modes and shows
        them while the entity is not loaded. Added early, the entity would
        save only off, and an integration that reads the list once, at its
        start (HomeKit Bridge), would offer nothing else.
        """
        nonlocal added
        data = coordinator.data
        if added or data.state.installation is None or data.zone is None:
            return
        added = True
        async_add_entities([BonaireClimate(coordinator)])

    add_once_reported()
    entry.async_on_unload(coordinator.async_add_listener(add_once_reported))


def _hvac_modes(installation: Installation | None) -> list[HVACMode]:
    modes = [HVACMode.OFF]
    if installation is None:
        return modes
    if installation.has(ApplianceType.HEAT):
        modes.append(HVACMode.HEAT)
    if installation.has(ApplianceType.COOL) or installation.has(ApplianceType.EVAP):
        modes.append(HVACMode.COOL)
    if any(installation.has(appliance) for appliance in ApplianceType):
        modes.append(HVACMode.FAN_ONLY)
    return modes


def _has_set_point(installation: Installation | None) -> bool:
    """Heat and cool take a temperature; evap and fan only do not."""
    return installation is not None and (
        installation.has(ApplianceType.HEAT) or installation.has(ApplianceType.COOL)
    )


def _whole_degrees(temperature: float, current: int | None) -> int:
    """The whole degree a requested temperature stands for.

    The unit takes whole degrees. A half stays on the side of the `current`
    set point, and goes up without one. Apple Home steps by half a degree:
    half a step from the set point then changes nothing, so its dial is not
    corrected while the user is still adjusting, and the next half step
    sets the whole degree.
    """
    whole = math.floor(temperature)
    if temperature - whole != 0.5:
        return round(temperature)
    if current is not None and current < temperature:
        return whole
    return whole + 1


def _unsupported_mode(hvac_mode: HVACMode) -> dict[str, str]:
    raise InvalidCommandError(
        InvalidCommandReason.UNSUPPORTED, f"HVAC mode {hvac_mode} is not supported"
    )


class BonaireClimate(BonaireEntity, ClimateEntity):
    """The heating and cooling system."""

    _attr_name = None
    _attr_translation_key = "bonaire"
    _attr_min_temp = commands.TEMPERATURE_MIN
    _attr_max_temp = commands.TEMPERATURE_MAX
    _attr_target_temperature_step = 1
    _attr_precision = PRECISION_WHOLE

    def __init__(self, coordinator: BonaireCoordinator) -> None:
        super().__init__(coordinator, None)
        # Set here, not on the class: the native name is not known there.
        self._set_temperature_attr("temperature_unit", UnitOfTemperature.CELSIUS)
        self._logged: set[str] = set()
        self._update_attributes()

    @property
    def available(self) -> bool:
        # Nothing to show without zone info.
        return super().available and self.coordinator.data.zone is not None

    @callback
    def _handle_coordinator_update(self) -> None:
        self._update_attributes()
        super()._handle_coordinator_update()

    def _set_temperature_attr(self, name: str, value: float | str | None) -> None:
        """Set `_attr_<name>` under the name this Home Assistant expects."""
        setattr(self, _TEMPERATURE_ATTRS[name], value)

    def _log_once(self, key: str, message: str, value: str | None) -> None:
        if key not in self._logged:
            self._logged.add(key)
            _LOGGER.warning(message, value)

    def _update_attributes(self) -> None:
        installation = self.coordinator.data.state.installation
        self._attr_hvac_modes = _hvac_modes(installation)
        self._attr_hvac_mode = None
        self._set_temperature_attr("target_temperature", None)
        self._attr_preset_modes = None
        self._attr_preset_mode = None
        self._attr_fan_modes = None
        self._attr_fan_mode = None
        self._attr_swing_modes = None
        self._attr_swing_mode = None
        features = _BASE_FEATURES

        zone = self.coordinator.data.zone
        self._set_temperature_attr(
            "current_temperature",
            zone.room_temp if zone is not None else None,
        )
        if zone is not None:
            features |= self._update_mode(zone)
        if (
            self._attr_hvac_mode is not None
            and self._attr_hvac_mode not in self._attr_hvac_modes
        ):
            # Never show a mode that is not in the list (e.g. no installation).
            self._attr_hvac_modes = [*self._attr_hvac_modes, self._attr_hvac_mode]
        if self._attr_fan_modes:
            features |= ClimateEntityFeature.FAN_MODE
        if self._attr_preset_modes:
            features |= ClimateEntityFeature.PRESET_MODE
        if self._attr_swing_modes:
            features |= ClimateEntityFeature.SWING_MODE
        self._attr_supported_features = features

    def _update_mode(self, zone: ZoneInfo) -> ClimateEntityFeature:
        """Set mode, presets and fan modes; returns the target feature."""
        if zone.system == "off":
            self._attr_hvac_mode = HVACMode.OFF
            self._show_controls(zone)
            # Offered so a temperature can come with a mode; no target is
            # shown (in heat the unit reports a placeholder 10 while off).
            if _has_set_point(self.coordinator.data.state.installation):
                return ClimateEntityFeature.TARGET_TEMPERATURE
            return _NO_FEATURES
        if zone.system != "on":
            # A neutral state, logged once per value.
            self._log_once(
                f"system:{zone.system}",
                "Unknown MyClimate power state %r; please report it",
                zone.system,
            )
            return _NO_FEATURES
        if not isinstance(zone.type, ApplianceType):
            # A neutral state, logged once per type.
            self._log_once(
                f"type:{zone.type}",
                "Unknown MyClimate appliance type %r; please report it",
                zone.type,
            )
            return _NO_FEATURES
        if zone.mode is None:
            # No mode to show presets, targets or fan speeds for: either a
            # type switch that left the mode to the unit, not reported yet,
            # or a report without one, which is logged once.
            reported = self.coordinator.data.state.zone_info
            if reported is not None and reported.mode is None:
                self._log_once(
                    f"no-mode:{zone.type}",
                    "MyClimate reported %s without a mode; please report it",
                    zone.type,
                )
            if zone.type is ApplianceType.HEAT:
                self._attr_hvac_mode = HVACMode.HEAT
            else:
                self._attr_hvac_mode = HVACMode.COOL
            return _NO_FEATURES
        self._show_controls(zone)
        if zone.mode == "fan":
            self._attr_hvac_mode = HVACMode.FAN_ONLY
            return _NO_FEATURES
        if zone.type is ApplianceType.EVAP:
            self._attr_hvac_mode = HVACMode.COOL
            return _NO_FEATURES
        if zone.type is ApplianceType.HEAT:
            self._attr_hvac_mode = HVACMode.HEAT
        else:
            self._attr_hvac_mode = HVACMode.COOL
        state = self.coordinator.data.state
        if (
            state.zone_info is not None
            and state.zone_info.system == "off"
            and "setPoint" not in state.pending
        ):
            # Turning on: the set point reported while off is no target.
            return ClimateEntityFeature.TARGET_TEMPERATURE
        # In program the set point is the schedule's, or what overrides it.
        # With no period of the schedule in effect the unit reports a value
        # that is no temperature: nothing is shown.
        target = zone.set_point
        if target is not None and not (
            commands.TEMPERATURE_MIN <= target <= commands.TEMPERATURE_MAX
        ):
            target = None
        self._set_temperature_attr("target_temperature", target)
        return ClimateEntityFeature.TARGET_TEMPERATURE

    def _show_controls(self, zone: ZoneInfo) -> None:
        installation = self.coordinator.data.state.installation
        self._attr_preset_modes = climate_controls.zone_presets(installation, zone)
        self._attr_preset_mode = climate_controls.zone_preset(installation, zone)
        self._attr_swing_modes = climate_controls.operations(zone)
        self._attr_swing_mode = climate_controls.operation(zone)
        self._attr_fan_modes = climate_controls.levels(zone)
        self._attr_fan_mode = climate_controls.level(zone)

    # Commands

    def _installation(self) -> Installation:
        installation = self.coordinator.data.state.installation
        if installation is None:
            raise not_ready()
        return installation

    def _mode_command(self, hvac_mode: HVACMode) -> Callable[[], Mapping[str, str]]:
        """The builder of an HVAC mode's fields.

        A mode the unit has no equivalent for gets a builder that refuses
        it, so nothing is sent.
        """
        if hvac_mode == HVACMode.OFF:
            return commands.turn_off
        if hvac_mode == HVACMode.HEAT:
            return functools.partial(
                commands.heat,
                self._installation(),
                self._zone(),
                self.coordinator.client.last_modes,
            )
        if hvac_mode == HVACMode.COOL:
            return functools.partial(
                commands.cool,
                self._installation(),
                self._zone(),
                self.coordinator.client.last_modes,
            )
        if hvac_mode == HVACMode.FAN_ONLY:
            return functools.partial(
                commands.fan_only,
                self._installation(),
                self._zone(),
            )
        return functools.partial(_unsupported_mode, hvac_mode)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        await self._send(self._mode_command(hvac_mode))

    async def async_turn_on(self) -> None:
        await self._send(commands.turn_on)

    async def async_turn_off(self) -> None:
        await self._send(commands.turn_off)

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        zone = self._zone()
        installation = self._installation()
        await self._send(
            functools.partial(
                climate_controls.set_zone_preset, installation, zone, preset_mode
            )
        )

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        zone = self._zone()
        await self._send(functools.partial(climate_controls.set_level, zone, fan_mode))

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        zone = self._zone()
        await self._send(
            functools.partial(climate_controls.set_operation, zone, swing_mode)
        )

    async def async_set_temperature(self, **kwargs: Any) -> None:
        hvac_mode = kwargs.get(ATTR_HVAC_MODE)
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if temperature is None or hvac_mode == HVACMode.OFF:
            # Off has no set point, so a temperature that comes with it is
            # dropped: HomeKit Bridge sends one along when it turns the
            # system off.
            if hvac_mode is not None:
                await self.async_set_hvac_mode(hvac_mode)
            return
        zone = self._zone()
        # Without a mode only the set point is posted; refused while off,
        # where a mode is needed. With one, both go in one post: validated
        # as a whole, so nothing is half-applied.
        mode_command: Callable[[], Mapping[str, str]] = (
            dict if hvac_mode is None else self._mode_command(hvac_mode)
        )

        def build() -> dict[str, str]:
            fields = mode_command()
            # A mode that changes anything may bring its own set point: the
            # current one then says nothing about which side a half is on.
            keeps_set_point = all(
                commands.same_field(name, zone.field(name), wanted)
                for name, wanted in fields.items()
            )
            value = _whole_degrees(
                float(temperature), zone.set_point if keeps_set_point else None
            )
            return commands.with_temperature(fields, zone, value)

        await self._send(build)
