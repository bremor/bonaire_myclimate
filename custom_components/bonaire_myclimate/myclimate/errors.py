"""Exceptions raised by the MyClimate protocol package."""

from enum import StrEnum


class CommandFailure(StrEnum):
    """Why a command did not take effect."""

    TIMEOUT = "timeout"
    REJECTED = "rejected"
    NOT_APPLIED = "not_applied"
    STOPPED = "stopped"


class InvalidCommandReason(StrEnum):
    """Why a command was refused before anything was sent."""

    INVALID_KEY = "invalid_key"
    LAST_ZONE = "last_zone"
    MODE_UNAVAILABLE = "mode_unavailable"
    OUT_OF_RANGE = "out_of_range"
    SETTING_NOT_IN_MODE = "setting_not_in_mode"
    SYSTEM_OFF = "system_off"
    TEMPERATURE_NEEDS_MODE = "temperature_needs_mode"
    TEMPERATURE_NOT_SETTABLE = "temperature_not_settable"
    UNSUPPORTED = "unsupported"
    ZONE_UNAVAILABLE = "zone_unavailable"


class MyClimateError(Exception):
    """Base class for MyClimate errors."""


class NotConnectedError(MyClimateError):
    """There is no open connection to the device."""


class CommandError(MyClimateError):
    """The device did not accept a command, or did not apply it."""

    def __init__(self, reason: CommandFailure, message: str | None = None) -> None:
        super().__init__(message or reason.value)
        self.reason = reason


class CommandNotAppliedError(CommandError):
    """The unit acknowledged the command but its next report disagreed.

    `fields` maps each field to (value the unit reported, value requested).
    """

    def __init__(self, fields: dict[str, tuple[str | None, str]]) -> None:
        super().__init__(CommandFailure.NOT_APPLIED, f"Not applied: {fields}")
        self.fields = fields


class InvalidCommandError(MyClimateError, ValueError):
    """The command is not valid; nothing was sent."""

    def __init__(
        self, reason: InvalidCommandReason, message: str | None = None
    ) -> None:
        super().__init__(message or reason.value)
        self.reason = reason
