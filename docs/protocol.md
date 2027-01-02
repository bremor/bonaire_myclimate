# MyClimate protocol

What is known about the Bonaire MyClimate unit's local protocol. It comes
from captures of one heat/cool unit with two zones and one wall controller
(firmware 1.2.3), and from upstream issues and pull requests.
Evaporative details come from issues #30 and #43 and PR #42. Open questions
are listed under [Unknowns](#unknowns).

## Messages

Every message is one XML document with root `<myclimate>`, sent on a
single line with no length prefix. A read may hold part of a message or
several, so the stream is split on `<myclimate` … `</myclimate>`. The
examples below are indented for reading.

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
(issues #14, #30).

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

## Fields and values

| Field | Values |
| --- | --- |
| `system` | `on`, `off` |
| `type` | `heat`, `cool`, `evap`; kept while off or in fan mode |
| `zoneList` | the active zones, e.g. `1`, `2`, `1,2` |
| `mode` | see below |
| `setPoint` | °C, or an evap level; absent in modes without one |
| `fanSpeed` | `1`–`8`; absent in modes without one |
| `roomTemp` | °C, once per zone, all equal with one wall controller; also `Common` where the system has it |

| Type | Mode | `setPoint` | `fanSpeed` |
| --- | --- | --- | --- |
| heat | `thermo`, `econ`, `boost` | °C | – |
| heat, cool | `program` (the wall controller's schedule) | °C: the schedule's, or a wall override (still `program` while the wall shows "Override") | – |
| cool | `thermo` | °C | – |
| heat, cool | `fan` | – | `1`–`8` |
| evap | `thermo` | level `1`–`8` | – |
| evap | `manual`, `fan` | – | `1`–`8` |
| evap | `boost` | – | `8` |

## Unknowns

- Whether evap `thermo`'s `setPoint` is a level rather than °C (PR #42).
