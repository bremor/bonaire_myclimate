"""UDP discovery: a subnet broadcast, or a request sent to the unit itself."""

import asyncio
import socket
from dataclasses import dataclass

from . import messages
from .const import PORT_DISCOVERY


@dataclass(frozen=True)
class DiscoveryTarget:
    """Where to send one discovery request from.

    `local_ip` is the address of the interface to use, announced to the unit
    as the address to connect back to; `address` is where the request goes:
    that subnet's broadcast address, or the unit's own address. Tests point
    `port` at a simulated unit.
    """

    local_ip: str
    address: str
    port: int = PORT_DISCOVERY


def local_ip_for(host: str) -> str:
    """This machine's address on the way to `host`; OSError without a route.

    Connecting a UDP socket only picks the route: nothing is sent.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect((host, PORT_DISCOVERY))
        local_ip: str = sock.getsockname()[0]
    return local_ip


async def send_discovery(target: DiscoveryTarget) -> None:
    """Send one discovery request from a fresh socket; raises OSError.

    The socket is closed after each request, so none is held between
    requests (issue #47).
    """
    loop = asyncio.get_running_loop()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.setblocking(False)
        sock.bind((target.local_ip, 0))
        await loop.sock_sendto(
            sock,
            messages.build_discovery(target.local_ip),
            (target.address, target.port),
        )
