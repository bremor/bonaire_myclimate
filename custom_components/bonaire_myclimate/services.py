"""The integration's actions: `set_zones` and `send_raw_command`."""

from collections.abc import Callable, Coroutine
from functools import partial
from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .compat import SERVICE_CALL_HAS_HASS
from .const import (
    ATTR_CONFIG_ENTRY_ID,
    ATTR_RAW_COMMAND,
    ATTR_ZONES,
    DOMAIN,
    SERVICE_SEND_RAW,
    SERVICE_SET_ZONES,
)
from .coordinator import BonaireConfigEntry
from .entity import current_zone, not_ready, send_command, translated_error
from .myclimate import MyClimateError, commands
from .myclimate.const import FIELD_NAME_PATTERN
from .schema import vol


def _raw_command(value: Any) -> dict[str, str]:
    """A dict of tag names to string values; the names are checked here."""
    if not isinstance(value, dict):
        raise vol.Invalid("expected a dictionary of fields")
    fields: dict[str, str] = {}
    for key, field in value.items():
        if not isinstance(key, str) or not FIELD_NAME_PATTERN.fullmatch(key):
            raise vol.Invalid(
                f"invalid field name {key!r}: use letters, digits and underscores, "
                "starting with a letter"
            )
        fields[key] = cv.string(field)
    return fields


SEND_RAW_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_RAW_COMMAND): _raw_command,
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
    }
)


def _not_none(value: Any) -> Any:
    """No value is not no zones: only an empty list turns them all off.

    A template that renders to none must not close every zone.
    """
    if value is None:
        raise vol.Invalid("zones needs a value; give [] for no zones")
    return value


SET_ZONES_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_ZONES): vol.All(_not_none, cv.ensure_list, [cv.string]),
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
    }
)


def _loaded_entry(hass: HomeAssistant, entry_id: str | None) -> BonaireConfigEntry:
    """The requested entry, or the one loaded entry; it must be loaded."""
    if entry_id is not None:
        entry = hass.config_entries.async_get_entry(entry_id)
        entries = [entry] if entry is not None and entry.domain == DOMAIN else []
    else:
        entries = hass.config_entries.async_entries(DOMAIN)
    for entry in entries:
        if entry.state is ConfigEntryState.LOADED:
            return entry
    raise ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key="not_loaded",
    )


async def _send_raw(hass: HomeAssistant, call: ServiceCall) -> None:
    entry = _loaded_entry(hass, call.data.get(ATTR_CONFIG_ENTRY_ID))
    try:
        await entry.runtime_data.client.send_raw(call.data[ATTR_RAW_COMMAND])
    except MyClimateError as error:
        raise translated_error(error) from error


async def _async_send_raw(call: ServiceCall) -> None:
    await _send_raw(call.hass, call)


async def _set_zones(hass: HomeAssistant, call: ServiceCall) -> None:
    """One change to exactly these zones, built like a zone switch's."""
    coordinator = _loaded_entry(hass, call.data.get(ATTR_CONFIG_ENTRY_ID)).runtime_data
    zone = current_zone(coordinator)
    installation = coordinator.data.state.installation
    if installation is None:
        raise not_ready()
    await send_command(
        coordinator,
        partial(commands.set_zones, installation, zone, call.data[ATTR_ZONES]),
    )


async def _async_set_zones(call: ServiceCall) -> None:
    await _set_zones(call.hass, call)


def async_setup_services(hass: HomeAssistant) -> None:
    """Register the services once, from `async_setup`."""
    # compat(2025.1): register _async_send_raw and _async_set_zones only
    send_raw: Callable[[ServiceCall], Coroutine[Any, Any, None]] = (
        _async_send_raw if SERVICE_CALL_HAS_HASS else partial(_send_raw, hass)
    )
    set_zones: Callable[[ServiceCall], Coroutine[Any, Any, None]] = (
        _async_set_zones if SERVICE_CALL_HAS_HASS else partial(_set_zones, hass)
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_SEND_RAW,
        send_raw,
        schema=SEND_RAW_SCHEMA,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_ZONES,
        set_zones,
        schema=SET_ZONES_SCHEMA,
    )
