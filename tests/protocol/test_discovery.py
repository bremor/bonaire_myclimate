"""Tests for UDP discovery."""

import asyncio
import socket
import unittest
from unittest.mock import patch

from myclimate import messages
from myclimate.discovery import DiscoveryTarget, local_ip_for, send_discovery


class _Receiver(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.received: asyncio.Queue[tuple[bytes, tuple]] = asyncio.Queue()

    def datagram_received(self, data, addr) -> None:
        self.received.put_nowait((data, addr))


class TestSendDiscovery(unittest.IsolatedAsyncioTestCase):
    async def test_discovery_sends_to_target(self):
        loop = asyncio.get_running_loop()
        transport, receiver = await loop.create_datagram_endpoint(
            _Receiver, local_addr=("127.0.0.1", 0)
        )
        try:
            port = transport.get_extra_info("sockname")[1]
            target = DiscoveryTarget("127.0.0.1", "127.0.0.1", port)
            for _ in range(2):
                await send_discovery(target)
                data, addr = await asyncio.wait_for(receiver.received.get(), 2.0)
                self.assertEqual(data, messages.build_discovery("127.0.0.1"))
                self.assertEqual(addr[0], "127.0.0.1")
        finally:
            transport.close()

    async def test_failure_raises_oserror(self):
        target = DiscoveryTarget("192.0.2.1", "127.0.0.1", 9)  # not a local address
        with self.assertRaises(OSError):
            await send_discovery(target)

    def test_target_defaults_to_discovery_port(self):
        self.assertEqual(DiscoveryTarget("a", "b").port, 10001)


class TestLocalIp(unittest.TestCase):
    def test_is_the_address_the_unit_is_reached_from(self):
        self.assertEqual(local_ip_for("127.0.0.1"), "127.0.0.1")

    def test_sends_nothing(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as unit:
            unit.bind(("127.0.0.1", 0))
            unit.settimeout(0.1)
            with patch("myclimate.discovery.PORT_DISCOVERY", unit.getsockname()[1]):
                local_ip_for("127.0.0.1")
            with self.assertRaises(TimeoutError):
                unit.recvfrom(1024)

    def test_no_route_raises_oserror(self):
        with patch("myclimate.discovery.socket.socket") as factory:
            sock = factory.return_value.__enter__.return_value
            sock.connect.side_effect = OSError("Network is unreachable")
            with self.assertRaises(OSError):
                local_ip_for("192.0.2.50")
