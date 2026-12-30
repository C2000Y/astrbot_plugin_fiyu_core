"""Drive real staging operations with a local synthetic package and event barriers."""
import asyncio
import hashlib
import io
import threading
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import Mock, patch

from astrbot_plugin_fiyu_core.core import dependencies as deps
from astrbot_plugin_fiyu_core.core.config import ConfigStore
from astrbot_plugin_fiyu_core.core.engine import Engine
from test_v034_media import FakeResponse, FakeSession


class InstallCancellation(IsolatedAsyncioTestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        cfg = ConfigStore(root)
        self.manager = deps.DependencyManager(root, cfg, Mock())
        self.manager.root.mkdir()
        self.engine = SimpleNamespace(config=cfg, running=True, tasks=set(), states={}, _dota=None,
                                      conversation_media=Mock(), log=Mock())
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as z:
            for name in deps.TOOLS:
                z.writestr(f"{deps.PACKAGE}/bin/{name}.exe", b"MZfixture")
        self.package = data.getvalue()
        self.proof = self.manager.root / (deps.PACKAGE + ".zip")
        self.enterContext(patch.object(deps, "SHA256", hashlib.sha256(self.package).hexdigest()))
        self.session = self.enterContext(patch.object(deps.aiohttp, "ClientSession",
                                                      return_value=FakeSession(FakeResponse([self.package]))))
        self.enterContext(patch.object(deps, "windows_install_supported", return_value=True))

    async def cancel_at(self, operation, *, shutdown=False, last=False, repeat=False):
        loop = asyncio.get_running_loop()
        entered, finished = asyncio.Event(), asyncio.Event()
        release = threading.Event()
        original = getattr(deps, operation)
        order = []
        before = asyncio.all_tasks()

        def worker(*args):
            result = original(*args)
            if last and args[0].stem != deps.TOOLS[-1]:
                return result
            loop.call_soon_threadsafe(entered.set)
            try:
                if not release.wait(10):
                    raise TimeoutError("test barrier not released")
                order.append("worker")
                return result
            finally:
                loop.call_soon_threadsafe(finished.set)

        cleanup = deps.TemporaryDirectory.cleanup

        def record_cleanup(temp):
            order.append("cleanup")
            return cleanup(temp)

        with patch.object(deps, operation, worker), patch.object(deps.TemporaryDirectory, "cleanup", record_cleanup):
            task = Engine.spawn(self.engine, self.manager.install(), "media_dependency")
            stopper = None
            try:
                await asyncio.wait_for(entered.wait(), 10)
                if shutdown:
                    stopper = asyncio.create_task(Engine.stop(self.engine))
                else:
                    task.cancel()
                # FIFO callbacks acknowledge delivery, without elapsed-time polling.
                for n in range(2):
                    checkpoint = asyncio.Event()
                    loop.call_soon(checkpoint.set)
                    await checkpoint.wait()
                    if repeat and n == 0:
                        task.cancel()
                pending = not task.done() and bool(list(self.manager.root.glob(".ffmpeg-install-*")))
            finally:
                release.set()
            await asyncio.wait_for(finished.wait(), 10)
            if stopper:
                await stopper
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual(order, ["worker", "cleanup"])
            self.assertTrue(pending)
            self.assertEqual(self.manager.state, "cancelled")
            self.manager.log.emit.assert_not_called()
            self.assertFalse(self.manager.managed.exists())
            self.assertFalse(list(self.manager.root.glob(".ffmpeg-install-*")))
            self.assertFalse(self.engine.tasks)
            self.assertFalse(asyncio.all_tasks() - before)

    async def test_archive_check(self):
        await self.cancel_at("archive_pins")
        self.assertFalse(self.proof.exists())

    async def test_extraction_repeated_cancel(self):
        await self.cancel_at("unpack_verified", repeat=True)
        self.assertFalse(self.proof.exists())

    async def test_binary_digest(self):
        await self.cancel_at("binary_digest")
        self.assertFalse(self.proof.exists())

    async def test_last_digest_before_publish(self):
        await self.cancel_at("binary_digest", last=True)
        self.assertFalse(self.proof.exists())

    async def test_shutdown_preserves_existing_archive(self):
        self.proof.write_bytes(self.package)
        await self.cancel_at("binary_digest", shutdown=True)
        self.assertEqual(self.proof.read_bytes(), self.package)

    async def test_destination_conflict_preserves_install(self):
        self.manager.managed.mkdir()
        old = self.manager.managed / "ffmpeg.exe"
        old.write_bytes(b"original")
        await self.manager.install()
        self.assertEqual(self.manager.state, "failed")
        self.assertEqual(old.read_bytes(), b"original")
        self.assertFalse(self.proof.exists())
        self.assertFalse(list(self.manager.root.glob(".ffmpeg-install-*")))

    async def test_publish_boundary_cancels_before_link(self):
        entered = asyncio.Event()
        resume = asyncio.Event()

        async def checkpoint(delay):
            self.assertEqual(delay, 0)
            entered.set()
            await resume.wait()

        with patch.object(deps.asyncio, "sleep", checkpoint):
            task = asyncio.create_task(self.manager.install())
            try:
                await asyncio.wait_for(entered.wait(), 10)
                task.cancel()
            finally:
                resume.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(self.manager.state, "cancelled")
        self.assertFalse(self.proof.exists())
        self.assertFalse(self.manager.managed.exists())
        self.assertFalse(list(self.manager.root.iterdir()))

    async def test_publish_error_removes_only_own_proof(self):
        with patch.object(Path, "rename", side_effect=PermissionError):
            await self.manager.install()
        self.assertEqual(self.manager.state, "failed")
        self.assertFalse(list(self.manager.root.iterdir()))

    def start_install(self, spawn=None):
        def schedule(coro, label):
            return Engine.spawn(self.engine, coro, label)

        return self.manager.start(spawn or schedule, current={"status": "idle", "source": "system"})

    def assert_not_started(self):
        self.assertFalse(self.engine.tasks)
        self.session.assert_not_called()
        self.manager.log.emit.assert_not_called()
        self.assertFalse(list(self.manager.root.glob(".ffmpeg-install-*")))
        self.assertFalse(self.manager.managed.exists())
        self.assertEqual(self.manager.downloaded, 0)
        self.assertEqual(self.manager.state, "cancelled")
        self.assertEqual(self.manager.message, "安装已停止")

    async def test_cancel_before_first_step_twice(self):
        self.proof.write_bytes(self.package)
        self.assertEqual(self.start_install()["status"], "downloading")
        task, = self.engine.tasks
        task.cancel()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.proof.read_bytes(), self.package)
        self.assert_not_started()

    async def test_stop_before_first_step_then_restart_same_manager(self):
        self.assertEqual(self.start_install()["status"], "downloading")
        first, = self.engine.tasks
        await Engine.stop(self.engine)
        await Engine.stop(self.engine)
        self.assertTrue(first.cancelled())
        self.assert_not_started()
        self.engine.running = True
        self.assertEqual(self.start_install()["status"], "downloading")
        second, = self.engine.tasks
        self.assertIsNot(second, first)
        await second
        self.assertEqual(self.manager.state, "ready")
        self.assertFalse(self.engine.tasks)
        self.session.assert_called_once()
        self.assertEqual(self.proof.read_bytes(), self.package)
        original = {p.name: p.read_bytes() for p in self.manager.managed.iterdir()}
        self.assertFalse(list(self.manager.root.glob(".ffmpeg-install-*")))
        ready = self.manager.status()
        self.assertEqual(self.manager.start(Mock(side_effect=AssertionError), current=ready), ready)
        self.assertEqual({p.name: p.read_bytes() for p in self.manager.managed.iterdir()}, original)

    async def test_successor_before_previous_completion_callback(self):
        # Registered before the manager callback. FIFO ordering guarantees
        # the successor claims ownership while the old completion is queued.
        observed = []

        def handoff(_):
            observed.append(self.start_install()["status"])
            observed.extend(self.engine.tasks)

        def schedule(coro, label):
            task = Engine.spawn(self.engine, coro, label)
            task.add_done_callback(handoff)
            return task

        self.start_install(schedule)
        first, = self.engine.tasks
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        self.assertEqual(len(observed), 2)
        status, successor = observed
        self.assertEqual(status, "downloading")
        self.assertEqual(self.manager.state, "downloading")
        self.assertEqual(self.engine.tasks, {successor})
        successor.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await successor
        self.assert_not_started()

    async def test_duplicate_start_and_validation_failure(self):
        self.session.return_value = FakeSession(FakeResponse([b"wrong digest"]))
        self.assertEqual(self.start_install()["status"], "downloading")
        first, = self.engine.tasks
        current = {"status": "downloading", "source": "system"}
        self.assertEqual(self.manager.start(Mock(side_effect=AssertionError), current=current), current)
        self.assertEqual(self.engine.tasks, {first})
        await first
        self.assertFalse(self.engine.tasks)
        self.assertEqual(self.manager.state, "failed")
        self.assertIn("SHA-256", self.manager.message)
        self.manager.log.emit.assert_called_once()
        self.assertFalse(list(self.manager.root.iterdir()))

    async def test_cancel_after_download_starts(self):
        entered = asyncio.Event()
        release = asyncio.Event()

        async def chunks(_):
            entered.set()
            await release.wait()
            yield self.package

        self.session.return_value.get.return_value.iter_chunked = chunks
        self.start_install()
        task, = self.engine.tasks
        await asyncio.wait_for(entered.wait(), 10)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.manager.state, "cancelled")
        self.assertFalse(self.engine.tasks)
        self.assertFalse(list(self.manager.root.iterdir()))
        self.manager.log.emit.assert_not_called()

    async def test_spawn_refused_or_raises(self):
        self.engine.running = False
        self.assertEqual(self.start_install()["status"], "failed")
        rejected = []

        def broken(coro, _):
            rejected.append(coro)
            raise RuntimeError("fixture")

        with self.assertRaisesRegex(RuntimeError, "fixture"):
            self.start_install(broken)
        self.assertIsNone(rejected[0].cr_frame)
        self.assertEqual(self.manager.state, "failed")
        self.assertFalse(self.engine.tasks)
        self.session.assert_not_called()
        self.assertFalse(list(self.manager.root.iterdir()))
