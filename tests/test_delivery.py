"""R4-C submission traces against real SQLite and a controlled adapter."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from astrbot_plugin_fiyu_core.core.conversation_media import Delivery
from astrbot_plugin_fiyu_core.core.engine import SessionState, TurnControl
from astrbot_plugin_fiyu_core.core.media import MeteredResult
from astrbot_plugin_fiyu_core.core.tool_contracts import DeferredAction
from test_chat10 import LateSupplementFixture
from test_core import add_message, event, metadata
from test_turn_control import Gate, TurnFixture
from test_v0314_decisions import NOW, message


class SubmissionTests(TurnFixture):
    def setUp(self):
        super().setUp()
        clock = patch("time.time", return_value=NOW)
        self.clock = clock.start()
        self.addCleanup(clock.stop)
        self.cfg["reply"].update(split_enabled=True, max_parts=3)
        self.cfg["decision"]["continuation_seconds"] = 100
        self.cfg["social"]["relationships_enabled"] = True
        self.engine.rng.seed(31406)
        self.meta = metadata()
        self.target = message(1, directed=True)
        self.target.event = event("a", "你好", direct=True)
        self.target.info.update(images=[], media=[])
        self.target.row["scope"] = self.meta["scope"]
        self.target.row["ext_id"] = "a"
        self.engine.states[self.meta["scope"]] = SessionState(turn=TurnControl("alice", 1))
        add_message(self.engine.store, self.meta, "alice", "你好", "seed")
        self.attempts = []
        self.results = []
        self.deliveries = []
        self.host.send = self.adapter
        self.cfg["media"]["acknowledge_long_tasks"] = False
        for kind in ("image", "tts", "omni"):
            self.cfg["media"][kind].update(
                enabled=True, allowed_groups=["g1"], backend="astrbot",
                provider=kind, free_only=False, daily_units=100, scope_daily_units=100,
            )
        self.cfg["media"]["tts"]["text_with_audio"] = False

    async def adapter(self, ev, text):
        self.attempts.append(text)
        self.clock.return_value += 1
        result = self.results.pop(0) if self.results else True
        if isinstance(result, Exception):
            raise result
        if result:
            self.host.sent.append((ev, text))
        return result

    async def send(self, text="甲\n乙\n丙", ordinary=True, **kwargs):
        return await self.engine._send(
            self.meta, self.state, self.target, text, self.cfg, ordinary, model_reply=True, **kwargs)

    def check(self, texts, status, *, history=None, replied=1, parts=None):
        engine = self.engine
        self.assertFalse(engine.tasks)
        self.assertFalse(engine.media_jobs.active)
        self.assertEqual(engine.media.inflight, 0)
        self.assertEqual([t for _, t in self.host.sent], texts)
        states = {}
        for scope, s in engine.states.items():
            states[scope] = [s.last_target, s.last_text, s.last_reply, s.last_ordinary_reply,
                             list(s.replies), list(s.unsolicited), s.energy, s.energy_at,
                             s.attention_until, s.attention_replies]
        logs = [(c.args[1], c.kwargs.get("status"), c.kwargs.get("parts"),
                 c.kwargs.get("planned"), c.kwargs.get("reason"))
                for c in engine.log.emit.call_args_list if c.args[1] in (
                    "submitted_to_adapter", "submission_stopped", "not_submitted",
                    "ack_submitted", "job_finished", "operation_finished")]
        if status:
            self.assertEqual(logs[-1][1], status)
        with engine.store.connection() as db:
            rows = [tuple(r) for r in db.execute(
                "SELECT scope,text,ts,image_count,memory_done FROM messages WHERE bot=1 ORDER BY seq")]
            counts = dict(db.execute("SELECT kind,sum(n) FROM daily_events GROUP BY kind"))
            interactions = [tuple(r) for r in db.execute(
                "SELECT uid,interactions,last_interaction FROM people WHERE uid!='BOT' ORDER BY scope,uid")]
            usage = [tuple(r) for r in db.execute(
                "SELECT module,calls,failures,input_other,input_cached,output FROM usage ORDER BY module")]
            media = [r[0] for r in db.execute("SELECT value FROM kv WHERE key LIKE 'media_usage:%' ORDER BY key")]
        self.assertEqual([r[1] for r in rows], texts if history is None else history)
        self.assertEqual(counts.get("sent_parts", 0), len(rows) if parts is None else parts)
        self.assertEqual(counts.get("replied", 0), replied)
        self.snapshot = dict(attempts=self.attempts, accepted=texts, deliveries=self.deliveries,
                             logs=logs, rows=rows, counts=counts, interactions=interactions, usage=usage,
                             media=media, states=states, complete=self.target.info.get("reply_complete"),
                             tasks=len(engine.tasks), jobs=len(engine.media_jobs.active))

    async def test_model_length_and_usage(self):
        self.engine.states.clear()
        self.cfg["reply"]["max_reply_chars"] = 40
        self.host.responses.append("好" * 60)
        await self.post("a")
        await asyncio.wait_for(asyncio.gather(*list(self.engine.tasks)), 5)
        suffix = "…（可继续问）"
        self.check(["好" * (40 - len(suffix)) + suffix], "complete")
        row, = self.snapshot["usage"]
        self.assertEqual(row[1:], (1, 0, 100, 20, 20))
        self.assertFalse(self.engine.gateway.running)
        self.assertFalse(any(self.engine.gateway.reserved_pools.values()))

    async def test_single(self):
        self.assertTrue(await self.send("好"))
        self.assertTrue(self.target.info["reply_complete"])
        self.check(["好"], "complete")
        self.assertEqual(self.snapshot["interactions"], [("alice", 1, NOW + 1)])

    async def test_multiple_and_gap(self):
        self.cfg["reply"].update(gap_min=1, gap_max=2)
        with patch.object(self.engine.rng, "uniform", return_value=0) as gap:
            self.assertTrue(await self.send())
        self.assertEqual([c.args for c in gap.call_args_list], [(1, 2), (1, 2)])
        self.assertEqual(self.state.last_ordinary_reply, NOW + 3)
        self.assertEqual(list(self.state.unsolicited), [NOW + 3])
        self.check(["甲", "乙", "丙"], "complete")

    async def test_before_first(self):
        self.state.turn.event.set()
        self.assertFalse(await self.send())
        self.assertEqual(self.attempts, [])
        self.check([], "cancelled", replied=0)

    async def second_failure(self, result, status):
        self.results = [True, result]
        self.assertTrue(await self.send())
        self.assertEqual(self.attempts, ["甲", "乙"])
        self.assertFalse(self.target.info["reply_complete"])
        self.assertEqual(self.state.last_ordinary_reply, NOW + 1)
        self.assertEqual(self.state.last_text, "甲")
        self.check(["甲"], status)

    async def test_declined(self):
        await self.second_failure(False, "adapter_declined")

    async def test_exception(self):
        await self.second_failure(RuntimeError(), "adapter_unconfirmed")

    async def test_timeout(self):
        await self.second_failure(asyncio.TimeoutError(), "adapter_unconfirmed")

    async def first_accepted(self):
        gate = Gate()
        self.hold(self.host, "send", gate)
        task = self.engine.spawn(self.send())
        await gate.reached()
        return task, gate

    async def test_turn_replaced(self):
        task, gate = await self.first_accepted()
        self.state.turn.event.set()
        self.state.turn = TurnControl("alice", 2)
        gate.release.set()
        self.assertTrue(await task)
        self.assertFalse(self.state.turn.event.is_set())
        self.check(["甲"], "interrupted")

    async def test_revoked(self):
        task, gate = await self.first_accepted()
        self.cfg["access"]["allowed_groups"] = ["g2"]
        gate.release.set()
        self.assertTrue(await task)
        self.check(["甲"], "access_changed")

    async def test_blocked(self):
        task, gate = await self.first_accepted()
        self.engine.store.edit_person(self.meta["scope"], "alice", {"blocked": True})
        gate.release.set()
        self.assertTrue(await task)
        self.check(["甲"], "blocked")

    async def test_cancel_during_second(self):
        gate = Gate()

        async def send(ev, text):
            if text == "乙":
                await gate.pause()
            return await self.adapter(ev, text)

        self.host.send = send
        task = self.engine.spawn(self.send())
        await gate.reached()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.check(["甲"], "cancelled")

    async def test_history_aborted(self):
        with self.engine.store.connection() as db:
            db.execute("""CREATE TRIGGER abort_bot BEFORE INSERT ON messages WHEN NEW.bot=1
                          BEGIN SELECT RAISE(ABORT,'fixture'); END""")
        self.assertTrue(await self.send())
        self.assertEqual(self.attempts, ["甲"])
        self.assertEqual(self.state.last_ordinary_reply, NOW + 1)
        self.assertFalse(self.target.info["reply_complete"])
        self.check(["甲"], "history_failed", history=[])

    async def test_ack_direct_ordinary(self):
        await self.send("普通")
        await self.send("稍等", False, status_ack=True)
        self.assertTrue(self.target.info["reply_complete"])
        self.assertEqual(self.state.last_reply, NOW + 1)
        await self.send("直接", False)
        self.assertEqual(self.state.last_ordinary_reply, NOW + 1)
        self.target.info["attention_candidate"] = True
        await self.send("续聊")
        self.assertEqual(self.state.attention_replies, 1)
        self.check(["普通", "稍等", "直接", "续聊"], "complete", replied=3)

    async def test_concurrent_scopes(self):
        task, gate = await self.first_accepted()
        other = metadata("g2")
        state = self.engine.states[other["scope"]] = SessionState()
        await self.engine._send(other, state, message(2), "另一群", self.cfg, False)
        self.state.turn.event.set()
        gate.release.set()
        await task
        self.assertIsNone(state.last_ordinary_reply)
        self.assertEqual(state.last_text, "另一群")
        self.check(["甲", "另一群"], "interrupted", history=["另一群", "甲"], replied=2)

    async def sticker(self, complete):
        ident = "S" + "a" * 16
        self.target.info["sticker_choices"] = {ident: False}
        self.engine._model_reply = AsyncMock(return_value="甲\n乙[[FIYU_STICKER:" + ident + "]]")
        self.engine.stickers.submit = AsyncMock(return_value=True)
        self.results = [True, complete]
        await self.engine._respond(self.meta, self.state, [self.target], self.target, self.cfg, [], [], True)
        self.assertEqual(self.engine.stickers.submit.await_count, int(complete))
        self.check(["甲", "乙"] if complete else ["甲"], "complete" if complete else "adapter_declined",
                   history=["甲", "乙", "[表情包]"] if complete else ["甲"])

    async def test_complete_sticker(self):
        await self.sticker(True)

    async def test_partial_no_sticker(self):
        await self.sticker(False)

    async def schedule(self, name="generate_image", *, target=None, meta=None, **kwargs):
        args = {"generate_image": {"prompt": "蓝天"}, "speak": {"text": "早安"},
                "analyze_media": {"detail": "observe"}}[name]
        meta = meta or self.meta
        await self.engine._schedule_media(DeferredAction(name, args), meta, self.state,
                                          target or self.target, self.cfg, **kwargs)
        return self.engine.media_jobs.active.get((meta["scope"], meta["uid"]))

    def draw(self, *gates, submitted=1):
        barriers = iter(gates)

        async def draw(meta, state, target, prompt, edit, count, interrupt, *, before, **kwargs):
            async def provider(settings):
                gate = next(barriers, None)
                if gate:
                    await gate.pause()
                return MeteredResult("synthetic", 1)

            await self.engine.media.run("image", meta, 1, provider, before=before)
            if interrupt.is_set():
                return Delivery()
            self.deliveries.append(("image", meta["uid"], submitted))
            return Delivery(True, submitted)

        self.engine.conversation_media.draw = draw

    async def test_media_ack_and_image(self):
        self.draw()
        self.cfg["media"]["acknowledge_long_tasks"] = True
        self.engine.interactions.render = AsyncMock(return_value="正在画")
        job = await self.schedule()
        await job.task
        self.assertEqual(len(self.state.replies), 2)
        self.assertIsNone(self.state.last_ordinary_reply)
        self.check(["正在画"], "succeeded", history=["正在画", "[图片回复]"], replied=2)

    async def test_image_unknown(self):
        self.draw(submitted=0)
        self.engine.interactions.render = AsyncMock(return_value="状态未知")
        job = await self.schedule()
        await job.task
        self.assertEqual(job.reason, "submission_unknown")
        self.assertEqual(len(self.deliveries), 1)
        self.check(["状态未知"], "unknown")

    async def test_voice(self):
        async def speak(meta, target, text, interrupt):
            self.deliveries.append(("audio", text))
            return Delivery(True, 1)

        self.engine.conversation_media.speak = speak
        job = await self.schedule("speak")
        await job.task
        self.assertIsNone(self.state.last_ordinary_reply)
        self.check([], "succeeded", history=["[语音回复] 早安"])

    async def test_video_observation(self):
        item = SimpleNamespace(asset_id="v1", message=1, kind="video")
        self.engine.conversation_media.caption = AsyncMock(return_value="海边")
        self.engine._model_reply = AsyncMock(return_value="是海呀")
        job = await self.schedule("analyze_media", input_item=item, ordinary=True)
        await job.task
        self.assertFalse(self.engine._model_reply.await_args.kwargs["allow_media_actions"])
        self.assertEqual(self.state.last_ordinary_reply, NOW + 1)
        self.check(["是海呀"], "succeeded")

    async def test_media_cancel(self):
        gate = Gate()
        self.draw(gate)
        job = await self.schedule()
        await gate.reached()
        self.assertFalse(self.engine.media_jobs.cancel(job.scope, job.uid, "停"))
        self.assertTrue(self.engine.media_jobs.cancel(job.scope, job.uid, "取消画图"))
        gate.release.set()
        await job.task
        self.assertFalse(self.deliveries)
        row, = await self.engine.media.overview()
        self.assertEqual((row["success"], row["used"], row["pending"]), (1, 1, 0))
        self.check([], "cancelled", replied=0)

    async def test_shutdown(self):
        gate = Gate()
        self.draw(gate)
        job = await self.schedule()
        await gate.reached()
        await self.engine.stop()
        self.assertTrue(job.task.cancelled())
        row, = await self.engine.media.overview()
        self.assertEqual((row["unknown"], row["estimated_units"], row["pending_units"]), (1, 1, 0))
        self.check([], "cancelled", replied=0)

    async def test_new_wait_survives_old_job(self):
        gate = Gate()
        self.draw(gate)
        old = await self.schedule()
        await gate.reached()
        self.state.turn = TurnControl("alice", 2)
        target = message(2, directed=True)
        self.engine.interactions.render = AsyncMock(return_value="请发参考图")
        await self.engine._schedule_media(
            DeferredAction("edit_image", {"prompt": "换背景"}), self.meta,
            self.state, target, self.cfg)
        waiting = self.state.media_clarifications["alice"]
        gate.release.set()
        await old.task
        self.assertIs(self.state.media_clarifications["alice"], waiting)
        self.assertEqual(waiting.after_seq, 2)
        self.check(["请发参考图"], "succeeded", history=["请发参考图", "[图片回复]"], replied=2)
        self.snapshot["waiting"] = waiting.context()

    async def test_old_job_finishes_with_successor_live(self):
        first, second = Gate(), Gate()
        self.cfg["media"]["max_parallel_jobs"] = 2
        self.draw(first, second)
        old = await self.schedule()
        await first.reached()
        self.engine.interactions.render = AsyncMock(return_value="忙")
        self.assertIs(await self.schedule(), old)
        other = await self.schedule(target=message(2, uid="bob"), meta=metadata(uid="bob"))
        await second.reached()
        self.state.turn = TurnControl("bob", 2)
        first.release.set()
        await old.task
        self.assertIs(self.engine.media_jobs.active[(old.scope, "bob")], other)
        self.assertFalse(other.interruption.is_set())
        second.release.set()
        await other.task
        self.assertEqual(self.deliveries, [("image", "alice", 1), ("image", "bob", 1)])
        self.check(["忙"], "succeeded", history=["忙", "[图片回复]", "[图片回复]"], replied=3)


class PublishedWaitingTests(LateSupplementFixture):
    async def test_chat11_published_before_stop(self):
        # A stopped request must not collect a later, unrelated upload.
        await self.start()
        self.engine.media.enabled = lambda *args: True
        await self.engine.on_event(event("supp", "补充一下，等我发两张参考图，帮我改图", direct=True))
        original = self.state.media_clarifications["alice"]
        self.assertEqual((original.after_seq, original.expected_count), (2, 2))
        await self.stop_turn()
        await self.check()
        self.assertNotIn("alice", self.state.media_clarifications)
        upload = event("next", "")
        upload.info["images"] = [object()]
        self.engine._handle_batch = AsyncMock()
        await self.engine.on_event(upload)
        await asyncio.gather(*list(self.engine.tasks))
        pending, = self.engine._handle_batch.await_args.args[2]
        self.assertIsNone(pending.info.get("pending_media_task"))
        self.assertFalse(pending.info.get("media_collecting"))
        self.assertNotIn("alice", self.state.media_clarifications)
        collected = original.collected_ids
        self.assertEqual(tuple(collected), ())
        self.snapshot.update(after_seq=original.after_seq, collected=collected)
