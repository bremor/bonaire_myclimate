"""Helpers for the Home Assistant tests: a real client against the simulator.

HA's test harness allows sockets on 127.0.0.1 only, so discovery goes to
the simulated unit's port on loopback instead of a broadcast.
"""

import asyncio
import functools
import time
from collections.abc import Callable
from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant

from custom_components.bonaire_myclimate.const import DOMAIN
from custom_components.bonaire_myclimate.coordinator import (
    BonaireCoordinator,
    ClientFactory,
    Thresholds,
)
from custom_components.bonaire_myclimate.myclimate import (
    DiscoveryTarget,
    MyClimateClient,
    Timings,
)
from custom_components.bonaire_myclimate.myclimate.server import DeviceServer
from tests.sim.unit import SimulatedUnit

HOST = "127.0.0.1"
SERIAL = "000-0000-000001"
ENTITY_ID = "climate.bonaire_myclimate"
# Fixed: the climate unique ID and device identifier, and the
# other unique IDs' prefix.
UNIQUE_ID = "Bonaire MyClimate"

# The simulator runs at 1/100 of real time, so it answers within ~15 ms.
# The timeouts leave a wide margin for a busy CI runner: an answer that
# misses one turns into a retry, which makes a test slow or flaky. The
# discovery timeout is also how long a failed reconnect takes, which the
# availability tests wait for twice. A session closed before `stable_after`
# counts as a failed reconnect: tests that close sessions on purpose wait
# for the counters to reset first when that matters.
FAST = Timings(
    discovery_timeout=0.5,
    response_timeout=1.0,
    # Off unless a test sets it: the fixture's unit keeps idle sessions.
    keepalive_interval=30.0,
    stable_after=0.1,
    command_ack_timeout=1.0,
    command_attempts=3,
    command_deadline=5.0,
    # No window: tests of the window set their own.
    merge_window=0.0,
)

# Unavailable after two failed reconnects, so the tests wait for fewer.
THRESHOLDS = Thresholds(unavailable_after_attempts=2, repair_after=1.0)


def sim_client_factory(
    unit: SimulatedUnit,
    *,
    connect: bool = True,
    local_port: int = 0,
) -> ClientFactory:
    """Clients that discover `unit` on loopback.

    With `connect=False` the unit is never told the client's port, so it
    answers nothing.
    """

    def factory(**options: Any) -> MyClimateClient:
        client: MyClimateClient | None = None

        async def targets() -> list[DiscoveryTarget]:
            assert client is not None
            if connect:
                unit.tcp_port = client.local_port
            return [DiscoveryTarget(HOST, HOST, unit.discovery_port)]

        options["targets"] = targets
        options["timings"] = FAST
        client = MyClimateClient(
            local_port=local_port,
            server_factory=functools.partial(DeviceServer, host=HOST),
            **options,
        )
        return client

    return factory


def sim_coordinator(
    unit: SimulatedUnit,
    **options: Any,
) -> Callable[..., BonaireCoordinator]:
    """A BonaireCoordinator whose client talks to `unit`."""
    return functools.partial(
        BonaireCoordinator,
        client_factory=sim_client_factory(unit, **options),
        timings=FAST,
        thresholds=THRESHOLDS,
    )


async def until(predicate: Callable[[], bool], seconds: float = 5.0) -> None:
    """Yield to the loop until `predicate()` holds; fail if it takes too long."""
    deadline = time.monotonic() + seconds
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.01)


async def external(hass: HomeAssistant, unit: SimulatedUnit, **fields: str) -> None:
    """A change at the wall, pushed by the unit; wait until HA has it."""
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    client = entry.runtime_data.client

    def reported() -> bool:
        zone_info = client.state.zone_info
        return zone_info is not None and all(
            zone_info.field(name) == value for name, value in fields.items()
        )

    unit.external_change(**fields)
    await until(reported)
    await hass.async_block_till_done()


def assert_not_ready(entry: ConfigEntry, translation_key: str) -> None:
    """The entry waits for a retry, for the given translated reason."""
    assert entry.state is ConfigEntryState.SETUP_RETRY
    # Home Assistant 2024.5 added the key; before it only the state is
    # checked.
    # compat(2024.5): drop the condition
    if hasattr(entry, "error_reason_translation_key"):
        assert entry.error_reason_translation_key == translation_key
