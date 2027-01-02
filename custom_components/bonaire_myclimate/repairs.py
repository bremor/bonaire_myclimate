"""Repair flows: the notice that the controls changed is confirmed to dismiss.

It is persistent, so a restart before the user has read it does not lose it.
Home Assistant deletes it when the flow finishes.
"""

from homeassistant.components.repairs import ConfirmRepairFlow, RepairsFlow
from homeassistant.core import HomeAssistant


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    """The only fixable notice needs nothing but a confirmation."""
    return ConfirmRepairFlow()
