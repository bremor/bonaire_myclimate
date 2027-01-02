"""The config flow: a connection test against the simulated unit."""

import asyncio
import socket
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    SOURCE_USER,
    ConfigEntryDisabler,
    ConfigEntryState,
)
from homeassistant.const import CONF_HOST, MAJOR_VERSION, MINOR_VERSION
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.bonaire_myclimate.config_flow import (
    RECONFIGURE_TESTING,
    async_find_unit,
)
from custom_components.bonaire_myclimate.const import DOMAIN, ISSUE_PORT_IN_USE, NAME
from custom_components.bonaire_myclimate.coordinator import BonaireCoordinator
from custom_components.bonaire_myclimate.myclimate import MyClimateClient
from tests.integration.common import (
    HOST,
    set_up,
    sim_client_factory,
    sim_coordinator,
    until,
)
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


# Before 2024.6, Home Assistant aborts a single-entry integration's
# reconfigure before the flow runs.
# compat(2024.6): drop the skip
needs_reconfigure = pytest.mark.skipif(
    (MAJOR_VERSION, MINOR_VERSION) < (2024, 6),
    reason="reconfigure of a single-entry integration needs Home Assistant 2024.6",
)


async def start_reconfigure(hass: HomeAssistant, entry: MockConfigEntry) -> Any:
    return await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id},
    )


DELETE = b"<myclimate><delete>connection</delete></myclimate>"


@contextmanager
def silent(unit: SimulatedUnit) -> Generator[None]:
    """`unit` ignores discovery while this is open, so no session comes up."""
    with patch.object(unit, "_discovered", lambda data: None):
        yield


@pytest.fixture
def silent_unit(unit: SimulatedUnit) -> Generator[None]:
    """`unit` is silent for the whole test."""
    with silent(unit):
        yield


async def start_test(
    hass: HomeAssistant, entry: MockConfigEntry, host: str
) -> asyncio.Task[Any]:
    """Submit `host` in a task; return once the flow has unloaded the entry."""
    result = await start_reconfigure(hass, entry)
    task = hass.async_create_task(
        hass.config_entries.flow.async_configure(result["flow_id"], {CONF_HOST: host})
    )
    await until(
        lambda: (
            RECONFIGURE_TESTING in hass.data
            and entry.state is ConfigEntryState.NOT_LOADED
        )
    )
    return task


async def reconnected(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Wait for the reload the flow scheduled and the entry's session."""
    await hass.async_block_till_done()
    await until(lambda: entry.state is ConfigEntryState.LOADED)
    await until(lambda: entry.runtime_data.client.state.connected)


@needs_reconfigure
async def test_reconfigure_sets_host(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
    flow_client: None,
) -> None:
    """Tested with the flow's own client, then saved and reloaded."""
    old = loaded_entry.runtime_data
    result = await start_reconfigure(hass, loaded_entry)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert suggested(result, CONF_HOST) is None

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "192.0.2.50"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert loaded_entry.data == {CONF_HOST: "192.0.2.50"}
    await reconnected(hass, loaded_entry)
    # Cleared once the reload has finished.
    assert RECONFIGURE_TESTING not in hass.data
    assert loaded_entry.runtime_data is not old
    # The entry's session, the test's, and the reloaded entry's.
    assert unit.connections == 3
    assert unit.received.count(DELETE) == 2


@needs_reconfigure
async def test_reconfigure_cannot_connect(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
    flow_client: None,
    short_test: None,
) -> None:
    """Nothing saved; the entry is reloaded with its own setting."""
    with silent(unit):
        result = await start_reconfigure(hass, loaded_entry)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.50"}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}
    assert suggested(result, CONF_HOST) == "192.0.2.50"
    assert loaded_entry.data == {}
    await reconnected(hass, loaded_entry)


@needs_reconfigure
async def test_reconfigure_clears_host(
    hass: HomeAssistant,
    unit: SimulatedUnit,
    use_sim: None,
    flow_client: None,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=NAME,
        version=1,
        data={CONF_HOST: "192.0.2.50"},
    )
    entry.add_to_hass(hass)
    await set_up(hass, entry)

    result = await start_reconfigure(hass, entry)
    assert suggested(result, CONF_HOST) == "192.0.2.50"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {}
    await reconnected(hass, entry)


@needs_reconfigure
async def test_reconfigure_port_in_use(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    """Reported straight away; the entry stays loaded."""
    with socket.socket() as busy:
        busy.bind((HOST, 0))
        busy.listen()
        with patch(
            "custom_components.bonaire_myclimate.BonaireCoordinator",
            sim_coordinator(unit, local_port=busy.getsockname()[1]),
        ):
            assert await hass.config_entries.async_setup(config_entry.entry_id)
            await hass.async_block_till_done()
            result = await start_reconfigure(hass, config_entry)
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_HOST: "192.0.2.50"}
            )

    assert result["errors"] == {"base": "port_in_use"}
    assert config_entry.data == {}
    assert config_entry.state is ConfigEntryState.LOADED


@needs_reconfigure
@pytest.mark.parametrize("disabled_by", [None, ConfigEntryDisabler.USER])
async def test_reconfigure_entry_not_loaded(
    hass: HomeAssistant,
    use_sim: None,
    flow_client: None,
    disabled_by: ConfigEntryDisabler | None,
) -> None:
    """Tested and saved; then set up, unless disabled."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=NAME,
        version=1,
        disabled_by=disabled_by,
    )
    entry.add_to_hass(hass)

    result = await start_reconfigure(hass, entry)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "192.0.2.50"}
    )
    await hass.async_block_till_done()

    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {CONF_HOST: "192.0.2.50"}
    if disabled_by is None:
        await reconnected(hass, entry)
    else:
        assert entry.state is ConfigEntryState.NOT_LOADED


@needs_reconfigure
async def test_reconfigure_entry_not_loaded_cannot_connect(
    hass: HomeAssistant,
    flow_client: None,
    silent_unit: None,
    short_test: None,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=NAME,
        version=1,
        disabled_by=ConfigEntryDisabler.USER,
    )
    entry.add_to_hass(hass)

    result = await start_reconfigure(hass, entry)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "192.0.2.50"}
    )

    assert result["errors"] == {"base": "cannot_connect"}
    assert entry.data == {}


@needs_reconfigure
async def test_reconfigure_cancelled_reloads_unchanged(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
    flow_client: None,
) -> None:
    with silent(unit):
        task = await start_test(hass, loaded_entry, "192.0.2.50")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert loaded_entry.data == {}
    await reconnected(hass, loaded_entry)
    assert RECONFIGURE_TESTING not in hass.data


@needs_reconfigure
async def test_reconfigure_stopped_by_shutdown_leaves_it_unloaded(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    flow_client: None,
    silent_unit: None,
) -> None:
    """Nothing is reloaded while Home Assistant stops."""
    task = await start_test(hass, loaded_entry, "192.0.2.50")
    hass.set_state(CoreState.stopping)
    try:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await hass.async_block_till_done()
    finally:
        hass.set_state(CoreState.running)

    assert loaded_entry.data == {}
    assert loaded_entry.state is ConfigEntryState.NOT_LOADED


@needs_reconfigure
async def test_reconfigure_survives_a_reload_meanwhile(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
    flow_client: None,
    short_test: None,
) -> None:
    """The entry ends up loaded, with no port notice left."""
    with silent(unit):
        task = await start_test(hass, loaded_entry, "192.0.2.50")
        await hass.config_entries.async_reload(loaded_entry.entry_id)
        result = await task

    assert result["errors"] == {"base": "cannot_connect"}
    assert loaded_entry.data == {}
    await reconnected(hass, loaded_entry)
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_PORT_IN_USE) is None


@needs_reconfigure
async def test_reconfigure_disabled_meanwhile_stays_off(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    flow_client: None,
    silent_unit: None,
    short_test: None,
) -> None:
    task = await start_test(hass, loaded_entry, "192.0.2.50")
    await hass.config_entries.async_set_disabled_by(
        loaded_entry.entry_id, ConfigEntryDisabler.USER
    )
    result = await task
    await hass.async_block_till_done()

    assert result["errors"] == {"base": "cannot_connect"}
    assert loaded_entry.data == {}
    assert loaded_entry.state is ConfigEntryState.NOT_LOADED


@needs_reconfigure
async def test_reconfigure_cancelled_while_unloading(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
    flow_client: None,
) -> None:
    """The unload finishes before the reload starts."""
    # The unit never closes the session, so the unload takes a while.
    unit.close_after_delete = False
    result = await start_reconfigure(hass, loaded_entry)
    task = hass.async_create_task(
        hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.50"}
        )
    )
    # The unload is now in progress.
    await until(lambda: DELETE in unit.received)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert RECONFIGURE_TESTING in hass.data
    unit.close_after_delete = True

    await reconnected(hass, loaded_entry)
    assert loaded_entry.data == {}
    assert RECONFIGURE_TESTING not in hass.data


@needs_reconfigure
async def test_second_reconfigure_refused_until_the_reload_ends(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
    flow_client: None,
    short_test: None,
) -> None:
    """A second submit is refused until the first test's reload ends."""
    gate = asyncio.Event()
    start = BonaireCoordinator.async_start

    async def held(coordinator: BonaireCoordinator) -> None:
        await gate.wait()
        await start(coordinator)

    with (
        patch.object(BonaireCoordinator, "async_start", held),
        silent(unit),
    ):
        result = await start_reconfigure(hass, loaded_entry)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.50"}
        )
        assert result["errors"] == {"base": "cannot_connect"}

        retry = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.50"}
        )
        assert retry["type"] is FlowResultType.ABORT
        assert retry["reason"] == "reconfigure_in_progress"
        gate.set()
        await hass.async_block_till_done()

    assert RECONFIGURE_TESTING not in hass.data
    await reconnected(hass, loaded_entry)


@needs_reconfigure
async def test_reconfigure_entry_removed_meanwhile(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    flow_client: None,
    silent_unit: None,
    short_test: None,
) -> None:
    task = await start_test(hass, loaded_entry, "192.0.2.50")
    await hass.config_entries.async_remove(loaded_entry.entry_id)
    result = await task
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_removed"
    assert RECONFIGURE_TESTING not in hass.data


@needs_reconfigure
async def test_reconfigure_entry_busy(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """An entry being set up is not tested."""
    result = await start_reconfigure(hass, config_entry)
    config_entry._async_set_state(hass, ConfigEntryState.SETUP_IN_PROGRESS, None)
    try:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.50"}
        )
    finally:
        config_entry._async_set_state(hass, ConfigEntryState.NOT_LOADED, None)

    assert result["errors"] == {"base": "entry_busy"}
    assert config_entry.data == {}
    assert RECONFIGURE_TESTING not in hass.data


@needs_reconfigure
async def test_second_reconfigure_test_aborts(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
) -> None:
    hass.data[RECONFIGURE_TESTING] = True
    result = await start_reconfigure(hass, loaded_entry)

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_in_progress"
    assert loaded_entry.state is ConfigEntryState.LOADED


@needs_reconfigure
async def test_reconfigure_invalid_host(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
) -> None:
    result = await start_reconfigure(hass, loaded_entry)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "unit.local"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_HOST: "invalid_host"}
    assert loaded_entry.data == {}
