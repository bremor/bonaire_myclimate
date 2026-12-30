"""Shared helpers for protocol tests."""

import asyncio
import time
from collections.abc import Callable


async def until(predicate: Callable[[], bool], limit: float = 2.0) -> None:
    """Yield to the loop until `predicate()` holds; fail if it takes too long."""
    deadline = time.monotonic() + limit
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.001)
