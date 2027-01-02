"""Setting up and unloading the entry against the simulated unit."""

import json
import socket
from pathlib import Path
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.bonaire_myclimate.const import DOMAIN, NAME
from custom_components.bonaire_myclimate.coordinator import BonaireCoordinator
from tests.integration.common import (
    ENTITY_ID,
    HOST,
    SERIAL,
    UNIQUE_ID,
    assert_not_ready,
    sim_coordinator,
    until,
)
from tests.sim.unit import SimulatedUnit

COMPONENT = Path(__file__).parents[2] / "custom_components" / "bonaire_myclimate"
DELETE = b"<myclimate><delete>connection</delete></myclimate>"


async def test_setup_and_unload(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    use_sim: None,
    unit: SimulatedUnit,
) -> None:
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    coordinator = config_entry.runtime_data
    assert isinstance(coordinator, BonaireCoordinator)
    assert coordinator.client.state.connected
    assert coordinator.client.state.discovery is not None
    assert coordinator.client.state.discovery.serial == SERIAL
    assert hass.states.get(ENTITY_ID) is not None
    assert unit.connections == 1

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.NOT_LOADED
    assert not coordinator.client.state.connected
    await until(lambda: DELETE in unit.received)


async def test_shutdown_stops_the_client(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    client = loaded_entry.runtime_data.client

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    assert not client.state.connected
    await until(lambda: DELETE in unit.received)


async def test_port_in_use_not_ready(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    with socket.socket() as busy:
        busy.bind((HOST, 0))
        busy.listen()
        port = busy.getsockname()[1]
        with patch(
            "custom_components.bonaire_myclimate.BonaireCoordinator",
            sim_coordinator(unit, local_port=port),
        ):
            assert not await hass.config_entries.async_setup(config_entry.entry_id)

    assert_not_ready(config_entry, "port_in_use")


async def test_no_response_not_ready(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    with (
        patch(
            "custom_components.bonaire_myclimate.BonaireCoordinator",
            sim_coordinator(unit, connect=False),
        ),
        patch("custom_components.bonaire_myclimate.CONNECT_TIMEOUT", 0.2),
    ):
        assert not await hass.config_entries.async_setup(config_entry.entry_id)

    assert_not_ready(config_entry, "no_response")
    assert unit.connections == 0


async def test_fixed_ids(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
) -> None:
    """Fixed IDs; the serial is shown on the device, never an ID."""
    entities = er.async_get(hass)
    registered = {
        (entity.unique_id, entity.entity_id)
        for entity in er.async_entries_for_config_entry(entities, loaded_entry.entry_id)
    }
    assert registered == {(UNIQUE_ID, ENTITY_ID)}

    devices = dr.async_entries_for_config_entry(
        dr.async_get(hass), loaded_entry.entry_id
    )
    assert len(devices) == 1
    assert devices[0].identifiers == {(DOMAIN, UNIQUE_ID)}
    assert devices[0].serial_number == SERIAL
    assert devices[0].sw_version == "1.2.3"
    assert loaded_entry.unique_id is None


@pytest.mark.parametrize("unit_options", [{"serial": ""}])
async def test_reply_without_serial_sets_up(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
) -> None:
    assert loaded_entry.state is ConfigEntryState.LOADED
    devices = dr.async_entries_for_config_entry(
        dr.async_get(hass), loaded_entry.entry_id
    )
    assert devices[0].serial_number is None
    assert hass.states.get(ENTITY_ID) is not None


async def test_existing_entry_keeps_its_ids(
    hass: HomeAssistant,
    use_sim: None,
    unit: SimulatedUnit,
) -> None:
    """An entry whose device and climate entity are registered keeps them."""
    entry = MockConfigEntry(domain=DOMAIN, title=NAME, version=1, data={})
    entry.add_to_hass(hass)
    devices = dr.async_get(hass)
    device = devices.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, UNIQUE_ID)},
        name=NAME,
    )
    entities = er.async_get(hass)
    climate = entities.async_get_or_create(
        "climate",
        DOMAIN,
        UNIQUE_ID,
        config_entry=entry,
        device_id=device.id,
        suggested_object_id="bonaire_myclimate",
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    registered = entities.async_get(ENTITY_ID)
    assert registered is not None
    assert registered.id == climate.id
    entry_devices = dr.async_entries_for_config_entry(devices, entry.entry_id)
    assert len(entry_devices) == 1
    assert entry_devices[0].id == device.id
    assert hass.states.get(ENTITY_ID) is not None


def test_translations_identical() -> None:
    strings = json.loads((COMPONENT / "strings.json").read_text(encoding="utf-8"))
    english = (COMPONENT / "translations" / "en.json").read_text(encoding="utf-8")
    assert strings == json.loads(english)
