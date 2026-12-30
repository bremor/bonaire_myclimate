"""Exceptions raised by the MyClimate protocol package."""

from enum import StrEnum


class CommandFailure(StrEnum):
    """Why a command did not take effect."""

    REJECTED = "rejected"


class InvalidCommandReason(StrEnum):
    """Why a command was refused before anything was sent."""

    INVALID_KEY = "invalid_key"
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


class CommandError(MyClimateError):
    """The device did not accept a command."""

    def __init__(self, reason: CommandFailure, message: str | None = None) -> None:
        super().__init__(message or reason.value)
        self.reason = reason


class InvalidCommandError(MyClimateError, ValueError):
    """The command is not valid; nothing was sent."""

    def __init__(
        self, reason: InvalidCommandReason, message: str | None = None
    ) -> None:
        super().__init__(message or reason.value)
        self.reason = reason
