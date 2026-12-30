"""Fallbacks for older Home Assistant releases.

The integration supports Home Assistant from the minimum in hacs.json.
Every fallback, here and where it is used, carries a `compat(YYYY.M)`
comment naming the release that made it unnecessary and what to delete;
tests/protocol/test_compat_markers.py fails once hacs.json's minimum
reaches that release, listing each place, including the fallback's
checks in tests/integration/test_compat.py.
"""

import inspect
from typing import TYPE_CHECKING

from homeassistant.core import ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)

if TYPE_CHECKING:
    from homeassistant.components.binary_sensor.const import BinarySensorDeviceClass
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
else:
    # In the component's const module, which the component no longer
    # re-exports from; before, defined in the component itself.
    # compat(2026.10): import BinarySensorDeviceClass from binary_sensor.const
    try:
        from homeassistant.components.binary_sensor.const import (
            BinarySensorDeviceClass,
        )
    except ImportError:
        from homeassistant.components.binary_sensor import BinarySensorDeviceClass

    # The config entry flavour of the callback; before it, platforms got the
    # plain one (same call).
    # compat(2025.3): import AddConfigEntryEntitiesCallback directly
    try:
        from homeassistant.helpers.entity_platform import (
            AddConfigEntryEntitiesCallback,
        )
    except ImportError:
        from homeassistant.helpers.entity_platform import (
            AddEntitiesCallback as AddConfigEntryEntitiesCallback,
        )

# Coordinators take their config entry; before, they read it from a context
# set only during setup.
# compat(2024.11): drop COORDINATOR_TAKES_ENTRY
COORDINATOR_TAKES_ENTRY = (
    "config_entry" in inspect.signature(DataUpdateCoordinator.__init__).parameters
)

# UpdateFailed is a HomeAssistantError, so it takes a translation; before,
# a plain exception with a message.
# compat(2024.12): drop UPDATE_FAILED_TRANSLATES
UPDATE_FAILED_TRANSLATES = issubclass(UpdateFailed, HomeAssistantError)

# A service call carries its HomeAssistant; before, the handler must be
# given it when registered.
# compat(2025.1): drop SERVICE_CALL_HAS_HASS
SERVICE_CALL_HAS_HASS = hasattr(ServiceCall, "hass")

__all__ = [
    "COORDINATOR_TAKES_ENTRY",
    "SERVICE_CALL_HAS_HASS",
    "UPDATE_FAILED_TRANSLATES",
    "AddConfigEntryEntitiesCallback",
    "BinarySensorDeviceClass",
]
