"""Constants for the Bonaire MyClimate integration."""

from typing import Final

DOMAIN: Final = "bonaire_myclimate"

NAME: Final = "Bonaire MyClimate"
MANUFACTURER: Final = "Bonaire"
MODEL: Final = "MyClimate"

# The device identifier and the climate unique ID, fixed so the IDs never
# change with the unit; the other unique IDs add a suffix to it.
BASE_ID: Final = "Bonaire MyClimate"

# How long the config flow's connection test waits for the unit, in seconds.
CONNECT_TIMEOUT: Final = 30.0

# The Repairs issue shown while the unit cannot be reached.
ISSUE_POWER_CYCLE: Final = "power_cycle_module"

# The Repairs issue while port 10003 is taken, and the retry interval (s).
ISSUE_PORT_IN_USE: Final = "port_in_use"
PORT_RETRY_INTERVAL: Final = 30.0

# Raised once, for an entry made before the climate controls changed.
ISSUE_CONTROLS: Final = "controls_changed"
UPGRADING_URL: Final = "https://github.com/bremor/bonaire_myclimate#upgrading-from-14"

SERVICE_SEND_RAW: Final = "send_raw_command"
SERVICE_SET_CLIMATE: Final = "set_climate"
SERVICE_SET_ZONES: Final = "set_zones"
ATTR_SYSTEM: Final = "system"
ATTR_MODE: Final = "mode"
ATTR_TEMPERATURE: Final = "temperature"
ATTR_FAN_SPEED: Final = "fan_speed"
ATTR_LEVEL: Final = "level"
ATTR_RAW_COMMAND: Final = "raw_command"
ATTR_ZONES: Final = "zones"
ATTR_CONFIG_ENTRY_ID: Final = "config_entry_id"
