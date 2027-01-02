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
from dataclasses import dataclass, field
from types import MappingProxyType

from . import commands, messages
from .channel import Channel, ConnectionLost
from .errors import CommandError, CommandFailure, CommandNotAppliedError
from .models import COMMON_ZONE, PER_TYPE_FIELDS, ZoneInfo
from .tasks import TaskFactory
from .timings import Timings

_LOGGER = logging.getLogger(__name__)

_EMPTY: Mapping[str, str] = MappingProxyType({})
# Settings a waiting post has for its own type: a switch to another type
# goes after them, never with them.
_OLD_TYPE_FIELDS = frozenset({"setPoint", "fanSpeed", "zoneList"})


class _Kind(enum.Enum):
    POST = "post"  # merged, verified, shown in the overlay
    RAW = "raw"  # sent as given, acknowledged only; a refresh follows it
    REFRESH = "refresh"  # a zone info request


@dataclass
class _Tries:
    """Tries of one command that went out and got no answer."""

    used: int = 0


@dataclass(eq=False)
class _Item:
    """One queued unit of work, shared by every caller merged into it."""

    kind: _Kind
    fields: dict[str, str]
    # Loop time by which the latest caller wants an answer: a merged item
    # runs until then, and earlier callers time out on their own.
    deadline: float
    future: "asyncio.Future[None]"
    # Zone info when the command started, and fields since changed by
    # others, which the overlay no longer shows.
    baseline: ZoneInfo | None = None
    overridden: set[str] = field(default_factory=set)
    # Values sent on the way to the requested ones (the zone bridge).
    intermediate: dict[str, str] = field(default_factory=dict)


def _turns_off(fields: Mapping[str, str]) -> bool:
    return fields.get("system") == "off"


def _switches_type(fields: Mapping[str, str], type_now: str | None) -> bool:
    """A new type: the unit restores that type's own mode, set point and zones.

    `type_now` is the type in effect before these fields. The new type's own
    values come back, except those these fields set.
    """
    return fields.get("type", type_now) != type_now


def _old_type_fields(
    earlier: Mapping[str, str], fields: Mapping[str, str]
) -> list[str]:
    """Per-type fields in `earlier` that `fields`, a switch, does not set."""
    return [name for name in PER_TYPE_FIELDS if name in earlier and name not in fields]


def _old_mode_setting(
    earlier: Mapping[str, str], fields: Mapping[str, str], type_: str | None
) -> bool:
    """Whether `earlier` has a setting that the mode `fields` asks for may lack.

    A fan speed and evap's level are their mode's own; a set point is shared
    by the modes of its type, except fan only, which has none.
    """
    mode = fields.get("mode", earlier.get("mode"))
    if mode == earlier.get("mode"):
        return False
    own_set_point = type_ == "evap" or mode == "fan"
    return "fanSpeed" in earlier or (own_set_point and "setPoint" in earlier)


def _cuts_out(leaving: set[str], entering: set[str]) -> bool:
    """Whether a direct change between these zones turns the fan off.

    The unit appears to change zones in number order, so no zone is on for
    a moment when every zone turned off comes before every zone turned on
    (1 to 2, not 2 to 1). Zone ids that are not numbers are bridged, to be
    safe.
    """
    try:
        return max(map(int, leaving)) < min(map(int, entering))
    except ValueError:
        return True


def _retrieve(future: "asyncio.Future[None]") -> None:
    # Callers that gave up never read the result; avoid "never retrieved".
    if not future.cancelled():
        future.exception()


class CommandQueue:
    """Merge, run, verify and confirm commands, one at a time.

    Each rule, and what it guards against:

    - One request at a time, in order: the unit's replies name no request.
    - A post waiting for its turn absorbs newer posts (later values win per
      field), and every caller gets the shared result: a burst of clicks
      is not replayed one by one. A waiting refresh does not stop this:
      the post keeps its place before it. A waiting refresh absorbs a
      newer one.
    - A post reaching an idle queue waits `Timings.merge_window` (fixed,
      no cap) before it runs, so the posts sent with it (a scene, an
      automation) go out with it as one. Only a post waits: a refresh, a
      raw command or a post turning the system off merges with nothing,
      and work behind a command in flight never waits.
    - A post that turns the system off never merges with another, before
      or after it: settings meant for while it is on are sent while it is
      on, and one failing does not fail the other's callers.
    - A post that changes the type or mode merges into a waiting one only if
      the waiting settings still mean the same afterwards; otherwise they go
      first (docs/architecture.md). A waiting switch that sets only a mode is
      replaced by the next switch.
    - A post whose fields all match the latest zone info is not sent: it
      would cost a confirmation and change nothing.
    - A zone change to a set sharing no zone with the current one goes
      through the union first when it is from lower-numbered zones to
      higher ones, the swap on which the firmware turns the fan off. Not
      with a type switch: the new type's zones are not the ones on now. If
      someone else changes the zones on the way, theirs stand. Each try is
      planned from the latest zone info, so a try on a new session sees
      what changed while the last one was lost.
    - After the ack and the zone info that follows it, a field still at its
      value from before the command was not applied
      (`CommandNotAppliedError`, no retry); a third value means someone else
      changed it, which counts as done: an ack alone is no proof. Nor is a
      field at a third value sent again on a new session: theirs is newer.
    - Each caller's deadline counts from its own request: queueing behind
      others never makes a caller wait longer than it asked.
    - A session that ends before the answer, including one ended because
      this command got no answer in time (the unit goes silent on a session
      it no longer serves), sends the command again on the next session.
      A try that went out uses one of the command's
      `Timings.command_attempts`, whichever step it was: a
      command the unit never answers would otherwise end session after
      session, and short sessions count as failed reconnects. A send that
      finds the connection gone uses none.
    - An acknowledged raw command is done. A refresh runs right after it,
      before anything waiting: the next command is planned from what the
      raw one did, and its effect shows without waiting for the next
      keep-alive. Nobody waits for that refresh, and its failure is not
      the command's.
    - `stop()` fails every command at once with STOPPED: callers do not
      wait out their deadlines once the client stops.
    - `pending` overlays the requested fields until the command finishes,
      so controls do not bounce back; a field someone else changes
      meanwhile leaves the overlay, so a wall change is not hidden.

    `zone_info()` is the unit's last reported zone info, as published;
    `zone_info_changed()` is called each time one is published.
    """

    def __init__(
        self,
        *,
        channel: Channel,
        zone_info: Callable[[], ZoneInfo | None],
        create_task: TaskFactory,
        on_pending: Callable[[Mapping[str, str]], None],
        timings: Timings | None = None,
    ) -> None:
        self._channel = channel
        self._zone_info = zone_info
        self._create_task = create_task
        self._on_pending = on_pending
        self._timings = timings or Timings()

        self._waiting: collections.deque[_Item] = collections.deque()
        self._current: _Item | None = None
        self._wakeup = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._stopped = False
        self._pending: Mapping[str, str] = _EMPTY

    @property
    def pending(self) -> Mapping[str, str]:
        return self._pending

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
        self._update_pending()

    def zone_info_changed(self) -> None:
        """A zone info was published: drop fields changed by someone else.

        A field of the command in flight at a third value (not requested,
        not from before, not a step on the way) leaves the overlay.
        """
        item = self._current
        zone_info = self._zone_info()
        if (
            item is None
            or item.kind is not _Kind.POST
            or item.baseline is None
            or zone_info is None
        ):
            return
        for name, wanted in item.fields.items():
            reported = zone_info.field(name)
            ours = (wanted, item.baseline.field(name), item.intermediate.get(name))
            if not any(commands.same_field(name, reported, value) for value in ours):
                item.overridden.add(name)
        self._update_pending()

    # Requests

    async def post(self, fields: Mapping[str, str]) -> None:
        """Send state fields; merged, verified and confirmed."""
        messages.build_post(fields)  # validates the keys
        await self._enqueue(_Kind.POST, dict(fields))

    async def post_raw(self, fields: Mapping[str, str]) -> None:
        """Send fields as given: never merged or verified, acknowledged only.

        A refresh follows it, which the caller does not wait for.
        """
        messages.build_post(fields)
        await self._enqueue(_Kind.RAW, dict(fields))

    async def refresh(self) -> None:
        """Ask for zone info; merged with a refresh already waiting."""
        await self._enqueue(_Kind.REFRESH, {})

    async def _enqueue(self, kind: _Kind, fields: dict[str, str]) -> None:
        if self._stopped:
            raise CommandError(CommandFailure.STOPPED, "Client stopped")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._timings.command_deadline
        item = self._mergeable(kind, fields)
        if item is not None:
            item.fields.update(fields)
            item.deadline = max(item.deadline, deadline)
        else:
            item = _Item(kind, fields, deadline, loop.create_future())
            item.future.add_done_callback(_retrieve)
            self._waiting.append(item)
            self._wakeup.set()
        if kind is _Kind.POST:
            self._update_pending()

        # Not asyncio.shield: that logs the item's error when it comes after
        # this caller gave up. `wait` leaves the item running for the rest.
        await asyncio.wait([item.future], timeout=deadline - loop.time())
        if not item.future.done():
            raise CommandError(
                CommandFailure.TIMEOUT,
                f"Not confirmed within {self._timings.command_deadline}s",
            )
        item.future.result()

    def _refresh_next(self) -> None:
        """Put a refresh first in the queue: one already waiting, else one
        nobody waits for."""
        item = self._mergeable(_Kind.REFRESH, {})
        if item is not None:
            self._waiting.remove(item)
        else:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + self._timings.command_deadline
            item = _Item(_Kind.REFRESH, {}, deadline, loop.create_future())
            item.future.add_done_callback(_retrieve)
        self._waiting.appendleft(item)
        self._wakeup.set()

    def _mergeable(self, kind: _Kind, fields: Mapping[str, str]) -> _Item | None:
        if kind is _Kind.POST:
            # The last waiting post, unless a raw command came after it;
            # never when either turns the system off, nor a type switch
            # into a post with settings for the old type.
            last = next(
                (i for i in reversed(self._waiting) if i.kind is not _Kind.REFRESH),
                None,
            )
            if (
                last is None
                or last.kind is not _Kind.POST
                or _turns_off(last.fields)
                or _turns_off(fields)
            ):
                return None
            type_ = self._type_queued()
            if not _switches_type(fields, type_):
                return None if _old_mode_setting(last.fields, fields, type_) else last
            if not _OLD_TYPE_FIELDS.isdisjoint(last.fields):
                return None
            if "mode" in last.fields:
                # A waiting switch is replaced, with the mode it names.
                replaced = "mode" in fields and _switches_type(
                    last.fields, self._type_queued(before=last)
                )
                return last if replaced else None
            return last
        if kind is _Kind.REFRESH:
            return next((i for i in self._waiting if i.kind is _Kind.REFRESH), None)
        return None

    def _reported_type(self) -> str | None:
        zone_info = self._zone_info()
        return zone_info.field("type") if zone_info is not None else None

    def _type_queued(self, before: _Item | None = None) -> str | None:
        """The type in effect once the command in flight and every waiting
        one (those ahead of `before`, if given) apply: the last type they
        set, else the unit's."""
        type_ = self._reported_type()
        for item in (self._current, *self._waiting):
            if item is not None and item is before:
                break
            if item is not None and "type" in item.fields:
                type_ = item.fields["type"]
        return type_

    def modes_queued(self) -> dict[str, str]:
        """The mode each type gets from the command in flight and the
        waiting ones, fan only aside."""
        modes: dict[str, str] = {}
        type_ = self._reported_type()
        for item in (self._current, *self._waiting):
            if item is None or item.kind is not _Kind.POST:
                continue
            type_ = item.fields.get("type", type_)
            mode = item.fields.get("mode")
            if "mode" in item.overridden or type_ is None or mode is None:
                continue
            if commands.is_resumable(type_, mode):
                modes[type_] = mode
        return modes

    # Worker

    async def _work(self) -> None:
        while True:
            while not self._waiting:
                self._wakeup.clear()
                await self._wakeup.wait()
            # Idle until now: let the posts sent with this one join it.
            # Callers' deadlines keep counting, and stop() cancels the wait.
            # Not for a post turning the system off: nothing merges with it.
            first = self._waiting[0]
            window = self._timings.merge_window
            if window > 0 and first.kind is _Kind.POST and not _turns_off(first.fields):
                await asyncio.sleep(window)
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
        self._update_pending()

    async def _run(self, item: _Item) -> None:
        loop = asyncio.get_running_loop()
        if loop.time() >= item.deadline:
            raise CommandError(CommandFailure.TIMEOUT, "Expired while queued")
        try:
            async with asyncio.timeout_at(item.deadline):
                if item.kind is _Kind.POST:
                    await self._run_post(item)
                elif item.kind is _Kind.RAW:
                    await self._attempts(item.fields)
                    self._refresh_next()
                else:
                    await self._attempts(None)
        except TimeoutError:
            raise CommandError(
                CommandFailure.TIMEOUT,
                f"Not confirmed within {self._timings.command_deadline}s",
            ) from None

    async def _run_post(self, item: _Item) -> None:
        await self._channel.wait_live()
        current = self._zone_info()
        if current is not None and all(
            commands.same_field(name, current.field(name), value)
            for name, value in item.fields.items()
        ):
            # Nothing to change: sending it would only cost a confirmation.
            _LOGGER.debug("Command changes nothing, not sent: %s", item.fields)
            return
        item.baseline = current

        remaining = dict(item.fields)
        tries = _Tries()
        while remaining:
            await self._channel.wait_live()
            step = self._next_step(item, remaining)
            if step is None:
                return
            if await self._try(step, tries, verify=True):
                remaining = {
                    name: value
                    for name, value in remaining.items()
                    if not commands.same_field(name, step.get(name), value)
                }

    def _next_step(
        self, item: _Item, remaining: dict[str, str]
    ) -> dict[str, str] | None:
        """What to send now, from the latest zone info; None if nothing."""
        # Changed elsewhere on the way: theirs stand.
        remaining = {k: v for k, v in remaining.items() if k not in item.overridden}
        current = self._zone_info()
        if current is not None and all(
            commands.same_field(name, current.field(name), value)
            for name, value in remaining.items()
        ):
            return None
        target = remaining.get("zoneList")
        if (
            current is not None
            and target is not None
            and not _switches_type(remaining, current.field("type"))
        ):
            wanted = {zone for zone in target.split(",") if zone}
            now = set(current.zone_list)
            # Common is always on, in both, so it is no reason to skip the
            # bridge: the zones that swap are the others.
            entering, leaving = wanted - {COMMON_ZONE}, now - {COMMON_ZONE}
            if (
                entering
                and leaving
                and entering.isdisjoint(leaving)
                and _cuts_out(leaving, entering)
            ):
                union = commands.join_zones(wanted | now)
                item.intermediate["zoneList"] = union
                return {**remaining, "zoneList": union}
        return remaining

    async def _attempts(self, fields: dict[str, str] | None) -> None:
        """Send `fields` (or ask for zone info if None) until answered."""
        tries = _Tries()
        while not await self._try(fields, tries, verify=False):
            pass

    async def _try(
        self, fields: dict[str, str] | None, tries: _Tries, *, verify: bool
    ) -> bool:
        """Send `fields` (or ask for zone info if None) once, confirming them
        if `verify`; False if the session ended first, to try on the next.
        """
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
            # The channel is closed by now, so the next try waits for the
            # next session rather than spinning.
            if error.sent or acked:
                tries.used += 1
                _LOGGER.debug("Attempt %s not confirmed: %s", tries.used, error)
                if tries.used >= self._timings.command_attempts:
                    raise CommandError(
                        CommandFailure.TIMEOUT,
                        f"Not confirmed after {tries.used} attempts: {error}",
                    ) from None
            else:
                # Nothing went out, so no attempt is used.
                _LOGGER.debug("Not sent (%s); waiting for the next session", error)
            return False
        if verify and fields is not None and reported is not None:
            # A live session has reported zone info since its handshake.
            assert baseline is not None
            self._confirm(fields, baseline, reported)
        return True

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

    def _update_pending(self) -> None:
        pending: dict[str, str] = {}
        for item in (self._current, *self._waiting):
            if item is None or item.kind is not _Kind.POST:
                continue
            type_now = pending.get("type") or self._reported_type()
            if _switches_type(item.fields, type_now):
                # An earlier mode and set point were for the old type and
                # are unknown until the unit reports. So are the new type's
                # zones, but the old ones stay shown, so a zone change is
                # built from the zones the user sees.
                for name in _old_type_fields(pending, item.fields):
                    del pending[name]
            pending.update(
                (name, value)
                for name, value in item.fields.items()
                if name not in item.overridden
            )
        if pending != self._pending:
            self._pending = MappingProxyType(pending) if pending else _EMPTY
            self._on_pending(self._pending)
