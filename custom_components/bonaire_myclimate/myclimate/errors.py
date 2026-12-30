"""Exceptions raised by the MyClimate protocol package."""


class MyClimateError(Exception):
    """Base class for MyClimate errors."""


class NotConnectedError(MyClimateError):
    """There is no open connection to the device."""
