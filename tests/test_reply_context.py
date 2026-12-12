"""Synchronous reply construction with the standard library only (python -S)."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from astrbot_plugin_fiyu_core.core import reply_context as context, reply_prompt as prompt
from astrbot_plugin_fiyu_core.core.personality import INDEPENDENCE, SILENT


class ReplyContextTests(unittest.TestCase):
    def setUp(self):
        self.target = SimpleNamespace(
            row={"seq": 3, "ts": 500, "ref": "a", "text": "这个呢"},
            info={"reply_intent": "joining", "mention_target": "other"}, scene="", detail="",
        )
        self.rows = [{"seq": 2, "ts": 320, "text": "Python 代码"}, self.target.row]
        self.focus = context.select_focus([self.target], self.target, self.rows, False)

    def test_inherited_topic_does_not_grant_direct_reply(self):
        self.assertEqual(self.focus.topic, "Python 代码\n这个呢")
        self.assertEqual((self.focus.scene, self.focus.detail, self.focus.intent),
                         ("technical", "short", "joining"))
        self.assertEqual(self.target.scene, "")
        self.target.info.update(reply_intent="requested", at_others=True)
        self.assertFalse(context.select_focus([self.target], self.target, self.rows, False).requested)
        self.assertTrue(context.select_focus([self.target], self.target, self.rows, True).requested)

    def test_participant_order_blocking_and_shared_alias_budget(self):
        cfg = {"access": {"blocked_users": ["b"]}, "social": {"relationships_enabled": False},
               "learning": {"affinity_enabled": True}}
        people = {k: dict(ref=k, uid=k, name="昵称" + k, aliases=[k * 60], note="备注",
                          role="friend", affinity=4, blocked=k == "c") for k in "abcdefghijklmnopqr"}
        refs = context.related_refs({"identity_refs": {"mentioned": ["d", "b"], "quoted": ["d", "a", "c"]}},
                                    list(people.values()), ["b"])
        self.assertEqual(refs, ["d", "a"])
        known = context.participants(cfg, list(people), people, {})
        self.assertEqual([p["speaker"] for p in known], list("adefghijklmnopq"))
        self.assertEqual(sum("aliases" in p for p in known), 5)
        self.assertEqual(known[0]["relationship"], "熟悉")
        self.assertNotIn("uid", known[0])

    def test_link_freshness_batch_override_and_deduplication(self):
        def link(seq, ts, name, uid="a"):
            return dict(message=seq, ts=ts, url="https://example.org/" + name, uid=uid)

        links = [link(2, 319, "old"), link(2, 320, "boundary"), link(2, 321, "boundary"),
                 link(3, 0, "current"), link(2, 500, "blocked", "b"), link(4, 500, "future")]
        index = context.shared_links(links, self.target.row, self.rows, [3, 4], [], ["b"])
        self.assertEqual([x["url"].split("/")[-1] for x in index], ["boundary", "current"])

    def test_order_and_transcript_contract(self):
        render = Mock(return_value='[{"n":3}]')
        with patch.object(context, "stamp", return_value="fixed"):
            data = context.build_context(self.focus, "group", 3, [self.target], self.rows, 720,
                                         transcript=render, participants=[], memories="记忆",
                                         style="表达", vision=[], links=[])
        render.assert_called_once_with(self.rows, 720, batch_ids=[3], timing=True, addressing={3: "other"})
        self.assertEqual(list(data), [
            "time", "session_type", "target_message", "target_text", "reply_intent", "current_speaker",
            "participants", "chat", "related_memories", "style_examples", "image_descriptions",
        ])
        self.assertEqual(data["chat"], [{"n": 3}])
        self.assertEqual(data["time"], "fixed")

    def test_persona_and_conditional_suffix_order(self):
        cfg = dict(persona=dict(fallback_prompt="备用", extra_prompt="补充"),
                   social=dict(enabled=False), reply=dict(split_enabled=False))
        system = prompt.system_prompt(cfg, {"system": ""}, "group", self.focus,
                                      negatives=[{}], can_silent=True, stickers={"s1": True})
        self.assertTrue(system.startswith("备用\n\n补充\n\n" + prompt.CHAT_RULES + "\n\n" + INDEPENDENCE))
        self.assertLess(system.index("style_counterexamples"), system.index(SILENT))
        self.assertLess(system.index(SILENT), system.index("sticker_candidates"))

    def test_media_order_and_notice_priority(self):
        data = {}
        prompt.add_media_context(data, missing_image=True, assets=[{}], observations=[{}],
                                 input_status=[{}], explicit=True)
        self.assertEqual(list(data), [
            "image_notice", "recent_assets", "media_observations", "media_observation_notice",
            "media_input_status", "audio_notice", "remember_notice",
        ])
        intent = SimpleNamespace(needs_details=True, operation="edit", awaiting="reference", inquiry=True)
        self.assertIn("改图", prompt.media_notice(intent))
        intent.needs_details = False
        self.assertIn("等候", prompt.media_notice(intent))
