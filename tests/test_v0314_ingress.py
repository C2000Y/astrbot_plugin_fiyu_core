"""R4-A characterization at the real ingress, SQLite and worker boundaries."""
from __future__ import annotations

import asyncio
import sqlite3
import time
import unittest
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from astrbot_plugin_fiyu_core.core import engine as engine_module
from astrbot_plugin_fiyu_core.core.diagnostics import turn_trace
from astrbot_plugin_fiyu_core.core.engine import Engine, Pending, SessionState, TurnControl
from test_core import FakeHost, LOGGER, event, metadata


class IngressTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.engine = Engine(Path(tmp.name), FakeHost(), LOGGER)
        self.addAsyncCleanup(self.engine.stop)
        self.cfg = self.engine.config.snapshot()
        self.cfg["access"].update(mode="active", allowed_groups=["g1", "g2"],
                                  private_enabled=True, private_open=True)
        self.cfg["decision"].update(merge_wait_seconds=0, merge_max_wait_seconds=0.1,
                                    max_pending_messages=12, max_batch_messages=4)
        self.cfg["persona"]["history_enabled"] = False
        self.engine.config.snapshot = lambda: self.cfg
        self.engine.running = True
        self.engine.log.emit = Mock()
        self.scope = metadata()["scope"]
        self.batches = []
        self.engine._handle_batch = self.capture

    async def capture(self, meta, state, batch, cfg):
        self.batches.append((meta, batch, turn_trace.get().message, asyncio.current_task()))

    @property
    def state(self):
        return self.engine.states[self.scope]

    def consumed(self):
        return [item.row["ext_id"] for _, batch, _, _ in self.batches for item in batch]

    def received(self, scope):
        with self.engine.store.connection() as db:
            return db.execute("SELECT SUM(n) FROM daily_events WHERE scope=? AND kind='received'",
                              (scope,)).fetchone()[0] or 0

    async def drain(self):
        tasks = list(self.engine.tasks)
        if tasks:
            await asyncio.wait_for(asyncio.gather(*tasks), timeout=3)
        await asyncio.sleep(0)  # Let spawn's done callbacks retire completed tasks.
        self.assertFalse(self.engine.tasks)

    async def test_real_concurrent_duplicate_delivery_and_isolated_scopes(self):
        # No worker barrier or artificial arrival delays. Batch boundaries may vary.
        expected = {(location, str(i)) for location in ("g1", "g2") for i in range(8)}
        messages = [event(str(i), "并发消息", uid=f"u{i}", location=location)
                    for i in range(8) for location in ("g1", "g2") for _ in range(2)]
        await asyncio.gather(*(self.engine.on_event(m) for m in messages))
        await self.drain()
        actual = []
        for meta, batch, trace_id, task in self.batches:
            rows = [p.row for p in batch]
            self.assertLessEqual(len(batch), 4)
            self.assertEqual([r["seq"] for r in rows], sorted(r["seq"] for r in rows))
            self.assertEqual((meta["uid"], trace_id), (rows[-1]["uid"], rows[-1]["seq"]))
            self.assertEqual({r["scope"] for r in rows}, {meta["scope"]})
            actual.extend((meta["location"], r["ext_id"]) for r in rows)
        self.assertEqual(Counter(actual), Counter(expected))
        self.assertEqual(len(self.engine.states), 2)
        for scope, state in self.engine.states.items():
            self.assertEqual(len(self.engine.store.context(scope, 32)), 8)
            self.assertEqual(self.received(scope), 8)
            self.assertEqual(len(state.traffic.messages), 8)
            self.assertFalse(state.pending)
            self.assertIsNone(state.worker)

    async def test_duplicate_attachments_keep_source_and_ordinals_once(self):
        self.engine.media.enabled = Mock(return_value=True)
        self.engine.stickers.offer = Mock()
        message = event("media", "", uid="sender")
        message.info.update(images=["pic"], image_senders=["quoted"],
                            media=[("audio", "one"), ("video", "two")],
                            media_components=["Record", "Video"])
        await self.engine.on_event(message)
        await self.engine.on_event(message)
        await self.drain()
        self.assertEqual(self.consumed(), ["media"])
        self.assertEqual(self.received(self.scope), 1)
        pending, = self.batches[0][1]
        self.assertIs(pending.event, message)
        self.assertEqual(pending.row["text"], "[语音] [视频]")
        self.assertEqual(pending.trace.message, pending.row["seq"])
        pic, = self.state.images
        self.assertEqual((pic.sender, pic.source, pic.asset_id), ("sender", "quoted", "img-1-1"))
        self.engine.stickers.offer.assert_called_once()
        self.assertEqual([(m.sender, m.kind, m.asset_id) for m in self.state.media],
                         [("sender", "audio", "aud-1-1"), ("sender", "video", "vid-1-2")])

    async def test_private_admission_precedes_duplicate_check(self):
        self.cfg["access"]["private_requests_per_minute"] = 2
        for ext_id in ("same", "same", "over-limit"):
            await self.engine.on_event(event(ext_id, "私聊", location="alice", kind="private"))
        await self.drain()
        self.assertEqual(self.consumed(), ["same"])
        self.assertEqual([len(q) for q in self.engine.private_rate.values()], [2])
        scope, = self.engine.states
        self.assertEqual(self.received(scope), 1)
        self.assertFalse(self.engine.states[scope].traffic.messages)
        codes = [call.args[1] for call in self.engine.log.emit.call_args_list]
        self.assertLess(codes.index("duplicate_message"), codes.index("private_rate_limit"))

    def hold_worker(self):
        entered, release = asyncio.Event(), asyncio.Event()
        worker = self.engine._worker

        async def hold(meta, state):
            entered.set()
            await release.wait()
            await worker(meta, state)

        self.engine._worker = hold
        return entered, release

    async def test_storage_completion_inverts_enqueue_order_but_not_batch_tail(self):
        stored, resume = asyncio.Event(), asyncio.Event()
        call = self.engine.store.call

        async def delay(method, *args, **kwargs):
            result = await call(method, *args, **kwargs)
            if method == "ingest" and args[1]["ext_id"] == "first":
                stored.set()
                await resume.wait()
            return result

        self.engine.store.call = delay
        entered, release = self.hold_worker()
        first = asyncio.create_task(self.engine.on_event(event("first", "第一条", uid="a")))
        try:
            await asyncio.wait_for(stored.wait(), timeout=3)
            self.assertEqual(self.state.last_arrival, 0)
            await self.engine.on_event(event("second", "第二条", uid="b"))
            await asyncio.wait_for(entered.wait(), timeout=3)
            owner = self.state.worker
            queued = self.state.last_arrival
            before_release = time.monotonic()
            resume.set()
            await first
            self.assertIs(self.state.worker, owner)
            self.assertLessEqual(queued, before_release)
            self.assertGreaterEqual(self.state.last_arrival, before_release)
            self.assertEqual([p.row["seq"] for p in self.state.pending], [2, 1])
        finally:
            resume.set()
            release.set()
            await asyncio.gather(first, return_exceptions=True)
        await self.drain()
        self.assertEqual(self.consumed(), ["first", "second"])
        meta, batch, trace_id, task = self.batches[0]
        self.assertEqual((meta["uid"], trace_id, task), ("b", 2, owner))
        self.assertEqual([p.event.info["uid"] for p in batch], ["a", "b"])
        self.assertEqual(self.received(self.scope), 2)

    async def test_last_batch_reuses_worker_then_exit_allows_replacement(self):
        async def last_step(meta, state, batch, cfg):
            await self.capture(meta, state, batch, cfg)
            if len(self.batches) == 1:
                await self.engine.on_event(event("during", "取批后到达"))

        self.engine._handle_batch = last_step
        await self.engine.on_event(event("first", "第一条"))
        await self.drain()
        self.assertIsNone(self.state.worker)
        await self.engine.on_event(event("after", "退出后到达"))
        await self.drain()
        self.assertEqual(self.consumed(), ["first", "during", "after"])
        workers = [b[-1] for b in self.batches]
        self.assertIs(workers[0], workers[1])
        self.assertIsNot(workers[1], workers[2])

    async def test_full_protected_queue_direct_and_ordinary_compete(self):
        _, release = self.hold_worker()
        for i in range(12):
            await self.engine.on_event(event(str(i), "明确请求", direct=True))
        await asyncio.gather(self.engine.on_event(event("ordinary", "普通消息")),
                             self.engine.on_event(event("direct", "明确请求", direct=True)))
        self.assertEqual(len(self.state.pending), 12)
        self.assertEqual(self.received(self.scope), 14)
        self.assertEqual(len(self.engine.store.context(self.scope, 20)), 14)
        codes = [call.args[1] for call in self.engine.log.emit.call_args_list]
        self.assertEqual(codes.count("queue_full_ordinary"), 1)
        self.assertEqual(codes.count("queue_overflow"), 1)
        release.set()
        await self.drain()
        self.assertEqual(self.consumed(), [str(i) for i in range(1, 12)] + ["direct"])

    async def test_replan_priority_and_ordinary_drop_do_not_reset_timer(self):
        _, release = self.hold_worker()
        for i in range(12):
            await self.engine.on_event(event(str(i), "群内发言", direct=i >= 2))
        self.state.pending[0].replan_depth = 1
        await self.engine.on_event(event("new", "明确请求", direct=True))
        last = self.state.last_arrival
        await self.engine.on_event(event("drop", "只入库"))
        self.assertEqual(self.state.last_arrival, last)
        release.set()
        await self.drain()
        self.assertEqual(self.consumed(), ["0"] + [str(i) for i in range(2, 12)] + ["new"])

    async def test_interrupt_before_queue_preserves_stop_and_replan_semantics(self):
        state = self.engine.states[self.scope] = SessionState(turn=TurnControl("alice", 0))
        _, release = self.hold_worker()
        await self.engine.on_event(event("extra", "补充一下还有这个"))
        self.assertEqual(state.turn.action, "supplement")
        self.assertTrue(state.turn.event.is_set())
        self.assertEqual(state.pending[0].replan_depth, 1)
        last = state.last_arrival
        await self.engine.on_event(event("stop", "停一下"))
        self.assertEqual(state.turn.action, "stop")
        self.assertEqual(state.last_arrival, last)
        self.assertFalse(state.pending)
        self.assertEqual(self.received(self.scope), 2)
        release.set()
        await self.drain()
        self.assertFalse(self.batches)

    async def test_worker_deadlines_and_capacity_with_controlled_clocks(self):
        for attention, count, expected in [(0, 1, [2, 1]), (2000, 1, [4, 2]), (0, 4, [])]:
            with self.subTest(attention=attention, count=count):
                self.cfg["decision"].update(merge_wait_seconds=2, merge_max_wait_seconds=3,
                                            attention_merge_seconds=4, max_batch_messages=4)
                state = SessionState(last_arrival=100, attention_until=attention)
                for seq in reversed(range(1, count + 1)):
                    state.pending.append(Pending(None, dict(seq=seq, uid="alice"), {"umo": "tail"}, {}))
                tick = 100
                sleeps = []

                async def sleep(seconds):
                    nonlocal tick
                    sleeps.append(seconds)
                    if len(sleeps) > 2:
                        raise AssertionError("Worker exceeded the total wait")
                    tick += seconds
                    state.last_arrival = tick

                with patch.object(engine_module, "time", SimpleNamespace(monotonic=lambda: tick)), \
                        patch.object(engine_module, "now", return_value=1000), \
                        patch.object(engine_module, "asyncio", SimpleNamespace(sleep=sleep)):
                    await self.engine._worker(metadata(), state)
                self.assertEqual(sleeps, expected)
                self.assertFalse(state.pending)
                self.assertEqual(self.batches[-1][2], count)
                self.assertEqual(self.batches[-1][0]["umo"], "tail")

    async def test_storage_error_rolls_back_before_redelivery(self):
        message = event("db", "存储边界")
        with patch.object(self.engine.store, "ingest", side_effect=sqlite3.OperationalError("ingest")):
            with self.assertRaisesRegex(sqlite3.OperationalError, "ingest"):
                await self.engine.on_event(message)
        self.assertFalse(self.engine.store.context(self.scope, 5))
        with patch.object(self.engine.store, "_count_event", side_effect=sqlite3.OperationalError("count")):
            with self.assertRaisesRegex(sqlite3.OperationalError, "count"):
                await self.engine.on_event(message)
        self.assertFalse(self.state.traffic.messages)
        self.assertFalse(self.engine.store.context(self.scope, 5))
        self.assertEqual(self.received(self.scope), 0)
        self.assertFalse(self.state.pending)
        self.assertIsNone(self.state.worker)
        await self.engine.on_event(message)
        await self.engine.on_event(message)
        await self.drain()
        self.assertEqual(self.consumed(), ["db"])
        self.assertEqual(self.received(self.scope), 1)
        self.assertEqual(len(self.state.traffic.messages), 1)
        self.assertEqual(len(self.engine.store.context(self.scope, 5)), 1)

    async def test_cancel_before_dequeue_and_stop_do_not_consume_pending(self):
        self.cfg["decision"].update(merge_wait_seconds=2, merge_max_wait_seconds=3)
        started = asyncio.Event()
        sleep = asyncio.sleep

        async def waiting(seconds):
            started.set()
            await sleep(seconds)

        with patch.object(engine_module, "asyncio", SimpleNamespace(sleep=waiting, create_task=asyncio.create_task)):
            await self.engine.on_event(event("cancel", "待处理"))
            await asyncio.wait_for(started.wait(), timeout=3)
            task = self.state.worker
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertTrue(task.cancelled())
        self.assertEqual([p.row["ext_id"] for p in self.state.pending], ["cancel"])
        self.cfg["decision"]["merge_wait_seconds"] = 0
        await self.engine.on_event(event("restart", "后续消息"))
        await self.drain()
        self.assertEqual(self.consumed(), ["cancel", "restart"])
        entered, _ = self.hold_worker()
        await self.engine.on_event(event("stop", "停机前"))
        await asyncio.wait_for(entered.wait(), timeout=3)
        owner = self.state.worker
        await self.engine.stop()
        self.assertTrue(owner.cancelled())
        self.assertFalse(self.engine.states)
        self.assertFalse(self.engine.tasks)
        self.assertEqual(self.consumed(), ["cancel", "restart"])
