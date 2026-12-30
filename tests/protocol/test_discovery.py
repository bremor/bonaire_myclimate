"""Tests for UDP discovery."""

import asyncio
import unittest

from myclimate import messages
from myclimate.discovery import DiscoveryTarget, send_discovery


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
