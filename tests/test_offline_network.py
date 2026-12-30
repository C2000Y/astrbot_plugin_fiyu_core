"""Lifecycle of shared requests, including the last cancelled waiter."""
import asyncio
import io
import socket
import threading
from contextlib import redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, patch

from offline.sitecustomize import NetworkGuard, guard_proactor

from astrbot_plugin_fiyu_core.core.engine import Engine
from test_core import FakeHost, LOGGER


class IsolationTests(TestCase):
    def test_external_targets_are_recorded_before_transport(self):
        class Transport:
            def connect(self, conn, address):
                return address

            def sendto(self, conn, buf, flags, addr):
                return addr

        guard = NetworkGuard()
        guard_proactor(Transport, guard)
        transport = Transport()
        self.assertEqual(transport.connect(None, ("::1", 80)), ("::1", 80))
        self.assertEqual(transport.sendto(None, b"", addr=("127.0.0.1", 80)), ("127.0.0.1", 80))
        log = io.StringIO()
        with redirect_stderr(log):
            with self.assertRaises(socket.gaierror):
                guard.audit("socket.getaddrinfo", ("blocked.invalid",))
            with self.assertRaises(socket.gaierror):
                transport.connect(None, ("192.0.2.1", 443))
            with self.assertRaises(socket.gaierror):
                transport.sendto(None, b"", addr=("2001:db8::1", 80))
        self.assertEqual(guard.counts["blocked"], 3)
        self.assertIn("blocked.invalid", log.getvalue())
        self.assertIn("test_external_targets", log.getvalue())


class ShutdownTests(IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        engine = Engine(Path(tmp.name), FakeHost(), LOGGER)
        self.addAsyncCleanup(engine.stop)
        self.engine = engine
        self.cfg = engine.config.snapshot()["dota"]

    async def test_stop_waits_for_reservation_thread(self):
        engine = self.engine
        quota = engine.dota.quota
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        release = threading.Event()
        order = []
        reserve = quota.reserve

        def worker(*args):
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(5):
                raise TimeoutError("reservation barrier")
            reserve(*args)
            order.append("closed")

        request = AsyncMock()
        engine.running = True
        with patch.object(quota, "reserve", worker):
            waiter = engine.spawn(quota.fetch("blocked", self.cfg, request))
            try:
                await asyncio.wait_for(entered.wait(), 5)
                waiter.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await waiter
                shared = quota.inflight["blocked"]
                shared.add_done_callback(lambda _: order.append("finished"))
                stop = asyncio.create_task(engine.stop())
                checkpoint = asyncio.Event()
                loop.call_soon(checkpoint.set)
                await checkpoint.wait()
                self.assertFalse(shared.done())
            finally:
                release.set()
            await stop
        self.assertEqual(order, ["closed", "finished"])
        request.assert_not_awaited()
        self.assertFalse(quota.inflight)
        self.assertEqual(quota.status(self.cfg)["windows"]["hour"]["used"], 1)

    async def test_stop_owns_shielded_quota_request(self):
        engine, cfg = self.engine, self.cfg
        quota = engine.dota.quota
        entered = asyncio.Event()
        closed = asyncio.Event()

        async def request():
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                closed.set()

        engine.running = True
        first = engine.spawn(quota.fetch("same", cfg, request))
        await asyncio.wait_for(entered.wait(), 5)
        shared = quota.inflight["same"]
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        self.assertFalse(shared.done())
        await engine.stop()
        self.assertTrue(closed.is_set())
        self.assertTrue(shared.cancelled())
        self.assertFalse(quota.inflight)
        self.assertEqual(quota.status(cfg)["windows"]["hour"]["used"], 1)
        await engine.stop()
