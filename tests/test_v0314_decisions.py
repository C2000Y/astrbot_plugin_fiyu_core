"""R2 characterization at the Engine boundary with a fixed clock, draws and judge."""
from __future__ import annotations

import asyncio
import json
import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from astrbot_plugin_fiyu_core.core import engine as engine_module
from astrbot_plugin_fiyu_core.core.config import defaults
from astrbot_plugin_fiyu_core.core.engine import Engine, Pending, SessionState
from test_core import FakeHost, LOGGER, metadata


NOW = 1_800_000_000


def message(seq, *, uid="alice", text="今晚一起玩吗", named=False, other=False,
            directed=False, poke=False, depth=0, age=0):
    row = dict(seq=seq, ts=NOW - age, uid=uid, ref=uid, name=uid, text=text,
               directed=directed, bot=False, image_count=0)
    info = dict(original=text, text=text, at_others=other, name_hit=named, poke=poke,
                direct_reason="poke" if poke else "at", umo=metadata()["umo"])
    return Pending(object(), row, info, {}, replan_depth=depth)


def judgment(target, *, confidence=0.9, intent="joining"):
    result = dict(reply=True, target=target, confidence=confidence, intent=intent,
                  scene="game", detail="short", query_signal="possible")
    return SimpleNamespace(
        completion_text=json.dumps(result),
        usage=SimpleNamespace(input_other=10, input_cached=3, output=4),
    )


class DecisionBoundaryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        engine = self.engine = Engine(Path(tmp.name), FakeHost(), LOGGER)
        self.addAsyncCleanup(engine.stop)
        engine.running = True
        self.meta = metadata()
        self.state = SessionState()
        self.cfg = defaults()
        self.cfg["access"].update(mode="active", allowed_groups=["g1"])
        self.cfg["decision"].update(ordinary_check_probability=0.5, dynamic_enabled=False)
        self.cfg["social"]["energy_enabled"] = False
        engine.config.snapshot = Mock(return_value=self.cfg)
        engine.log.emit = Mock()
        engine.store.call = AsyncMock(return_value=None)
        engine._observe_vision = AsyncMock()
        engine._decision_vision = AsyncMock(return_value=[])
        engine._respond = AsyncMock()
        engine.gateway.generate = AsyncMock(return_value=judgment(1))
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.draw = stack.enter_context(patch.object(engine.rng, "random", return_value=0.25))
        self.clock = stack.enter_context(patch("time.time", return_value=NOW))
        stack.enter_context(patch.object(engine_module, "time", SimpleNamespace(monotonic=lambda: 500)))

    async def decide(self, batch, people=None):
        return await self.engine._decide(
            self.meta, self.state, batch, self.cfg, [p.row for p in batch], people,
        )

    async def handle(self, batch):
        self.engine._safe_context = AsyncMock(return_value=([p.row for p in batch], []))
        await self.engine._handle_batch(self.meta, self.state, batch, self.cfg)

    def last_code(self):
        return self.engine.log.emit.call_args.args[1]

    def request(self):
        return json.loads(self.engine.gateway.generate.await_args.args[2])

    async def test_supplement_and_direct_priority_over_poke_and_smart_name(self):
        self.cfg["decision"]["enabled"] = False
        first = message(1, directed=True)
        supplement = message(2, depth=1)
        poke = message(3, directed=True, poke=True)
        named = message(4, named=True)
        for batch, target, reason in (
            ([first, supplement, poke, named], supplement, "supplement"),
            ([supplement, first, poke], first, "at"),
            ([message(5, directed=True, poke=True), poke], poke, "poke"),
        ):
            chosen, result = await self.decide(batch)
            self.assertIs(chosen, target)
            self.assertEqual(result, reason)
        self.draw.assert_not_called()
        self.engine.gateway.generate.assert_not_awaited()

    async def test_disabled_judge_smart_name_and_visible_target_exclusion(self):
        self.cfg["decision"]["enabled"] = False
        named = message(1, named=True, text="肥鱼，说说吧")
        other = message(2, uid="bob", other=True)
        self.assertEqual(await self.decide([other]), (None, "read_air_disabled"))
        self.cfg["decision"]["decision_messages"] = 1
        self.assertEqual(await self.decide([named, other]), (None, "no_visible_candidate"))
        self.cfg["decision"]["decision_messages"] = 2
        self.engine.gateway.generate.return_value = judgment(1, intent="")
        await self.handle([named, other])
        self.assertEqual(self.request()["new_ids"], [1])
        self.assertEqual(named.info["reply_intent"], "requested")
        args = self.engine._respond.await_args.args
        self.assertIs(args[3], named)
        self.assertTrue(args[-1])
        self.assertNotIn("reply_intent", other.info)
        self.draw.assert_not_called()

    async def test_hard_limit_then_cooldown_then_density_then_gap(self):
        state = self.state
        state.replies.extend([NOW - 61, NOW - 60])
        state.unsolicited.extend([NOW - 301, NOW - 300])
        state.last_reply = NOW - 1
        state.last_ordinary_reply = NOW - 1
        state.attention_until = NOW
        self.cfg["decision"].update(max_replies_per_minute=1, max_unsolicited_replies=1)
        for reason in ("hard_rate_limit", "attention_cooldown", "ordinary_density_limit", "ordinary_gap"):
            await self.handle([message(1)])
            self.assertEqual(self.last_code(), reason)
            if reason == "hard_rate_limit":
                self.assertEqual(list(state.replies), [NOW - 60])
                self.assertEqual(list(state.unsolicited), [NOW - 300])
                state.replies.clear()
            elif reason == "attention_cooldown":
                state.attention_until = NOW - 20
            else:
                state.unsolicited.clear()
        self.engine._observe_vision.assert_not_awaited()
        self.draw.assert_not_called()

    async def test_sample_boundary_staleness_and_silence_do_not_select_a_target(self):
        self.draw.side_effect = [0.5, 0.499]
        self.assertEqual(await self.decide([message(1, age=46)]), (None, "stale_batch"))
        self.assertEqual(await self.decide([message(1, text="嗯")]), (None, "empty_chatter"))
        batch = [message(1, age=45)]
        self.assertEqual(await self.decide(batch), (None, "ordinary_sample_skipped"))
        self.engine.gateway.generate.return_value = judgment(1, confidence=0.1)
        self.assertEqual(await self.decide(batch), (None, "model_silent"))
        self.assertEqual(self.engine.log.emit.call_args.kwargs["reason"], "below_confidence_threshold")
        self.assertNotIn("reply_intent", batch[0].info)
        self.assertEqual(self.draw.call_count, 2)
        self.engine.gateway.generate.assert_awaited_once()

    async def test_dynamic_sampling_uses_monotonic_time_and_excludes_blocked_speakers(self):
        self.cfg["decision"]["dynamic_enabled"] = True
        self.cfg["access"]["blocked_users"] = ["blocked"]
        traffic = self.state.traffic
        traffic.messages.extend([(409, "old"), (490, "blocked"), (491, "local"), (492, "alice")])
        self.draw.return_value = 0.99
        result = await self.decide([message(1)], [{"uid": "local", "blocked": True}])
        self.assertEqual(result, (None, "ordinary_sample_skipped"))
        self.assertEqual((traffic.last_sample, traffic.latest.speakers, traffic.latest.short_rate),
                         (500, 1, 4))
        self.assertEqual(len(traffic.messages), 3)
        self.assertEqual(self.last_code(), "dynamic_sampling")
        self.assertFalse(self.engine.log.emit.call_args.kwargs["sampled"])
        self.cfg["decision"]["dynamic_enabled"] = False
        await self.decide([message(1)])
        self.assertIsNone(traffic.factor)
        self.assertIsNone(traffic.latest)
        self.assertEqual(traffic.last_sample, 500)

    async def test_attention_overrides_named_mode_and_preserves_third_party_intent(self):
        self.state.last_target = "alice"
        self.state.attention_until = NOW + 5
        named = message(1, named=True)
        other = message(2, uid="bob", other=True)
        self.engine.gateway.generate.return_value = judgment(2, intent="requested")
        await self.handle([named, other])
        self.assertEqual(self.request()["new_ids"], [1, 2])
        self.assertEqual(self.request()["participation"], "whole_group_attention")
        self.assertEqual(self.engine.store.call.await_args_list[0].args[2], "attention")
        self.assertEqual((self.state.attention_calls, self.state.attention_input,
                          self.state.attention_output), (1, 13, 4))
        args = self.engine._respond.await_args.args
        self.assertIs(args[3], other)
        self.assertFalse(args[-1])
        self.assertEqual((other.info["reply_intent"], other.info["query_signal"],
                          other.info["attention_candidate"], other.scene, other.detail),
                         ("joining", "possible", True, "game", "short"))
        self.assertIsNone(self.state.turn)
        self.draw.assert_not_called()

    async def test_precheck_name_does_not_exempt_selected_ordinary_target(self):
        self.state.last_reply = NOW - 1
        self.state.last_ordinary_reply = NOW - 1
        await self.handle([message(1), message(2, named=True)])
        self.assertEqual(self.request()["new_ids"], [1, 2])
        self.assertEqual(self.last_code(), "ordinary_gap")
        self.engine._respond.assert_not_awaited()
        self.assertEqual(self.state.last_reply, NOW - 1)

    async def test_stale_recheck_after_vision_and_after_judgment(self):
        async def slow_vision(*args, **kwargs):
            self.clock.return_value += 1
            return []

        self.engine._decision_vision.side_effect = slow_vision
        self.assertEqual(await self.decide([message(1, age=45)]), (None, "stale_batch"))
        self.engine.gateway.generate.assert_not_awaited()
        self.clock.return_value = NOW
        self.engine._decision_vision.side_effect = None

        async def slow_judge(*args, **kwargs):
            self.clock.return_value += 1
            return judgment(1)

        self.engine.gateway.generate.side_effect = slow_judge
        await self.handle([message(1, age=45)])
        self.assertEqual(self.last_code(), "stale_batch")
        self.engine._respond.assert_not_awaited()

    async def submit_selected(self, meta, state, batch, target, cfg, rows, people, direct):
        await self.engine._send(meta, state, target, f"回复{target.row['seq']}", cfg, not direct)

    async def test_chat_08_direct_then_ordinary_then_named_during_gap(self):
        state = self.state

        self.engine._respond.side_effect = self.submit_selected
        await self.handle([message(1, directed=True)])
        self.assertEqual((state.last_reply, state.last_target, state.attention_until),
                         (NOW, "alice", NOW + 105))
        self.assertIsNone(state.last_ordinary_reply)
        self.assertFalse(state.unsolicited)

        self.clock.return_value = NOW + 1
        self.engine.gateway.generate.return_value = judgment(2)
        await self.handle([message(2, uid="bob")])
        self.assertEqual(state.last_ordinary_reply, NOW + 1)
        self.assertEqual(state.last_target, "bob")

        self.clock.return_value = NOW + 10
        self.engine.gateway.generate.return_value = judgment(3, intent="requested")
        await self.handle([message(3, named=True, text="肥鱼，你看")])
        self.assertTrue(self.engine._respond.await_args.args[-1])
        self.assertEqual((state.last_reply, state.last_ordinary_reply), (NOW + 10, NOW + 1))
        self.assertEqual(state.attention_until, NOW + 115)

        self.clock.return_value = NOW + 12
        await self.handle([message(4)])
        self.assertEqual(self.last_code(), "ordinary_gap")
        self.clock.return_value = NOW + 13
        self.engine.gateway.generate.return_value = judgment(5)
        await self.handle([message(5)])
        self.assertEqual(state.last_ordinary_reply, NOW + 13)
        self.assertEqual(list(state.unsolicited), [NOW + 1, NOW + 13])
        self.assertEqual(list(state.replies), [NOW, NOW + 1, NOW + 10, NOW + 13])
        self.assertEqual(self.engine._respond.await_count, 4)
        self.draw.assert_not_called()

    async def test_explicit_name_then_natural_mention_then_at(self):
        state = self.state

        self.engine._respond.side_effect = self.submit_selected
        self.engine.gateway.generate.return_value = judgment(1, intent="requested")
        await self.handle([message(1, named=True, text="肥鱼，来吗")])
        self.assertEqual(state.last_reply, NOW)
        self.assertIsNone(state.last_ordinary_reply)

        self.clock.return_value += 1
        self.engine.gateway.generate.return_value = judgment(2, intent="joining")
        await self.handle([message(2, named=True, text="刚刚看见肥鱼")])
        self.assertEqual(state.last_ordinary_reply, NOW + 1)
        self.clock.return_value += 1
        await self.handle([message(3, directed=True)])
        self.assertEqual((state.last_reply, state.last_ordinary_reply), (NOW + 2, NOW + 1))
        await self.handle([message(4)])
        self.assertEqual(self.last_code(), "ordinary_gap")
        self.assertEqual(list(state.unsolicited), [NOW + 1])

    async def test_split_reply_uses_last_accepted_part_even_when_interrupted_or_declined(self):
        self.cfg["reply"].update(split_enabled=True, split_on_newline=True, gap_min=0, gap_max=0)
        for stop in ("interrupt", "decline", "complete"):
            with self.subTest(stop=stop):
                state = SessionState()
                interrupt = asyncio.Event()
                target = message(1)

                async def send(event, part):
                    self.clock.return_value = NOW if part == "第一段" else NOW + 5
                    if stop == "interrupt":
                        interrupt.set()
                    return part == "第一段" or stop == "complete"

                self.engine.host.send = AsyncMock(side_effect=send)
                self.assertTrue(await self.engine._send(
                    self.meta, state, target, "第一段\n第二段", self.cfg, True,
                    model_reply=True, interruption=interrupt,
                ))
                self.assertEqual(state.last_ordinary_reply, NOW + 5 if stop == "complete" else NOW)
                self.assertEqual(state.last_reply, self.clock.return_value)
                self.assertEqual(list(state.unsolicited), [state.last_reply])
                self.assertEqual(target.info["reply_complete"], stop == "complete")
                self.assertEqual(self.engine.host.send.await_count, 1 if stop == "interrupt" else 2)

    async def test_no_submission_or_wait_notice_preserves_active_gap(self):
        state = SessionState(last_ordinary_reply=NOW - 3)
        target = message(1)
        interrupt = asyncio.Event()
        interrupt.set()
        self.assertFalse(await self.engine._send(
            self.meta, state, target, "打断", self.cfg, True, interruption=interrupt,
        ))
        self.assertTrue(await self.engine._send(
            self.meta, state, target, "稍等", self.cfg, True, status_ack=True,
        ))
        self.engine.host.send = AsyncMock(side_effect=[False, TimeoutError()])
        for text in ("拒绝", "超时"):
            self.assertFalse(await self.engine._send(self.meta, state, target, text, self.cfg, True))
        self.assertEqual(state.last_ordinary_reply, NOW - 3)
        self.assertEqual((state.last_reply, list(state.unsolicited)), (0, []))

    async def test_media_observation_follows_reply_intent_and_direct_outputs_keep_gap(self):
        state = self.state
        target = message(1)
        item = SimpleNamespace(asset_id="asset", message=1, kind="video")
        self.engine._safe_context = AsyncMock(return_value=([], []))
        self.engine._model_reply = AsyncMock(side_effect=["自然接话", "直接分析"])
        for ordinary in (True, False):
            self.assertTrue(await self.engine._reply_from_observation(
                self.meta, state, target, item, "观察", self.cfg, ordinary, asyncio.Event(),
            ))
            self.assertEqual(state.last_ordinary_reply, NOW)
            self.clock.return_value += 1
        for spoken in ("语音", ""):
            await self.engine._record_media_submission(self.meta, state, target, 1, self.cfg, spoken=spoken)
            self.assertEqual((state.last_ordinary_reply, state.last_reply), (NOW, self.clock.return_value))
            self.clock.return_value += 1
        self.assertEqual(list(state.unsolicited), [NOW])
        self.assertEqual(len(state.replies), 4)

    async def test_attention_event_await_precedes_reply_history_and_does_not_renew(self):
        state = self.state
        state.attention_until = NOW + 3
        target = message(1)
        target.info["attention_candidate"] = True
        observed = []

        async def record(*args, **kwargs):
            if args[-1] == "decision_attention_replies":
                observed.append((state.attention_replies, state.last_reply, list(state.replies)))

        self.engine.store.call.side_effect = record
        await self.engine._send(self.meta, state, target, "继续", self.cfg, True)
        self.assertEqual(observed, [(1, 0, [])])
        self.assertEqual((state.attention_until, state.last_reply), (NOW + 3, NOW))
        self.assertEqual(list(state.unsolicited), [NOW])
        self.assertEqual(list(state.replies), [NOW])

    async def test_ack_and_decline_do_not_count_but_media_updates_last_reply(self):
        state = self.state
        target = message(1)
        await self.engine._send(self.meta, state, target, "稍等", self.cfg, False, status_ack=True)
        self.engine.host.send = AsyncMock(return_value=False)
        await self.engine._send(self.meta, state, target, "失败", self.cfg, True)
        self.assertEqual((state.last_reply, state.attention_until, list(state.replies)), (0, 0, []))
        await self.engine._record_media_submission(self.meta, state, target, 1, self.cfg)
        self.assertEqual((state.last_reply, state.last_text, state.attention_until),
                         (NOW, "[图片回复]", 0))
        self.assertEqual(list(state.replies), [NOW])
        self.assertFalse(state.unsolicited)
        self.assertIsNone(state.last_ordinary_reply)
