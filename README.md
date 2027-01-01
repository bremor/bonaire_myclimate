# Bonaire MyClimate

[![hacs][hacsbadge]][hacs]

A Home Assistant integration for the Wi-Fi module of Bonaire heating and
cooling systems. It talks to the module over your local network; the Bonaire
cloud is not used.

It is a reverse engineered implementation and is in no way associated with
Bonaire. It comes with no guarantees or warranty. Use at your own risk. The
protocol as far as it is known is in [docs/protocol.md](docs/protocol.md).

## What it does

- One climate entity for the whole system: on/off, heat, cool and fan only,
  the target temperature, the zones, the unit's own modes such as `econ`, and
  the fan speed.
- One switch per zone, named after the zones on the unit.
- Whether Home Assistant can reach the unit.
- Only the modes your unit has, detected from its installation.
- Changes made at the wall controller show up within seconds.

Tested on a heat and cool unit with two zones (firmware 1.2.3). Evaporative
cooling is supported from user reports but has not been tried on hardware.

## Requirements

- Home Assistant 2024.4.1 or newer, set to Celsius.
- The Bonaire Wi-Fi module on the same network as Home Assistant; one unit
  per network.
- **The unit allows one local client at a time.** Home Assistant takes it,
  so close any other app connected to the unit.

## Installation

- **HACS:** search for "Bonaire MyClimate", download it and restart Home
  Assistant.
- **By hand:** copy `custom_components/bonaire_myclimate` into your
  `custom_components` directory and restart Home Assistant.

## Setup

**Settings > Devices & services > Add integration** and search for "Bonaire
MyClimate".

The form asks for one thing:

- **IP address**: leave it empty to find the unit automatically, by a
  broadcast on Home Assistant's networks. Give the unit's address if
  automatic finding fails, which happens when the unit's Wi-Fi misses
  broadcasts or the unit is on another subnet or VLAN. Then Home Assistant
  looks only at that address, so give the unit a fixed address in your
  router.

Home Assistant then looks for the unit and waits up to 30 seconds for it.
If no unit answers, the form says so; check the points under
[Setup finds no unit](#setup-finds-no-unit) and submit again.

To change the address later, or go back to automatic, select
**Reconfigure** on the integration. Home Assistant keeps the new setting
only if the unit answers with it. Reconfigure needs Home Assistant 2024.6
or later; on an older release, delete the integration and add it again.

## Entities

- `climate.bonaire_myclimate`: the whole system. Besides the temperature it
  has three lists. They have their own labels in Home Assistant, but
  automations know them as the preset, swing and fan mode:

  | Label | In automations | Values |
  | --- | --- | --- |
  | Zones | `preset_mode` | The combinations of your zones, such as `1,2` |
  | Operation | `swing_mode` | Heating: `econ`, `thermo`, `boost`. Cooling: `thermo`. Evaporative: `manual`, `boost`, `thermo` |
  | Level | `fan_mode` | `1` to `8` |

  "Level" is the comfort level in evaporative `thermo`, and otherwise the
  fan speed. A list the mode does not have is hidden, and nothing is
  selected while the system is off.
- `switch.bonaire_myclimate_zone_<n>`: one per zone, named after the zone
  on the unit. A zone renamed on the unit shows after a reload. An
  appliance with a single zone has no switch, unless `Common` is listed
  beside it. `Common` is the whole system rather than a zone: it is always
  on and has no switch, so the other zones can all be off. A switch is
  unavailable while the appliance in use does not serve its zone, or once
  the zone is gone from the unit; delete it then if you no longer need it.
- `binary_sensor.bonaire_myclimate_connectivity`: on while Home Assistant
  can reach the unit (diagnostic). It stays available when everything
  else is not, so it is the one to use in an alert. A session that is lost
  and restored within seconds does not turn it off: it goes off when
  reconnecting has failed three times in a row, which is also when the
  other entities become unavailable.

The entity IDs are fixed and do not depend on the unit's serial, so a
replaced Wi-Fi module just works.

## Services

### `bonaire_myclimate.set_climate`

Turns the system on in the mode you give, from any state, as one change.
Settings left out stay as the unit last had them for that system.

```yaml
action: bonaire_myclimate.set_climate
data:
  system: heat
  mode: thermo
  temperature: 21
  zones: ["2"]
```

| `system` | `mode` | Can also set |
| --- | --- | --- |
| `heat` | `econ`, `thermo`, `boost` | `temperature` |
| `cool` (refrigerated) | `thermo` | `temperature` |
| `evap` (evaporative) | `manual` | `fan_speed` |
| `evap` | `boost` | |
| `evap` | `thermo` | `level` |
| any | `fan` | `fan_speed` |

`temperature` is in whole degrees Celsius, `fan_speed` and `level` go from
1 to 8, and `zones` works in every mode, as for `set_zones`. Each system
keeps its own zones, so these are only for the one you name.

### `bonaire_myclimate.set_zones`

Turns on exactly the given zones and turns the others off, as one change.
Use it to change zones from an automation or script: the switches show only
the new zones throughout, and when every new zone is higher-numbered than
every old one, Home Assistant turns the old and new zones on together for a
moment so the fan does not cut out.

```yaml
action: bonaire_myclimate.set_zones
data:
  zones: ["2"]
```

`Common` is not given: it is always on, so `zones: []` turns every other
zone off. On a system without `Common`, at least one zone must stay on.

Heating and cooling each keep their own zones, and `set_zones` changes those
of the one in use. To switch and change zones together, use `set_climate`.

### `bonaire_myclimate.send_raw_command`

Sends fields to the unit exactly as given, for settings Home Assistant does
not offer. It bypasses every check, so a command the unit ignores is not
reported. The unit's state is read straight afterwards, so the entities
show what the unit did.

```yaml
action: bonaire_myclimate.send_raw_command
data:
  raw_command:
    system: "on"
    zoneList: "1,2"
```

## Use cases

- Warm the house before you get up, or cool it before you get home.
- Turn the system off when everyone has left.
- Heat or cool only the rooms in use, by switching zones from a schedule.
- Get told when Home Assistant loses the unit, instead of finding out when
  the house is cold.

## Examples

Turn the heating on at 6:30 on weekdays:

```yaml
automation:
  - alias: "Heat before getting up"
    triggers:
      - trigger: time
        at: "06:30:00"
    conditions:
      - condition: time
        weekday: [mon, tue, wed, thu, fri]
    actions:
      - action: climate.set_temperature
        target:
          entity_id: climate.bonaire_myclimate
        data:
          hvac_mode: heat
          temperature: 21
```

Turn the system off when everyone has left:

```yaml
automation:
  - alias: "Off when the house is empty"
    triggers:
      - trigger: numeric_state
        entity_id: zone.home
        below: 1
    actions:
      - action: climate.turn_off
        target:
          entity_id: climate.bonaire_myclimate
```

Get a notification when the unit cannot be reached for ten minutes:

```yaml
automation:
  - alias: "Bonaire unreachable"
    triggers:
      - trigger: state
        entity_id: binary_sensor.bonaire_myclimate_connectivity
        to: "off"
        for: "00:10:00"
    actions:
      - action: notify.notify
        data:
          message: "Home Assistant cannot reach the Bonaire unit."
```

## Data updates

The unit reports its state by itself, so changes made at the wall
controller show within seconds; Home Assistant does not poll. When the
unit has been quiet for 30 seconds, Home Assistant asks it for its state
to check the connection. Each command is confirmed against the unit's
next report. If the unit cannot be reached, Home Assistant tries again
every 10 seconds at first, slowing to once a minute.

## Known limitations

- Only one app can be connected to the unit at a time, so no other app can
  control the unit locally while Home Assistant is connected.
- Celsius only, and one unit per network.
- Turning the system off and on several times in quick succession sends
  each change in turn, so the unit can take a few seconds to settle.
- A zone renamed on the unit shows its new name after a reload.
- Evaporative cooling has not been tested on hardware.

## Removing the integration

1. Go to **Settings > Devices & services > Bonaire MyClimate**, open the
   menu and select **Delete**.
2. If you installed it through HACS, remove it there too; otherwise delete
   `custom_components/bonaire_myclimate`. Restart Home Assistant.

Nothing on the unit needs undoing: once Home Assistant lets go of the
connection, other apps can connect again.

## Using "Simple Thermostat"

The [Simple Thermostat](https://github.com/nervetattoo/simple-thermostat)
card works well with the climate entity. This example has a button for each
combination of zones:

![image](https://user-images.githubusercontent.com/34525505/123367525-6c73dd80-d5bd-11eb-8efb-229a32e3e9aa.png)

```yaml
type: custom:simple-thermostat
entity: climate.bonaire_myclimate
header: false
layout:
  step: row
  mode:
    headings: false
hide:
  state: true
decimals: '0'
step_size: '1'
control:
  _headings: false
  hvac:
    cool:
      name: Cool
    fan_only:
      name: Fan Only
    heat:
      name: Heat
    'off':
      name: 'Off'
  preset:
    '1':
      name: Downstairs
    '2':
      name: Upstairs
    _hide_when_off: true
    1,2:
      name: Everywhere
```

## Upgrading from 1.4

Automations, scripts and scenes may need changing.

**The unit's own modes are now the swing mode**, which Home Assistant shows
as "Operation", instead of the fan mode:

| | In 1.4 | Now |
| --- | --- | --- |
| Heating | Fan mode `econ`, `thermo` or `boost` | Swing mode `econ`, `thermo` or `boost` |
| Refrigerated cooling | Fan mode `thermo` | Swing mode `thermo` |
| Evaporative cooling | Fan mode `1` to `7` | Swing mode `manual`, then fan mode `1` to `8` |
| Evaporative cooling | Fan mode `8` | Swing mode `boost` |

Evaporative fan mode `0` is gone. Zones and **Fan only** are set as before.

**Zones and the temperature cannot be set while the system is off.** This
now gives an error, which stops an automation. Turn the system on first, or
do it all in one step:

```yaml
action: bonaire_myclimate.set_climate
data:
  system: heat
  mode: econ
  temperature: 21
  zones: ["1", "2"]
```

**Save your scenes again**, including those saved while the system was off.

## Troubleshooting

### Setup finds no unit

The unit connects back to Home Assistant, so Home Assistant must be able to
**send UDP to port 10001** (to find the unit: a broadcast, or the unit's
address if you gave one) and **receive TCP connections on port 10003** (the
unit's connection). Firewalls and VLANs between the two must allow this,
and in Docker Home Assistant needs host networking. Broadcasts do not cross
subnets: if the unit is on another one, give its IP address. Also check
that no other app is connected to the unit.

### "Bonaire MyClimate cannot reach the unit"

This notice appears under **Settings > Repairs** once the unit has not
answered for about five minutes. Close any other app connected to the
unit; if that does not help, switch the unit off at the wall for a few
seconds to restart its Wi-Fi module. If you gave the unit's IP address,
check it has not changed, and change it with **Reconfigure** if it has. The
notice clears by itself once the connection has held for about 30 seconds.

### "Bonaire MyClimate cannot use TCP port 10003"

Something else on the host, such as another integration, uses the port
the unit connects back to. Stop it; the notice clears within 30 seconds.

### Reporting a problem

Attach a debug log. Add this to `configuration.yaml`, restart Home
Assistant, and repeat the problem. The log shows each message to and from
the unit, with its serial number and addresses hidden.

```yaml
logger:
  default: warn
  logs:
    custom_components.bonaire_myclimate: debug
```

<a href="https://www.buymeacoffee.com/bremor" target="_blank"><img src="https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png" alt="Buy Me A Coffee" height=40px width=144px></a>

[hacs]: https://hacs.xyz
[hacsbadge]: https://img.shields.io/badge/HACS-Default-orange.svg?style=for-the-badge
