"""How the client starts its background tasks.

The caller supplies the factory, so tasks are tracked and cancelled the way
it expects.
"""

import asyncio
from collections.abc import Callable, Coroutine
from typing import Any

TaskFactory = Callable[[Coroutine[Any, Any, None], str], "asyncio.Task[None]"]
