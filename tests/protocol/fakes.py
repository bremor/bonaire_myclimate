"""Shared helpers for protocol tests."""

import asyncio
import time
from collections.abc import Callable

from myclimate.timings import Timings

# The simulator runs at 1/100 of real time; these keep the same proportions
# where it matters and stay generous where Windows timers are coarse.
FAST = Timings(
    discovery_timeout=0.3,
    response_timeout=0.2,
    # As the real 30 s against the simulator's 240 s idle limit.
    keepalive_interval=0.3,
    # Shorter than any session a test means to keep.
    stable_after=0.05,
)


async def until(predicate: Callable[[], bool], limit: float = 2.0) -> None:
    """Yield to the loop until `predicate()` holds; fail if it takes too long."""
    deadline = time.monotonic() + limit
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.001)
