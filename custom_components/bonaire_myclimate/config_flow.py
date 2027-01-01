"""Config flow: find the unit, then add the single MyClimate system."""

import asyncio
import logging
from collections.abc import Coroutine
from typing import Any

from homeassistant.config_entries import (
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OperationNotAllowed,
    UnknownEntry,
)
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant

from .const import CONNECT_TIMEOUT, DOMAIN, NAME
from .coordinator import BonaireConfigEntry, async_get_discovery_targets, parse_host
from .myclimate import DiscoveryTarget, MyClimateClient, MyClimateState
from .schema import vol

_LOGGER = logging.getLogger(__name__)

# Set in hass.data while a Reconfigure test and the reload after it run:
# one at a time, as each needs the port.
RECONFIGURE_TESTING = f"{DOMAIN}_reconfigure_testing"


def _host_schema(default: str | None) -> vol.Schema:
    """The one field: the unit's address, empty for automatic."""
    return vol.Schema(
        {vol.Optional(CONF_HOST, description={"suggested_value": default}): str}
    )


def _entry_data(host: str | None) -> dict[str, str]:
    """The entry's data: the address if one was given, else nothing."""
    return {} if host is None else {CONF_HOST: host}


async def async_find_unit(hass: HomeAssistant, host: str | None) -> bool:
    """Run a client until the unit answers; whether it did.

    The same client as at runtime, so this tests what setup needs: the
    local port, discovery in the chosen mode (the unit's address, or
    broadcasts on Home Assistant's networks) and the unit connecting back.
    The stop waits for the unit to close the session, so the entry's setup
    right after finds the unit free.
    """

    def create_task(coro: Coroutine[Any, Any, None], name: str) -> asyncio.Task[None]:
        return hass.async_create_background_task(coro, name, eager_start=False)

    async def targets() -> list[DiscoveryTarget]:
        return await async_get_discovery_targets(hass, host)

    def ignore(_state: MyClimateState) -> None:
        pass

    client = MyClimateClient(targets=targets, on_state=ignore, create_task=create_task)
    try:
        await client.start()
        async with asyncio.timeout(CONNECT_TIMEOUT):
            await client.wait_ready()
    except (OSError, TimeoutError):
        _LOGGER.debug("No MyClimate unit found", exc_info=True)
        return False
    finally:
        await client.stop(wait_for_close=True)
    return True


class BonaireConfigFlow(ConfigFlow, domain=DOMAIN):
    """Ask for the unit's address or automatic, find it, create the entry.

    The entry stores `host` only when an address was given.
    """

    VERSION = 1
    # 2: made after the unit's modes stopped being fan modes, so without the
    # notice about it (__init__.py).
    MINOR_VERSION = 2

    async def async_step_user(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Ask for the address, then look for the unit and create the entry.

        After a failure the form suggests the address typed, so it need not
        be typed again.
        """
        errors: dict[str, str] = {}
        suggestion: str | None = None
        if user_input is not None:
            suggestion = user_input.get(CONF_HOST)
            try:
                host = parse_host(suggestion)
            except ValueError:
                errors[CONF_HOST] = "invalid_host"
            else:
                if await async_find_unit(self.hass, host):
                    return self.async_create_entry(title=NAME, data=_entry_data(host))
                errors["base"] = "cannot_connect"
        return self.async_show_form(
            step_id="user", data_schema=_host_schema(suggestion), errors=errors
        )

    # compat(2024.6): drop the README's note on reconfigure before 2024.6
    async def async_step_reconfigure(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Change the unit's address, or clear it for automatic.

        The address is saved only if the unit answers: see
        `_async_change_host`.

        Before Home Assistant 2024.6 a single-entry integration's reconfigure
        aborts before this step runs; there, the entry is removed and added
        again (README).
        """
        entries = self.hass.config_entries
        if (entry := entries.async_get_entry(self.context["entry_id"])) is None:
            return self.async_abort(reason="entry_removed")
        errors: dict[str, str] = {}
        suggestion = entry.data.get(CONF_HOST)
        if user_input is not None:
            suggestion = user_input.get(CONF_HOST)
            try:
                host = parse_host(suggestion)
            except ValueError:
                errors[CONF_HOST] = "invalid_host"
            else:
                if self.hass.data.get(RECONFIGURE_TESTING):
                    return self.async_abort(reason="reconfigure_in_progress")
                error = await self._async_change_host(entry, host)
                if entries.async_get_entry(entry.entry_id) is None:
                    return self.async_abort(reason="entry_removed")
                if error is None:
                    return self.async_abort(reason="reconfigure_successful")
                errors["base"] = error
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_host_schema(suggestion),
            errors=errors,
        )

    async def _async_change_host(
        self, entry: BonaireConfigEntry, host: str | None
    ) -> str | None:
        """Test `host` and save it if the unit answers; the error key, or None.

        The entry holds the port and the unit's only session, so it is
        unloaded for the test and always reloaded afterwards. The address
        is saved only after a successful test, so nothing needs undoing.
        """
        hass = self.hass
        entries = hass.config_entries
        if not entry.state.recoverable:
            return "entry_busy"
        if entry.state is ConfigEntryState.LOADED and not entry.runtime_data.listening:
            return "port_in_use"
        hass.data[RECONFIGURE_TESTING] = True
        unload: asyncio.Task[bool] | None = None
        try:
            if entry.state is ConfigEntryState.LOADED:
                # Shielded, so a cancelled step cannot stop it halfway.
                unload = hass.async_create_task(entries.async_unload(entry.entry_id))
                if not await asyncio.shield(unload):
                    return "cannot_connect"
            if not await async_find_unit(hass, host):
                return "cannot_connect"
            if entries.async_get_entry(entry.entry_id) is None:
                return "cannot_connect"
            entries.async_update_entry(entry, data=_entry_data(host))
            return None
        except (OperationNotAllowed, UnknownEntry):
            _LOGGER.debug("Cannot unload the entry to test the unit", exc_info=True)
            return "cannot_connect"
        finally:
            # No await, so this also runs when the step is cancelled.
            task = hass.async_create_task(
                self._async_reload(entry.entry_id, unload),
                "bonaire_myclimate reconfigure reload",
            )
            task.add_done_callback(lambda _: hass.data.pop(RECONFIGURE_TESTING, None))

    async def _async_reload(
        self, entry_id: str, unload: asyncio.Task[bool] | None
    ) -> None:
        """Reload the entry after a test; the next Reconfigure waits for it.

        Skipped while Home Assistant stops: the next start loads the entry.
        """
        if unload is not None:
            # Let an unload still in progress finish first.
            await asyncio.gather(unload, return_exceptions=True)
        entries = self.hass.config_entries
        if self.hass.is_stopping or entries.async_get_entry(entry_id) is None:
            return
        await entries.async_reload(entry_id)
