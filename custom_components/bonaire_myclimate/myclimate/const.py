"""Constants for the MyClimate protocol."""

import re

PORT_DISCOVERY = 10001
PORT_LOCAL = 10003

BROADCAST_ADDRESS = "255.255.255.255"

MAX_MESSAGE_SIZE = 64 * 1024

IPV4_PATTERN = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
IP_MASK = "**IP**"

FIELD_NAME_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9_]*")

FAN_SPEEDS = tuple("12345678")
