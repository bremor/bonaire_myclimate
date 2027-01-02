"""MyClimate device protocol: no Home Assistant imports allowed here."""

from .client import MyClimateClient, MyClimateState
from .discovery import DiscoveryTarget
from .errors import (
    CommandError,
    CommandFailure,
    InvalidCommandError,
    InvalidCommandReason,
    MyClimateError,
)
from .models import ApplianceType, Installation, ZoneInfo
from .timings import Timings

__all__ = [
    "ApplianceType",
    "CommandError",
    "CommandFailure",
    "DiscoveryTarget",
    "Installation",
    "InvalidCommandError",
    "InvalidCommandReason",
    "MyClimateClient",
    "MyClimateError",
    "MyClimateState",
    "Timings",
    "ZoneInfo",
]
