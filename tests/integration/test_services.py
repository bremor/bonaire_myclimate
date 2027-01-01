"""The integration's actions: send_raw_command, set_zones and set_climate."""

from dataclasses import replace

import pytest
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.bonaire_myclimate.const import DOMAIN
from custom_components.bonaire_myclimate.schema import vol
from tests.integration.common import external, set_up, until
from tests.sim.unit import SimulatedUnit

SERVICE = "send_raw_command"
SET_CLIMATE = "set_climate"
SET_ZONES = "set_zones"
ZONE_1 = "switch.bonaire_myclimate_zone_1"
ZONE_2 = "switch.bonaire_myclimate_zone_2"


async def test_raw_command_default_entry(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    await hass.services.async_call(
        DOMAIN,
        SERVICE,
        {"raw_command": {"zoneList": "1"}},
        blocking=True,
    )

    assert unit.posts[-1] == {"zoneList": "1"}


async def test_raw_command_shows_without_waiting_for_a_keep_alive(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    await hass.services.async_call(
        DOMAIN,
        SERVICE,
        {"raw_command": {"setPoint": "24"}},
        blocking=True,
    )

    # The refresh behind the command brings the state; the action does not
    # wait for it.
    def shown() -> bool:
        state = hass.states.get("climate.bonaire_myclimate")
        return state is not None and state.attributes["temperature"] == 24

    await until(shown)


async def test_raw_command_with_entry_id(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    await hass.services.async_call(
        DOMAIN,
        SERVICE,
        {"raw_command": {"zoneList": "2"}, "config_entry_id": loaded_entry.entry_id},
        blocking=True,
    )

    assert unit.posts[-1] == {"zoneList": "2"}


@pytest.mark.parametrize(
    "key",
    ["1zone", "zone list", "", "a-b", "zone/list", "zone\n"],
)
async def test_raw_command_invalid_key_rejected(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    key: str,
) -> None:
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            SERVICE,
            {"raw_command": {key: "x"}},
            blocking=True,
        )


async def test_raw_command_must_be_a_dictionary(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
) -> None:
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            SERVICE,
            {"raw_command": "system on"},
            blocking=True,
        )


async def test_raw_command_rejected_by_the_unit(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    unit.ack_script = [(0.0, "error")]

    with pytest.raises(HomeAssistantError) as raised:
        await hass.services.async_call(
            DOMAIN,
            SERVICE,
            {"raw_command": {"zoneList": "1"}},
            blocking=True,
        )

    assert raised.value.translation_key == "rejected"


async def test_raw_command_not_loaded(hass: HomeAssistant) -> None:
    # `async_setup` registers the service even with no entry at all.
    assert await async_setup_component(hass, DOMAIN, {})

    with pytest.raises(ServiceValidationError) as raised:
        await hass.services.async_call(
            DOMAIN,
            SERVICE,
            {"raw_command": {"system": "on"}},
            blocking=True,
        )

    assert raised.value.translation_key == "not_loaded"


async def test_raw_command_unknown_entry_id(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
) -> None:
    with pytest.raises(ServiceValidationError) as raised:
        await hass.services.async_call(
            DOMAIN,
            SERVICE,
            {"raw_command": {"system": "on"}, "config_entry_id": "missing"},
            blocking=True,
        )

    assert raised.value.translation_key == "not_loaded"


async def test_service_registered_once(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
) -> None:
    assert hass.services.has_service(DOMAIN, SERVICE)
    registered = hass.services.async_services_for_domain(DOMAIN)[SERVICE]

    assert await hass.config_entries.async_unload(loaded_entry.entry_id)
    await hass.async_block_till_done()
    # Not tied to the entry: still there while nothing is loaded.
    assert hass.services.has_service(DOMAIN, SERVICE)

    await set_up(hass, loaded_entry)

    assert sorted(hass.services.async_services_for_domain(DOMAIN)) == [
        SERVICE,
        SET_CLIMATE,
        SET_ZONES,
    ]
    assert hass.services.async_services_for_domain(DOMAIN)[SERVICE] is registered


async def set_zones(hass: HomeAssistant, zones: object) -> None:
    await hass.services.async_call(DOMAIN, SET_ZONES, {"zones": zones}, blocking=True)


def zones_shown(hass: HomeAssistant) -> tuple[str, str]:
    return (hass.states.get(ZONE_1).state, hass.states.get(ZONE_2).state)


async def test_set_zones_swap_up_goes_through_both(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    await external(hass, unit, zoneList="1")
    unit.posts.clear()

    await set_zones(hass, ["2"])
    await hass.async_block_till_done()

    assert [post["zoneList"] for post in unit.posts] == ["1,2", "2"]
    assert not unit.fan_off_bug_triggered
    assert zones_shown(hass) == ("off", "on")


async def test_set_zones_swap_down_is_direct(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    await external(hass, unit, zoneList="2")
    unit.posts.clear()

    # Numbers in YAML arrive as numbers.
    await set_zones(hass, [1])
    await hass.async_block_till_done()

    assert [post["zoneList"] for post in unit.posts] == ["1"]
    assert zones_shown(hass) == ("on", "off")


async def test_set_zones_never_shows_both_during_swap(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    await external(hass, unit, zoneList="1")
    await hass.async_block_till_done()
    seen: list[tuple[str, str]] = []

    @callback
    def record(event: Event) -> None:
        # Run in the loop, as each state is written, to see every step.
        if event.data["entity_id"] in (ZONE_1, ZONE_2):
            seen.append(zones_shown(hass))

    unsubscribe = hass.bus.async_listen("state_changed", record)
    await set_zones(hass, ["2"])
    await hass.async_block_till_done()
    unsubscribe()

    assert seen
    assert ("on", "on") not in seen
    assert seen[-1] == ("off", "on")


async def test_set_zones_nothing_to_change(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    unit.posts.clear()

    await set_zones(hass, ["2", "1"])

    assert unit.posts == []


async def test_set_zones_zone_not_offered(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    unit.posts.clear()

    with pytest.raises(ServiceValidationError) as raised:
        await set_zones(hass, ["3"])

    assert raised.value.translation_domain == DOMAIN
    assert raised.value.translation_key == "zone_unavailable"
    assert unit.posts == []


async def test_set_zones_needs_a_zone(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    """No zones is the last zone off, unless Common stays on."""
    unit.posts.clear()

    with pytest.raises(ServiceValidationError) as raised:
        await set_zones(hass, [])

    assert raised.value.translation_domain == DOMAIN
    assert raised.value.translation_key == "last_zone"
    assert unit.posts == []


async def test_set_zones_none_is_not_no_zones(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    """A template that renders to none must not turn every zone off."""
    unit.posts.clear()

    with pytest.raises(vol.Invalid):
        await set_zones(hass, None)

    assert unit.posts == []


async def test_set_zones_not_loaded(hass: HomeAssistant) -> None:
    assert await async_setup_component(hass, DOMAIN, {})

    with pytest.raises(ServiceValidationError) as raised:
        await set_zones(hass, ["1"])

    assert raised.value.translation_key == "not_loaded"


async def test_set_zones_refused_while_off(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    await external(hass, unit, system="off")
    unit.posts.clear()

    with pytest.raises(ServiceValidationError) as raised:
        await set_zones(hass, ["1"])

    assert raised.value.translation_key == "system_off"
    assert unit.posts == []


async def test_set_zones_before_the_unit_reports(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    coordinator = loaded_entry.runtime_data
    coordinator.data = replace(coordinator.data, zone=None)
    unit.posts.clear()

    with pytest.raises(HomeAssistantError) as raised:
        await set_zones(hass, ["1"])

    assert raised.value.translation_key == "not_ready"
    assert unit.posts == []


async def set_climate(hass: HomeAssistant, **data: object) -> None:
    await hass.services.async_call(DOMAIN, SET_CLIMATE, data, blocking=True)


async def test_set_climate_switches_with_its_settings_and_zones(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    await external(hass, unit, system="off")
    unit.posts.clear()

    # Numbers as the action editor and templates give them.
    await set_climate(hass, system="cool", mode="thermo", temperature=24.0, zones=[2])
    await hass.async_block_till_done()

    assert unit.posts == [
        {
            "system": "on",
            "type": "cool",
            "mode": "thermo",
            "setPoint": "24",
            "zoneList": "2",
        }
    ]
    assert zones_shown(hass) == ("off", "on")
    state = hass.states.get("climate.bonaire_myclimate")
    assert state.state == "cool"
    assert state.attributes["temperature"] == 24

    # Heat kept its own zones.
    await set_climate(hass, system="heat", mode="fan", fan_speed="3")
    await hass.async_block_till_done()

    assert unit.posts[-1] == {
        "system": "on",
        "type": "heat",
        "mode": "fan",
        "fanSpeed": "3",
    }
    assert zones_shown(hass) == ("on", "on")


@pytest.mark.parametrize(
    ("data", "key"),
    [
        ({"system": "evap", "mode": "manual"}, "unsupported"),
        ({"system": "heat", "mode": "program"}, "mode_unavailable"),
        ({"system": "heat", "mode": "thermo", "level": 3}, "setting_not_in_mode"),
        ({"system": "heat", "mode": "fan", "fan_speed": 9}, "out_of_range"),
        ({"system": "heat", "mode": "fan", "zones": ["3"]}, "zone_unavailable"),
    ],
)
async def test_set_climate_refused(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
    data: dict[str, object],
    key: str,
) -> None:
    unit.posts.clear()

    with pytest.raises(ServiceValidationError) as raised:
        await set_climate(hass, **data)

    assert raised.value.translation_domain == DOMAIN
    assert raised.value.translation_key == key
    assert unit.posts == []


@pytest.mark.parametrize(
    "data",
    [
        {"system": "heat"},
        {"system": "gas", "mode": "thermo"},
        {"system": "heat", "mode": "thermo", "temperature": 21.5},
        {"system": "heat", "mode": "fan", "fan_speed": "fast"},
        {"system": "heat", "mode": "fan", "fan_speed": None},
        {"system": "heat", "mode": "thermo", "zones": None},
    ],
)
async def test_set_climate_invalid_data(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
    data: dict[str, object],
) -> None:
    unit.posts.clear()

    with pytest.raises(vol.Invalid):
        await set_climate(hass, **data)

    assert unit.posts == []
