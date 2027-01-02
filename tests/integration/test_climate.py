"""The climate entity against the simulated unit."""

import asyncio
from dataclasses import replace
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.components.climate.const import (
    ATTR_FAN_MODE,
    ATTR_FAN_MODES,
    ATTR_HVAC_MODES,
    ATTR_PRESET_MODE,
    ATTR_PRESET_MODES,
    ATTR_SWING_MODE,
    ATTR_SWING_MODES,
    SERVICE_SET_FAN_MODE,
    SERVICE_SET_HVAC_MODE,
    SERVICE_SET_PRESET_MODE,
    SERVICE_SET_SWING_MODE,
    SERVICE_SET_TEMPERATURE,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.components.climate.const import DOMAIN as CLIMATE_DOMAIN
from homeassistant.components.climate.reproduce_state import async_reproduce_states
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_SUPPORTED_FEATURES,
    ATTR_TEMPERATURE,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.bonaire_myclimate import climate as climate_module
from custom_components.bonaire_myclimate.climate import BonaireClimate
from custom_components.bonaire_myclimate.const import DOMAIN
from tests.integration import common
from tests.integration.common import ENTITY_ID, external, set_up, until
from tests.sim.unit import SimulatedUnit

HEAT_COOL_MODES = [HVACMode.OFF, HVACMode.HEAT, HVACMode.COOL, HVACMode.FAN_ONLY]
FAN_SPEEDS = ["1", "2", "3", "4", "5", "6", "7", "8"]
EVAP_MODES = ["manual", "boost", "thermo"]
PRESET = ClimateEntityFeature.PRESET_MODE
TARGET = ClimateEntityFeature.TARGET_TEMPERATURE
FAN = ClimateEntityFeature.FAN_MODE
SWING = ClimateEntityFeature.SWING_MODE
EVAP_THERMO = {
    "installation": "installation_evap.xml",
    "zone_info": "zoneinfo_evap_thermo.xml",
}
EVAP_MANUAL = {**EVAP_THERMO, "zone_info": "zoneinfo_evap_manual.xml"}


def climate(hass: HomeAssistant) -> State:
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    return state


def features(hass: HomeAssistant) -> ClimateEntityFeature:
    return ClimateEntityFeature(climate(hass).attributes[ATTR_SUPPORTED_FEATURES])


async def call(hass: HomeAssistant, service: str, **data: Any) -> None:
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        service,
        {ATTR_ENTITY_ID: ENTITY_ID, **data},
        blocking=True,
    )


async def test_heat_modes_are_operations(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    state = climate(hass)
    assert state.state == HVACMode.HEAT
    assert state.attributes[ATTR_HVAC_MODES] == HEAT_COOL_MODES
    assert state.attributes[ATTR_SWING_MODES] == ["econ", "thermo", "boost"]
    assert state.attributes[ATTR_SWING_MODE] == "thermo"
    assert state.attributes[ATTR_TEMPERATURE] == 22
    assert state.attributes["current_temperature"] == 21
    assert features(hass) & (PRESET | TARGET | SWING | FAN) == PRESET | TARGET | SWING

    await call(hass, SERVICE_SET_SWING_MODE, swing_mode="econ")

    assert unit.posts == [{"mode": "econ"}]
    assert climate(hass).attributes[ATTR_SWING_MODE] == "econ"


async def test_zones_are_presets(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    state = climate(hass)
    assert state.attributes[ATTR_PRESET_MODES] == ["1", "2", "1,2"]
    assert state.attributes[ATTR_PRESET_MODE] == "1,2"

    await call(hass, SERVICE_SET_PRESET_MODE, preset_mode="2")

    assert unit.posts == [{"zoneList": "2"}]
    assert climate(hass).attributes[ATTR_PRESET_MODE] == "2"

    await external(hass, unit, zoneList="1")

    assert climate(hass).attributes[ATTR_PRESET_MODE] == "1"


async def test_zone_preset_while_off_refused(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    await external(hass, unit, system="off")
    state = climate(hass)
    assert state.attributes[ATTR_PRESET_MODES] == ["1", "2", "1,2"]
    assert state.attributes[ATTR_PRESET_MODE] is None
    assert state.attributes[ATTR_SWING_MODES] == ["econ", "thermo", "boost"]
    assert state.attributes[ATTR_SWING_MODE] is None

    with pytest.raises(ServiceValidationError) as raised:
        await call(hass, SERVICE_SET_PRESET_MODE, preset_mode="1")

    assert raised.value.translation_key == "system_off"
    assert unit.posts == []


async def test_turn_off_and_on(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    await call(hass, SERVICE_TURN_OFF)

    assert climate(hass).state == HVACMode.OFF
    assert unit.posts[-1] == {"system": "off"}

    await call(hass, SERVICE_TURN_ON)

    assert climate(hass).state == HVACMode.HEAT
    assert unit.posts[-1] == {"system": "on"}


async def test_a_scene_saved_while_off_only_turns_off(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    await call(hass, SERVICE_TURN_OFF)
    off = climate(hass)
    # Older Home Assistant releases also set the empty temperature, and fail.
    saved = State(
        off.entity_id,
        off.state,
        {k: v for k, v in off.attributes.items() if k != ATTR_TEMPERATURE},
    )
    await call(hass, SERVICE_TURN_ON)
    unit.posts.clear()

    await async_reproduce_states(hass, [saved])

    assert climate(hass).state == HVACMode.OFF
    assert unit.posts == [{"system": "off"}]


@pytest.mark.parametrize("unit_options", [{"zone_info": "zoneinfo_cool.xml"}])
async def test_cool_shows_program_only_while_in_it(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    state = climate(hass)
    assert state.state == HVACMode.COOL
    assert state.attributes[ATTR_SWING_MODES] == ["thermo"]
    assert state.attributes[ATTR_SWING_MODE] == "thermo"

    await external(hass, unit, mode="program")

    state = climate(hass)
    assert state.state == HVACMode.COOL
    assert state.attributes[ATTR_SWING_MODES] == ["thermo", "program"]
    assert state.attributes[ATTR_SWING_MODE] == "program"


@pytest.mark.parametrize("unit_options", [{"zone_info": "zoneinfo_heat_program.xml"}])
async def test_program_takes_a_temperature(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    state = climate(hass)
    assert state.attributes[ATTR_SWING_MODE] == "program"
    assert state.attributes[ATTR_SWING_MODES] == ["econ", "thermo", "boost", "program"]
    assert features(hass) & TARGET
    assert state.attributes[ATTR_TEMPERATURE] == 10

    await call(hass, SERVICE_SET_TEMPERATURE, temperature=21)

    # Only the set point: the unit stays in program, its schedule overridden.
    assert unit.posts == [{"setPoint": "21"}]
    state = climate(hass)
    assert state.attributes[ATTR_SWING_MODE] == "program"
    assert state.attributes[ATTR_TEMPERATURE] == 21

    await call(hass, SERVICE_SET_SWING_MODE, swing_mode="thermo")

    assert unit.posts[-1] == {"mode": "thermo"}
    assert climate(hass).attributes[ATTR_SWING_MODES] == ["econ", "thermo", "boost"]


@pytest.mark.parametrize("unit_options", [{"zone_info": "zoneinfo_heat_program.xml"}])
async def test_program_without_a_period_in_effect_shows_no_target(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    await external(hass, unit, setPoint="236")

    assert climate(hass).attributes[ATTR_TEMPERATURE] is None
    assert features(hass) & TARGET


@pytest.mark.parametrize("unit_options", [{"zone_info": "zoneinfo_heat_fan.xml"}])
async def test_level_in_fan_only(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    state = climate(hass)
    assert state.state == HVACMode.FAN_ONLY
    assert state.attributes[ATTR_FAN_MODES] == FAN_SPEEDS
    assert state.attributes[ATTR_FAN_MODE] == "4"
    assert not features(hass) & SWING
    assert not features(hass) & TARGET
    assert state.attributes[ATTR_PRESET_MODE] == "1,2"

    await call(hass, SERVICE_SET_FAN_MODE, fan_mode="6")
    assert unit.posts[-1] == {"fanSpeed": "6"}

    await call(hass, SERVICE_SET_HVAC_MODE, hvac_mode=HVACMode.HEAT)

    assert unit.posts[-1] == {"system": "on", "type": "heat", "mode": "thermo"}
    state = climate(hass)
    assert state.state == HVACMode.HEAT
    assert state.attributes[ATTR_SWING_MODES] == ["econ", "thermo", "boost"]
    assert state.attributes[ATTR_SWING_MODE] == "thermo"


@pytest.mark.parametrize("unit_options", [EVAP_THERMO])
async def test_evap_modes_and_levels(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    state = climate(hass)
    assert state.state == HVACMode.COOL
    assert state.attributes[ATTR_HVAC_MODES] == [
        HVACMode.OFF,
        HVACMode.COOL,
        HVACMode.FAN_ONLY,
    ]
    assert state.attributes[ATTR_PRESET_MODES] == ["Common"]
    assert state.attributes[ATTR_PRESET_MODE] == "Common"
    assert state.attributes[ATTR_SWING_MODES] == EVAP_MODES
    assert state.attributes[ATTR_SWING_MODE] == "thermo"
    assert state.attributes[ATTR_FAN_MODES] == FAN_SPEEDS
    assert state.attributes[ATTR_FAN_MODE] == "1"
    assert not features(hass) & TARGET

    # In thermo the level is the comfort level, in manual the fan speed.
    await call(hass, SERVICE_SET_FAN_MODE, fan_mode="5")
    assert unit.posts[-1] == {"setPoint": "5", "mode": "thermo"}
    assert climate(hass).attributes[ATTR_FAN_MODE] == "5"

    await call(hass, SERVICE_SET_SWING_MODE, swing_mode="manual")
    assert unit.posts[-1] == {"mode": "manual"}
    await call(hass, SERVICE_SET_FAN_MODE, fan_mode="3")
    assert unit.posts[-1] == {"fanSpeed": "3"}
    state = climate(hass)
    assert state.attributes[ATTR_SWING_MODE] == "manual"
    assert state.attributes[ATTR_FAN_MODE] == "3"

    await call(hass, SERVICE_SET_SWING_MODE, swing_mode="boost")
    assert unit.posts[-1] == {"mode": "boost", "fanSpeed": "8"}
    assert climate(hass).attributes[ATTR_SWING_MODE] == "boost"
    assert not features(hass) & FAN

    await call(hass, SERVICE_SET_HVAC_MODE, hvac_mode=HVACMode.FAN_ONLY)
    assert climate(hass).attributes[ATTR_FAN_MODES] == FAN_SPEEDS
    assert not features(hass) & SWING


async def test_lists_shown_only_where_the_mode_has_one(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    for hvac_mode, shown in (
        (HVACMode.HEAT, SWING),
        (HVACMode.COOL, SWING),
        (HVACMode.FAN_ONLY, FAN),
    ):
        await call(hass, SERVICE_SET_HVAC_MODE, hvac_mode=hvac_mode)
        assert features(hass) & (SWING | FAN) == shown


@pytest.mark.parametrize("unit_options", [EVAP_MANUAL])
async def test_a_scene_restores_the_level_in_its_mode(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    await call(hass, SERVICE_SET_FAN_MODE, fan_mode="3")
    saved = climate(hass)
    await call(hass, SERVICE_SET_SWING_MODE, swing_mode="thermo")
    await call(hass, SERVICE_SET_FAN_MODE, fan_mode="6")

    await async_reproduce_states(hass, [saved])

    state = climate(hass)
    assert state.attributes[ATTR_SWING_MODE] == "manual"
    assert state.attributes[ATTR_FAN_MODE] == "3"
    # Thermo's own level is as it was left.
    await call(hass, SERVICE_SET_SWING_MODE, swing_mode="thermo")
    assert climate(hass).attributes[ATTR_FAN_MODE] == "6"


async def test_unknown_heat_mode_neutral(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    # A mode that is not listed still shows heat.
    await external(hass, unit, mode="turbo")
    await external(hass, unit, setPoint="23")

    state = climate(hass)
    assert state.state == HVACMode.HEAT
    assert state.attributes[ATTR_SWING_MODE] is None
    assert state.attributes[ATTR_TEMPERATURE] == 23


async def test_without_zone_info_nothing_is_shown(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
) -> None:
    """Unavailable, as before the unit has reported."""
    coordinator = loaded_entry.runtime_data
    assert climate(hass).attributes["current_temperature"] == 21

    coordinator.async_set_updated_data(replace(coordinator.data, zone=None))
    await hass.async_block_till_done()

    state = climate(hass)
    assert state.state == STATE_UNAVAILABLE
    assert "current_temperature" not in state.attributes


async def test_current_mode_is_always_in_the_mode_list(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
) -> None:
    coordinator = loaded_entry.runtime_data
    assert climate(hass).state == HVACMode.HEAT

    # The installation is gone while the zone info still says heat.
    data = coordinator.data
    no_installation = replace(data, state=replace(data.state, installation=None))
    coordinator.async_set_updated_data(no_installation)
    await hass.async_block_till_done()

    state = climate(hass)
    assert state.state == HVACMode.HEAT
    assert HVACMode.HEAT in state.attributes[ATTR_HVAC_MODES]


async def test_native_temperature_names(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
) -> None:
    """Where Home Assistant has the `native_*` names, those are set."""
    native = {
        name: f"_attr_native_{name}" for name in climate_module._TEMPERATURE_ATTRS
    }
    with patch.dict(climate_module._TEMPERATURE_ATTRS, native):
        entity = BonaireClimate(loaded_entry.runtime_data)

    assert entity._attr_native_current_temperature == 21
    assert entity._attr_native_target_temperature == 22
    assert entity._attr_native_temperature_unit == UnitOfTemperature.CELSIUS


async def test_unknown_type_neutral(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await external(hass, unit, type="ducted")
    await external(hass, unit, setPoint="23")

    state = climate(hass)
    assert state.state == STATE_UNKNOWN
    assert state.attributes["current_temperature"] == 21
    assert not features(hass) & (PRESET | TARGET | FAN)
    assert caplog.text.count("Unknown MyClimate appliance type 'ducted'") == 1

    await external(hass, unit, system="off")

    assert climate(hass).state == HVACMode.OFF


async def test_unknown_power_state_neutral(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await external(hass, unit, system="standby")
    await external(hass, unit, setPoint="23")

    state = climate(hass)
    assert state.state == STATE_UNKNOWN
    assert not features(hass) & (PRESET | TARGET | FAN)
    assert caplog.text.count("Unknown MyClimate power state 'standby'") == 1
    assert "appliance type" not in caplog.text

    await external(hass, unit, system="on")

    assert climate(hass).state == HVACMode.HEAT


@pytest.mark.parametrize(
    ("requested", "posted"),
    [
        # From 22: a half stays on the set point's side.
        (22.5, None),
        (21.5, None),
        (23.5, "23"),
        (20.5, "21"),
        (22.6, "23"),
    ],
)
async def test_set_temperature_in_half_degree_steps(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
    requested: float,
    posted: str | None,
) -> None:
    """Apple Home steps by half a degree: half a step from the set point
    changes nothing, the next sets the whole degree."""
    assert climate(hass).attributes[ATTR_TEMPERATURE] == 22

    await call(hass, SERVICE_SET_TEMPERATURE, temperature=requested)

    assert unit.posts == ([{"setPoint": posted}] if posted else [])
    assert climate(hass).attributes[ATTR_TEMPERATURE] == int(posted or 22)


async def test_half_a_step_with_the_current_mode_changes_nothing(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    assert climate(hass).state == HVACMode.HEAT

    await call(hass, SERVICE_SET_TEMPERATURE, temperature=22.5, hvac_mode=HVACMode.HEAT)

    assert unit.posts == []
    assert climate(hass).attributes[ATTR_TEMPERATURE] == 22


async def test_set_temperature_out_of_range_raises_validation(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    with pytest.raises(ServiceValidationError):
        await call(hass, SERVICE_SET_TEMPERATURE, temperature=33)

    assert unit.posts == []


@pytest.mark.parametrize("unit_options", [{"zone_info": "zoneinfo_cool.xml"}])
async def test_set_temperature_with_hvac_mode_is_one_post(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    await call(hass, SERVICE_SET_TEMPERATURE, temperature=20, hvac_mode=HVACMode.HEAT)

    assert unit.posts == [
        {"system": "on", "type": "heat", "mode": "thermo", "setPoint": "20"}
    ]
    state = climate(hass)
    assert state.state == HVACMode.HEAT
    assert state.attributes[ATTR_SWING_MODE] == "thermo"
    assert state.attributes[ATTR_TEMPERATURE] == 20


async def test_set_temperature_with_fan_only_refused(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    with pytest.raises(ServiceValidationError) as raised:
        await call(
            hass,
            SERVICE_SET_TEMPERATURE,
            temperature=20,
            hvac_mode=HVACMode.FAN_ONLY,
        )

    assert raised.value.translation_domain == DOMAIN
    assert raised.value.translation_key == "temperature_not_settable"
    assert unit.posts == []
    assert climate(hass).state == HVACMode.HEAT


async def test_set_temperature_posts_the_set_point_only(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    await call(hass, SERVICE_SET_TEMPERATURE, temperature=24)

    assert unit.posts == [{"setPoint": "24"}]
    assert climate(hass).attributes[ATTR_TEMPERATURE] == 24


@pytest.mark.parametrize("unit_options", [{"zone_info": "zoneinfo_off.xml"}])
async def test_off_offers_a_target_without_a_value(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
) -> None:
    # The unit reports a placeholder set point of 10 while off.
    state = climate(hass)
    assert state.state == HVACMode.OFF
    assert features(hass) & TARGET
    assert state.attributes[ATTR_TEMPERATURE] is None


@pytest.mark.parametrize("unit_options", [{"zone_info": "zoneinfo_off.xml"}])
async def test_turning_on_shows_no_target_until_reported(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    unit.ack_script = [(50.0, "ok")]  # 0.5 s before the ack
    # Once on, the unit reports heat's own set point.
    unit.after_post = lambda fields: unit.state.update(setPoint="22")

    request = asyncio.create_task(call(hass, SERVICE_TURN_ON))
    await until(lambda: climate(hass).state == HVACMode.HEAT)

    assert not request.done()
    assert features(hass) & TARGET
    assert climate(hass).attributes[ATTR_TEMPERATURE] is None

    await request
    await hass.async_block_till_done()
    assert climate(hass).attributes[ATTR_TEMPERATURE] == 22


@pytest.mark.parametrize("unit_options", [{"zone_info": "zoneinfo_off.xml"}])
async def test_turning_on_with_a_temperature_shows_it_at_once(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    unit.ack_script = [(50.0, "ok")]  # 0.5 s before the ack

    request = asyncio.create_task(
        call(
            hass,
            SERVICE_SET_TEMPERATURE,
            temperature=21,
            hvac_mode=HVACMode.HEAT,
        )
    )
    await until(lambda: climate(hass).state == HVACMode.HEAT)

    assert not request.done()
    assert climate(hass).attributes[ATTR_TEMPERATURE] == 21
    await request


@pytest.mark.parametrize("unit_options", [EVAP_THERMO])
async def test_off_evap_only_has_no_target(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    await external(hass, unit, system="off")

    assert climate(hass).state == HVACMode.OFF
    assert not features(hass) & TARGET


async def test_off_without_installation_has_no_target(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    await external(hass, unit, system="off")
    assert features(hass) & TARGET

    coordinator = loaded_entry.runtime_data
    data = coordinator.data
    no_installation = replace(data, state=replace(data.state, installation=None))
    coordinator.async_set_updated_data(no_installation)
    await hass.async_block_till_done()

    assert climate(hass).state == HVACMode.OFF
    assert not features(hass) & TARGET


@pytest.mark.parametrize("unit_options", [{"zone_info": "zoneinfo_off.xml"}])
async def test_set_temperature_from_off_with_hvac_mode_is_one_post(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    await call(hass, SERVICE_SET_TEMPERATURE, temperature=21, hvac_mode=HVACMode.HEAT)

    assert unit.posts == [{"system": "on", "type": "heat", "setPoint": "21"}]
    state = climate(hass)
    assert state.state == HVACMode.HEAT
    assert state.attributes[ATTR_TEMPERATURE] == 21


async def test_set_temperature_with_off_turns_off_and_drops_the_temperature(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    await call(hass, SERVICE_SET_TEMPERATURE, temperature=21, hvac_mode=HVACMode.OFF)

    assert unit.posts == [{"system": "off"}]
    assert climate(hass).state == HVACMode.OFF


async def test_off_then_a_temperature_with_off_is_one_post(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    # As HomeKit Bridge turns the system off: the mode, then the mode again
    # with the temperature, without waiting for the first.
    await asyncio.gather(
        call(hass, SERVICE_SET_HVAC_MODE, hvac_mode=HVACMode.OFF),
        call(hass, SERVICE_SET_TEMPERATURE, temperature=21, hvac_mode=HVACMode.OFF),
    )

    assert unit.posts == [{"system": "off"}]
    assert climate(hass).state == HVACMode.OFF


@pytest.mark.parametrize("unit_options", [{"zone_info": "zoneinfo_off.xml"}])
async def test_set_temperature_from_off_without_hvac_mode_refused(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    with pytest.raises(ServiceValidationError) as raised:
        await call(hass, SERVICE_SET_TEMPERATURE, temperature=21)

    assert raised.value.translation_domain == DOMAIN
    assert raised.value.translation_key == "temperature_needs_mode"
    assert unit.posts == []
    assert climate(hass).state == HVACMode.OFF


async def test_not_applied_raises_translated_error(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    # The unit acknowledges, then keeps its old set point.
    unit.after_post = lambda fields: unit.state.update(setPoint="22")

    with pytest.raises(HomeAssistantError) as raised:
        await call(hass, SERVICE_SET_TEMPERATURE, temperature=25)
    await hass.async_block_till_done()

    assert raised.value.translation_domain == DOMAIN
    assert raised.value.translation_key == "not_applied"
    assert climate(hass).attributes[ATTR_TEMPERATURE] == 22


async def test_overlay_shows_pending_then_confirmed(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    unit.ack_script = [(50.0, "ok")]  # 0.5 s before the ack
    request = asyncio.create_task(call(hass, SERVICE_SET_TEMPERATURE, temperature=25))

    await until(lambda: climate(hass).attributes[ATTR_TEMPERATURE] == 25)
    assert not request.done()

    await request
    await hass.async_block_till_done()
    assert climate(hass).attributes[ATTR_TEMPERATURE] == 25
    assert unit.state["setPoint"] == "25"


HEAT_EVAP = {"installation": "installation_heat_evap.xml"}


@pytest.mark.parametrize("unit_options", [HEAT_EVAP])
async def test_heat_and_evap_modes_and_cool_is_evap(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    state = climate(hass)
    assert state.state == HVACMode.HEAT
    assert state.attributes[ATTR_HVAC_MODES] == HEAT_COOL_MODES
    assert features(hass) & TARGET

    await call(hass, SERVICE_SET_HVAC_MODE, hvac_mode=HVACMode.COOL)

    assert unit.posts[-1] == {"system": "on", "type": "evap", "mode": "manual"}
    state = climate(hass)
    assert state.state == HVACMode.COOL
    assert state.attributes[ATTR_HVAC_MODES] == HEAT_COOL_MODES
    # Evap has no temperature to target.
    assert not features(hass) & TARGET
    assert state.attributes.get(ATTR_TEMPERATURE) is None

    await call(hass, SERVICE_SET_HVAC_MODE, hvac_mode=HVACMode.HEAT)

    state = climate(hass)
    assert state.state == HVACMode.HEAT
    assert features(hass) & TARGET
    assert state.attributes[ATTR_TEMPERATURE] == 22


async def test_cool_after_fan_only_and_heat_cools(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    # The unit remembers fan only as cool's mode.
    await call(hass, SERVICE_SET_HVAC_MODE, hvac_mode=HVACMode.COOL)
    await call(hass, SERVICE_SET_HVAC_MODE, hvac_mode=HVACMode.FAN_ONLY)
    await call(hass, SERVICE_SET_HVAC_MODE, hvac_mode=HVACMode.HEAT)

    await call(hass, SERVICE_SET_HVAC_MODE, hvac_mode=HVACMode.COOL)

    assert climate(hass).state == HVACMode.COOL
    assert unit.state["mode"] == "thermo"


async def test_heat_after_fan_only_restores_the_heat_mode(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    await call(hass, SERVICE_SET_SWING_MODE, swing_mode="econ")
    await call(hass, SERVICE_SET_HVAC_MODE, hvac_mode=HVACMode.FAN_ONLY)

    await call(hass, SERVICE_SET_HVAC_MODE, hvac_mode=HVACMode.HEAT)

    assert unit.posts[-1] == {"system": "on", "type": "heat", "mode": "econ"}
    assert climate(hass).attributes[ATTR_SWING_MODE] == "econ"


@pytest.mark.parametrize("unit_options", [{"zone_info": "zoneinfo_cool.xml"}])
async def test_heat_then_a_temperature_without_waiting(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    # As HomeKit Bridge does: the mode, then the mode again with the
    # temperature, before the unit has confirmed the first.
    unit.ack_script = [(50.0, "ok")]  # 0.5 s before the ack
    heat = asyncio.create_task(
        call(hass, SERVICE_SET_HVAC_MODE, hvac_mode=HVACMode.HEAT)
    )
    await until(lambda: climate(hass).state == HVACMode.HEAT)
    assert not heat.done()
    assert features(hass) & TARGET

    await call(hass, SERVICE_SET_TEMPERATURE, temperature=21, hvac_mode=HVACMode.HEAT)
    await heat

    state = climate(hass)
    assert state.state == HVACMode.HEAT
    assert state.attributes[ATTR_TEMPERATURE] == 21


async def test_heat_restores_the_heat_mode_used_last(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    await call(hass, SERVICE_SET_SWING_MODE, swing_mode="econ")
    await call(hass, SERVICE_SET_HVAC_MODE, hvac_mode=HVACMode.COOL)

    assert unit.posts[-1] == {"system": "on", "type": "cool", "mode": "thermo"}
    assert climate(hass).state == HVACMode.COOL

    await call(hass, SERVICE_SET_HVAC_MODE, hvac_mode=HVACMode.HEAT)

    # Econ is named; the unit brings back its set point.
    assert unit.posts[-1] == {"system": "on", "type": "heat", "mode": "econ"}
    state = climate(hass)
    assert state.state == HVACMode.HEAT
    assert state.attributes[ATTR_SWING_MODE] == "econ"
    assert state.attributes[ATTR_TEMPERATURE] == 22


@pytest.mark.parametrize("unit_options", [{"zone_info": "zoneinfo_cool.xml"}])
async def test_heat_from_off(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    await external(hass, unit, system="off")
    assert climate(hass).state == HVACMode.OFF

    await call(hass, SERVICE_SET_HVAC_MODE, hvac_mode=HVACMode.HEAT)

    assert unit.posts == [{"system": "on", "type": "heat", "mode": "thermo"}]
    state = climate(hass)
    assert state.state == HVACMode.HEAT
    assert state.attributes[ATTR_SWING_MODE] == "thermo"
    assert state.attributes[ATTR_TEMPERATURE] == 22


@pytest.mark.parametrize("unit_options", [{"zone_info": "zoneinfo_cool.xml"}])
async def test_cool_after_cool_program_resumes_the_program(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    await external(hass, unit, mode="program")
    await call(hass, SERVICE_SET_HVAC_MODE, hvac_mode=HVACMode.HEAT)
    assert climate(hass).state == HVACMode.HEAT

    await call(hass, SERVICE_SET_HVAC_MODE, hvac_mode=HVACMode.COOL)

    assert unit.posts[-1] == {"system": "on", "type": "cool", "mode": "program"}
    state = climate(hass)
    assert state.state == HVACMode.COOL
    assert state.attributes[ATTR_SWING_MODE] == "program"
    assert features(hass) & TARGET


@pytest.mark.parametrize("hvac_mode", [HVACMode.AUTO, HVACMode.HEAT_COOL, HVACMode.DRY])
async def test_unsupported_hvac_mode_refused_before_sending(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
    hvac_mode: HVACMode,
) -> None:
    # Called on the entity: Home Assistant may refuse a mode not in the list
    # before it gets here.
    entity = BonaireClimate(loaded_entry.runtime_data)

    with pytest.raises(ServiceValidationError) as raised:
        await entity.async_set_hvac_mode(hvac_mode)
    assert raised.value.translation_key == "unsupported"

    with pytest.raises(ServiceValidationError) as raised:
        await entity.async_set_temperature(temperature=21, hvac_mode=hvac_mode)
    assert raised.value.translation_key == "unsupported"

    assert unit.posts == []
    assert climate(hass).state == HVACMode.HEAT


@pytest.mark.parametrize("unit_options", [{"zone_info": "zoneinfo_heat_program.xml"}])
async def test_control_the_unit_lacks_refused(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    # Called on the entity: Home Assistant may refuse a value not in the
    # list before it gets here.
    entity = BonaireClimate(loaded_entry.runtime_data)

    for request in (
        entity.async_set_swing_mode("program"),
        entity.async_set_swing_mode("turbo"),
        entity.async_set_preset_mode("eco"),
        entity.async_set_preset_mode("3"),
    ):
        with pytest.raises(ServiceValidationError) as raised:
            await request
        assert raised.value.translation_key == "unsupported"

    assert unit.posts == []
    assert climate(hass).attributes[ATTR_SWING_MODE] == "program"


async def test_set_temperature_with_cool_after_a_waiting_heat_mode(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    use_sim: None,
    unit: SimulatedUnit,
) -> None:
    # A window, so the heat mode is still waiting when cool is chosen.
    with patch.object(common, "FAST", replace(common.FAST, merge_window=0.5)):
        await set_up(hass, config_entry)

    boost = asyncio.ensure_future(
        call(hass, SERVICE_SET_SWING_MODE, swing_mode="boost")
    )
    await asyncio.sleep(0.05)
    await call(hass, SERVICE_SET_TEMPERATURE, temperature=24, hvac_mode=HVACMode.COOL)
    await boost

    # Boost is heat's: it goes out before the switch, never with it.
    assert unit.posts == [
        {"mode": "boost"},
        {"system": "on", "type": "cool", "mode": "thermo", "setPoint": "24"},
    ]
    state = climate(hass)
    assert state.state == HVACMode.COOL
    assert state.attributes[ATTR_SWING_MODE] == "thermo"
    assert state.attributes[ATTR_TEMPERATURE] == 24


@pytest.mark.parametrize("unit_options", [HEAT_EVAP])
async def test_type_switch_shows_no_old_values_until_confirmed(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await call(hass, SERVICE_SET_SWING_MODE, swing_mode="econ")
    unit.ack_script = [(50.0, "ok")]  # 0.5 s before the ack

    request = asyncio.create_task(
        call(hass, SERVICE_SET_HVAC_MODE, hvac_mode=HVACMode.COOL)
    )
    await until(lambda: climate(hass).state == HVACMode.COOL)

    # Heat's econ and set point are not shown as evap's, and evap's level is
    # not known yet.
    assert not request.done()
    state = climate(hass)
    assert state.attributes.get(ATTR_TEMPERATURE) is None
    assert state.attributes[ATTR_SWING_MODE] == "manual"
    assert state.attributes.get(ATTR_FAN_MODE) is None
    assert not features(hass) & TARGET

    await request
    await hass.async_block_till_done()
    state = climate(hass)
    assert state.attributes[ATTR_SWING_MODES] == EVAP_MODES
    assert state.attributes[ATTR_FAN_MODE] == "2"
    assert "without a mode" not in caplog.text


async def test_type_switch_keeps_the_zones_shown_until_confirmed(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    zone_1 = "switch.bonaire_myclimate_zone_1"
    zone_2 = "switch.bonaire_myclimate_zone_2"
    # Heat in zone 1 only; cool has its own zones, both on.
    await external(hass, unit, zoneList="1")
    unit.ack_script = [(50.0, "ok")]  # 0.5 s before the ack

    request = asyncio.create_task(
        call(hass, SERVICE_SET_HVAC_MODE, hvac_mode=HVACMode.COOL)
    )
    await until(lambda: climate(hass).state == HVACMode.COOL)

    # Cool's set point and zones are not known yet; heat's zones stay shown.
    assert not request.done()
    assert climate(hass).attributes.get(ATTR_TEMPERATURE) is None
    assert hass.states.get(zone_1).state == STATE_ON
    assert hass.states.get(zone_2).state == STATE_OFF

    await request
    await hass.async_block_till_done()
    assert climate(hass).attributes[ATTR_TEMPERATURE] == 24
    assert hass.states.get(zone_1).state == STATE_ON
    assert hass.states.get(zone_2).state == STATE_ON


async def test_report_without_a_mode_logged_once(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = loaded_entry.runtime_data.client

    def no_mode() -> bool:
        zone_info = client.state.zone_info
        return zone_info is not None and zone_info.mode is None

    unit.state.pop("mode")
    unit.push_now()
    await until(no_mode)
    await external(hass, unit, setPoint="23")

    state = climate(hass)
    assert state.state == HVACMode.HEAT
    assert not features(hass) & (PRESET | TARGET | FAN)
    assert caplog.text.count("MyClimate reported heat without a mode") == 1
