"""Standalone policy tests. Run with python -S, without a plugin host or database."""
from __future__ import annotations

import unittest
from collections import deque
from types import SimpleNamespace
from unittest.mock import Mock

from astrbot_plugin_fiyu_core.core import reply_policy as policy
from astrbot_plugin_fiyu_core.core.decision import DecisionTraffic, Judgment


def pending(seq, *, direct=False, poke=False, depth=0, named=False, other=False,
            text="开一把", ts=1000):
    return SimpleNamespace(
        row=dict(seq=seq, text=text, ts=ts, directed=direct, image_count=0),
        info=dict(name_hit=named, original=text, poke=poke, at_others=other,
                  direct_reason="poke" if poke else "at"),
        replan_depth=depth,
    )


class ReplyPolicyTests(unittest.TestCase):
    def setUp(self):
        self.d = dict(
            enabled=True, name_mode="smart", continuation_seconds=105,
            attention_cooldown_seconds=20, max_replies_per_minute=2,
            unsolicited_window_seconds=300, max_unsolicited_replies=1,
            unsolicited_gap_seconds=12, stale_seconds=45,
            ordinary_check_probability=0.5, dynamic_enabled=False,
        )
        self.cfg = dict(
            decision=self.d, persona={"names": ["肥鱼"]}, access={"blocked_users": []},
            social=dict(enabled=True, energy_enabled=False, interests=["刀塔"]),
        )
        self.state = SimpleNamespace(
            attention_until=0, attention_replies=0, last_reply=0, last_ordinary_reply=None, last_target="",
            replies=deque(), unsolicited=deque(), traffic=DecisionTraffic(),
            energy_at=0, energy=0.65,
        )
        self.clock = Mock(return_value=1000)
        self.monotonic = Mock(return_value=70)
        self.draw = Mock(return_value=0.25)

    def select(self, *items):
        return policy.select_candidate(
            self.state, items, self.cfg, kind="group", people=[],
            clock=self.clock, monotonic=self.monotonic, draw=self.draw,
        )

    def test_private_and_reply_windows_have_different_inclusive_boundaries(self):
        requests = deque([10, 11])
        self.assertFalse(policy.admit_private_request(requests, 2, 69.99))
        self.assertEqual(list(requests), [10, 11])
        self.assertTrue(policy.admit_private_request(requests, 2, 70))
        self.assertEqual(list(requests), [11, 70])
        self.state.replies.extend([940, 941])
        self.state.unsolicited.extend([699, 700])
        self.assertEqual(policy.reply_limit(self.state, self.cfg, True, 1000), "hard_rate_limit")
        self.assertEqual(list(self.state.replies), [940, 941])
        self.assertEqual(list(self.state.unsolicited), [700])
        self.assertEqual(policy.reply_limit(self.state, self.cfg, False, 1000), "hard_rate_limit")
        self.d["max_replies_per_minute"] = 3
        self.assertEqual(policy.reply_limit(self.state, self.cfg, False, 1000), "ordinary_density_limit")
        self.assertEqual(policy.reply_limit(self.state, self.cfg, False, 1000.01), "")

    def test_cooldown_begins_at_expiry_and_ends_on_exact_boundary(self):
        self.state.attention_until = 1000
        self.assertEqual(policy.attention_cooldown(self.state, self.cfg, 999), 0)
        self.assertEqual(policy.attention_cooldown(self.state, self.cfg, 1000), 20)
        self.assertEqual(self.select(pending(1)).reason, "attention_cooldown")
        self.state.unsolicited.append(900)
        self.assertEqual(policy.reply_limit(self.state, self.cfg, False, 1019), "attention_cooldown")
        self.assertEqual(policy.reply_limit(self.state, self.cfg, True, 1019), "")
        self.assertEqual(policy.reply_limit(self.state, self.cfg, False, 1020), "ordinary_density_limit")
        self.d["continuation_seconds"] = 0
        self.assertEqual(policy.attention_cooldown(self.state, self.cfg, 1000), 0)
        self.draw.assert_not_called()

    def test_recent_non_poke_wins_before_sampling_and_read_air_switch(self):
        self.d["enabled"] = False
        self.state.attention_until = 1020
        a = pending(1, direct=True)
        b = pending(2, depth=1)
        c = pending(3, direct=True, poke=True)
        result = self.select(a, b, c, pending(4, named=True))
        self.assertIs(result.target, b)
        self.assertEqual((result.mode, result.reason), ("direct", "supplement"))
        self.assertIs(self.select(c, a).target, a)
        self.assertIs(self.select(pending(4, direct=True, poke=True), c).target, c)
        self.draw.assert_not_called()
        self.clock.assert_not_called()

    def test_attention_and_smart_name_priority_when_judge_disabled(self):
        self.state.attention_until = 1001
        self.d["enabled"] = False
        self.assertEqual(self.select(pending(1)).reason, "read_air_disabled")
        named = pending(2, named=True)
        self.assertEqual(self.select(named).mode, "attention")
        self.clock.return_value = 1001
        self.assertEqual(self.select(named).mode, "named")
        self.draw.assert_not_called()

    def test_named_batch_excludes_only_third_party_and_invisible_candidates(self):
        batch = [pending(1, named=True), pending(2, other=True), pending(3)]
        plan = self.select(*batch)
        self.assertEqual(plan.visible_targets(batch, {1, 2}), {1: batch[0]})
        self.assertEqual(list(plan.visible_targets(batch, {2, 3})), [3])
        self.state.attention_until = 1001
        attention = self.select(*batch)
        self.assertEqual(list(attention.visible_targets(batch, {1, 2, 3})), [1, 2, 3])
        self.draw.assert_not_called()

    def test_judgment_intent_and_legacy_vocative_fallback(self):
        for named, other, text, intent, expected, direct in (
            (True, False, "肥鱼，你在吗", "", "requested", True),
            (True, False, "昨天肥鱼也在", "", "joining", False),
            (True, False, "肥鱼，说说", "correction", "correction", False),
            (False, False, "今晚开一把", "requested", "requested", False),
            (True, True, "肥鱼，说说", "requested", "joining", False),
        ):
            with self.subTest(text=text, intent=intent, other=other):
                item = pending(1, text=text, named=named, other=other)
                result = Judgment(True, 0.9, 1, intent=intent, query_signal="required")
                chosen, actual = policy.resolve_judgment({1: item}, result, self.cfg)
                self.assertIs(chosen, item)
                self.assertEqual((actual, chosen.info["query_signal"]), (expected, "required"))
                self.assertEqual(policy.solicited(self.cfg, chosen), direct)
        untouched = pending(1)
        silent = Judgment(False, 1)
        self.assertEqual(policy.resolve_judgment({1: untouched}, silent, self.cfg), (None, ""))
        self.assertNotIn("reply_intent", untouched.info)

    def test_initial_invitation_is_rechecked_against_actual_target_and_freshness(self):
        ordinary = pending(1, ts=900)
        named = pending(2, named=True, ts=955)
        batch = [ordinary, named]
        self.state.last_reply = 999
        self.state.last_ordinary_reply = 999
        self.assertEqual(policy.batch_filter(self.state, self.cfg, batch, clock=self.clock),
                         (True, ""))
        self.assertEqual(policy.batch_filter(self.state, self.cfg, batch, ordinary, clock=self.clock),
                         (False, "ordinary_gap"))
        self.state.last_reply = 988
        self.state.last_ordinary_reply = 988
        self.assertEqual(policy.batch_filter(self.state, self.cfg, batch, ordinary, clock=self.clock),
                         (False, ""))
        self.clock.return_value += 0.01
        self.assertEqual(policy.batch_filter(self.state, self.cfg, batch, ordinary, clock=self.clock),
                         (False, "stale_batch"))

    def test_fixed_draw_sequence_and_signal_precedence(self):
        self.draw.side_effect = [0.5, 0.49, 0.0, 0.99]
        self.assertEqual(self.select(pending(1, text="嗯", ts=954)).reason, "stale_batch")
        self.assertEqual(self.select(pending(2, text="嗯")).reason, "empty_chatter")
        self.assertEqual(self.select(pending(3)).reason, "ordinary_sample_skipped")
        picture = pending(4, text="")
        picture.row["image_count"] = 1
        self.assertEqual(self.select(picture).mode, "sampled")
        self.d["ordinary_check_probability"] = 0
        self.assertEqual(self.select(pending(5)).mode, "skip")
        self.d["ordinary_check_probability"] = 1
        self.assertEqual(self.select(pending(6)).mode, "sampled")
        self.assertEqual(self.draw.call_count, 4)
        self.monotonic.assert_not_called()

    def test_energy_and_interest_adjust_probability_before_draw(self):
        self.cfg["social"]["energy_enabled"] = True
        self.state.energy_at = 1000
        self.state.energy = 0.2
        self.draw.return_value = 0.4
        self.assertEqual(self.select(pending(1)).mode, "skip")
        self.assertEqual(self.select(pending(2, text="来打刀塔")).mode, "sampled")
        self.assertEqual(self.state.energy_at, 1000)
        self.assertEqual(self.draw.call_count, 2)

    def test_dynamic_sampling_uses_separate_clock_and_recovers_over_time(self):
        self.d.update(dynamic_enabled=True, dynamic_short_seconds=15, dynamic_window_seconds=90,
                      dynamic_busy_rate=40, dynamic_busy_speakers=5, dynamic_min_probability=0.03,
                      dynamic_max_probability=0.75, dynamic_recovery_seconds=45)
        traffic = self.state.traffic
        for i in range(15):
            traffic.record(70, str(i))
        burst = self.select(pending(1))
        self.assertEqual((burst.mode, burst.activity.activity), ("skip", "burst"))
        self.assertEqual(traffic.last_sample, 70)
        self.monotonic.return_value = 161
        quiet = self.select(pending(2))
        self.assertEqual((quiet.mode, quiet.activity.activity), ("sampled", "quiet"))
        self.assertGreater(quiet.activity.probability, burst.activity.probability)
        self.assertEqual(traffic.last_sample, 161)
        self.assertFalse(traffic.messages)
        self.assertEqual(self.draw.call_count, 2)

    def test_attention_transition_after_judge_crosses_window_boundary(self):
        state = self.state
        state.attention_until = 1001
        target = pending(1)
        target.info["attention_candidate"] = True
        self.assertTrue(policy.update_attention(state, self.cfg, target, True, 1002))
        self.assertEqual((state.attention_until, state.attention_replies), (1001, 1))
        self.assertFalse(policy.update_attention(state, self.cfg, target, False, 1003))
        self.assertEqual((state.attention_until, state.attention_replies), (1108, 1))

    def test_ordinary_third_party_does_not_open_a_window_or_extend_it(self):
        state = self.state
        self.assertFalse(policy.update_attention(state, self.cfg, pending(1, other=True), True, 1000))
        self.assertEqual(state.attention_until, 0)
        self.assertFalse(policy.update_attention(state, self.cfg, pending(2), True, 1000))
        self.assertEqual(state.attention_until, 1105)
        self.assertFalse(policy.update_attention(state, self.cfg, pending(3), True, 1005))
        self.assertEqual(state.attention_until, 1105)

    def test_chat_08_direct_submission_leaves_gap_inactive(self):
        self.cfg["social"]["energy_enabled"] = True
        policy.record_submission(self.state, self.cfg, "alice", "收到", 1000,
                                 ordinary=False, clock=lambda: 1001)
        self.assertEqual((self.state.last_reply, self.state.energy_at), (1000, 1001))
        self.assertEqual((self.state.last_target, self.state.last_text), ("alice", "收到"))
        self.assertEqual(list(self.state.replies), [1000])
        self.assertFalse(self.state.unsolicited)
        self.assertIsNone(self.state.last_ordinary_reply)
        self.assertEqual(policy.reply_limit(self.state, self.cfg, False, 1011), "")
        self.assertEqual(policy.reply_limit(self.state, self.cfg, False, 1012), "")

    def test_gap_outlives_density_history_and_direct_submissions(self):
        self.d.update(unsolicited_window_seconds=30, unsolicited_gap_seconds=90)
        self.state.last_ordinary_reply = 0
        self.state.unsolicited.append(0)
        policy.record_submission(self.state, self.cfg, "alice", "收到", 80, ordinary=False)
        self.assertEqual(policy.reply_limit(self.state, self.cfg, True, 89), "")
        self.assertFalse(self.state.unsolicited)
        self.assertEqual(self.state.last_ordinary_reply, 0)
        self.assertEqual(policy.reply_limit(self.state, self.cfg, False, 89), "ordinary_gap")
        self.assertEqual(policy.reply_limit(self.state, self.cfg, False, 90), "")
