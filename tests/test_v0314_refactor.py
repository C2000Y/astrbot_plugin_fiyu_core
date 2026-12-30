"""Offline characterization of the state, balance and background task boundaries."""
from __future__ import annotations

import asyncio
import time
import unittest
from collections import deque
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch

from astrbot_plugin_fiyu_core.core.billing import fingerprint, legacy_account
from astrbot_plugin_fiyu_core.core.engine import Engine, Pending, SessionState, TurnControl
from astrbot_plugin_fiyu_core.core.util import now, stamp
from test_core import FakeHost, LOGGER, add_message, metadata
from test_v039 import account


class SessionTests(unittest.TestCase):
    def test_scope_defaults_and_independent_containers(self):
        first, second = SessionState(), SessionState()
        self.assertEqual((first.last_reply, first.attention_until, first.energy), (0, 0, 0.65))
        self.assertIsNone(first.worker)
        self.assertIsNone(first.turn)
        self.assertIsNone(first.last_vision_observation)
        for name, limit in (
            ("pending", None), ("images", 50), ("media", 12), ("web_links", 40),
            ("replies", None), ("unsolicited", None),
        ):
            queue = getattr(first, name)
            self.assertIsInstance(queue, deque)
            self.assertEqual(queue.maxlen, limit)
            queue.append(object())
            self.assertFalse(getattr(second, name))
        for name in ("media_clarifications", "media_cancelled_before"):
            getattr(first, name)["one"] = 1
            self.assertEqual(getattr(second, name), {})
        first.traffic.record(1, "alice")
        self.assertFalse(second.traffic.messages)

    def test_turn_and_message_factories_are_independent(self):
        one, two = TurnControl("alice", 1), TurnControl("bob", 2)
        one.event.set()
        self.assertFalse(two.event.is_set())
        self.assertEqual((two.replan_depth, two.action, two.web_turn), (0, "", None))
        a, b = Pending(None, {}, {}, {}), Pending(None, {}, {}, {})
        a.cooldown.append("one")
        a.vision.files["image"] = "one"
        self.assertEqual(b.cooldown, [])
        self.assertEqual(b.vision.files, {})
        self.assertIsNone(b.trace)
        self.assertEqual((b.denied, b.scene, b.detail, b.replan_depth, b.replan_parent),
                         ("", "", "", 0, 0))


class EngineCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.host = FakeHost()
        self.engine = Engine(self.root, self.host, LOGGER)
        self.addAsyncCleanup(self.engine.stop)

    def configure(self, *accounts):
        cfg = self.engine.config.snapshot()
        cfg["access"].update(mode="active", allowed_groups=["g1"])
        cfg["dota"]["enabled"] = False
        cfg["billing"]["accounts"] = list(accounts)
        self.engine.config.save(cfg, self.engine.config.revision())
        return self.engine.config.snapshot()

    async def capture_loops(self):
        # Drive a real startup without allowing a background coroutine to run early.
        loops = {}

        def capture(coro, label):
            self.addCleanup(coro.close)
            loops[label] = coro

        with patch.object(self.engine, "spawn", side_effect=capture) as spawn:
            await self.engine.start()
        self.assertEqual([c.args[1] for c in spawn.call_args_list],
                         ["maintenance", "learning", "external", "sticker_collection"])
        return loops


class BalanceTests(EngineCase):
    async def test_interval_force_expiry_and_fingerprint(self):
        engine = self.engine
        cfg = self.configure(account(interval_minutes=5), account("second", interval_minutes=10))
        self.host.balance_account = AsyncMock(return_value={"amount": 10, "currency": "USD"})
        start = now()
        with patch("time.time", return_value=start) as clock:
            self.assertTrue(engine.balance_due(cfg))
            self.assertEqual((await engine.check_balance(force=False))["checked"], 2)
            clock.return_value = start + 299
            self.assertFalse(engine.balance_due(cfg))
            self.assertEqual((await engine.check_balance(force=False))["checked"], 0)
            clock.return_value = start + 300
            self.assertTrue(engine.balance_due(cfg))
            self.assertEqual((await engine.check_balance(force=False))["state"], "正常")
            self.assertEqual(self.host.balance_account.await_count, 3)
            self.assertEqual((await engine.check_balance())["checked"], 2)
            clock.return_value += 600
            self.assertEqual(engine.billing_rows(cfg)[0]["state"], "正常")
            clock.return_value += 1
            self.assertEqual(engine.billing_rows(cfg)[0]["state"], "过期")
            cfg["billing"]["accounts"][0]["provider"] = "another"
            self.assertEqual(engine.billing_rows(cfg)[0]["state"], "未检查")

    async def test_low_cooldown_restart_and_recovery(self):
        meta = metadata()
        cfg = self.configure(account(target_umo=meta["umo"], mention_id="alice", remind_hours=1))
        add_message(self.engine.store, meta, "alice", "fixture", "balance-1")
        low = {"amount": 2, "currency": "USD"}
        high = {"amount": 5, "currency": "USD"}
        self.host.balance_account = AsyncMock(side_effect=[low, low, low, high, low])
        start = now()
        with patch("time.time", return_value=start) as clock:
            await self.engine.check_balance()
            self.assertEqual(self.host.notify_calls,
                             [(meta["umo"], "alpha 的余额只剩 2.00 USD，记得检查额度哦。", "alice")])
            restored = Engine(self.root, self.host, LOGGER)
            self.addAsyncCleanup(restored.stop)
            with patch.object(restored, "spawn", side_effect=lambda coro, label: coro.close()):
                await restored.start()
            self.assertFalse(restored.balance_due(cfg))
            self.assertEqual(restored.billing_rows(cfg)[0]["amount"], 2)
            clock.return_value += 3599
            await restored.check_balance()
            self.assertEqual(len(self.host.notify_calls), 1)
            clock.return_value += 1
            await restored.check_balance()
            self.assertEqual(len(self.host.notify_calls), 2)
            self.assertEqual((await restored.check_balance())["state"], "正常")
            self.assertEqual(restored.store.get_kv("balance_last_alert:alpha"), 0)
            await restored.check_balance()
            self.assertEqual(len(self.host.notify_calls), 3)
        self.assertEqual(self.host.calls, [])

    async def test_legacy_restore_and_read_only_account_test(self):
        engine = self.engine
        budget = engine.config.snapshot()["budget"]
        budget.update(balance_enabled=True, balance_provider="fixture", balance_currency="CNY")
        legacy = legacy_account(budget)
        cfg = self.configure(legacy)
        prior = {"amount": 3, "currency": "CNY", "checked_at": stamp()}
        engine.store.set_kv("balance_status", prior)
        engine.store.set_kv("billing_status_v1", [])
        await self.capture_loops()
        row = engine.billing_rows(cfg)[0]
        self.assertEqual((row["state"], row["fingerprint"], row["attempted_ts"]),
                         ("过期", fingerprint(legacy), 0))
        value = await engine.test_balance_account(legacy)
        self.assertEqual(value, {"amount": 2.1, "currency": "CNY", "available": True})
        self.assertEqual(engine.store.get_kv("balance_status"), prior)
        self.assertEqual(engine.store.get_kv("billing_status_v1"), [])
        self.assertTrue(engine.balance_due(cfg))
        await engine.check_balance(force=False)
        self.assertEqual(engine.store.get_kv("balance_status")["amount"], 2.1)
        self.assertEqual(self.host.notify_calls, [])

    async def test_concurrent_check_cancel_and_changed_account(self):
        engine = self.engine
        self.configure(account())
        entered, release = asyncio.Event(), asyncio.Event()

        async def query(_):
            entered.set()
            await release.wait()
            return {"amount": 1, "currency": "USD"}

        self.host.balance_account = AsyncMock(side_effect=query)
        task = asyncio.create_task(engine.check_balance(force=False))
        await asyncio.wait_for(entered.wait(), 3)
        self.assertTrue(engine.balance_lock.locked())
        self.assertEqual(await engine.check_balance(), {"state": "检查中"})
        self.host.balance_account.assert_awaited_once()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(engine.balance_lock.locked())
        entered.clear()
        task = asyncio.create_task(engine.check_balance())
        await asyncio.wait_for(entered.wait(), 3)
        self.configure({**account(), "provider": "changed"})
        release.set()
        self.assertEqual((await task)["checked"], 0)
        self.assertIsNone(engine.store.get_kv("billing_status_v1"))

    async def test_notification_requires_permission_and_failure_is_isolated(self):
        meta = metadata(group="outside")
        add_message(self.engine.store, meta, "alice", "fixture", "balance-2")
        self.configure(account(target_umo=meta["umo"]))
        self.host.balance_account = AsyncMock(return_value={"amount": 9, "currency": "USD",
                                                           "available": False})
        self.host.notify = AsyncMock(side_effect=RuntimeError)
        self.assertEqual((await self.engine.check_balance())["state"], "余额低")
        self.host.notify.assert_not_awaited()
        add_message(self.engine.store, metadata(), "alice", "fixture", "balance-3")
        self.configure(account(target_umo=metadata()["umo"]))
        self.assertEqual((await self.engine.check_balance())["state"], "余额低")
        self.host.notify.assert_awaited_once()
        self.assertIsNone(self.engine.store.get_kv("balance_last_alert:alpha"))


class MaintenanceTests(EngineCase):
    async def test_cleanup_retains_busy_scopes_and_recent_material(self):
        engine = self.engine
        cfg = self.configure()
        old_log = engine.log.path / "fiyu-2000-01-01.jsonl"
        old_log.touch()
        engine.history.directory.mkdir(exist_ok=True)
        orphan = engine.history.directory / "orphan.jpg"
        orphan.touch()
        add_message(engine.store, metadata(), "alice", "fixture", "expired", ts=1)
        recent = SessionState(last_seen=now())
        for queue in (recent.images, recent.media):
            queue.extend([SimpleNamespace(timestamp=1), SimpleNamespace(timestamp=now())])
        engine.states.update(idle=SessionState(), recent=recent, job=SessionState(),
                             working=SessionState(worker=asyncio.current_task()),
                             queued=SessionState(pending=deque([object()])))
        engine.media_jobs.has_scope = lambda scope: scope == "job"
        engine.private_rate.update(old=[time.monotonic() - 61], new=[time.monotonic()], empty=[])
        with patch.object(engine.stickers.library, "cleanup") as cleanup:
            result = await engine.maintain()
            cleanup.assert_called_once_with(cfg)
        self.assertEqual((result["logs_removed"], result["raw_removed"]), (1, 1))
        self.assertFalse(orphan.exists())
        self.assertFalse(old_log.exists())
        self.assertEqual(set(engine.states), {"recent", "job", "working", "queued"})
        self.assertEqual((len(recent.images), len(recent.media)), (1, 1))
        self.assertEqual(list(engine.private_rate), ["new"])

    async def test_maintenance_contention_and_cancel_release(self):
        engine = self.engine
        entered = asyncio.Event()

        async def blocked(*args):
            entered.set()
            await asyncio.Event().wait()

        with patch.object(engine.store, "call", side_effect=blocked) as store:
            task = asyncio.create_task(engine.maintain())
            await asyncio.wait_for(entered.wait(), 3)
            self.assertEqual(await engine.maintain(), {"state": "已经正在维护"})
            store.assert_awaited_once()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertIn("logs_removed", await engine.maintain())

    async def test_start_stop_and_action_cancellation(self):
        engine = self.engine
        await engine.start()
        tasks = set(engine.tasks)
        self.assertCountEqual([task.get_name() for task in tasks], [
            "fiyu:maintenance", "fiyu:learning", "fiyu:external", "fiyu:sticker_collection",
        ])
        engine.states["one"] = SessionState()
        engine.conversation_media.cache["one"] = object()
        self.assertTrue(engine.start_action("maintenance"))
        self.assertFalse(engine.start_action("maintenance"))
        await engine.stop()
        self.assertTrue(all(task.cancelled() for task in tasks))
        self.assertEqual(engine.actions["maintenance"]["state"], "cancelled")
        self.assertFalse(engine.tasks or engine.states or engine.conversation_media.cache)
        self.assertFalse(engine.running)

    async def test_maintenance_retry_then_normal_period(self):
        engine = self.engine
        engine.maintain = AsyncMock(side_effect=[RuntimeError(), {}, {}])
        loops = await self.capture_loops()
        ticks = iter([30, 30, 899, 1])

        async def advance(seconds):
            self.assertEqual(seconds, 30)
            delta = next(ticks, None)
            if delta is None:
                raise asyncio.CancelledError
            clock.return_value += delta

        with patch("time.time", return_value=now()) as clock, patch("asyncio.sleep", advance):
            with self.assertRaises(asyncio.CancelledError):
                await loops["maintenance"]
        self.assertEqual(engine.maintain.await_count, 3)

    async def test_learning_periods_independent_switches_and_exception_isolation(self):
        engine = self.engine
        cfg = self.configure()
        cfg["learning"]["enabled"] = False
        cfg["memory"]["profile_auto_enabled"] = True
        engine.memory.learn_once = AsyncMock(side_effect=[RuntimeError(), None, None, None, None, None])
        engine.memory.embed_once = AsyncMock()
        engine.cognition.organize_once = AsyncMock()
        loops = await self.capture_loops()
        ticks = iter([12, 90, 91])

        async def advance(seconds):
            self.assertEqual(seconds, 12)
            delta = next(ticks, None)
            if delta is None:
                raise asyncio.CancelledError
            clock.return_value += delta
            if delta == 90:
                cfg["learning"]["enabled"] = True

        with patch.object(engine.config, "snapshot", return_value=cfg), \
                patch("time.time", return_value=now()) as clock, patch("asyncio.sleep", advance):
            with self.assertRaises(asyncio.CancelledError):
                await loops["learning"]
        self.assertEqual(engine.memory.learn_once.await_args_list,
                         [call(cfg), call(cfg), call(cfg), call(cfg, module="style"),
                          call(cfg), call(cfg, module="style")])
        self.assertEqual(engine.memory.embed_once.await_count, 2)
        self.assertEqual(engine.cognition.organize_once.await_count, 2)

    async def test_external_active_idle_and_busy_gates(self):
        engine = self.engine
        cfg = self.configure(account())
        cfg["research"].update(enabled=True, daily_topics=1, start_hour=0)
        cfg["tools"]["web_enabled"] = True
        cfg["web"]["quota_refresh_minutes"] = 10
        engine.start_action = Mock()
        engine.web.refresh = AsyncMock()

        def spawn(coro, label):
            coro.close()
            self.assertEqual(label, "web_quota")

        async def advance(seconds):
            self.assertEqual(seconds, 45)
            if not engine.states:
                engine.states["queued"] = SessionState(pending=deque([object()]))
            elif cfg["access"]["mode"] == "active":
                cfg["access"]["mode"] = "observe"
            else:
                raise asyncio.CancelledError

        with patch.object(engine, "spawn", side_effect=spawn) as scheduled:
            loops = await self.capture_loops()
            with patch.object(engine.config, "snapshot", return_value=cfg), patch("asyncio.sleep", advance):
                with self.assertRaises(asyncio.CancelledError):
                    await loops["external"]
        self.assertEqual(engine.start_action.call_args_list, [
            call("research_once", automatic=True), call("balance_check", automatic=True),
            call("balance_check", automatic=True),
        ])
        scheduled.assert_called_once()
        self.assertIsNone(engine._dota)

    async def test_external_dota_order_and_failure_recovery(self):
        engine = self.engine
        cfg = self.configure(account())
        cfg["dota"].update(enabled=True, auto_sync=True, sync_hour=0,
                           knowledge_auto_sync=True, sample_enabled=True)
        cfg["tools"]["web_enabled"] = False
        engine.start_action = Mock()
        engine._dota = SimpleNamespace(
            quota=SimpleNamespace(shutdown=AsyncMock()),
            last_sync_attempt=0,
            auto_sync_due=AsyncMock(side_effect=[RuntimeError(), True]),
            knowledge=SimpleNamespace(next_attempt=0, lock=asyncio.Lock()),
            public_samples=SimpleNamespace(due=lambda: True),
        )
        loops = await self.capture_loops()
        start = now()

        async def advance(seconds):
            self.assertEqual(seconds, 45)
            if clock.return_value > start:
                raise asyncio.CancelledError
            clock.return_value += 901

        with patch.object(engine.config, "snapshot", return_value=cfg), \
                patch("time.time", return_value=start) as clock, patch("asyncio.sleep", advance):
            with self.assertRaises(asyncio.CancelledError):
                await loops["external"]
        self.assertEqual(engine._dota.last_sync_attempt, start + 901)
        self.assertEqual(engine.start_action.call_args_list, [
            call(name, automatic=True) for name in
            ("dota_sync", "dota_knowledge", "dota_public_collect", "balance_check")
        ])
