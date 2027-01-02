"""Decode, classify and build MyClimate XML messages."""

import logging
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from xml.sax.saxutils import escape

from .const import FIELD_NAME_PATTERN, MAX_MESSAGE_SIZE
from .errors import InvalidCommandError, InvalidCommandReason

_LOGGER = logging.getLogger(__name__)

_DISCOVERY_REQUEST = (
    "<myclimate><get>discovery</get><ip>{}</ip>"
    "<platform>android</platform><version>1.0.0</version></myclimate>"
)
INSTALLATION_REQUEST = b"<myclimate><get>installation</get></myclimate>"
ZONE_INFO_REQUEST = b"<myclimate><get>getzoneinfo</get></myclimate>"
DELETE_REQUEST = b"<myclimate><delete>connection</delete></myclimate>"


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


class MessageType(StrEnum):
    """Kinds of message the device sends."""

    DISCOVERY = "discovery"
    INSTALLATION = "installation"
    ZONE_INFO = "zone_info"
    COMMAND_RESULT = "command_result"
    UNKNOWN = "unknown"


def decode(data: bytes) -> ET.Element | None:
    """Parse one XML document; log a warning and return None if malformed.

    Bytes that are not UTF-8 become U+FFFD, so a stray one in a zone name
    does not cost the whole message.
    """
    try:
        return ET.fromstring(data.decode(errors="replace"))
    except ET.ParseError as error:
        _LOGGER.warning("Ignoring malformed MyClimate XML message: %s", error)
        return None


def classify(root: ET.Element) -> MessageType:
    """Work out what kind of message this is."""
    response = root.findtext("response")
    if response == "discovery":
        return MessageType.DISCOVERY
    if response == "installation":
        return MessageType.INSTALLATION
    if response == "getzoneinfo" or root.findtext("post") == "postzoneinfo":
        return MessageType.ZONE_INFO
    if response == "postzoneinfo":
        return MessageType.COMMAND_RESULT
    return MessageType.UNKNOWN


def command_ok(root: ET.Element) -> bool:
    """Return True if a command result reports success."""
    return root.findtext("result") == "ok"


@dataclass(frozen=True)
class DiscoveryReply:
    """The unit's answer to a discovery broadcast."""

    ip: str
    serial: str
    version: str

    @classmethod
    def from_xml(cls, root: ET.Element) -> "DiscoveryReply":
        return cls(
            ip=root.findtext("ip") or "",
            serial=root.findtext("serial") or "",
            version=root.findtext("version") or "",
        )


def build_discovery(local_ip: str) -> bytes:
    """The discovery request, asking the unit to connect back to `local_ip`."""
    return _DISCOVERY_REQUEST.format(local_ip).encode()


def build_post(fields: Mapping[str, str]) -> bytes:
    """Build a postzoneinfo command; keys are checked, values XML-escaped."""
    for key in fields:
        if not FIELD_NAME_PATTERN.fullmatch(key):
            raise InvalidCommandError(
                InvalidCommandReason.INVALID_KEY, f"Invalid field name: {key!r}"
            )
    body = "".join(f"<{key}>{escape(value)}</{key}>" for key, value in fields.items())
    return f"<myclimate><post>postzoneinfo</post>{body}</myclimate>".encode()
