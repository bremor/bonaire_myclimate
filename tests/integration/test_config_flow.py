"""The config flow: a connection test against the simulated unit."""

from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.bonaire_myclimate.config_flow import async_find_unit
from custom_components.bonaire_myclimate.const import DOMAIN, NAME
from custom_components.bonaire_myclimate.myclimate import MyClimateClient
from tests.integration.common import sim_client_factory
from tests.sim.unit import SimulatedUnit


def suggested(result: Any, field: str) -> str | None:
    """The value a form suggests for `field`."""
    for key in result["data_schema"].schema:
        if key == field:
            return (key.description or {}).get("suggested_value")
    raise AssertionError(f"no field {field!r}")


@pytest.fixture
def no_setup() -> Generator[None]:
    """The flow is tested on its own: setup is tested in test_init.py."""
    with patch(
        "custom_components.bonaire_myclimate.async_setup_entry",
        return_value=True,
    ):
        yield


@pytest.fixture
def flow_client(unit: SimulatedUnit) -> Generator[None]:
    """The flow's connection test finds `unit` on loopback."""
    with patch(
        "custom_components.bonaire_myclimate.config_flow.MyClimateClient",
        sim_client_factory(unit),
    ):
        yield


@pytest.fixture
def short_test() -> Generator[None]:
    """The flow's connection test gives up quickly."""
    with patch("custom_components.bonaire_myclimate.config_flow.CONNECT_TIMEOUT", 0.2):
        yield


async def test_user_flow_creates_entry(
    hass: HomeAssistant,
    unit: SimulatedUnit,
    flow_client: None,
    no_setup: None,
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == NAME
    # Left empty: no address is stored, the unit is found automatically.
    assert result["data"] == {}
    assert unit.connections == 1


async def test_connection_test_waits_for_the_unit_to_close(
    hass: HomeAssistant,
    flow_client: None,
    no_setup: None,
) -> None:
    """The session ends with a delete and the unit's close, so setup right
    after finds the unit free."""
    with patch.object(
        MyClimateClient,
        "stop",
        autospec=True,
        side_effect=MyClimateClient.stop,
    ) as stop:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    stop.assert_awaited_once()
    assert stop.await_args.kwargs == {"wait_for_close": True}


async def test_user_flow_cannot_connect(
    hass: HomeAssistant,
    unit: SimulatedUnit,
    no_setup: None,
    short_test: None,
) -> None:
    with patch(
        "custom_components.bonaire_myclimate.config_flow.MyClimateClient",
        sim_client_factory(unit, connect=False),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}
    assert unit.connections == 0


async def test_user_flow_cannot_connect_keeps_the_address(
    hass: HomeAssistant,
    unit: SimulatedUnit,
    no_setup: None,
    short_test: None,
) -> None:
    with patch(
        "custom_components.bonaire_myclimate.config_flow.MyClimateClient",
        sim_client_factory(unit, connect=False),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.50"}
        )

    assert result["errors"] == {"base": "cannot_connect"}
    assert suggested(result, CONF_HOST) == "192.0.2.50"


async def test_user_flow_with_host(
    hass: HomeAssistant,
    flow_client: None,
    no_setup: None,
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert suggested(result, CONF_HOST) is None

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: " 192.0.2.50 "}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_HOST: "192.0.2.50"}


@pytest.mark.parametrize(
    "host",
    ["unit.local", "fe80::1", "192.0.2", "0.0.0.0", "224.0.0.1", "127.0.0.1"],
)
async def test_user_flow_invalid_host(
    hass: HomeAssistant,
    unit: SimulatedUnit,
    flow_client: None,
    no_setup: None,
    host: str,
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: host}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_HOST: "invalid_host"}
    assert unit.connections == 0


async def test_connection_test_uses_the_given_address(hass: HomeAssistant) -> None:
    """The flow tests the mode the user chose: only the unit's address."""
    clients: list[dict[str, Any]] = []

    def fake_client(**options: Any) -> AsyncMock:
        # No sockets: the client only records how it would find the unit.
        clients.append(options)
        return AsyncMock()

    with (
        patch(
            "custom_components.bonaire_myclimate.config_flow.MyClimateClient",
            fake_client,
        ),
        patch(
            "custom_components.bonaire_myclimate.config_flow.async_get_discovery_targets",
            AsyncMock(return_value=[]),
        ) as lookup,
    ):
        assert await async_find_unit(hass, "192.0.2.50")
        await clients[0]["targets"]()

    lookup.assert_awaited_once_with(hass, "192.0.2.50")


async def test_second_entry_refused(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


async def test_entry_added_during_flow_aborts(
    hass: HomeAssistant,
    flow_client: None,
    no_setup: None,
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    MockConfigEntry(domain=DOMAIN, title=NAME, version=1).add_to_hass(hass)

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
