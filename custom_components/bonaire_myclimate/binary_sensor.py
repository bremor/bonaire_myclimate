"""Connectivity: whether Home Assistant can reach the unit."""

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant

from .compat import AddConfigEntryEntitiesCallback, BinarySensorDeviceClass
from .coordinator import BonaireConfigEntry, BonaireCoordinator
from .entity import BonaireEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BonaireConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([BonaireConnectivity(entry.runtime_data)])


class BonaireConnectivity(BonaireEntity, BinarySensorEntity):
    """On while the unit can be reached; never unavailable itself.

    A lost session alone does not turn it off: it follows the failed
    reconnects that make the other entities unavailable.
    """

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: BonaireCoordinator) -> None:
        super().__init__(coordinator, "connectivity")

    @property
    def available(self) -> bool:
        # This is what tells the user the unit cannot be reached.
        return True

    @property
    def is_on(self) -> bool:
        return self.coordinator.reachable(self.coordinator.data.state)
