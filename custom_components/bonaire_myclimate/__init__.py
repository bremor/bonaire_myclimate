"""The Bonaire MyClimate integration."""

import asyncio

from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.typing import ConfigType

from .const import CONNECT_TIMEOUT, DOMAIN, ISSUE_POWER_CYCLE
from .coordinator import BonaireConfigEntry, BonaireCoordinator, BonaireData
from .myclimate.const import PORT_LOCAL
from .services import async_setup_services

PLATFORMS = [Platform.CLIMATE]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the services once, whether or not an entry is loaded."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: BonaireConfigEntry) -> bool:
    """Start the client, wait for the unit, then set up the platforms."""
    coordinator = BonaireCoordinator(hass, entry)
    client = coordinator.client
    try:
        await client.start()
    except OSError as error:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="port_in_use",
            translation_placeholders={"port": str(PORT_LOCAL)},
        ) from error
    entry.async_on_unload(client.stop)
    try:
        async with asyncio.timeout(CONNECT_TIMEOUT):
            state = await client.wait_ready()
    except TimeoutError as error:
        # Free the port now; every retry needs it.
        await client.stop()
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="no_response",
        ) from error

    async def stop_client(_event: Event) -> None:
        # Ends the unit's only local session cleanly on shutdown.
        await client.stop()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, stop_client)
    )

    coordinator.async_set_updated_data(BonaireData.of(state))
    # compat(2024.6): delete this comment. Before 2024.6 ConfigEntry has no
    # runtime_data, so this sets a plain attribute that unloading never
    # clears; readers check that the entry is loaded first.
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: BonaireConfigEntry) -> bool:
    """Unload the platforms; the client stops through `async_on_unload`."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded and entry.disabled_by is not None:
        # Stopped first: its last report could raise the notice again.
        await entry.runtime_data.client.stop()
        ir.async_delete_issue(hass, DOMAIN, ISSUE_POWER_CYCLE)
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: BonaireConfigEntry) -> None:
    """Deleting the integration leaves no notice behind."""
    ir.async_delete_issue(hass, DOMAIN, ISSUE_POWER_CYCLE)
