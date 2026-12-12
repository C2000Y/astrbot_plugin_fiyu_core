"""CHAT-09. Fail real SQLite writes, observe the original worker and fake adapter."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import unittest
from contextlib import contextmanager
from unittest.mock import AsyncMock, Mock, patch

import test_v030_media as media
from test_core import event, metadata


class ReceiptTests(unittest.IsolatedAsyncioTestCase):
    save = media.MediaTests.save
    deliver = media.MediaTests.deliver

    async def asyncSetUp(self):
        await media.MediaTests.asyncSetUp(self)
        self.cfg["persona"]["history_enabled"] = True
        self.cfg["reply"]["image_enabled"] = False
        self.cfg["media"]["omni"]["auto_understand"] = False
        self.cfg["media"]["stt"]["auto_transcribe"] = False
        self.cfg["models"]["chat_provider"] = "chat"
        self.save()
        self.scope = metadata()["scope"]
        self.store = self.engine.store
        self.batch = self.engine._handle_batch = AsyncMock(wraps=self.engine._handle_batch)
        self.host.responses.append("收到啦")
        self.archive = self.engine._archive_image = AsyncMock()
        self.offer = self.engine.stickers.offer = Mock()

    @property
    def state(self):
        return self.engine.states[self.scope]

    @contextmanager
    def failing(self, table, when="1", operation="INSERT"):
        # Store opens a new connection per operation, so use a trigger in the private fixture DB.
        with self.store.connection() as db:
            db.execute(f"""CREATE TRIGGER fixture_fault BEFORE {operation} ON {table}
                           WHEN {when} BEGIN SELECT RAISE(ABORT, 'private-fixture-detail'); END""")
        try:
            yield
        finally:
            with self.store.connection() as db:
                db.execute("DROP TRIGGER fixture_fault")

    def assets(self):
        with self.store.connection() as db:
            return {r[0] for r in db.execute("SELECT asset_id FROM chat_assets")}

    def assert_counts(self, received, replies):
        with self.store.connection() as db:
            self.assertEqual(db.execute("PRAGMA quick_check").fetchone()[0], "ok")
            counts = dict(db.execute("SELECT bot, COUNT(*) FROM messages GROUP BY bot"))
            totals = dict(db.execute("SELECT kind, SUM(n) FROM daily_events GROUP BY kind"))
        self.assertEqual(counts.get(0, 0), received)
        self.assertEqual(counts.get(1, 0), replies)
        self.assertEqual(totals.get("received", 0), received)
        self.assertEqual(totals.get("sent_parts", 0), replies)
        self.assertEqual(len(self.state.traffic.messages), received)
        self.assertFalse(self.state.pending)
        self.assertIsNone(self.state.worker)
        self.assertEqual(self.batch.await_count, replies)
        self.assertEqual(len(self.host.calls), replies)
        self.assertEqual(len(self.host.sent), replies)
        if replies:
            self.assertEqual([p.row["ext_id"] for p in self.batch.await_args.args[2]], ["same"])
            self.assertEqual(self.host.sent[0][1], "收到啦")

    def diagnostics(self, code):
        logs = list(self.engine.log.recent)
        self.assertNotIn("private-fixture-detail", json.dumps(logs))
        return [entry for entry in logs if entry["code"] == code]

    async def test_message_and_received_rollback_then_concurrent_redelivery(self):
        msg = event("same", "收到了吗", direct=True)
        msg.info.update(images=["piece"], web_links=["https://example.com/path"])
        self.cfg["tools"]["web_enabled"] = True
        self.save()
        for table, condition in [("messages", "1"), ("daily_events", "NEW.kind='received'")]:
            with self.subTest(table=table), self.failing(table, condition):
                with self.assertRaises(sqlite3.IntegrityError):
                    await self.engine.on_event(msg)
                self.assert_counts(0, 0)
                self.assertIsNone(self.store.person(self.scope, "alice"))
                self.assertFalse(self.state.images)
                self.assertFalse(self.state.web_links)
                self.assertEqual(self.state.last_arrival, 0)
                self.assertFalse(self.assets())
                self.archive.assert_not_called()
        await asyncio.gather(*(self.engine.on_event(msg) for _ in range(12)))
        await self.deliver(msg)
        self.assert_counts(1, 1)
        self.assertEqual(len(self.state.web_links), 1)
        self.assertEqual(self.assets(), {"img-1-1"})
        self.archive.assert_awaited_once()
        self.assertEqual(len(self.diagnostics("ingest_failed")), 2)

    async def test_existing_received_counter_survives_failed_upsert(self):
        self.store.event_count(self.scope, "received", 7)
        msg = event("same", "计数更新测试", direct=True)
        with self.failing("daily_events", "NEW.kind='received'", "UPDATE"):
            with self.assertRaises(sqlite3.IntegrityError):
                await self.engine.on_event(msg)
        self.assertEqual(self.store.totals()["today"]["received"], 7)
        self.assertFalse(self.store.context(self.scope, 5))
        self.assertFalse(self.state.traffic.messages)
        await self.deliver(msg, msg)
        self.assertEqual(self.store.totals()["today"]["received"], 8)
        self.assertEqual((self.batch.await_count, len(self.host.calls), len(self.host.sent)), (1, 1, 1))

    async def failed_index(self, kind, expected_id):
        msg = event("same", "收到了吗", direct=True)
        if kind == "image":
            msg.info.update(images=["pic"], image_senders=["quoted"])
        else:
            msg.info.update(media=[(kind, "piece")])
        with self.failing("chat_assets"):
            await asyncio.gather(*(self.engine.on_event(msg) for _ in range(6)))
            await self.deliver(msg)
            self.assert_counts(1, 1)
        await self.deliver(msg)
        self.assert_counts(1, 1)
        self.assertFalse(self.assets())
        items = [*self.state.images, *self.state.media]
        self.assertEqual([i.asset_id for i in items], [expected_id])
        self.assertEqual(items[0].sender, "alice")
        if kind == "image":
            self.assertEqual(items[0].source, "quoted")
        self.archive.assert_not_called()
        self.offer.assert_not_called()
        self.host.transcribe.assert_not_called()
        self.omni.assert_not_called()
        entry, = self.diagnostics("asset_index_failed")
        self.assertEqual((entry["turn_id"], entry["media_type"], entry["asset_ids"]),
                         (1, kind, [expected_id]))

    async def test_image_index(self):
        await self.failed_index("image", "img-1-1")

    async def test_audio_index(self):
        await self.failed_index("audio", "aud-1-1")

    async def test_video_index(self):
        await self.failed_index("video", "vid-1-1")

    async def test_partial_index_continues_in_original_order(self):
        msg = event("same", "收到了吗", direct=True)
        msg.info.update(images=["first", "second", "third"], media=[("audio", "a"), ("video", "b")])
        with self.failing("chat_assets", "NEW.asset_id IN ('img-1-2','aud-1-1')"):
            await self.deliver(msg)
        await self.deliver(msg)
        self.assert_counts(1, 1)
        self.assertEqual(self.assets(), {"img-1-1", "img-1-3", "vid-1-2"})
        self.assertEqual([pic.ordinal for pic in self.state.images], [0, 1, 2])
        self.assertEqual([i.asset_id for i in self.state.media], ["aud-1-1", "vid-1-2"])
        self.assertEqual([call.args[1].ordinal for call in self.archive.await_args_list], [0, 2])
        self.offer.assert_not_called()
        self.assertEqual(len(self.diagnostics("asset_index_failed")), 2)

    async def test_disabled_media_does_not_gain_access_on_index_failure(self):
        self.cfg["media"]["stt"]["enabled"] = False
        self.cfg["media"]["omni"]["enabled"] = False
        self.save()
        msg = event("same", "收到了吗", direct=True)
        msg.info.update(media=[("audio", "a"), ("video", "b")])
        with self.failing("chat_assets"):
            await self.deliver(msg, msg)
        self.assert_counts(1, 1)
        self.assertFalse(self.state.media)
        self.assertFalse(self.assets())
        self.host.transcribe.assert_not_called()
        self.omni.assert_not_called()

    async def test_transcript_remains_usable_during_persistent_index_failure(self):
        self.cfg["media"]["stt"]["auto_transcribe"] = True
        self.save()
        msg = event("same", "", direct=True)
        msg.info.update(media=[("audio", str(self.path))])
        with self.failing("chat_assets"):
            await self.deliver(msg, msg)
        self.assert_counts(1, 1)
        self.host.transcribe.assert_awaited_once()
        self.assertIn("合成语音测试", json.loads(self.host.calls[0]["prompt"])["target_text"])
        self.assertFalse(self.assets())
        self.assertEqual(sum(r["used"] for r in await self.engine.media.overview()), 1)

    async def test_cancel_index_wait_propagates_without_enqueue(self):
        entered, resume, finished = asyncio.Event(), threading.Event(), asyncio.Event()
        loop = asyncio.get_running_loop()
        original = self.engine.history.index

        def slow_index(*args):
            if args[2] == "image":
                return original(*args)
            loop.call_soon_threadsafe(entered.set)
            try:
                if not resume.wait(5):
                    raise TimeoutError()
                return original(*args)
            finally:
                loop.call_soon_threadsafe(finished.set)

        msg = event("same", "正在接收", direct=True)
        msg.info.update(images=["pic"], media=[("audio", "piece")])
        with patch.object(self.engine.history, "index", slow_index):
            task = asyncio.create_task(self.engine.on_event(msg))
            try:
                await asyncio.wait_for(entered.wait(), 3)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            finally:
                resume.set()
                await asyncio.wait_for(finished.wait(), 3)
        await self.deliver(msg)
        self.assert_counts(1, 0)
        self.assertEqual(self.assets(), {"img-1-1", "aud-1-1"})
        self.assertFalse(self.state.images)
        self.assertFalse(self.state.media)
        self.archive.assert_not_called()
        self.assertFalse(self.diagnostics("asset_index_failed"))

    async def test_link_and_sticker_failures_are_independent(self):
        self.cfg["tools"]["web_enabled"] = True
        self.cfg["persona"]["history_enabled"] = False
        self.save()
        msg = event("same", "收到了吗", direct=True)
        msg.info.update(images=["piece"], web_links=["https://example.com"])
        self.offer.side_effect = RuntimeError("private-fixture-detail")
        with patch("astrbot_plugin_fiyu_core.core.ingress.public_url",
                   side_effect=ValueError("private-fixture-detail")):
            await self.deliver(msg, msg)
        self.assert_counts(1, 1)
        self.assertFalse(self.state.web_links)
        self.assertEqual(len(self.state.images), 1)
        self.offer.assert_called_once()
        self.assertEqual(len(self.diagnostics("link_index_failed")), 1)
        self.assertEqual(len(self.diagnostics("sticker_offer_failed")), 1)

    async def test_failed_image_archive_scheduling_does_not_stop_chat_worker(self):
        msg = event("same", "收到了吗", direct=True)
        msg.info.update(images=["piece"])
        spawn = self.engine.spawn

        def fail_archive(coro, label):
            if label == "archive_image":
                raise RuntimeError("private-fixture-detail")
            return spawn(coro, label)

        with patch.object(self.engine, "spawn", fail_archive):
            await self.deliver(msg, msg)
        self.assert_counts(1, 1)
        self.assertEqual(self.assets(), {"img-1-1"})
        self.archive.assert_not_awaited()
        self.offer.assert_not_called()
        self.assertEqual(len(self.diagnostics("archive_schedule_failed")), 1)

    async def test_diagnostic_failure_does_not_mask_rollback_or_block_admission(self):
        msg = event("same", "收到了吗", direct=True)
        msg.info.update(images=["piece"])
        emit = self.engine.log.emit

        def fail_log(module, code, *args, **fields):
            if code in ("message_received", "ingest_failed", "asset_index_failed", "addressing"):
                raise OSError("private-fixture-detail")
            return emit(module, code, *args, **fields)

        with patch.object(self.engine.log, "emit", fail_log):
            with self.failing("daily_events", "NEW.kind='received'"):
                with self.assertRaises(sqlite3.IntegrityError):
                    await self.engine.on_event(msg)
            self.assert_counts(0, 0)
            with self.failing("chat_assets"):
                await self.deliver(msg, msg)
        self.assert_counts(1, 1)
        self.assertFalse(self.assets())

    async def test_untrusted_private_event_never_attempts_history_or_media(self):
        self.cfg["access"].update(private_enabled=True, private_open=True, private_users=[])
        self.cfg["media"]["stt"].update(auto_transcribe=True, allow_private=True)
        self.cfg["media"]["omni"].update(auto_understand=True, allow_private=True)
        self.save()
        msg = event("same", "收到了吗", kind="private", location="alice")
        msg.info.update(images=["pic"], media=[("audio", "piece"), ("video", "piece")])
        with patch.object(self.engine.history, "index") as index:
            await self.deliver(msg, msg)
        index.assert_not_called()
        self.assertFalse(self.assets())
        self.archive.assert_not_called()
        self.host.transcribe.assert_not_called()
        self.omni.assert_not_called()
        self.assertFalse(self.engine.states[metadata("alice", "private")["scope"]].media)
        self.assertEqual((self.batch.await_count, len(self.host.calls), len(self.host.sent)), (1, 1, 1))

    async def test_caption_write_failure_preserves_transcript_without_repeat_charge(self):
        self.cfg["media"]["stt"]["auto_transcribe"] = True
        self.save()
        msg = event("same", "", direct=True)
        msg.info.update(media=[("audio", str(self.path))])
        with self.failing("chat_assets", "NEW.kind='audio'", "UPDATE"):
            await self.deliver(msg, msg)
        self.assert_counts(1, 1)
        self.host.transcribe.assert_awaited_once()
        self.assertIn("合成语音测试", json.loads(self.host.calls[0]["prompt"])["target_text"])
        with self.store.connection() as db:
            row = db.execute("SELECT status, caption FROM chat_assets").fetchone()
            self.assertEqual(tuple(row), ("placeholder", ""))
        self.assertEqual(len(self.diagnostics("asset_caption_failed")), 1)
        self.assertEqual(sum(r["used"] for r in await self.engine.media.overview()), 1)

    async def test_blocked_sender_no_index_or_automatic_retry(self):
        self.cfg["access"].update(blocked_users=["alice"])
        self.save()
        msg = event("same", "收到了吗", direct=True)
        msg.info.update(images=["pic"], media=[("audio", "a"), ("video", "b")])
        with self.failing("chat_assets"):
            await self.deliver(msg, msg)
        self.assertFalse(self.engine.states)
        self.assertFalse(self.assets())
        self.assertFalse(self.store.context(self.scope, 5))
        self.assertNotIn("received", self.store.totals()["today"])
        self.assertFalse(self.diagnostics("asset_index_failed"))
        self.assertEqual((self.batch.await_count, len(self.host.calls), len(self.host.sent)), (0, 0, 0))

    async def test_traffic_record_failure_does_not_restart_receipt(self):
        msg = event("same", "收到了吗", direct=True)
        with patch("astrbot_plugin_fiyu_core.core.decision.DecisionTraffic.record",
                   side_effect=RuntimeError("private-fixture-detail")) as record:
            await self.deliver(msg, msg)
        record.assert_called_once()
        self.assertEqual(len(self.diagnostics("traffic_record_failed")), 1)
        self.assertFalse(self.state.traffic.messages)
        self.assertEqual(self.store.totals()["today"]["received"], 1)
        self.assertEqual((self.batch.await_count, len(self.host.calls), len(self.host.sent)), (1, 1, 1))
