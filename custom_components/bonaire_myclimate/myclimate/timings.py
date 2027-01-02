"""How long the client waits for the unit, and how often it retries."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Timings:
    """Timeouts and intervals, in seconds; tests scale these down."""

    discovery_timeout: float = 10.0
    response_timeout: float = 5.0
    # The unit sometimes ignores a request on a working session, so ask
    # this many times before treating the session as lost. A command is
    # sent once per session.
    zone_info_attempts: int = 3
    # The unit usually acknowledges a post within about a second.
    command_ack_timeout: float = 3.0
    # Tries of a command that went out but got no answer (each ends its
    # session); one that could not be sent does not count.
    command_attempts: int = 3
    command_deadline: float = 30.0
    # A command reaching an idle queue waits this long, so the ones sent
    # with it (a scene, an automation) go out with it as one post.
    merge_window: float = 0.2
    # A live session with no request for this long gets a zone info
    # request: the unit stops serving a session left idle for about 4
    # minutes (see docs/protocol.md).
    keepalive_interval: float = 30.0
    # A session must last this long before the failures before it are
    # forgotten; one lost sooner counts as a failed reconnect.
    stable_after: float = 30.0
    # (failing for at least, then attempts start at most this often):
    # every discovery timeout for the first 2 minutes, then every 30 s,
    # then every 60 s.
    reconnect_intervals: tuple[tuple[float, float], ...] = (
        (120.0, 30.0),
        (300.0, 60.0),
    )
    # The unit closes the connection about 2.4 s after a delete; a stop
    # that waits for it waits at most this long.
    quiet_period: float = 3.0

    def reconnect_interval(self, failing_for: float) -> float:
        """How far apart attempts start once reconnecting has failed this long.

        At least `discovery_timeout`, so an attempt that fails at once
        cannot spin.
        """
        interval = 0.0
        for after, every in self.reconnect_intervals:
            if failing_for >= after:
                interval = every
        return max(interval, self.discovery_timeout)
