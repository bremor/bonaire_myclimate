"""Fixtures for the Home Assistant tests; helpers live in `common.py`."""

from collections.abc import AsyncGenerator, Generator
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.bonaire_myclimate.const import DOMAIN, NAME
from tests.integration.common import sim_coordinator
from tests.sim.unit import SimulatedUnit


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Allow Home Assistant to load integrations from custom_components."""


@pytest.fixture
def unit_options() -> dict[str, Any]:
    """Override with `pytest.mark.parametrize` to change the simulated unit."""
    return {}


@pytest.fixture
async def unit(
    hass: HomeAssistant,
    socket_enabled: None,
    unit_options: dict[str, Any],
) -> AsyncGenerator[SimulatedUnit]:
    """A simulated unit on loopback; no pushes or idle limit unless asked.

    The entry is unloaded first, while sockets are still enabled, so the
    client never tries to rediscover a stopped unit and no setup retry runs
    without the simulator.
    """
    options: dict[str, Any] = {"push_cycle": None, "idle_limit": None}
    unit = SimulatedUnit(**{**options, **unit_options})
    await unit.start()
    yield unit
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state in (ConfigEntryState.LOADED, ConfigEntryState.SETUP_RETRY):
            await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    await unit.stop()


@pytest.fixture
def use_sim(unit: SimulatedUnit) -> Generator[None]:
    """Every setup of the entry talks to `unit`."""
    with patch(
        "custom_components.bonaire_myclimate.BonaireCoordinator",
        sim_coordinator(unit),
    ):
        yield


@pytest.fixture
def config_entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, title=NAME, version=1)
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
async def loaded_entry(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    use_sim: None,
) -> MockConfigEntry:
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry
