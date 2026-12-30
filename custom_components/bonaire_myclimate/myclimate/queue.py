"""Run commands one at a time on the live session and confirm them.

A command is confirmed when the unit acknowledges it and the zone info we
request after the ack shows its fields. The unit processes requests in
order, so that zone info reflects the command; pushes, which can carry the
state from before the command, never confirm one. The session's channel
sends and pairs the replies; this module decides what to send and when.
"""

import asyncio
import collections
import enum
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from . import commands, messages
from .channel import Channel, ConnectionLost
from .errors import CommandError, CommandFailure, CommandNotAppliedError
from .models import ZoneInfo
from .tasks import TaskFactory
from .timings import Timings

_LOGGER = logging.getLogger(__name__)


class _Kind(enum.Enum):
    POST = "post"  # verified against the zone info after its ack
    RAW = "raw"  # sent as given, acknowledged only
    REFRESH = "refresh"  # a zone info request


@dataclass(eq=False)
class _Item:
    """One queued unit of work."""

    kind: _Kind
    fields: dict[str, str]
    # Loop time by which the caller wants an answer.
    deadline: float
    future: "asyncio.Future[None]"


def _retrieve(future: "asyncio.Future[None]") -> None:
    # Callers that gave up never read the result; avoid "never retrieved".
    if not future.cancelled():
        future.exception()


class CommandQueue:
    """Run, verify and confirm commands, one at a time.

    Each rule, and what it guards against:

    - One request at a time, in order: the unit's replies name no request.
    - After the ack and the zone info that follows it, a field still at its
      value from before the command was not applied
      (`CommandNotAppliedError`, no retry); a third value means someone else
      changed it, which counts as done: an ack alone is no proof.
    - Each caller's deadline counts from its own request: queueing behind
      others never makes a caller wait longer than it asked.
    - A session that ends before the answer, including one ended because
      this command got no answer in time (the unit goes silent on a session
      it no longer serves), sends the command again on the next session.
      A try that went out uses one of `Timings.command_attempts`: a
      command the unit never answers would otherwise end session after
      session, and short sessions count as failed reconnects. A send that
      finds the connection gone uses none.
    - `stop()` fails every command at once with STOPPED: callers do not
      wait out their deadlines once the client stops.

    `zone_info()` is the unit's last reported zone info.
    """

    def __init__(
        self,
        *,
        channel: Channel,
        zone_info: Callable[[], ZoneInfo | None],
        create_task: TaskFactory,
        timings: Timings | None = None,
    ) -> None:
        self._channel = channel
        self._zone_info = zone_info
        self._create_task = create_task
        self._timings = timings or Timings()

        self._waiting: collections.deque[_Item] = collections.deque()
        self._current: _Item | None = None
        self._wakeup = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._stopped = False

    def start(self) -> None:
        if self._task is None and not self._stopped:
            self._task = self._create_task(self._work(), "myclimate commands")

    async def stop(self) -> None:
        """Fail every queued command with STOPPED at once, then stop."""
        self._stopped = True
        items = [self._current, *self._waiting]
        self._waiting.clear()
        for item in items:
            if item is not None and not item.future.done():
                item.future.set_exception(
                    CommandError(CommandFailure.STOPPED, "Client stopped")
                )
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._current = None

    # Requests

    async def post(self, fields: Mapping[str, str]) -> None:
        """Send state fields; verified and confirmed."""
        messages.build_post(fields)  # validates the keys
        await self._enqueue(_Kind.POST, dict(fields))

    async def post_raw(self, fields: Mapping[str, str]) -> None:
        """Send fields as given: never verified, acknowledged only."""
        messages.build_post(fields)
        await self._enqueue(_Kind.RAW, dict(fields))

    async def refresh(self) -> None:
        """Ask for zone info."""
        await self._enqueue(_Kind.REFRESH, {})

    async def _enqueue(self, kind: _Kind, fields: dict[str, str]) -> None:
        if self._stopped:
            raise CommandError(CommandFailure.STOPPED, "Client stopped")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._timings.command_deadline
        item = _Item(kind, fields, deadline, loop.create_future())
        item.future.add_done_callback(_retrieve)
        self._waiting.append(item)
        self._wakeup.set()

        # Not asyncio.shield: that logs the item's error when it comes after
        # this caller gave up.
        await asyncio.wait([item.future], timeout=deadline - loop.time())
        if not item.future.done():
            raise CommandError(
                CommandFailure.TIMEOUT,
                f"Not confirmed within {self._timings.command_deadline}s",
            )
        item.future.result()

    # Worker

    async def _work(self) -> None:
        while True:
            while not self._waiting:
                self._wakeup.clear()
                await self._wakeup.wait()
            while self._waiting:
                await self._run_next()

    async def _run_next(self) -> None:
        item = self._waiting.popleft()
        self._current = item
        try:
            await self._run(item)
        except CommandError as error:
            if not item.future.done():
                item.future.set_exception(error)
        except Exception as error:
            _LOGGER.exception("Unexpected error running a MyClimate command")
            if not item.future.done():
                item.future.set_exception(error)
        else:
            if not item.future.done():
                item.future.set_result(None)
        finally:
            self._current = None

    async def _run(self, item: _Item) -> None:
        loop = asyncio.get_running_loop()
        if loop.time() >= item.deadline:
            raise CommandError(CommandFailure.TIMEOUT, "Expired while queued")
        try:
            async with asyncio.timeout_at(item.deadline):
                if item.kind is _Kind.POST:
                    await self._attempts(item.fields, verify=True)
                elif item.kind is _Kind.RAW:
                    await self._attempts(item.fields, verify=False)
                else:
                    await self._attempts(None, verify=False)
        except TimeoutError:
            raise CommandError(
                CommandFailure.TIMEOUT,
                f"Not confirmed within {self._timings.command_deadline}s",
            ) from None

    async def _attempts(self, fields: dict[str, str] | None, *, verify: bool) -> None:
        """Send `fields` (or ask for zone info if None) until confirmed.

        Each try that loses its session waits for the next one.
        """
        attempts = 0
        while True:
            await self._channel.wait_live()
            baseline = self._zone_info()
            acked = False
            reported: ZoneInfo | None = None
            try:
                if fields is not None:
                    await self._channel.post(fields)
                    acked = True
                if fields is None or verify:
                    reported = await self._channel.get_zone_info()
            except ConnectionLost as error:
                # The channel is closed by now, so the next try waits for
                # the next session rather than spinning.
                if error.sent or acked:
                    attempts += 1
                    _LOGGER.debug("Attempt %s not confirmed: %s", attempts, error)
                    if attempts >= self._timings.command_attempts:
                        raise CommandError(
                            CommandFailure.TIMEOUT,
                            f"Not confirmed after {attempts} attempts: {error}",
                        ) from None
                else:
                    # Nothing went out, so no attempt is used.
                    _LOGGER.debug("Not sent (%s); waiting for the next session", error)
                continue
            if verify and fields is not None and reported is not None:
                # A live session has reported zone info since its handshake.
                assert baseline is not None
                self._confirm(fields, baseline, reported)
            return

    def _confirm(
        self, fields: dict[str, str], baseline: ZoneInfo, reported: ZoneInfo
    ) -> None:
        try:
            commands.confirm(fields, baseline, reported)
        except CommandNotAppliedError as error:
            _LOGGER.warning(
                "MyClimate unit acknowledged but did not apply: %s",
                ", ".join(
                    f"{name} is {value!r}, requested {wanted!r}"
                    for name, (value, wanted) in error.fields.items()
                ),
            )
            raise
