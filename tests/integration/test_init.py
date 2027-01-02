"""Setting up and unloading the entry against the simulated unit."""

import asyncio
import json
import socket
from pathlib import Path
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    EVENT_HOMEASSISTANT_STOP,
    STATE_OFF,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.bonaire_myclimate.const import DOMAIN, ISSUE_PORT_IN_USE, NAME
from custom_components.bonaire_myclimate.coordinator import BonaireCoordinator
from tests.integration.common import (
    ENTITY_ID,
    HOST,
    SERIAL,
    UNIQUE_ID,
    set_up,
    sim_coordinator,
    until,
)
from tests.sim.unit import SimulatedUnit

COMPONENT = Path(__file__).parents[2] / "custom_components" / "bonaire_myclimate"
DELETE = b"<myclimate><delete>connection</delete></myclimate>"
CONNECTIVITY_ID = "binary_sensor.bonaire_myclimate_connectivity"


async def test_setup_and_unload(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    use_sim: None,
    unit: SimulatedUnit,
) -> None:
    await set_up(hass, config_entry)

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


async def test_port_in_use_tried_again(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    """Loaded meanwhile, with an issue: no setup retry removes the sensor."""
    with patch(
        "custom_components.bonaire_myclimate.coordinator.PORT_RETRY_INTERVAL", 0.05
    ):
        with socket.socket() as busy:
            busy.bind((HOST, 0))
            busy.listen()
            port = busy.getsockname()[1]
            with patch(
                "custom_components.bonaire_myclimate.BonaireCoordinator",
                sim_coordinator(unit, local_port=port),
            ):
                assert await hass.config_entries.async_setup(config_entry.entry_id)
                await hass.async_block_till_done()

            assert config_entry.state is ConfigEntryState.LOADED
            connectivity = hass.states.get(CONNECTIVITY_ID)
            assert connectivity is not None
            assert connectivity.state == STATE_OFF
            issue = port_issue(hass)
            assert issue is not None
            assert issue.translation_placeholders == {"port": "10003"}

        await until(lambda: config_entry.runtime_data.client.state.connected)
        await hass.async_block_till_done()

    assert port_issue(hass) is None
    climate = hass.states.get(ENTITY_ID)
    assert climate is not None
    assert climate.state != STATE_UNAVAILABLE


async def test_unload_while_the_port_is_retried_clears_the_issue(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    """The retry ends before the issue is cleared, so it cannot come back."""
    with (
        patch(
            "custom_components.bonaire_myclimate.coordinator.PORT_RETRY_INTERVAL",
            0.01,
        ),
        socket.socket() as busy,
    ):
        busy.bind((HOST, 0))
        busy.listen()
        with patch(
            "custom_components.bonaire_myclimate.BonaireCoordinator",
            sim_coordinator(unit, local_port=busy.getsockname()[1]),
        ):
            assert await hass.config_entries.async_setup(config_entry.entry_id)
            await hass.async_block_till_done()
        assert port_issue(hass) is not None

        assert await hass.config_entries.async_unload(config_entry.entry_id)
        assert port_issue(hass) is None
        # Retries would have run several times by now.
        await asyncio.sleep(0.1)
        await hass.async_block_till_done()

    assert port_issue(hass) is None


def port_issue(hass: HomeAssistant) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_PORT_IN_USE)


async def test_loads_without_the_unit(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    """The sensor off; no climate entity and no switches yet."""
    with patch(
        "custom_components.bonaire_myclimate.BonaireCoordinator",
        sim_coordinator(unit, connect=False),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(ENTITY_ID) is None
    assert hass.states.async_entity_ids("switch") == []
    connectivity = hass.states.get(CONNECTIVITY_ID)
    assert connectivity is not None
    assert connectivity.state == STATE_OFF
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
    assert registered == {
        (UNIQUE_ID, ENTITY_ID),
        (f"{UNIQUE_ID}_zone_1", "switch.bonaire_myclimate_zone_1"),
        (f"{UNIQUE_ID}_zone_2", "switch.bonaire_myclimate_zone_2"),
        (
            f"{UNIQUE_ID}_connectivity",
            "binary_sensor.bonaire_myclimate_connectivity",
        ),
    }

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

    await set_up(hass, entry)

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
