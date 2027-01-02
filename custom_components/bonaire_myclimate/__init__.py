"""The Bonaire MyClimate integration."""

import functools

from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.typing import ConfigType

from .const import (
    DOMAIN,
    ISSUE_CONTROLS,
    ISSUE_PORT_IN_USE,
    ISSUE_POWER_CYCLE,
    UPGRADING_URL,
)
from .coordinator import BonaireConfigEntry, BonaireCoordinator, BonaireData
from .services import async_setup_services

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.CLIMATE,
    Platform.SWITCH,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the services once, whether or not an entry is loaded."""
    async_setup_services(hass)
    return True


def _tell_of_controls(hass: HomeAssistant, entry: BonaireConfigEntry) -> None:
    """Tell the user of an older entry, once, that the controls changed.

    The minor version records that this is done. Only the minor version
    moves, so an older release still loads the entry.
    """
    if entry.version != 1 or entry.minor_version >= 2:
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        ISSUE_CONTROLS,
        is_fixable=True,
        is_persistent=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_CONTROLS,
        translation_placeholders={"readme": UPGRADING_URL},
    )
    hass.config_entries.async_update_entry(entry, minor_version=2)


async def async_setup_entry(hass: HomeAssistant, entry: BonaireConfigEntry) -> bool:
    """Set up the platforms, then start the client; the unit is not waited for.

    The logbook skips an entity's first state after a restart, so the
    connectivity sensor starts off and logs the connection as it turns on.
    """
    coordinator = BonaireCoordinator(hass, entry)
    coordinator.async_set_updated_data(BonaireData.of(coordinator.client.state))
    # compat(2024.6): delete this comment. Before 2024.6 ConfigEntry has no
    # runtime_data, so this sets a plain attribute that unloading never
    # clears; readers check that the entry is loaded first.
    entry.runtime_data = coordinator
    # First, so the sensor starts out off.
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Waits for the unit to close the session, so a reload finds it free.
    entry.async_on_unload(
        functools.partial(coordinator.async_stop, wait_for_close=True)
    )

    async def stop_client(_event: Event) -> None:
        # Ends the unit's only local session cleanly on shutdown.
        await coordinator.async_stop()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, stop_client)
    )
    _tell_of_controls(hass, entry)
    await coordinator.async_start()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: BonaireConfigEntry) -> bool:
    """Unload the platforms; the coordinator stops through `async_on_unload`."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded and entry.disabled_by is not None:
        # Stopped first: its last report could raise the notice again.
        await entry.runtime_data.async_stop(wait_for_close=True)
        ir.async_delete_issue(hass, DOMAIN, ISSUE_POWER_CYCLE)
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: BonaireConfigEntry) -> None:
    """Deleting the integration leaves no notice behind."""
    ir.async_delete_issue(hass, DOMAIN, ISSUE_CONTROLS)
    ir.async_delete_issue(hass, DOMAIN, ISSUE_POWER_CYCLE)
    ir.async_delete_issue(hass, DOMAIN, ISSUE_PORT_IN_USE)
