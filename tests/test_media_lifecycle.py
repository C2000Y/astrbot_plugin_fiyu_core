"""Deterministic waiting, job ownership and authorization races on temporary SQLite."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from astrbot_plugin_fiyu_core.core.attachments import current_task, wait_for_task
from astrbot_plugin_fiyu_core.core.conversation_media import RecentMedia
from astrbot_plugin_fiyu_core.core.engine import SessionState, TurnControl
from astrbot_plugin_fiyu_core.core.media import MeteredResult, note_billed_units
from astrbot_plugin_fiyu_core.core.tool_contracts import DeferredAction
from astrbot_plugin_fiyu_core.core.turn_control import active_turn, interrupt
from astrbot_plugin_fiyu_core.core.util import now
from astrbot_plugin_fiyu_core.core.vision import RecentImage
from offline_http import local_responses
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

    async def asyncSetUp(self):
        self.state.worker = asyncio.get_running_loop().create_future()
        self.addCleanup(self.state.worker.cancel)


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
        # Make the first maintenance pass due at any local hour.
        dota = self.cfg["dota"]
        dota["sync_hour"] = 0
        routes = {
            "https://www.dota2.com/datafeed/patchnoteslist?language=english": (503, {}),
            "https://www.dota2.com/datafeed/herolist?language=schinese": (503, {}),
            "https://www.dota2.com/webapi/IDOTA2Plus/GetPlusStatsData/v001": (503, {}),
            "https://www.dota2.com/webapi/IDOTA2Plus/GetPlusHeroAllyAndEnemyData/v001": (503, {}),
            "https://api.opendota.com/api/heroStats": (503, {}),
            f"https://api.opendota.com/api/publicMatches?min_rank={dota['sample_min_rank']}": (200, []),
        }
        async with local_responses(self, routes) as ready:
            try:
                await self.engine.start()
                loops = set(self.engine.tasks)
                self.engine.states[self.meta["scope"]] = SessionState()
                new = await self.schedule()
                self.assertIsNot(new, old)
                await new.task
                await asyncio.wait_for(ready.wait(), 5)
                actions = [t for t in self.engine.tasks if t.get_name().startswith("fiyu:dota_")]
                await asyncio.gather(*actions)
                self.assertEqual(self.engine.actions["dota_public_collect"]["state"], "done")
                self.assertEqual(self.engine.dota.public_samples.data["last_error"], "")
            finally:
                await self.engine.stop()
            self.assertTrue(all(task.done() for task in loops))
            self.assertFalse(self.engine.dota.quota.inflight)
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


class AuthorizationTests(JobFixture):
    async def paused(self, allowed=True):
        gate = Gate()
        authorize = self.meter.authorized

        async def delayed(*args):
            result = await authorize(*args)
            self.meter.authorized = authorize
            await gate.pause()
            return allowed and result

        self.meter.authorized = delayed
        task = self.engine.spawn(self.schedule())
        await gate.reached()
        return task, gate

    async def stop_while_checking(self, command, allowed=True):
        task, gate = await self.paused(allowed)
        await self.engine.on_event(event("stop", command))
        gate.release.set()
        job = await task
        if job:
            await job.task
        self.assertEqual((len(self.jobs.recent), self.draw.await_count, self.host.send_media.await_count),
                         (0, 0, 0))
        self.assertFalse(await self.meter.overview())
        self.assertFalse(self.host.sent)

    async def test_chat_stop(self):
        await self.stop_while_checking("停")

    async def test_media_cancel(self):
        await self.stop_while_checking("取消画图")

    async def test_both(self):
        await self.stop_while_checking("停一下")

    async def test_stop_denied(self):
        await self.stop_while_checking("停", False)

    async def successor(self, allowed):
        task, gate = await self.paused(allowed)
        newer = waiting(self.state, self.cfg, 2)
        gate.release.set()
        job = await task
        if job:
            await job.task
        self.assertIs(current_task(self.state, "alice"), newer)
        self.assertFalse(self.host.sent)
        self.assertFalse(self.jobs.recent)

    async def test_successor_granted(self):
        await self.successor(True)

    async def test_successor_denied(self):
        await self.successor(False)

    async def test_turn_changed(self):
        task, gate = await self.paused()
        self.state.turn = TurnControl("alice", 2)
        gate.release.set()
        self.assertIsNone(await task)
        self.assertFalse(self.state.turn.event.is_set())

    async def test_person_blocked_before_resume(self):
        task, gate = await self.paused()
        self.engine.store.edit_person(self.meta["scope"], "alice", {"blocked": True})
        gate.release.set()
        self.assertIsNone(await task)
        self.assertFalse(self.jobs.recent)
        self.assertFalse(self.host.sent)

    async def test_permission_revoked(self):
        task, gate = await self.paused()
        self.cfg["media"]["image"]["enabled"] = False
        gate.release.set()
        self.assertIsNone(await task)
        self.draw.assert_not_called()

    async def test_expired_during_authorization(self):
        prior = self.target.info["pending_media_task"] = waiting(self.state, self.cfg, 1)
        task, gate = await self.paused()
        with patch("time.time", return_value=prior.expires):
            gate.release.set()
            self.assertIsNone(await task)
        self.assertFalse(self.jobs.recent)

    async def test_cancel_during_clarification(self):
        gate = Gate()
        self.hold(self.engine.interactions, "render", gate)
        task = self.engine.spawn(self.schedule(DeferredAction("edit_image", {"prompt": "背景"})))
        await gate.reached()
        await self.engine.on_event(event("cancel", "取消画图"))
        gate.release.set()
        await task
        self.assertIsNone(current_task(self.state, "alice"))
        self.assertNotIn("提示", [t for _, t in self.host.sent])
        self.draw.assert_not_called()

    async def test_late_wait_after_media_cancel(self):
        gate = Gate()
        self.hold(self.engine.ingress, "ingest", gate)
        task = self.engine.spawn(self.engine.on_event(
            event("old", "等我发两张参考图，帮我改图", direct=True)))
        await gate.reached()
        await self.engine.on_event(event("cancel", "取消画图"))
        gate.release.set()
        await task
        self.assertIsNone(current_task(self.state, "alice"))
        self.assertEqual(self.state.media_cancelled_before["alice"], 3)

    async def test_older_media_cancel_preserves_new_request(self):
        gate = Gate()
        original = self.engine.store.call

        async def delayed(method, *args, **kwargs):
            result = await original(method, *args, **kwargs)
            if method == "ingest" and kwargs.get("count_received"):
                await gate.pause()
            return result

        self.engine.store.call = delayed
        task = self.engine.spawn(self.engine.on_event(event("cancel", "取消画图")))
        await gate.reached()
        self.target.row["seq"] = 3
        self.state.turn = TurnControl("alice", 3)
        provider = Gate()
        self.draw.side_effect = self.paused_draw(provider)
        job = await self.schedule()
        await provider.reached()
        newer = waiting(self.state, self.cfg, 4)
        gate.release.set()
        await task
        self.assertFalse(job.interruption.is_set())
        self.assertIs(current_task(self.state, "alice"), newer)
        provider.release.set()
        await job.task

    @staticmethod
    def paused_draw(gate):
        async def draw(*args):
            await gate.pause()
            return MeteredResult([PNG], 1)
        return draw


class ProviderTests(JobFixture):
    async def test_queued_cancel(self):
        gate = Gate()
        self.hold(self.meter, "authorized", None, gate)
        job = await self.schedule()
        await gate.reached()
        self.assertTrue(self.jobs.cancel(*self.key, "取消画图"))
        gate.release.set()
        await job.task
        self.assertEqual(job.status, "cancelled")
        self.draw.assert_not_called()
        self.assertFalse(await self.meter.overview())

    async def test_cancel_after_reservation(self):
        gate = Gate()
        signal = asyncio.Event()
        self.hold(self.meter, "authorized", None, None, gate)
        operation = AsyncMock(return_value=MeteredResult("x", 1))
        task = self.engine.spawn(self.meter.run(
            "image", self.meta, 1, operation, interruption=signal))
        await gate.reached()
        self.assertEqual((await self.meter.overview())[0]["pending"], 1)
        signal.set()
        gate.release.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        operation.assert_not_called()
        row, = await self.meter.overview()
        self.assertEqual((row["cancelled"], row["used"], row["pending"]), (1, 0, 0))

    async def test_parallel_users(self):
        gates = [Gate(), Gate()]
        self.cfg["media"]["max_parallel_jobs"] = 2

        async def draw(*args):
            await gates[self.draw.await_count - 1].pause()
            return MeteredResult([PNG], 1)

        self.draw.side_effect = draw
        first = await self.schedule()
        await gates[0].reached()
        other = metadata(uid="bob")
        target = message(2, uid="bob")
        await self.engine._schedule_media(self.action, other, self.state, target, self.cfg)
        second = self.jobs.active[other["scope"], "bob"]
        await gates[1].reached()
        self.jobs.cancel(*self.key, "取消画图")
        await first.task
        self.assertFalse(second.interruption.is_set())
        gates[1].release.set()
        await second.task
        self.host.send_media.assert_awaited_once()
        row, = await self.meter.overview()
        self.assertEqual((row["used"], row["success"], row["unknown"]), (2, 1, 1))

    async def test_exact_receipt_after_local_cancel(self):
        started = asyncio.Event()

        async def draw(*args):
            note_billed_units(1)
            started.set()
            await asyncio.Future()

        self.draw.side_effect = draw
        job = await self.schedule()
        await asyncio.wait_for(started.wait(), 5)
        self.jobs.cancel(*self.key, "取消画图")
        await job.task
        row, = await self.meter.overview()
        self.assertEqual((row["unknown"], row["estimated_units"], row["used"]), (1, 0, 1))
        self.host.send_media.assert_not_called()

    async def test_provider_inflight(self):
        started = asyncio.Event()

        async def draw(*args):
            started.set()
            await asyncio.Future()

        self.draw.side_effect = draw
        job = await self.schedule()
        await asyncio.wait_for(started.wait(), 5)
        self.jobs.cancel(*self.key, "取消画图")
        await job.task
        row, = await self.meter.overview()
        self.assertEqual((row["unknown"], row["estimated_units"], row["used"]), (1, 1, 1))
        self.host.send_media.assert_not_called()

    async def test_cancel_before_adapter(self):
        signal = asyncio.Event()
        gate = Gate()
        self.hold(self.meter, "authorized", None, gate)
        task = self.engine.spawn(self.engine.conversation_media.deliver(
            "image", self.meta, self.target, [PNG], signal))
        await gate.reached()
        signal.set()
        gate.release.set()
        result = await task
        self.assertFalse(result.attempted)
        self.host.send_media.assert_not_called()

    async def test_cancel_during_confirmed_delivery(self):
        gate = Gate()
        send = self.host.send_media

        async def sending(*args):
            await gate.pause()
            return True

        send.side_effect = sending
        job = await self.schedule()
        await gate.reached()
        self.jobs.cancel(*self.key, "取消画图")
        gate.release.set()
        await job.task
        send.assert_awaited_once()
        self.draw.assert_awaited_once()
        row, = await self.meter.overview()
        self.assertEqual((row["success"], row["used"]), (1, 1))
        self.assertEqual(self.state.last_text, "[图片回复]")
        self.assertEqual(len(self.state.replies), 1)

    async def test_adapter_unknown(self):
        self.host.send_media.side_effect = asyncio.TimeoutError()
        job = await self.schedule()
        await job.task
        self.assertEqual((job.status, job.reason), ("unknown", "submission_unknown"))
        self.host.send_media.assert_awaited_once()
        self.draw.assert_awaited_once()
        row, = await self.meter.overview()
        self.assertEqual((row["used"], row["success"]), (1, 1))

    async def test_tts(self):
        job = await self.schedule(DeferredAction("speak", {"text": "早安"}))
        await job.task
        self.assertEqual(job.status, "succeeded")
        self.host.synthesize.assert_awaited_once()
        self.host.send_media.assert_awaited_once()

    def reference(self):
        path = self.engine.root / "fixture.png"
        path.write_bytes(PNG)
        self.state.images.append(RecentImage(1, "alice", now(), str(path), "alice"))
        self.host.image_file = AsyncMock(return_value=str(path))

    async def test_cancel_edit_at_source_check(self):
        self.reference()
        gate = Gate()
        original = self.engine.store.call
        count = 0

        async def delayed(method, *args, **kwargs):
            nonlocal count
            result = await original(method, *args, **kwargs)
            if method == "scope_people":
                count += 1
                if count == 2:
                    await gate.pause()
            return result

        self.engine.store.call = delayed
        job = await self.schedule(DeferredAction("edit_image", {"prompt": "背景"}))
        await gate.reached()
        self.jobs.cancel(*self.key, "取消画图")
        await job.task
        self.draw.assert_not_called()
        row, = await self.meter.overview()
        self.assertEqual((row["used"], row["cancelled"], row["pending"]), (0, 1, 0))

    async def test_edit(self):
        self.reference()
        job = await self.schedule(DeferredAction("edit_image", {"prompt": "背景"}))
        await job.task
        self.assertEqual(job.status, "succeeded")
        self.assertEqual(self.draw.await_args.args[-1], [(PNG, "image/png")])
        self.host.send_media.assert_awaited_once()

    async def caption(self, video):
        kind = "video" if video else "audio"
        item = RecentMedia(1, "alice", now(), kind, object())
        prepared = SimpleNamespace(path=self.voice, seconds=1, data=b"fixture", url="",
                                   mime="video/mp4" if video else "audio/wav")
        action = DeferredAction("analyze_media" if video else "transcribe_audio", {})
        with patch("astrbot_plugin_fiyu_core.core.conversation_media.prepare", return_value=prepared):
            job = await self.schedule(action, input_item=item)
            await job.task
        self.assertEqual(job.status, "succeeded")
        row, = await self.meter.overview()
        self.assertEqual((row["used"], row["success"]), (3 if video else 1, 1))
        self.assertEqual(len(self.host.sent), 1)

    async def test_stt(self):
        await self.caption(False)
        self.host.transcribe.assert_awaited_once()

    async def test_video(self):
        await self.caption(True)
        self.video.assert_awaited_once()
