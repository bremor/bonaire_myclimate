"""Exceptions raised by the MyClimate protocol package."""

from enum import StrEnum


class InvalidCommandReason(StrEnum):
    """Why a command was refused before anything was sent."""

    LAST_ZONE = "last_zone"
    OUT_OF_RANGE = "out_of_range"
    SYSTEM_OFF = "system_off"
    TEMPERATURE_NEEDS_MODE = "temperature_needs_mode"
    TEMPERATURE_NOT_SETTABLE = "temperature_not_settable"
    UNSUPPORTED = "unsupported"


class MyClimateError(Exception):
    """Base class for MyClimate errors."""


class NotConnectedError(MyClimateError):
    """There is no open connection to the device."""


class InvalidCommandError(MyClimateError, ValueError):
    """The command is not valid; nothing was sent."""

    def __init__(
        self, reason: InvalidCommandReason, message: str | None = None
    ) -> None:
        super().__init__(message or reason.value)
        self.reason = reason
