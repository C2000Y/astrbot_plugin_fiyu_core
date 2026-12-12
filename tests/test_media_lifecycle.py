"""Deterministic waiting, job ownership and authorization races on temporary SQLite."""
import asyncio
from unittest.mock import patch

from astrbot_plugin_fiyu_core.core.attachments import current_task, wait_for_task
from astrbot_plugin_fiyu_core.core.engine import SessionState
from astrbot_plugin_fiyu_core.core.turn_control import active_turn, interrupt
from test_v0314_decisions import message
from test_chat10 import LateSupplementFixture
from test_core import event, metadata
from test_turn_control import Gate


def waiting(state, cfg, seq, uid="alice"):
    return wait_for_task(state, uid, cfg, kind="image", operation="edit",
                         request="参考图", waiting_for="reference", after_seq=seq, expected_count=2)


class WaitTests(LateSupplementFixture):
    async def publish(self):
        await self.start()
        self.engine.media.enabled = lambda *args: True
        await self.engine.on_event(event("supp", "补充一下，等我发两张参考图，帮我改图", direct=True))
        self.assertEqual(self.state.media_clarifications["alice"].after_seq, 2)

    async def test_partial_and_other_owners(self):
        await self.publish()
        other = waiting(self.state, self.cfg, 2, "bob")
        distant = self.engine.states[metadata("g2")["scope"]] = SessionState()
        remote = waiting(distant, self.cfg, 2)
        upload = event("pic", "")
        upload.info["images"] = [object()]
        await self.engine.on_event(upload)
        self.assertEqual(len(current_task(self.state, "alice").collected_ids), 1)
        await self.stop_turn()
        self.assertIsNone(current_task(self.state, "alice"))
        self.assertIs(current_task(self.state, "bob"), other)
        self.assertIs(current_task(distant, "alice"), remote)
        await self.check()

    async def test_index_resume_cannot_republish(self):
        await self.publish()
        gate = Gate()
        self.cfg["persona"]["history_enabled"] = True
        self.hold(self.engine.history, "index_for_chat", gate)
        upload = event("pic", "")
        upload.info["images"] = [object()]
        task = asyncio.create_task(self.engine.on_event(upload))
        self.addAsyncCleanup(self.cancel_if_pending, task)
        await gate.reached()
        await self.stop_turn()
        gate.release.set()
        await task
        self.assertIsNone(current_task(self.state, "alice"))
        await self.check()

    async def test_independent_replacement(self):
        await self.publish()
        newer = waiting(self.state, self.cfg, 3)
        await self.post("independent", "另外一个问题")
        await self.stop_turn()
        self.assertIs(current_task(self.state, "alice"), newer)
        self.assertEqual([p.row["seq"] for p in self.state.pending], [3])
        await self.check()

    async def test_late_chat_stop_does_not_erase_successor(self):
        await self.start()
        self.engine.media.enabled = lambda *args: True
        stop = await self.delay("early", "停", direct=False)
        await self.engine.on_event(event("later", "补充一下，等我发两张参考图，帮我改图", direct=True))
        newer = current_task(self.state, "alice")
        await self.stop_turn()
        await self.resume(stop, "early")
        self.assertEqual(self.state.turn.stop_seq, 2)
        self.assertIs(current_task(self.state, "alice"), newer)
        self.assertEqual(self.state.pending[0].replan_parent, 0)
        await self.check([("later", "新回复")], 2)

    async def test_unrelated_and_expired(self):
        await self.start()
        old = waiting(self.state, self.cfg, 0)
        await self.stop_turn()
        self.assertIs(current_task(self.state, "alice"), old)
        with patch("time.time", return_value=old.expires):
            self.assertIsNone(current_task(self.state, "alice"))
        await self.check()

    async def test_selected_followup_owns_wait_not_batch_tail(self):
        state = SessionState()
        target = message(4)
        target.info["pending_media_task"] = waiting(state, self.cfg, 2)
        stop = message(6, text="停")
        stop.row["scope"] = metadata()["scope"]
        with active_turn(state, [target, message(5)], target, self.cfg, self.engine.log) as turn:
            self.assertEqual(turn.seq, 5)
            self.assertEqual(interrupt(state, stop, self.cfg, self.engine.log), "stop")
            self.assertIsNone(current_task(state, "alice"))
        independent = waiting(state, self.cfg, 5)
        with active_turn(state, [target, message(5)], target, self.cfg, self.engine.log):
            interrupt(state, stop, self.cfg, self.engine.log)
            self.assertIs(current_task(state, "alice"), independent)
        self.snapshot = dict(retained=independent.after_seq)
