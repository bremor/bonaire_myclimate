"""The send_raw_command service."""

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.bonaire_myclimate.const import DOMAIN
from custom_components.bonaire_myclimate.schema import vol
from tests.integration.common import until
from tests.sim.unit import SimulatedUnit

SERVICE = "send_raw_command"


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

    assert await hass.config_entries.async_setup(loaded_entry.entry_id)
    await hass.async_block_till_done()

    assert list(hass.services.async_services_for_domain(DOMAIN)) == [SERVICE]
    assert hass.services.async_services_for_domain(DOMAIN)[SERVICE] is registered
