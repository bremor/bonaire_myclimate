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
  the target temperature, zones as presets, and heat modes and fan speeds as
  fan modes.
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

**Settings > Devices & services > Add integration**, search for "Bonaire
MyClimate" and submit. Home Assistant then looks for the unit, and
keeps trying until it answers.

## Entities

- `climate.bonaire_myclimate`: the whole system. Its presets are the
  combinations of your zones, such as `1,2`; its fan modes are `econ`,
  `thermo` and `boost` for heat, and otherwise the fan speeds.
- `binary_sensor.bonaire_myclimate_connectivity`: on while Home Assistant
  can reach the unit (diagnostic). It stays available when everything
  else is not, so it is the one to use in an alert. A session that is lost
  and restored within seconds does not turn it off: it goes off when
  reconnecting has failed three times in a row, which is also when the
  other entities become unavailable.

The entity IDs are fixed and do not depend on the unit's serial, so a
replaced Wi-Fi module just works.

## Services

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

## Troubleshooting

### Setup finds no unit

The unit connects back to Home Assistant, so Home Assistant must be able to
**send UDP broadcasts to port 10001** (to find the unit) and **receive TCP
connections on port 10003** (the unit's connection). Firewalls and VLANs
between the two must allow this, and in Docker Home Assistant needs host
networking. Also check that no other app is connected to the unit.

### "Bonaire MyClimate cannot reach the unit"

This notice appears under **Settings > Repairs** once the unit has not
answered for about five minutes. Close any other app connected to the
unit; if that does not help, switch the unit off at the wall for a few
seconds to restart its Wi-Fi module. The notice clears by itself once the
connection has held for about 30 seconds.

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
