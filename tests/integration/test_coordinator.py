"""The coordinator: discovery targets, availability and its data."""

import asyncio
import logging
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from homeassistant.const import CONF_HOST, EVENT_STATE_CHANGED, STATE_UNAVAILABLE
from homeassistant.core import Event, HomeAssistant, callback
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.bonaire_myclimate.const import DOMAIN
from custom_components.bonaire_myclimate.coordinator import BonaireCoordinator
from custom_components.bonaire_myclimate.myclimate import (
    CommandError,
    CommandFailure,
    DiscoveryTarget,
    MyClimateState,
)
from tests.integration.common import ENTITY_ID, until
from tests.sim.unit import SimulatedUnit

ADAPTERS = "homeassistant.components.network.async_get_adapters"
SOURCE_IP = "homeassistant.components.network.async_get_source_ip"
LOCAL_IP = "custom_components.bonaire_myclimate.coordinator.local_ip_for"
LOGGER = "custom_components.bonaire_myclimate"
REACHABLE_AGAIN = "The Bonaire MyClimate unit is reachable again"


def adapter(address: str, *, enabled: bool = True, prefix: int = 24) -> Any:
    return {
        "name": "eth0",
        "index": 1,
        "enabled": enabled,
        "auto": True,
        "default": True,
        "ipv6": [],
        "ipv4": [{"address": address, "network_prefix": prefix}],
    }


async def test_targets_follow_adapter_change(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    factory = MagicMock()
    BonaireCoordinator(hass, config_entry, client_factory=factory)
    targets = factory.call_args.kwargs["targets"]

    with patch(ADAPTERS, return_value=[adapter("192.0.2.30")]):
        first = await targets()
    with patch(ADAPTERS, return_value=[adapter("198.51.100.7", prefix=25)]):
        second = await targets()

    assert first == [DiscoveryTarget("192.0.2.30", "192.0.2.255")]
    assert second == [DiscoveryTarget("198.51.100.7", "198.51.100.127")]


async def test_targets_fall_back_to_source_ip(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    coordinator = BonaireCoordinator(hass, config_entry, client_factory=MagicMock())

    with (
        patch(ADAPTERS, return_value=[adapter("192.0.2.30", enabled=False)]),
        patch(SOURCE_IP, return_value="192.0.2.30"),
    ):
        targets = await coordinator.async_discovery_targets()

    assert targets == [DiscoveryTarget("192.0.2.30", "255.255.255.255")]


async def test_targets_with_a_host_are_only_the_unit(hass: HomeAssistant) -> None:
    """A configured address is the only target: no broadcast besides it."""
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_HOST: "192.0.2.50"})
    entry.add_to_hass(hass)
    coordinator = BonaireCoordinator(hass, entry, client_factory=MagicMock())

    with (
        patch(ADAPTERS, return_value=[adapter("192.0.2.30")]),
        patch(LOCAL_IP, return_value="192.0.2.30") as local_ip,
    ):
        targets = await coordinator.async_discovery_targets()

    assert targets == [DiscoveryTarget("192.0.2.30", "192.0.2.50")]
    local_ip.assert_called_once_with("192.0.2.50")


async def test_host_on_a_network_not_enabled_in_home_assistant(
    hass: HomeAssistant,
) -> None:
    """The unit is told the address that reaches it, not an enabled one."""
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_HOST: "198.51.100.50"})
    entry.add_to_hass(hass)
    coordinator = BonaireCoordinator(hass, entry, client_factory=MagicMock())
    adapters = [adapter("192.0.2.30"), adapter("198.51.100.7", enabled=False)]

    with (
        patch(ADAPTERS, return_value=adapters),
        patch(SOURCE_IP, return_value="192.0.2.30"),
        patch(LOCAL_IP, return_value="198.51.100.7"),
    ):
        targets = await coordinator.async_discovery_targets()

    assert targets == [DiscoveryTarget("198.51.100.7", "198.51.100.50")]


async def test_host_without_a_route_has_no_target(hass: HomeAssistant) -> None:
    """A network that is down is a failed attempt, tried again later."""
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_HOST: "192.0.2.50"})
    entry.add_to_hass(hass)
    coordinator = BonaireCoordinator(hass, entry, client_factory=MagicMock())

    with patch(LOCAL_IP, side_effect=OSError("Network is unreachable")):
        assert await coordinator.async_discovery_targets() == []


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        (" 192.0.2.50 ", [DiscoveryTarget("192.0.2.30", "192.0.2.50")]),
        ("", [DiscoveryTarget("192.0.2.30", "192.0.2.255")]),
        ("unit.local", [DiscoveryTarget("192.0.2.30", "192.0.2.255")]),
    ],
)
async def test_stored_host_is_checked(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    stored: str,
    expected: list[DiscoveryTarget],
) -> None:
    """A host written without the form's check (another release, by hand)
    is trimmed; one that cannot be the unit's falls back to automatic."""
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_HOST: stored})
    entry.add_to_hass(hass)
    coordinator = BonaireCoordinator(hass, entry, client_factory=MagicMock())

    with (
        patch(ADAPTERS, return_value=[adapter("192.0.2.30")]),
        patch(LOCAL_IP, return_value="192.0.2.30"),
        caplog.at_level(logging.WARNING, logger=LOGGER),
    ):
        first = await coordinator.async_discovery_targets()
        second = await coordinator.async_discovery_targets()

    assert first == second == expected
    warnings = [r for r in caplog.records if "not an IPv4 address" in r.message]
    # Warned once, not on every discovery attempt.
    assert len(warnings) == (1 if stored.strip() == "unit.local" else 0)


async def test_does_not_poll(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    coordinator = BonaireCoordinator(hass, config_entry, client_factory=MagicMock())
    assert coordinator.update_interval is None


async def test_unavailable_only_after_reconnect_failures(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    client = loaded_entry.runtime_data.client

    def entity_state() -> str:
        state = hass.states.get(ENTITY_ID)
        assert state is not None
        return state.state

    # A lost session alone keeps the entity available (one lost before
    # `stable_after` counts as a single failure, below the threshold).
    unit.close_session()
    await until(lambda: not client.state.connected)
    await hass.async_block_till_done()
    assert entity_state() != STATE_UNAVAILABLE
    await until(lambda: client.state.connected)
    # The new session has lasted: closing it counts no failure.
    await until(lambda: client.state.reconnect_failures == 0)

    # Failing to reconnect past the threshold makes it unavailable.
    with patch.object(unit, "_discovered", lambda data: None):
        unit.close_session()
        await until(lambda: entity_state() == STATE_UNAVAILABLE)
        assert client.state.reconnect_failures >= 2

    # Back once the unit answers again and the session has lasted.
    await until(lambda: entity_state() != STATE_UNAVAILABLE)
    assert client.state.connected
    assert client.state.reconnect_failures == 0


async def test_unavailable_after_three_failed_reconnects(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    # Default timings: the threshold users get.
    coordinator = BonaireCoordinator(hass, config_entry, client_factory=MagicMock())

    coordinator._on_state(MyClimateState(reconnect_failures=2))
    assert coordinator.last_update_success

    coordinator._on_state(MyClimateState(reconnect_failures=3))
    assert not coordinator.last_update_success

    coordinator._on_state(MyClimateState(connected=True))
    assert coordinator.last_update_success


async def test_refresh_in_flight_when_unit_becomes_unreachable(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER)
    coordinator = loaded_entry.runtime_data
    waiting = asyncio.Event()
    release = asyncio.Event()
    seen: list[str] = []

    async def refresh() -> None:
        # As a refresh without a session: it waits, then its deadline passes.
        waiting.set()
        await release.wait()
        raise CommandError(CommandFailure.TIMEOUT)

    @callback
    def record(event: Event) -> None:
        if event.data["entity_id"] == ENTITY_ID and event.data["new_state"]:
            seen.append(event.data["new_state"].state)

    with (
        patch.object(coordinator.client, "refresh", refresh),
        patch.object(unit, "_discovered", lambda data: None),
    ):
        refreshing = hass.async_create_task(coordinator.async_refresh())
        await until(waiting.is_set)

        # The threshold is crossed while the refresh waits.
        unit.close_session()
        await until(lambda: not coordinator.last_update_success)
        unsubscribe = hass.bus.async_listen(EVENT_STATE_CHANGED, record)
        try:
            release.set()
            await refreshing
            await hass.async_block_till_done()
        finally:
            unsubscribe()

        assert not coordinator.last_update_success
        assert all(state == STATE_UNAVAILABLE for state in seen)
        state = hass.states.get(ENTITY_ID)
        assert state is not None
        assert state.state == STATE_UNAVAILABLE
        assert "data recovered" not in caplog.text
        assert REACHABLE_AGAIN not in caplog.text

    # The unit answers again: back, and said so once.
    await until(lambda: coordinator.last_update_success)
    await hass.async_block_till_done()
    assert caplog.text.count(REACHABLE_AGAIN) == 1


async def test_reachable_again_logged_once_per_recovery(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER)
    coordinator = BonaireCoordinator(hass, config_entry, client_factory=MagicMock())

    # Connecting, and reconnecting before the threshold, log nothing.
    coordinator._on_state(MyClimateState(connected=True))
    coordinator._on_state(MyClimateState(reconnect_failures=2))
    coordinator._on_state(MyClimateState(connected=True))
    assert REACHABLE_AGAIN not in caplog.text

    for recoveries in (1, 2):
        for failures in (3, 4):
            coordinator._on_state(MyClimateState(reconnect_failures=failures))
        coordinator._on_state(MyClimateState(connected=True))
        coordinator._on_state(MyClimateState(connected=True))  # a report
        assert caplog.text.count(REACHABLE_AGAIN) == recoveries


async def test_refresh_returns_with_the_answer(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    coordinator = loaded_entry.runtime_data
    updates: list[int] = []
    remove = coordinator.async_add_listener(lambda: updates.append(1))

    # A change at the wall that the unit has not pushed.
    unit.external_change(push=False, setPoint="25")
    await coordinator.async_refresh()

    # The refresh waited for the unit's answer.
    assert coordinator.data.zone is not None
    assert coordinator.data.zone.set_point == 25
    assert updates

    # Nothing changed: the answer updates the listeners, the refresh does
    # not update them again.
    updates.clear()
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    remove()

    assert updates == [1]


async def test_data_shows_pending_request(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    coordinator = loaded_entry.runtime_data
    assert coordinator.data.zone is not None
    assert coordinator.data.zone.set_point == 22
    unit.ack_script = [(50.0, "ok")]  # 0.5 s before the ack

    request = asyncio.create_task(coordinator.client.send({"setPoint": "25"}))
    await until(lambda: coordinator.data.zone.set_point == 25)
    # Shown at once; the report itself still has the old value.
    assert coordinator.data.state.zone_info.set_point == 22
    await request
