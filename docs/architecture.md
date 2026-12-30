# Architecture

Two layers. The **protocol package**,
`custom_components/bonaire_myclimate/myclimate`, talks to the unit and knows
nothing about Home Assistant: it imports nothing from it, and its tests run
on the standard library alone. The **Home Assistant layer** (the other
modules in `custom_components/bonaire_myclimate`) turns its state into
entities and its methods into services. The wire format and what the unit
does are in [protocol.md](protocol.md).

## Who owns what

| Class or module | Owns |
|---|---|
| `MyClimateClient` | The facade callers use. Builds the pieces below and publishes one immutable `MyClimateState` through a callback. Writes each message to the debug log, the serial and addresses masked. |
| `Session` | The TCP server on port 10003, discovery, the handshake, the keep-alive, and the connection state (`connected`, `reconnect_failures`, `failing_since`). |
| `Channel` | Requests on the live session: one in flight (callers take turns), paired with the next reply of its kind. The session opens it after the handshake and closes it when the session ends; a request with no reply in time ends the session, a zone info request only once asked three times. |
| `CommandQueue` | Which command runs next: merging, the merge window, the zone bridge, verification, deadlines, and the `pending` fields of commands not yet finished. |
| `commands` | Builds and validates the fields of a command (pure functions). |
| `messages`, `models` | Builds requests and parses the unit's messages. |
| `BonaireCoordinator` | The client's state as Home Assistant data (`BonaireData`, with the pending fields applied), and availability after repeated failures. |
| Entities | Show `BonaireData` and build commands through `commands`; they hold no connection state. |

`Session` owns connection state, `CommandQueue` owns command state, and
neither reads the other's: the queue sees the session only through the
channel and the latest zone info.

## Connection life cycle

1. **Discovery.** The session sends a UDP discovery request on port 10001
   to each target the caller gives. The Home Assistant layer gives one per
   network enabled in Home Assistant, to its broadcast address, or, when
   the entry has the unit's address (`host`), only that address, from
   whichever network reaches it: never both.
2. **Connect back.** The unit connects to the TCP server on port 10003. Any
   address is accepted only while discovering; otherwise only the unit's.
3. **Handshake.** The unit's discovery reply, then the installation and the
   zone info. The channel opens and the state is published as connected.
4. **Live.** Pushes and replies update the state; commands go through the
   queue.
5. **Keep-alive.** The unit stops serving a session left without requests
   for about four minutes, and never closes it itself. So once 30 s have
   passed since the last request ended, the session asks for zone info, and
   asks again, up to three times in all, if that gets no reply. A request
   with no reply in time, a reset or a closed connection ends the session
   as lost, and reconnecting starts at once.
6. **Stable.** A session counts as good once it has lasted 30 s, and only
   then are earlier failures forgotten. One lost sooner counts as a failed
   reconnect, so a unit that keeps dropping the session shows as failing.
7. **Backoff.** Each failed attempt counts. Attempts start at most every
   10 s for the first two minutes, then every 30 s, then every 60 s.
   After three failures in a row the entities become unavailable; they
   come back once a session is stable.
8. **Stop.** The session ends with a delete; the unit closes the
   connection a few seconds later. The config flow's connection test waits
   for that close, at most 3 s, so the entry's setup right after finds the
   unit free.

The values are in `Timings`, and the Home Assistant layer's own in the
coordinator's `Thresholds`; tests scale both down.

Setup never waits for the unit or retries. It adds the platforms before
starting the client, so the connectivity sensor starts off and the
logbook, which skips an entity's first state, shows it turning on. The
climate entity and the zone switches are added when the unit first reports
its installation, never before: Home Assistant saves an entity's HVAC
modes and shows them while the entity is not loaded, so one added early
would save only off, and HomeKit Bridge, which reads the list once at its
start, would offer nothing else. A taken port 10003 is retried every 30 s
with a Repairs issue; the coordinator starts and stops the client and owns
that retry, so stopping ends it before the issue is cleared. The
coordinator also sets the device's firmware version and serial.

Reconfigure keeps a new address only if the unit answers with it. The
running entry holds the port and the unit's one session, so the flow
unloads it, tests the address with its own client, as when adding the
unit, writes the address only once that client had a session, and
reloads the entry whatever happened (not while Home Assistant stops).
The data is written once, after the test, so a failure, a cancelled
step, a reload or a restart leaves nothing to undo. The flow waits only
on the client it owns. A second Reconfigure is refused until the first
one's reload has finished, so it never races that reload for the port,
and an entry being set up or unloaded is not tested, as Home Assistant
cannot unload it then.

## Rules not to break

- **One request at a time** on a connection. The unit's replies carry no
  request id, so the channel pairs a reply with the one request in flight.
  A request that gets no reply ends its session, and replies count only on
  their own connection, so no late reply needs to be skipped. The one
  exception is zone info: the unit occasionally ignores a request on a
  session it still serves, so a zone info request is sent up to three
  times first. The unit answers in order, so a late reply to one is an
  answer to the next. That one's own reply may then answer the next zone
  info request, which it serves as well: it is just as current, and a
  post's ack is never taken for zone info.
- **The keep-alive never comes between a command's requests.** It takes its
  turn on the channel like any request, and is due only 30 s after the
  last request ended.
- **Verification happens after the ack.** A command is confirmed by the zone
  info requested after the ack, never by a push, which may carry the state
  from before it. A field still at its old value was not applied; a third
  value means it was changed elsewhere, which counts as done.
- **A lost session is not a failed command.** A command whose session ends
  before its answer, also because it got none, goes out again on the next
  session, within its 30 s deadline. A field changed elsewhere meanwhile is
  left as it is. After three tries that went out unanswered it fails, so a
  command the unit ignores cannot end session after session; a send that
  finds the session down is no try.
- **A raw command is followed by a zone info request**, before anything
  waiting. What it did is not checked, so the next command must be planned
  from the state after it.
- **Commands sent together go out together.** A setting reaching an idle
  queue waits 0.2 s, and one waiting for its turn absorbs newer ones (later
  values win), so a scene or a burst of clicks is one post. Turning the
  system off, a raw command and a refresh never wait. A setting whose
  fields all match the latest zone info is not sent.
- **A context change is never merged with settings meant for the previous
  context.** Nothing merges with turning the system off, in either
  direction: settings meant for while it is on go out while it is on. A
  type switch does not absorb a waiting mode or set point, even one it sets
  as well: those belong to the old type (the unit keeps them per type), so
  they go first. It does replace a waiting switch without a set point: that
  type was never started. Zones are shared by all types, so a zone change
  may merge into a switch, and settings sent after a switch may too.
- **A type switch names the mode to come back to.** The unit would restore
  the type's own last mode, which may be fan only. The client keeps the
  mode each type was last asked for or reported in, fan only aside, and the
  switch sends it; `thermo` (evap: `manual`) if none was seen yet. Leaving
  fan only for the same type sends it too.
- **Zones that swap entirely go through the union first** (both sets on,
  then the new one) when they go from lower-numbered zones to higher ones:
  the direction in which the unit turns the fan off. Zone ids that are not
  numbers always go through the union, to be safe.
- **Pending fields are shown until the command finishes**, so controls do
  not bounce back while it runs. A field changed elsewhere meanwhile stops
  being pending, so a change at the wall is never hidden.
  `ZoneInfo.with_fields` shows them over the reported zone info. During a
  type switch it shows no mode or set point the switch does not set, as
  the new type's own are unknown until the unit reports them, and keeps
  the zones as reported, which hold for every type, so a zone switch acts
  on what is shown. Turning on shows no target temperature until the unit
  reports it, unless one was sent: the set point reported while off is a
  placeholder.
- **The protocol package imports nothing from Home Assistant.**
