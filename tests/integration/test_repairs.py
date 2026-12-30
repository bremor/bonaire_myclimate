"""The power-cycle Repairs issue."""

import time
from unittest.mock import MagicMock, patch

from homeassistant.config_entries import ConfigEntryDisabler
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.bonaire_myclimate.const import DOMAIN
from custom_components.bonaire_myclimate.coordinator import BonaireCoordinator
from custom_components.bonaire_myclimate.myclimate import MyClimateState
from tests.integration.common import until
from tests.sim.unit import SimulatedUnit

ISSUE = "power_cycle_module"


def issue(hass: HomeAssistant) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, ISSUE)


def idle_coordinator(hass: HomeAssistant, entry: MockConfigEntry) -> BonaireCoordinator:
    """Default timings and no unit; the test reports the states itself."""
    return BonaireCoordinator(hass, entry, client_factory=MagicMock())


async def test_raised_while_failing_cleared_once_back(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    client = loaded_entry.runtime_data.client
    assert issue(hass) is None

    with patch.object(unit, "_discovered", lambda data: None):
        unit.close_session()
        await until(lambda: issue(hass) is not None)
        raised = issue(hass)
        assert raised is not None
        assert raised.translation_key == ISSUE
        assert raised.severity is ir.IssueSeverity.ERROR
        assert not raised.is_fixable

    # Cleared once the unit answers again and the session has lasted.
    await until(lambda: issue(hass) is None)
    assert client.state.connected


async def test_raised_after_five_minutes_failing(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    # The delay users get, however many attempts failed.
    coordinator = idle_coordinator(hass, config_entry)
    now = time.monotonic()

    coordinator._on_state(MyClimateState(reconnect_failures=9, failing_since=now - 290))
    assert issue(hass) is None

    coordinator._on_state(MyClimateState(reconnect_failures=1, failing_since=now - 310))
    assert issue(hass) is not None

    coordinator._on_state(MyClimateState(connected=True))
    assert issue(hass) is None


async def test_kept_after_a_reload_until_the_connection_holds(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    now = time.monotonic()
    before = idle_coordinator(hass, config_entry)
    before._on_state(MyClimateState(reconnect_failures=9, failing_since=now - 310))
    assert issue(hass) is not None

    # A reload starts counting afresh.
    after = idle_coordinator(hass, config_entry)
    after._on_state(MyClimateState(reconnect_failures=1, failing_since=now))
    assert issue(hass) is not None
    after._on_state(
        MyClimateState(connected=True, reconnect_failures=1, failing_since=now)
    )
    assert issue(hass) is not None

    after._on_state(MyClimateState(connected=True))
    assert issue(hass) is None


async def test_not_raised_as_the_unit_comes_back(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    coordinator = idle_coordinator(hass, config_entry)
    since = time.monotonic() - 310

    coordinator._on_state(
        MyClimateState(connected=True, reconnect_failures=9, failing_since=since)
    )
    assert issue(hass) is None

    # Lost again before it has lasted: still the same outage.
    coordinator._on_state(MyClimateState(reconnect_failures=10, failing_since=since))
    assert issue(hass) is not None


async def test_cleared_by_a_setup_that_connects(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    with patch.object(unit, "_discovered", lambda data: None):
        unit.close_session()
        await until(lambda: issue(hass) is not None)
        # The user reloads while the unit is still unreachable.
        assert await hass.config_entries.async_unload(loaded_entry.entry_id)
        await hass.async_block_till_done()
        assert issue(hass) is not None

    assert await hass.config_entries.async_setup(loaded_entry.entry_id)
    await hass.async_block_till_done()

    assert issue(hass) is None


async def test_removed_when_disabled(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    with patch.object(unit, "_discovered", lambda data: None):
        unit.close_session()
        await until(lambda: issue(hass) is not None)
        assert await hass.config_entries.async_set_disabled_by(
            loaded_entry.entry_id, ConfigEntryDisabler.USER
        )
        await hass.async_block_till_done()

    assert issue(hass) is None


async def test_removed_with_the_entry(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    with patch.object(unit, "_discovered", lambda data: None):
        unit.close_session()
        await until(lambda: issue(hass) is not None)
        assert await hass.config_entries.async_remove(loaded_entry.entry_id)
        await hass.async_block_till_done()

    assert issue(hass) is None
