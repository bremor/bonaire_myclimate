"""The connectivity sensor against the simulated unit."""

from unittest.mock import MagicMock, patch

from homeassistant.components.climate import HVACMode
from homeassistant.const import (
    EVENT_STATE_CHANGED,
    STATE_OFF,
    STATE_ON,
    EntityCategory,
)
from homeassistant.core import Event, HomeAssistant, State, callback
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.bonaire_myclimate.compat import BinarySensorDeviceClass
from custom_components.bonaire_myclimate.coordinator import BonaireCoordinator
from custom_components.bonaire_myclimate.myclimate import MyClimateState
from tests.integration.common import ENTITY_ID as CLIMATE_ID
from tests.integration.common import UNIQUE_ID, set_up, until
from tests.sim.unit import SimulatedUnit

ENTITY_ID = "binary_sensor.bonaire_myclimate_connectivity"


def climate(hass: HomeAssistant) -> State:
    state = hass.states.get(CLIMATE_ID)
    assert state is not None
    return state


def connectivity(hass: HomeAssistant) -> State:
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    return state


async def test_connectivity_attributes(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
) -> None:
    state = connectivity(hass)

    assert state.state == STATE_ON
    assert state.attributes["device_class"] == BinarySensorDeviceClass.CONNECTIVITY
    entry = er.async_get(hass).async_get(ENTITY_ID)
    assert entry is not None
    assert entry.unique_id == f"{UNIQUE_ID}_connectivity"
    assert entry.entity_category is EntityCategory.DIAGNOSTIC


async def test_connectivity_off_while_unreachable(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    client = loaded_entry.runtime_data.client

    # The sensor reports the outage instead of going unavailable with the
    # other entities.
    with patch.object(unit, "_discovered", lambda data: None):
        unit.close_session()
        await until(lambda: client.state.reconnect_failures >= 2)
        await hass.async_block_till_done()
        assert connectivity(hass).state == STATE_OFF

    await until(lambda: connectivity(hass).state == STATE_ON)


async def test_connectivity_stays_on_through_a_lost_session(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    client = loaded_entry.runtime_data.client
    states: list[str] = []

    @callback
    def record(event: Event) -> None:
        if event.data["entity_id"] == ENTITY_ID:
            states.append(event.data["new_state"].state)

    hass.bus.async_listen(EVENT_STATE_CHANGED, record)
    connections = unit.connections

    unit.close_session()
    await until(lambda: unit.connections > connections and client.state.connected)
    await hass.async_block_till_done()

    assert STATE_OFF not in states
    assert connectivity(hass).state == STATE_ON


async def test_connectivity_off_until_a_session_is_up(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    use_sim: None,
    unit: SimulatedUnit,
) -> None:
    answer = unit._answer

    async def no_zone_info(request: bytes, writer: object) -> None:
        if b"getzoneinfo" not in request:
            await answer(request, writer)

    # The unit reports its installation and then stalls: the handshake
    # fails with the installation known, and no session was ever up.
    with patch.object(unit, "_answer", no_zone_info):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        client = config_entry.runtime_data.client
        await until(
            lambda: (
                client.state.installation is not None
                and client.state.reconnect_failures >= 1
            )
        )
        await hass.async_block_till_done()
        assert connectivity(hass).state == STATE_OFF

    await until(lambda: connectivity(hass).state == STATE_ON)


async def test_reachable_once_failures_are_forgotten(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    # Default timings: unreachable from three failed reconnects.
    coordinator = BonaireCoordinator(hass, config_entry, client_factory=MagicMock())

    assert coordinator.reachable(MyClimateState(connected=True))
    assert not coordinator.reachable(MyClimateState())
    # Connected again after an outage, but the session is young: its
    # failures still count until it has lasted.
    young = MyClimateState(connected=True, reconnect_failures=3)
    assert not coordinator.reachable(young)
    assert coordinator.reachable(MyClimateState(connected=True, reconnect_failures=2))
    # An installation alone is no session: a handshake can fail after it.
    assert not coordinator.reachable(MyClimateState(installation=MagicMock()))


async def test_connection_logged_after_setup(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    use_sim: None,
) -> None:
    """Off first, then on: the logbook skips a first state, not a change."""
    changes: list[tuple[str | None, str]] = []

    @callback
    def record(event: Event) -> None:
        if event.data["entity_id"] == ENTITY_ID:
            old, new = event.data["old_state"], event.data["new_state"]
            changes.append((old and old.state, new.state))

    hass.bus.async_listen(EVENT_STATE_CHANGED, record)
    await set_up(hass, config_entry)

    assert changes == [(None, STATE_OFF), (STATE_OFF, STATE_ON)]


async def test_other_entities_wait_for_the_unit(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    use_sim: None,
    unit: SimulatedUnit,
) -> None:
    with patch.object(unit, "_discovered", lambda data: None):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        assert connectivity(hass).state == STATE_OFF
        # Not registered either: Home Assistant would save its HVAC modes
        # as only off, for whatever reads them before the unit reports.
        assert hass.states.get(CLIMATE_ID) is None
        assert er.async_get(hass).async_get(CLIMATE_ID) is None
        assert hass.states.async_entity_ids("switch") == []

    await until(lambda: hass.states.get(CLIMATE_ID) is not None)
    await until(lambda: connectivity(hass).state == STATE_ON)
    modes = [HVACMode.OFF, HVACMode.HEAT, HVACMode.COOL, HVACMode.FAN_ONLY]
    assert climate(hass).attributes["hvac_modes"] == modes
    saved = er.async_get(hass).async_get(CLIMATE_ID)
    assert saved is not None
    assert saved.capabilities is not None
    assert saved.capabilities["hvac_modes"] == modes
    assert len(hass.states.async_entity_ids("switch")) == 2
