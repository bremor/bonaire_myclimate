"""Zone switches against the simulated unit."""

import asyncio

import pytest
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.bonaire_myclimate.const import DOMAIN
from tests.integration.common import SERIAL, UNIQUE_ID, external, set_up, until
from tests.sim.unit import SimulatedUnit


def switch_id(hass: HomeAssistant, zone_id: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(
        SWITCH_DOMAIN, DOMAIN, f"{UNIQUE_ID}_zone_{zone_id}"
    )
    assert entity_id is not None
    return entity_id


def switch(hass: HomeAssistant, zone_id: str) -> State:
    state = hass.states.get(switch_id(hass, zone_id))
    assert state is not None
    return state


async def call(hass: HomeAssistant, service: str, zone_id: str) -> None:
    await hass.services.async_call(
        SWITCH_DOMAIN,
        service,
        {ATTR_ENTITY_ID: switch_id(hass, zone_id)},
        blocking=True,
    )


async def test_zone_switches_named_from_unit(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
) -> None:
    assert switch(hass, "1").name == "Bonaire MyClimate Living Rooms zone"
    assert switch(hass, "2").name == "Bonaire MyClimate Bedrooms zone"
    # Numbered entity IDs, whatever the zones are called.
    assert switch_id(hass, "1") == "switch.bonaire_myclimate_zone_1"
    assert switch_id(hass, "2") == "switch.bonaire_myclimate_zone_2"
    assert switch(hass, "1").state == STATE_ON
    assert switch(hass, "2").state == STATE_ON
    assert len(hass.states.async_entity_ids(SWITCH_DOMAIN)) == 2

    await call(hass, SERVICE_TURN_OFF, "1")
    await hass.async_block_till_done()

    assert switch(hass, "1").state == STATE_OFF
    assert switch(hass, "2").state == STATE_ON

    await call(hass, SERVICE_TURN_ON, "1")
    await hass.async_block_till_done()

    assert switch(hass, "1").state == STATE_ON


async def test_registered_entity_id_kept(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    use_sim: None,
) -> None:
    """The numbered entity ID is only for new switches."""
    er.async_get(hass).async_get_or_create(
        SWITCH_DOMAIN,
        DOMAIN,
        f"{UNIQUE_ID}_zone_1",
        config_entry=config_entry,
        suggested_object_id="lounge",
    )

    await set_up(hass, config_entry)

    assert switch_id(hass, "1") == "switch.lounge"
    assert switch(hass, "1").name == "Bonaire MyClimate Living Rooms zone"
    assert switch_id(hass, "2") == "switch.bonaire_myclimate_zone_2"


async def test_last_zone_refused(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    await call(hass, SERVICE_TURN_OFF, "1")
    await hass.async_block_till_done()
    posts = len(unit.posts)

    with pytest.raises(ServiceValidationError) as raised:
        await call(hass, SERVICE_TURN_OFF, "2")

    assert raised.value.translation_domain == DOMAIN
    assert raised.value.translation_key == "last_zone"
    assert len(unit.posts) == posts
    assert switch(hass, "2").state == STATE_ON


@pytest.mark.parametrize("unit_options", [{"zone_info": "zoneinfo_off.xml"}])
async def test_zone_toggle_while_off_refused(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    # The unit still reports the zones, so the switches stay available.
    assert switch(hass, "1").state == STATE_ON

    for service in (SERVICE_TURN_ON, SERVICE_TURN_OFF):
        with pytest.raises(ServiceValidationError) as raised:
            await call(hass, service, "1")
        assert raised.value.translation_key == "system_off"
    assert unit.posts == []


async def test_quick_zone_swap_avoids_firmware_bug(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    await call(hass, SERVICE_TURN_OFF, "2")
    await hass.async_block_till_done()
    unit.posts.clear()

    # Merged, the two requests would be `1` -> `2`, which turns the fan off.
    await asyncio.gather(
        call(hass, SERVICE_TURN_ON, "2"),
        call(hass, SERVICE_TURN_OFF, "1"),
    )
    await hass.async_block_till_done()

    assert [post["zoneList"] for post in unit.posts] == ["1,2", "2"]
    assert not unit.fan_off_bug_triggered
    assert switch(hass, "1").state == STATE_OFF
    assert switch(hass, "2").state == STATE_ON


async def test_switches_follow_type_change(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    # The unit lists no zones for evap.
    await external(hass, unit, type="evap")
    await hass.async_block_till_done()

    assert switch(hass, "1").state == STATE_UNAVAILABLE
    assert switch(hass, "2").state == STATE_UNAVAILABLE

    await external(hass, unit, type="heat")
    await hass.async_block_till_done()

    assert switch(hass, "1").state == STATE_ON
    assert switch(hass, "2").state == STATE_ON


@pytest.mark.parametrize(
    "unit_options", [{"installation": "installation_heat_evap.xml"}]
)
async def test_heat_zone_switches_unavailable_in_evap(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    # Evap runs on Common, so the heat zones 1 and 2 have nothing to switch.
    assert switch(hass, "1").state == STATE_ON
    assert switch(hass, "2").state == STATE_ON

    await external(hass, unit, type="evap", zoneList="Common", mode="manual")
    await hass.async_block_till_done()

    assert switch(hass, "1").state == STATE_UNAVAILABLE
    assert switch(hass, "2").state == STATE_UNAVAILABLE
    # Evap's single zone has no switch.
    assert hass.states.async_entity_ids(SWITCH_DOMAIN) == [
        switch_id(hass, "1"),
        switch_id(hass, "2"),
    ]

    await external(hass, unit, type="heat", zoneList="1,2", mode="thermo")
    await hass.async_block_till_done()

    assert switch(hass, "1").state == STATE_ON
    assert switch(hass, "2").state == STATE_ON


@pytest.mark.parametrize(
    "unit_options",
    [{"installation": "installation_common.xml"}],
)
async def test_common_only_no_switches(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
) -> None:
    assert hass.states.async_entity_ids(SWITCH_DOMAIN) == []


async def test_no_switch_for_common_beside_zones(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    use_sim: None,
    unit: SimulatedUnit,
) -> None:
    """Common is the system as a whole, not a zone."""
    unit.installation = installation_xml(
        {"Common": "Common", "1": "Zone One", "2": "Zone Two"}
    )

    await set_up(hass, config_entry)

    assert sorted(hass.states.async_entity_ids(SWITCH_DOMAIN)) == [
        "switch.bonaire_myclimate_zone_1",
        "switch.bonaire_myclimate_zone_2",
    ]


async def test_switch_for_one_zone_beside_common(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    use_sim: None,
    unit: SimulatedUnit,
) -> None:
    """With Common on, the one numbered zone can still be switched."""
    unit.installation = installation_xml({"Common": "Common", "1": "Zone One"})

    await set_up(hass, config_entry)

    assert hass.states.async_entity_ids(SWITCH_DOMAIN) == [
        "switch.bonaire_myclimate_zone_1"
    ]


async def test_device_shows_the_unit_without_switches(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    use_sim: None,
    unit: SimulatedUnit,
) -> None:
    """Set by the coordinator, so also with no switch."""
    unit.installation = installation_xml({"1": "Zone One"})

    await set_up(hass, config_entry)

    assert hass.states.async_entity_ids(SWITCH_DOMAIN) == []
    devices = dr.async_entries_for_config_entry(
        dr.async_get(hass), config_entry.entry_id
    )
    assert len(devices) == 1
    device = devices[0]
    assert device.identifiers == {(DOMAIN, UNIQUE_ID)}
    assert device.sw_version == "1.2.3"
    assert device.serial_number == SERIAL


async def test_switch_of_a_gone_zone_is_kept(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    use_sim: None,
) -> None:
    registry = er.async_get(hass)
    stale = registry.async_get_or_create(
        SWITCH_DOMAIN,
        DOMAIN,
        f"{UNIQUE_ID}_zone_9",
        config_entry=config_entry,
    )

    await set_up(hass, config_entry)

    # Left for the user to delete: kept, and not provided by the integration.
    assert registry.async_get(stale.entity_id) is not None
    state = hass.states.get(stale.entity_id)
    assert state is None or state.attributes.get("restored")
    assert switch(hass, "1").state == STATE_ON
    assert switch(hass, "2").state == STATE_ON


def installation_xml(zones: dict[str, str]) -> bytes:
    """An installation where heat and cool serve `zones` (id -> name)."""
    zone_list = ",".join(zones)
    names = "".join(f'<zoneName id="{i}">{n}</zoneName>' for i, n in zones.items())
    appliance = "<appliance><type>{}</type><zoneList>{}</zoneList></appliance>"
    return (
        "<myclimate><response>installation</response>"
        + appliance.format("heat", zone_list)
        + appliance.format("cool", zone_list)
        + appliance.format("evap", "")
        + names
        + "</myclimate>"
    ).encode()


async def test_switches_follow_installation_change(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    registry = er.async_get(hass)
    client = loaded_entry.runtime_data.client

    def registered(zone_id: str) -> bool:
        return (
            registry.async_get_entity_id(
                SWITCH_DOMAIN, DOMAIN, f"{UNIQUE_ID}_zone_{zone_id}"
            )
            is not None
        )

    async def report(zones: dict[str, str]) -> None:
        # The unit sends its installation again when the session restarts.
        # A session closed before it lasts counts as a failed reconnect.
        # Waiting until none is counted means at most one counted close is
        # outstanding at a time, below the unreachable threshold.
        await until(lambda: client.state.connected)
        await until(lambda: client.state.reconnect_failures == 0)
        unit.installation = installation_xml(zones)
        unit.close_session()

    one_two = {"1": "Living Rooms", "2": "Bedrooms"}
    three = {**one_two, "3": "Study"}

    await report(three)
    await until(lambda: registered("3"))
    await hass.async_block_till_done()
    assert switch(hass, "3").name == "Bonaire MyClimate Study zone"
    assert switch(hass, "3").state == STATE_OFF
    assert len(hass.states.async_entity_ids(SWITCH_DOMAIN)) == 3

    # A zone that leaves the installation keeps its switch, unavailable.
    await report(one_two)
    await until(lambda: switch(hass, "3").state == STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    assert registered("3")
    assert switch(hass, "3").name == "Bonaire MyClimate Study zone"
    assert len(hass.states.async_entity_ids(SWITCH_DOMAIN)) == 3

    # The zone comes back to the same switch.
    await report(three)
    await until(lambda: switch(hass, "3").state == STATE_OFF)
    await hass.async_block_till_done()
    assert len(hass.states.async_entity_ids(SWITCH_DOMAIN)) == 3


async def test_zone_ids_that_are_not_numbers(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    use_sim: None,
    unit: SimulatedUnit,
) -> None:
    """An entity ID allows only lowercase letters, digits and underscores."""
    unit.installation = installation_xml({"Zone A": "Front", "Zone-A": "Back"})

    await set_up(hass, config_entry)

    assert switch_id(hass, "Zone A") == "switch.bonaire_myclimate_zone_zone_a"
    # The same slug again: the registry gives the second one a suffix.
    assert switch_id(hass, "Zone-A") == "switch.bonaire_myclimate_zone_zone_a_2"
    assert switch(hass, "Zone A").name == "Bonaire MyClimate Front zone"
