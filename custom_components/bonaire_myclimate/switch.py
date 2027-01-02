"""Zone switches: one per zone of the installation.

The switches show the zones of the appliance the unit is using, so they
become unavailable when the type changes to one without that zone, or
when the zone leaves the installation. Switches are added live and never
removed. An appliance with a single zone has none: there is nothing to
choose.
"""

import functools
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.util import slugify

from .compat import AddConfigEntryEntitiesCallback
from .coordinator import BonaireConfigEntry, BonaireCoordinator, zone_ids
from .entity import BonaireEntity
from .myclimate import Installation, commands

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BonaireConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    known: set[str] = set()
    seen: Installation | None = None

    @callback
    def add_new_zones() -> None:
        """Add a switch for each zone not seen before; never remove one.

        A zone that leaves the installation keeps its switch, unavailable:
        one partial installation reply must not cost the user the entity
        ID, area and automations. Deleting a stale switch is up to the user.
        """
        nonlocal seen
        installation = coordinator.data.state.installation
        if installation is None or installation is seen:
            return
        seen = installation
        added = [zone_id for zone_id in zone_ids(installation) if zone_id not in known]
        known.update(added)
        if added:
            async_add_entities(
                BonaireZoneSwitch(coordinator, zone_id) for zone_id in added
            )

    add_new_zones()
    entry.async_on_unload(coordinator.async_add_listener(add_new_zones))


class BonaireZoneSwitch(BonaireEntity, SwitchEntity):
    """One zone of the system.

    Named after the zone on the unit, but the entity ID is numbered
    (switch.bonaire_myclimate_zone_1), so it does not change with a zone
    name and examples work for everyone.
    """

    _attr_translation_key = "zone"

    def __init__(self, coordinator: BonaireCoordinator, zone_id: str) -> None:
        super().__init__(coordinator, f"zone_{zone_id}")
        self._zone_id = zone_id
        # Only a suggestion for a new entity: the registry's entity ID wins
        # once the unique ID is registered, also after a rename by the user.
        # Slugified, as zone IDs need not be numbers; one taken already gets
        # a suffix from the registry.
        self.entity_id = f"switch.bonaire_myclimate_zone_{slugify(zone_id)}"
        # The unit's name when the switch is made; a reload picks up a new one.
        installation = coordinator.data.state.installation
        name = installation.zone_name(zone_id) if installation else zone_id
        self._attr_translation_placeholders = {"zone_name": name}

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        installation = self.coordinator.data.state.installation
        if installation is None:
            return False
        return self._zone_id in installation.offered_zones(self.coordinator.data.zone)

    @property
    def is_on(self) -> bool | None:
        zone = self.coordinator.data.zone
        if zone is None:
            return None
        return self._zone_id in zone.zone_list

    async def async_turn_on(self, **kwargs: Any) -> None:
        zone = self._zone()
        await self._send(functools.partial(commands.zone_on, zone, self._zone_id))

    async def async_turn_off(self, **kwargs: Any) -> None:
        zone = self._zone()
        await self._send(functools.partial(commands.zone_off, zone, self._zone_id))
