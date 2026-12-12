"""Deterministic waiting, job ownership and authorization races on temporary SQLite."""
import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from astrbot_plugin_fiyu_core.core.attachments import current_task, wait_for_task
from astrbot_plugin_fiyu_core.core.engine import SessionState, TurnControl
from astrbot_plugin_fiyu_core.core.media import MeteredResult
from astrbot_plugin_fiyu_core.core.tool_contracts import DeferredAction
from astrbot_plugin_fiyu_core.core.turn_control import active_turn, interrupt
from test_chat10 import LateSupplementFixture
from test_core import add_message, event, metadata
from test_turn_control import Gate, TurnFixture
from test_v030_media import PNG, sound
from test_v0314_decisions import message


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


class JobFixture(TurnFixture):
    def setUp(self):
        super().setUp()
        self.meta = metadata()
        self.target = message(1, directed=True)
        self.target.event = event("a", "画图：蓝天")
        self.target.row.update(scope=self.meta["scope"], ext_id="a")
        self.target.info.update(images=[], media=[])
        self.engine.states[self.meta["scope"]] = SessionState(turn=TurnControl("alice", 1))
        add_message(self.engine.store, self.meta, "alice", "画图：蓝天", "a")
        self.jobs = self.engine.media_jobs
        self.meter = self.engine.media
        self.key = self.meta["scope"], "alice"
        self.draw = AsyncMock(return_value=MeteredResult([PNG], 1))
        self.video = AsyncMock(return_value=MeteredResult("视频内容", 3))
        self.engine.conversation_media.api = lambda kind, provider, meta: (
            provider, SimpleNamespace(draw=self.draw, understand=self.video))
        self.host.send_media = AsyncMock(return_value=True)
        self.host.media_supported = lambda *args: True
        self.host.transcribe = AsyncMock(return_value="转写")
        self.voice = self.engine.root / "sample.wav"
        self.voice.write_bytes(sound())
        self.host.synthesize = AsyncMock(return_value=str(self.voice))
        self.cfg["media"]["acknowledge_long_tasks"] = False
        self.cfg["media"]["tts"]["text_with_audio"] = False
        self.cfg["persona"]["history_enabled"] = False
        for kind in ("image", "stt", "tts", "omni"):
            settings = self.cfg["media"][kind]
            settings.update(enabled=True, allowed_groups=["g1"], free_only=False,
                            daily_units=50000, scope_daily_units=50000)
            if kind in ("tts", "stt"):
                settings.update(backend="astrbot", provider=kind)
        self.engine.interactions.render = AsyncMock(return_value="提示")
        self.action = DeferredAction("generate_image", {"prompt": "蓝天"})

    async def schedule(self, action=None, **kwargs):
        await self.engine._schedule_media(action or self.action, self.meta, self.state,
                                          self.target, self.cfg, **kwargs)
        return self.jobs.active.get(self.key)

    async def asyncTearDown(self):
        await self.engine.stop()
        rows = await self.meter.overview()
        self.assertEqual(self.meter.inflight, 0)
        self.assertFalse(self.jobs.active)
        self.assertFalse(self.engine.tasks)
        self.assertFalse(any(r["pending"] or r["pending_units"] for r in rows))
        self.snapshot = dict(
            operations=[f.await_count for f in
                        (self.draw, self.host.synthesize, self.host.transcribe, self.video)],
            submitted=self.host.send_media.await_count,
            text=[t for _, t in self.host.sent],
            recent=[(r["kind"], r["status"], r["reason"]) for r in self.jobs.recent],
            ledger=[(r["kind"], r["success"], r["unknown"], r["cancelled"], r["used"],
                     r["estimated_units"]) for r in rows],
        )


class CleanupTests(JobFixture):
    async def test_cancel_before_start(self):
        job = await self.schedule()
        await self.engine.stop()
        await self.engine.stop()
        self.assertTrue(job.task.cancelled())
        self.assertNotIn(self.key, self.jobs.active)
        self.assertEqual([r["status"] for r in self.jobs.recent], ["cancelled"])
        self.assertFalse(await self.meter.overview())
        self.draw.assert_not_called()

    async def test_restart(self):
        old = await self.schedule()
        await self.engine.stop()
        await self.engine.start()
        self.engine.states[self.meta["scope"]] = SessionState()
        new = await self.schedule()
        self.assertIsNot(new, old)
        await new.task
        self.draw.assert_awaited_once()
        self.host.send_media.assert_awaited_once()
        self.assertEqual(len(self.jobs.recent), 2)

    async def test_spawn_none_or_exception(self):
        for error in (False, True):
            def spawn(coro, label):
                self.coro = coro
                if error:
                    raise RuntimeError("spawn failed")
                return None

            self.engine.media_scheduler.spawn = spawn
            try:
                if error:
                    with self.assertRaises(RuntimeError):
                        await self.schedule()
                else:
                    self.assertIsNone(await self.schedule())
                self.assertIsNone(self.coro.cr_frame)
                self.assertFalse(self.jobs.active)
            finally:
                self.coro.close()
        self.assertFalse(self.jobs.recent)
        self.assertFalse(await self.meter.overview())

    async def test_replacement_before_cleanup(self):
        gate = Gate()
        self.hold(self.meter, "authorized", None, gate)
        old = await self.schedule()
        await gate.reached()
        self.jobs.active.pop(self.key)
        new = await self.schedule()
        old.task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await old.task
        self.assertIs(self.jobs.active[self.key], new)
        await new.task
        self.assertEqual(len({j["job"] for j in self.jobs.recent}), len(self.jobs.recent))
        self.draw.assert_awaited_once()

    async def test_cancel_after_start(self):
        gate = Gate()
        self.hold(self.meter, "authorized", None, gate)
        job = await self.schedule()
        await gate.reached()
        job.task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await job.task
        self.assertEqual(len(self.jobs.recent), 1)
        self.assertEqual(job.status, "cancelled")
        self.draw.assert_not_called()
