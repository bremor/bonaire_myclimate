"""Tests for the device TCP server over real loopback sockets."""

import asyncio
import contextlib
import socket
import time
import unittest
from unittest.mock import patch

from myclimate import server as server_module
from myclimate.errors import NotConnectedError
from myclimate.server import DeviceServer

from tests.protocol.fakes import until

HOST = "127.0.0.1"
# A host nothing connects from (TEST-NET-1), standing in for "another device".
OTHER_HOST = "192.0.2.1"
DISCOVERY = b"<myclimate><response>discovery</response></myclimate>"
INSTALLATION = b"<myclimate><response>installation</response></myclimate>"
ZONE_INFO = b"<myclimate><response>getzoneinfo</response></myclimate>"


class TestDeviceServer(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.received: list[tuple[int, str]] = []
        self.disconnects: list[int] = []
        self.raw: list[tuple[str, bytes]] = []
        self.server = DeviceServer(
            lambda generation, root: self.received.append(
                (generation, root.findtext("response"))
            ),
            self.disconnects.append,
            host=HOST,
            port=0,
            on_raw=lambda direction, data: self.raw.append((direction, data)),
        )
        await self.server.start()
        self.writers: list[asyncio.StreamWriter] = []

    async def asyncTearDown(self):
        for writer in self.writers:
            writer.close()
        await self.server.stop()
        for writer in self.writers:
            with contextlib.suppress(ConnectionError):
                await writer.wait_closed()

    async def connect(self):
        reader, writer = await asyncio.open_connection(HOST, self.server.port)
        self.writers.append(writer)
        return reader, writer

    async def write(self, writer, data: bytes):
        writer.write(data)
        await writer.drain()

    async def test_stop_aborts_a_connection_that_does_not_close(self):
        _, writer = await self.connect()
        await self.write(writer, DISCOVERY)
        await until(lambda: self.server.connected)
        port = self.server.port
        # Stands in for a peer that never lets the close finish.
        original = asyncio.Server.wait_closed
        aborted = asyncio.Event()

        async def hanging(listener):
            await aborted.wait()
            await original(listener)

        transport = self.server._current.transport
        transport.close = lambda: None
        real_abort = transport.abort

        def abort():
            aborted.set()
            real_abort()

        transport.abort = abort
        with (
            patch.object(server_module, "CLOSE_TIMEOUT", 0.2),
            patch.object(asyncio.Server, "wait_closed", hanging),
        ):
            started = time.monotonic()
            await self.server.stop()
            took = time.monotonic() - started
        self.assertTrue(aborted.is_set())
        self.assertLess(took, 1.5)
        other = DeviceServer(lambda *_: None, lambda _: None, host=HOST, port=port)
        await other.start()
        await other.stop()

    async def test_fragmented_message_delivered_once(self):
        _, writer = await self.connect()

        await self.write(writer, DISCOVERY[:15])
        await self.write(writer, DISCOVERY[15:])
        await self.write(writer, INSTALLATION)
        await until(lambda: len(self.received) == 2)

        self.assertEqual(self.received, [(1, "discovery"), (1, "installation")])
        self.assertTrue(self.server.connected)
        self.assertEqual(self.server.generation, 1)

    async def test_malformed_message_dropped(self):
        _, writer = await self.connect()

        with self.assertLogs("myclimate.messages", "WARNING"):
            await self.write(writer, b"<myclimate><broken></myclimate>")
            await self.write(writer, DISCOVERY)
            await until(lambda: self.received)

        self.assertEqual(self.received, [(1, "discovery")])

    async def test_second_connection_replaces_first(self):
        first_reader, first_writer = await self.connect()
        await self.write(first_writer, DISCOVERY)
        await until(lambda: len(self.received) == 1)

        _, second_writer = await self.connect()
        await self.write(second_writer, DISCOVERY)
        await until(lambda: len(self.received) == 2)

        self.assertEqual(self.server.generation, 2)
        self.assertEqual(self.disconnects, [1])
        self.assertEqual(await asyncio.wait_for(first_reader.read(), 2.0), b"")

        with contextlib.suppress(ConnectionError):
            await self.write(first_writer, INSTALLATION)
        await self.write(second_writer, ZONE_INFO)
        await until(lambda: len(self.received) == 3)

        self.assertEqual(
            self.received, [(1, "discovery"), (2, "discovery"), (2, "getzoneinfo")]
        )
        self.assertEqual(self.disconnects, [1])

    async def test_send_and_peer_disconnect(self):
        reader, writer = await self.connect()
        await self.write(writer, DISCOVERY)
        await until(lambda: self.received)

        self.server.send(b"hello")
        self.assertEqual(await asyncio.wait_for(reader.readexactly(5), 2.0), b"hello")

        writer.close()
        await until(lambda: self.disconnects == [1])
        self.assertFalse(self.server.connected)
        with self.assertRaises(NotConnectedError):
            self.server.send(b"hello")

    async def test_send_without_connection_raises(self):
        with self.assertRaises(NotConnectedError):
            self.server.send(b"hello")

    async def test_close_connection(self):
        reader, writer = await self.connect()
        await self.write(writer, DISCOVERY)
        await until(lambda: self.received)

        self.server.close_connection()

        self.assertFalse(self.server.connected)
        self.assertEqual(self.disconnects, [1])
        self.assertEqual(await asyncio.wait_for(reader.read(), 2.0), b"")
        self.server.close_connection()
        self.assertEqual(self.disconnects, [1])

    async def test_stop_then_start_on_same_port(self):
        _, writer = await self.connect()
        await self.write(writer, DISCOVERY)
        await until(lambda: self.received)
        port = self.server.port

        await self.server.stop()
        await self.server.stop()

        replacement = DeviceServer(
            lambda generation, root: None,
            lambda generation: None,
            host=HOST,
            port=port,
        )
        await replacement.start()
        try:
            self.assertEqual(replacement.port, port)
        finally:
            await replacement.stop()

    async def test_raw_hook_sees_both_directions(self):
        reader, writer = await self.connect()

        await self.write(writer, DISCOVERY)
        await until(lambda: self.received)
        self.server.send(b"hello")
        await asyncio.wait_for(reader.readexactly(5), 2.0)

        self.assertEqual(self.raw, [("in", DISCOVERY), ("out", b"hello")])

    async def test_raw_hook_error_is_logged(self):
        def broken(direction, data):
            raise RuntimeError("boom")

        self.server._on_raw = broken
        _reader, writer = await self.connect()
        with self.assertLogs("myclimate.server", "ERROR"):
            await self.write(writer, DISCOVERY)
            await until(lambda: self.received)

    async def test_peer_rule_rejects_unknown_host(self):
        self.server.set_device_address(OTHER_HOST)
        self.server.allow_any_peer(False)
        with self.assertLogs("myclimate.server", "DEBUG") as logs:
            reader, writer = await self.connect()

            self.assertEqual(await asyncio.wait_for(reader.read(), 2.0), b"")
        with contextlib.suppress(ConnectionError):
            await self.write(writer, DISCOVERY)
        await asyncio.sleep(0.05)

        self.assertEqual(self.received, [])
        self.assertEqual(self.disconnects, [])
        self.assertFalse(self.server.connected)
        self.assertEqual(self.server.generation, 0)
        output = "\n".join(logs.output)
        self.assertIn("Closing connection from an unexpected host", output)
        self.assertNotIn(HOST, output)

    async def test_peer_rejection_leaves_live_connection_alone(self):
        _, writer = await self.connect()
        await self.write(writer, DISCOVERY)
        await until(lambda: self.received)
        self.server.set_device_address(HOST)
        self.server.allow_any_peer(False)
        self.assertEqual(self.server.peer_ip, HOST)

        self.server.set_device_address(OTHER_HOST)
        reader, _ = await self.connect()
        self.assertEqual(await asyncio.wait_for(reader.read(), 2.0), b"")

        self.assertTrue(self.server.connected)
        self.assertEqual(self.server.generation, 1)
        self.assertEqual(self.disconnects, [])

    async def test_peer_rule_accepts_known_host(self):
        self.server.set_device_address(HOST)
        self.server.allow_any_peer(False)
        _, writer = await self.connect()
        await self.write(writer, DISCOVERY)
        await until(lambda: self.received)
        self.assertEqual(self.received, [(1, "discovery")])

    async def test_peer_rule_accepts_while_discovering(self):
        self.server.set_device_address(OTHER_HOST)
        self.server.allow_any_peer(True)
        _, writer = await self.connect()
        await self.write(writer, DISCOVERY)
        await until(lambda: self.received)
        self.assertEqual(self.received, [(1, "discovery")])

    async def test_peer_rule_rejects_all_when_address_unknown(self):
        self.server.allow_any_peer(False)
        reader, _ = await self.connect()
        self.assertEqual(await asyncio.wait_for(reader.read(), 2.0), b"")
        self.assertFalse(self.server.connected)

    async def test_port_in_use_raises(self):
        clash = DeviceServer(
            lambda generation, root: None,
            lambda generation: None,
            host=HOST,
            port=self.server.port,
        )
        with self.assertRaises(OSError):
            await clash.start()


class TestCancelledStart(unittest.IsolatedAsyncioTestCase):
    """A cancelled start must not leave the port bound."""

    def free_port(self) -> int:
        with socket.socket() as probe:
            probe.bind((HOST, 0))
            return probe.getsockname()[1]

    def bound(self, port: int) -> bool:
        with socket.socket() as probe:
            try:
                probe.bind((HOST, port))
            except OSError:
                return True
        return False

    def make_server(self, port: int) -> DeviceServer:
        return DeviceServer(lambda *_: None, lambda _: None, host=HOST, port=port)

    async def cancel_start(self, port: int, *, once_bound: bool) -> None:
        server = self.make_server(port)
        starting = asyncio.ensure_future(server.start())
        await asyncio.sleep(0)
        while once_bound and not self.bound(port):
            self.assertFalse(starting.done())
            await asyncio.sleep(0)
        self.assertFalse(starting.done())
        starting.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await starting
        # As a caller would; it has no listener to close.
        await server.stop()

    async def assert_port_free(self, port: int) -> None:
        await until(lambda: not self.bound(port))
        server = self.make_server(port)
        await server.start()
        await server.stop()

    async def test_cancelled_once_bound_releases_the_port(self):
        port = self.free_port()
        await self.cancel_start(port, once_bound=True)
        await self.assert_port_free(port)

    async def test_cancelled_before_binding_releases_the_port(self):
        port = self.free_port()
        await self.cancel_start(port, once_bound=False)
        await self.assert_port_free(port)

    async def test_cancelled_start_on_a_taken_port_leaves_no_error_behind(self):
        holder = self.make_server(self.free_port())
        await holder.start()
        try:
            # The bind fails after the cancel: nothing may be logged.
            await self.cancel_start(holder.port, once_bound=False)
            with self.assertNoLogs("asyncio", "ERROR"):
                await asyncio.sleep(0.05)
        finally:
            await holder.stop()
