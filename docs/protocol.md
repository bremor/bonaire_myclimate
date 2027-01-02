# MyClimate protocol

What is known about the Bonaire MyClimate unit's local protocol. It comes
from captures of one heat/cool unit with two zones and one wall controller
(firmware 1.2.3), and from upstream issues and pull requests.
Evaporative details come from issues #30 and #43 and PR #42. Open questions
are listed under [Unknowns](#unknowns).

Examples use made-up values: serial `000-0000-000001`, unit `192.0.2.34`,
client `192.0.2.30`.

## Transport

The client broadcasts a discovery request to UDP port 10001. The unit
answers by connecting to the client on TCP port 10003, from the address in
its reply; the client never dials the unit. The unit answers each request
on that connection within a couple of seconds.

The reply's `port` (10002) accepts a direct connection only while a
connect-back session is open, and that connection gets no pushes, so it is
no alternative to the connect-back.

## Messages

Every message is one XML document with root `<myclimate>`, sent on a
single line with no length prefix. A read may hold part of a message or
several, so the stream is split on `<myclimate` … `</myclimate>`. The
examples below are indented for reading.

### Discovery

```xml
<myclimate>
  <get>discovery</get>
  <ip>192.0.2.30</ip>
  <platform>android</platform>
  <version>1.0.0</version>
</myclimate>
```

The reply is the first message on the unit's connection:

```xml
<myclimate>
  <response>discovery</response>
  <ip>192.0.2.34</ip>
  <serial>000-0000-000001</serial>
  <version>1.2.3</version>
  <port>10002</port>
  <status>router</status>
</myclimate>
```

### Installation

Request: `<myclimate><get>installation</get></myclimate>`

```xml
<myclimate>
  <response>installation</response>
  <appliance><type>heat</type><zoneList>1,2</zoneList></appliance>
  <appliance><type>cool</type><zoneList>1,2</zoneList></appliance>
  <appliance><type>evap</type><zoneList></zoneList></appliance>
  <zoneName id="1">Living Rooms</zoneName>
  <zoneName id="2">Bedrooms</zoneName>
</myclimate>
```

An appliance is present only if its `zoneList` is not empty: the unit above
has no evap. A system without zones lists the single zone `Common`
(issues #14, #30). `Common` is the system as a whole, not a zone, and
cannot be turned off. It may also be listed beside numbered zones
(`Common,1,2`). The integration makes no switch for it and keeps it in a
posted `zoneList` whenever the unit reports it, so the zone info after a
command matches what was sent.

### Zone info

Request: `<myclimate><get>getzoneinfo</get></myclimate>`

```xml
<myclimate>
  <response>getzoneinfo</response>
  <system>on</system>
  <type>heat</type>
  <zoneList>1,2</zoneList>
  <mode>thermo</mode>
  <setPoint>22</setPoint>
  <roomTemp id="1">21</roomTemp>
  <roomTemp id="2">21</roomTemp>
</myclimate>
```

A push, sent unasked, has the same fields with `<post>postzoneinfo</post>`
in place of `<response>getzoneinfo</response>`. Fields other than `system`
may be absent.

### Command and ack

```xml
<myclimate><post>postzoneinfo</post><setPoint>21</setPoint></myclimate>
```

```xml
<myclimate><response>postzoneinfo</response><result>ok</result></myclimate>
```

Any subset of the zone info fields may be posted. The ack names no post:
messages carry no request id.

### Delete

`<myclimate><delete>connection</delete></myclimate>` ends the session.

## Fields and values

| Field | Values |
| --- | --- |
| `system` | `on`, `off` |
| `type` | `heat`, `cool`, `evap`; kept while off or in fan mode |
| `zoneList` | the active zones, e.g. `1`, `2`, `1,2` |
| `mode` | see below |
| `setPoint` | °C, or an evap level; absent in modes without one |
| `fanSpeed` | `1`–`8`; absent in modes without one |
| `roomTemp` | °C, once per zone, all equal with one wall controller; also `Common` where the system has it, which is the room's reading |

| Type | Mode | `setPoint` | `fanSpeed` |
| --- | --- | --- | --- |
| heat | `thermo`, `econ`, `boost` | °C | – |
| heat, cool | `program` (the wall controller's schedule) | °C: the schedule's, or a wall override (still `program` while the wall shows "Override") | – |
| cool | `thermo` | °C | – |
| heat, cool | `fan` | – | `1`–`8` |
| evap | `thermo` | level `1`–`8` | – |
| evap | `manual`, `fan` | – | `1`–`8` |
| evap | `boost` | – | `8` |

Each type remembers its own mode, set point and zones, restored when
switching back to it. A post that switches type can set them too: they are
then the new type's. Zone changes sent while off are acknowledged but not
applied, and a zone change sent in `program` keeps `program`.

In `program` the unit works as in `thermo`, with the set point changed by
the schedule. With no period of the schedule in effect the wall shows `--`
and `setPoint` was 236.

Changing zones directly from `1` to `2` makes the unit turn the fan off;
going through `1,2` works. From `2` to `1` works directly. The unit
appears to change zones in number order, so going up turns zone 1 off
before zone 2 on, and no zone is on for a moment.

## Session

- Handshake: the unit connects a few seconds after the discovery broadcast,
  sends its discovery reply, then answers `installation` and `getzoneinfo`.
- Pushes: the unit also pushes zone info on its own, even with nothing
  changed. A change made at the wall arrives within seconds.
- Idle limit: a session lives as long as requests keep coming. With none,
  the unit stops pushing after about four minutes and goes silent; it never
  closes the connection, and the next request gets a TCP reset.
- Ignored requests: every hour or two, the unit ignores a `getzoneinfo`
  even though the session is still working. Asking again on the same
  connection can get an answer (seen on an evap unit, PR #48).
- Commands: the unit acknowledges a post within about a second. It answers
  requests in order, so the zone info asked for after an ack shows the
  command; a push may still carry the state from before it.
- An ack is no proof that a field was applied; the zone info after it
  shows what the unit did. For example, a change made at the wall at the
  same moment can win.
- Delete: the unit pushes zone info once more, then closes the connection.

## Unknowns

- What the discovery reply's `status` means.
- Whether a request soon after the pushes stop revives an idle session.
- Why the unit occasionally ignores a request, and whether asking again
  always gets an answer.
- What a result other than `ok` looks like: none has been seen.
- Whether evap `thermo`'s `setPoint` is a level rather than °C (PR #42).
