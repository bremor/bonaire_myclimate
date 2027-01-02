"""Base entity: everything belongs to one device, the MyClimate system."""

from collections.abc import Callable, Mapping

from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import BASE_ID, DOMAIN, MANUFACTURER, MODEL, NAME
from .coordinator import BonaireCoordinator
from .myclimate import CommandError, InvalidCommandError, MyClimateError, ZoneInfo


def translated_error(error: MyClimateError) -> HomeAssistantError:
    """The Home Assistant error to raise for a client error."""
    if isinstance(error, InvalidCommandError):
        return ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key=error.reason.value,
        )
    if isinstance(error, CommandError):
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=error.reason.value,
        )
    return not_ready()


def not_ready() -> HomeAssistantError:
    return HomeAssistantError(translation_domain=DOMAIN, translation_key="not_ready")


class BonaireEntity(CoordinatorEntity[BonaireCoordinator]):
    """An entity of the unit; available while the unit can be reached.

    IDs are fixed (one unit per network): the device identifier and unique
    IDs start with `BASE_ID`, so entities keep their IDs and a replaced
    Wi-Fi module changes nothing. The serial is shown on the device only.
    """

    _attr_has_entity_name = True

    def __init__(self, coordinator: BonaireCoordinator, key: str | None) -> None:
        """`key` is the unique ID's suffix; None for the climate entity."""
        super().__init__(coordinator)
        self._attr_unique_id = BASE_ID if key is None else f"{BASE_ID}_{key}"
        version: str | None = None
        serial: str | None = None
        if (discovery := coordinator.data.state.discovery) is not None:
            version = discovery.version or None
            serial = discovery.serial or None
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, BASE_ID)},
            name=NAME,
            manufacturer=MANUFACTURER,
            model=MODEL,
            sw_version=version,
            serial_number=serial,
        )

    def _zone(self) -> ZoneInfo:
        """The zone info to build a command from; not_ready without it."""
        zone = self.coordinator.data.zone
        if zone is None:
            raise not_ready()
        return zone

    async def _send(self, build: Callable[[], Mapping[str, str]]) -> None:
        """Build a command and send it; raises translated errors."""
        try:
            await self.coordinator.client.send(build())
        except MyClimateError as error:
            raise translated_error(error) from error
