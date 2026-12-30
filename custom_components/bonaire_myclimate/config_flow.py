"""Config flow: find the unit, then add the single MyClimate system."""

import asyncio
import logging
from collections.abc import Coroutine
from typing import Any

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant

from .const import CONNECT_TIMEOUT, DOMAIN, NAME
from .coordinator import async_get_discovery_targets, parse_host
from .myclimate import DiscoveryTarget, MyClimateClient, MyClimateState
from .schema import vol

_LOGGER = logging.getLogger(__name__)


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
