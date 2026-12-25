"""Decode and classify MyClimate XML messages."""

import logging

from .const import MAX_MESSAGE_SIZE

_LOGGER = logging.getLogger(__name__)


class MessageFramer:
    """Split the device's TCP byte stream into complete XML documents."""

    _START = b"<myclimate"
    _END = b"</myclimate>"
    _WHITESPACE = b" \t\r\n"

    def __init__(self, max_size: int = MAX_MESSAGE_SIZE) -> None:
        self._max_size = max_size
        self._buffer = bytearray()

    def feed(self, data: bytes) -> list[bytes]:
        """Add received bytes and return every message now complete, in order."""
        self._buffer.extend(data)
        found: list[bytes] = []
        buffer = self._buffer

        while buffer:
            whitespace = len(buffer) - len(buffer.lstrip(self._WHITESPACE))
            if whitespace:
                del buffer[:whitespace]
                if not buffer:
                    break

            start = buffer.find(self._START)
            if start == -1:
                if len(buffer) > self._max_size:
                    _LOGGER.warning(
                        "Discarding %s bytes without a MyClimate XML start tag",
                        len(buffer),
                    )
                    buffer.clear()
                break

            if start:
                prefix = bytes(buffer[:start])
                _LOGGER.warning(
                    "Discarding %s bytes before a MyClimate XML message: "
                    "repr=%r hex=%s",
                    start,
                    prefix,
                    prefix.hex(" "),
                )
                del buffer[:start]

            end = buffer.find(self._END)
            if end == -1:
                if len(buffer) > self._max_size:
                    _LOGGER.warning(
                        "Discarding oversized incomplete MyClimate XML message"
                    )
                    buffer.clear()
                break

            # A message cut short is followed by the next one's start tag.
            last = buffer.rfind(self._START, 0, end)
            if last > 0:
                _LOGGER.warning(
                    "Discarding %s bytes of an incomplete MyClimate XML message",
                    last,
                )
                del buffer[:last]
                end -= last

            end += len(self._END)
            found.append(bytes(buffer[:end]))
            del buffer[:end]

        return found
