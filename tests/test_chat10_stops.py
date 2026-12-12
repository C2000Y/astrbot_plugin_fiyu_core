"""CHAT-10: order repeated stops by committed sequence, not coroutine resumption."""
import asyncio
import sqlite3
from contextlib import contextmanager
from unittest.mock import Mock

from astrbot_plugin_fiyu_core.core.attachments import wait_for_task
from test_chat10 import LateSupplementFixture
from test_core import event, metadata
from test_turn_control import Gate


class StopOrderTests(LateSupplementFixture):
    async def start(self, *more):
        await super().start(*more)
        self.observed_turn = self.state.turn

    async def request(self):
        await self.engine.on_event(event("new", "补充一下，是新版", direct=True))

    async def repeat(self):
        await self.post("repeat", "先别发！")
        self.assertTrue(self.state.turn.event.is_set())
        self.assertEqual(self.state.turn.action, "stop")

    async def expect_new(self, turn, seq=2):
        await self.check([("new", "新回复")], 2)
        self.assertEqual(turn.stop_seq, seq)
        self.assertEqual(self.batches, [[("a", 0, 0)], [("new", 0, 0)]])

    async def test_ordered_control(self):
        await self.start()
        turn = self.state.turn
        await self.stop_turn()
        await self.request()
        await self.repeat()
        await self.expect_new(turn)

    async def test_queued_request_between_reverse_stops(self):
        await self.start()
        turn = self.state.turn
        early = await self.delay("early", "停", direct=False)
        await self.request()
        await self.repeat()
        self.assertEqual(self.seqs, dict(a=1, early=2, new=3, repeat=4))
        boundary = turn.stop_seq
        queued = list(self.state.pending)
        await self.resume(early, "early")
        await self.expect_new(turn)
        self.assertEqual(boundary, 2)
        self.assertEqual(queued[0].replan_depth, 0)
        self.assertIsNot(queued[0].info.get("_web_turn"), turn.web_turn)

    async def test_both_receipts_delayed(self):
        await self.start()
        turn = self.state.turn
        early = await self.delay("early", "停", direct=False)
        new = await self.delay("new")
        await self.repeat()
        await self.resume(early, "early")
        await self.resume(new, "new")
        await self.expect_new(turn)

    async def test_three_reverse_stops_with_old_and_new_supplements(self):
        await self.start()
        turn = self.state.turn
        old = await self.delay("old")
        first = await self.delay("first", "肥鱼，停！", direct=False)
        new = await self.delay("new")
        second = await self.delay("second", "等我说完", direct=False)
        await self.repeat()
        for key, task in (("second", second), ("new", new), ("first", first), ("old", old)):
            await self.resume(task, key)
        await self.expect_new(turn, 3)

    async def test_predecessor_exits_before_both_receipts(self):
        await self.start()
        turn = self.state.turn
        early = await self.delay("early", "停", direct=True)
        new = await self.delay("new")
        await self.repeat()
        self.model.release.set()
        await asyncio.wait_for(self.state.worker, 5)
        await self.resume(early, "early")
        self.assertIsNone(self.state.worker)
        await self.resume(new, "new")
        await self.expect_new(turn)

    async def test_later_stop_already_committed_cannot_cancel_successor(self):
        second = Gate()
        await self.start(second)
        turn = self.state.turn
        first = await self.delay("first", "停", direct=False)
        await self.engine.on_event(event("new", "新问题", direct=True))
        last = await self.delay("last", "停一下", direct=False)
        await self.resume(first, "first")
        self.model.release.set()
        await second.reached()
        successor = self.state.turn
        waiting = self.waiting(3)
        await self.resume(last, "last")
        self.assertIs(self.state.turn, successor)
        self.assertFalse(successor.event.is_set())
        self.assertIs(self.state.media_clarifications.get("alice"), waiting)
        second.release.set()
        await self.expect_new(turn)

    async def test_early_stop_resumes_in_successor(self):
        second = Gate()
        await self.start(second)
        turn = self.state.turn
        early = await self.delay("early", "先别说", direct=False)
        await self.engine.on_event(event("new", "新问题", direct=True))
        await self.repeat()
        self.model.release.set()
        await second.reached()
        waiting = self.waiting(3)
        await self.resume(early, "early")
        self.assertFalse(self.state.turn.event.is_set())
        self.assertIs(self.state.media_clarifications.get("alice"), waiting)
        second.release.set()
        await self.expect_new(turn)

    async def test_cancel_after_boundary_was_consumed(self):
        await self.start()
        turn = self.state.turn
        early = await self.delay("early", "停", direct=False)
        await self.request()
        await self.repeat()
        early.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await early
        await self.expect_new(turn)

    async def test_failure_after_boundary_was_consumed(self):
        await self.start()
        turn = self.state.turn
        store = self.engine.store.call

        async def fail_return(name, *args, **kwargs):
            row = await store(name, *args, **kwargs)
            if name == "ingest" and row and row["ext_id"] == "early":
                raise RuntimeError("after commit")
            return row

        self.engine.store.call = fail_return
        early = await self.delay("early", "停", direct=False)
        await self.request()
        await self.repeat()
        with self.assertRaisesRegex(RuntimeError, "after commit"):
            await self.resume(early, "early")
        await self.expect_new(turn)

    async def test_cancelled_before_adoption_is_withdrawn(self):
        await self.start()
        early = await self.delay("early", "停", direct=False)
        early.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await early
        await self.request()
        await self.repeat()
        self.assertEqual(self.state.turn.stop_seq, 4)
        await self.check()

    async def test_deny_rule_cannot_supply_boundary(self):
        await self.start()
        await self.engine.store.call("edit_person", metadata()["scope"], "alice",
                                     {"deny_keywords": ["等等"]})
        early = await self.delay("early", "等等", direct=False)
        await self.request()
        await self.repeat()
        await self.resume(early, "early")
        self.assertEqual(self.state.turn.stop_seq, 4)
        await self.check()

    async def test_other_sender_cannot_supply_boundary(self):
        await self.start()
        other = await self.delay("bob", "停", direct=False, uid="bob")
        await self.request()
        await self.repeat()
        await self.resume(other, "bob")
        self.assertEqual(self.state.turn.stop_seq, 4)
        await self.check()
        self.assertEqual(self.batches[-1], [("bob", 0, 0)])

    async def test_blocked_stop_never_registers(self):
        await self.start()
        self.cfg["access"]["blocked_users"] = ["alice"]
        await self.post("blocked", "停")
        self.cfg["access"]["blocked_users"] = []
        self.assertFalse(self.state.inflight)
        self.assertFalse(self.state.turn.event.is_set())
        await self.request()
        await self.repeat()
        self.assertEqual(self.state.turn.stop_seq, 3)
        await self.check()

    async def test_rolled_back_stop_still_returning_error(self):
        await self.start()
        store = self.engine.store
        connection, call = store.connection, store.call
        failed = Gate()

        @contextmanager
        def rollback():
            with connection() as db:
                yield db
                if db.total_changes:
                    raise sqlite3.IntegrityError("abort before commit")

        async def hold_error(*args, **kwargs):
            try:
                return await call(*args, **kwargs)
            except sqlite3.IntegrityError:
                await failed.pause()
                raise

        store.call = hold_error
        store.connection = rollback
        task = asyncio.create_task(self.post("rollback", "停"))
        self.addAsyncCleanup(self.cancel_if_pending, task)
        try:
            await failed.reached()
        finally:
            store.connection = connection
        await self.request()
        await self.repeat()
        self.assertEqual(self.seqs["new"], 2)
        self.assertEqual(self.state.turn.stop_seq, 3)
        failed.release.set()
        with self.assertRaises(sqlite3.IntegrityError):
            await task
        await self.check()

    async def test_stops_pending_during_decision(self):
        decision = Gate()
        self.hold(self.engine, "_decide", decision)
        await self.post()
        await decision.reached()
        early = await self.delay("early", "停", direct=False)
        await self.request()
        await self.post("repeat", "停")
        await self.resume(early, "early")
        decision.release.set()
        await self.check([("new", "新回复")], 1)
        self.assertEqual(self.batches[1], [("new", 0, 0)])

    def waiting(self, seq):
        return wait_for_task(self.state, "alice", self.cfg, kind="image", operation="edit",
                             waiting_for="reference", request="两张参考图", after_seq=seq, expected_count=2)

    async def test_stopped_supplement_cannot_create_wait(self):
        await self.start()
        self.engine.media.enabled = Mock(return_value=True)
        old = await self.delay("old", "补充一下，等我发两张参考图，帮我改图")
        await self.stop_turn()
        await self.resume(old, "old")
        self.assertFalse(self.state.media_clarifications)
        await self.check()

    async def test_stopped_upload_cannot_replace_new_wait(self):
        await self.start()
        self.waiting(1)
        upload = event("upload", "补充一下，是新版", direct=True)
        upload.info["images"] = [object()]
        self.gates["upload"] = Gate()
        task = asyncio.create_task(self.engine.on_event(upload))
        self.addAsyncCleanup(self.cancel_if_pending, task)
        await self.gates["upload"].reached()
        await self.stop_turn()
        newer = self.waiting(3)
        await self.resume(task, "upload")
        self.assertIs(self.state.media_clarifications["alice"], newer)
        self.assertEqual(newer.collected_ids, ())
        self.assertFalse(self.state.images)
        await self.check()

    async def test_stop_during_attachment_index(self):
        await self.start()
        self.cfg["persona"]["history_enabled"] = True
        self.engine.media.enabled = Mock(return_value=True)
        gate = Gate()
        self.hold(self.engine.history, "index_for_chat", gate)
        upload = event("upload", "补充一下，是新版", direct=True)
        upload.info.update(images=[object()], media=[("audio", object())])
        task = asyncio.create_task(self.engine.on_event(upload))
        self.addAsyncCleanup(self.cancel_if_pending, task)
        await gate.reached()
        await self.stop_turn()
        gate.release.set()
        await asyncio.wait_for(task, 5)
        self.assertFalse(self.state.images)
        self.assertFalse(self.state.media)
        with self.engine.store.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM chat_assets WHERE message=2").fetchone()[0], 2)
        await self.check()

    async def test_repeat_committed_after_first_stop_before_successor(self):
        second = Gate()
        await self.start(second)
        turn = self.state.turn
        await self.stop_turn()
        await self.request()
        last = await self.delay("last", "停", direct=False)
        self.model.release.set()
        await second.reached()
        await self.resume(last, "last")
        self.assertFalse(self.state.turn.event.is_set())
        second.release.set()
        await self.expect_new(turn)

    async def test_stop_sent_during_successor_still_works(self):
        second = Gate()
        await self.start(second)
        await self.stop_turn()
        await self.request()
        self.model.release.set()
        await second.reached()
        await self.repeat()
        self.assertEqual(self.state.turn.stop_seq, 4)
        second.release.set()
        await self.check(calls=2)
