"""Fallbacks for older Home Assistant: detection and the import paths.

CI runs this suite on the releases either side of each fallback, so
each detection is checked against the release that made the fallback
unnecessary. The import fallbacks are also forced here, on any release.
Each check carries the `compat(YYYY.M)` marker of its fallback, so it is
listed for deletion with it.
"""

import importlib
import os
import sys
from collections.abc import Generator

import pytest
from homeassistant.components import binary_sensor
from homeassistant.const import MAJOR_VERSION, MINOR_VERSION
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_platform
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.bonaire_myclimate import (
    climate,
    compat,
    coordinator,
    schema,
    services,
)
from custom_components.bonaire_myclimate.const import (
    DOMAIN,
    SERVICE_SEND_RAW,
    SERVICE_SET_ZONES,
)
from tests.compat_markers import (
    describe_gaps,
    minimum,
    pinned_legs,
    scan,
    untested_old_sides,
)
from tests.sim.unit import SimulatedUnit

HA = (MAJOR_VERSION, MINOR_VERSION)

TEMPERATURE_ATTR = climate._TEMPERATURE_ATTRS["current_temperature"]
CALLBACK = compat.AddConfigEntryEntitiesCallback
PLAIN_CALLBACK = entity_platform.AddEntitiesCallback

# Fallback: (the release that made it unnecessary, the new path detected).
DETECTIONS = {
    # compat(2026.10): drop this entry
    "binary_sensor_const": (
        (2026, 10),
        compat.BinarySensorDeviceClass.__module__.endswith(".const"),
    ),
    # compat(2025.1): drop this entry
    "service_call_hass": ((2025, 1), compat.SERVICE_CALL_HAS_HASS),
    # compat(2026.11): drop this entry
    "native_temperatures": ((2026, 11), "_native_" in TEMPERATURE_ATTR),
    # compat(2026.9): drop this entry
    "probatio": ((2026, 9), schema.vol.__name__ == "probatio"),
    # compat(2025.3): drop this entry
    "add_entities_callback": ((2025, 3), CALLBACK is not PLAIN_CALLBACK),
    # compat(2024.12): drop this entry
    "update_failed_translation": ((2024, 12), compat.UPDATE_FAILED_TRANSLATES),
    # compat(2024.11): drop this entry
    "coordinator_entry": ((2024, 11), compat.COORDINATOR_TAKES_ENTRY),
}


def test_runs_the_named_release() -> None:
    """Each CI leg sets HA_SERIES to the release its plugin pin is for.

    A wrong pin would otherwise go unnoticed: the detections below compare
    with whatever release is installed.
    """
    series = os.environ.get("HA_SERIES", "latest")
    if series == "latest":
        pytest.skip("not a pinned CI leg")
    assert f"{MAJOR_VERSION}.{MINOR_VERSION}" == series


def test_every_fallback_keeps_its_old_side() -> None:
    """Fails the update that moves the latest leg past a fallback, until
    ci.yml pins a leg on the release before it."""
    markers, _ = scan()
    gaps = untested_old_sides(markers, pinned_legs(), HA, minimum())
    assert not gaps, describe_gaps(gaps, HA)


@pytest.mark.parametrize("name", list(DETECTIONS))
def test_detection_matches_release(name: str) -> None:
    release, detected = DETECTIONS[name]
    assert detected == (release <= HA), f"{name} on Home Assistant {HA}"


# compat(2024.12): delete this test
def test_unreachable_error_matches_release() -> None:
    error = coordinator._unreachable_error()
    if compat.UPDATE_FAILED_TRANSLATES:
        assert error.translation_key == "unreachable"
    else:
        assert "cannot be reached" in str(error)


@pytest.fixture
def hide(monkeypatch: pytest.MonkeyPatch) -> Generator[pytest.MonkeyPatch]:
    """Hide new names for a reload; afterwards reload with them back."""
    yield monkeypatch
    monkeypatch.undo()
    importlib.reload(schema)
    importlib.reload(compat)


# compat(2026.9): delete this test
def test_schema_falls_back_to_voluptuous(hide: pytest.MonkeyPatch) -> None:
    hide.setitem(sys.modules, "probatio", None)
    # From 2026.9 Home Assistant aliases `voluptuous` to probatio.
    assert importlib.reload(schema).vol is sys.modules["voluptuous"]


# compat(2026.10): delete this test
def test_binary_sensor_device_class_falls_back(hide: pytest.MonkeyPatch) -> None:
    hide.setitem(sys.modules, "homeassistant.components.binary_sensor.const", None)
    fallback = importlib.reload(compat).BinarySensorDeviceClass
    assert fallback is binary_sensor.BinarySensorDeviceClass


# compat(2025.3): delete this test
def test_add_entities_callback_falls_back(hide: pytest.MonkeyPatch) -> None:
    hide.delattr(entity_platform, "AddConfigEntryEntitiesCallback", raising=False)
    fallback = importlib.reload(compat).AddConfigEntryEntitiesCallback
    assert fallback is entity_platform.AddEntitiesCallback


# compat(2025.1): delete this test
async def test_raw_command_without_call_hass(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Before 2025.1 a ServiceCall has no `hass`: register as there.
    monkeypatch.setattr(services, "SERVICE_CALL_HAS_HASS", False)
    services.async_setup_services(hass)

    await hass.services.async_call(
        DOMAIN,
        SERVICE_SEND_RAW,
        {"raw_command": {"zoneList": "1"}},
        blocking=True,
    )

    assert unit.posts[-1] == {"zoneList": "1"}


# compat(2025.1): delete this test
async def test_set_zones_without_call_hass(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(services, "SERVICE_CALL_HAS_HASS", False)
    services.async_setup_services(hass)

    await hass.services.async_call(
        DOMAIN,
        SERVICE_SET_ZONES,
        {"zones": ["1"]},
        blocking=True,
    )

    assert unit.posts[-1] == {"zoneList": "1"}
