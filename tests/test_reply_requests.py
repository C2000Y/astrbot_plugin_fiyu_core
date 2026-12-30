"""Model-boundary fixtures. Run as a script to emit one ordered JSON line per case."""
from __future__ import annotations

import asyncio
import json
import random
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from astrbot_plugin_fiyu_core.core.attachments import WaitingTask
from astrbot_plugin_fiyu_core.core.config import defaults
from astrbot_plugin_fiyu_core.core.engine import Engine, Pending, SessionState, TurnControl
from astrbot_plugin_fiyu_core.core.media_actions import MediaIntent
from astrbot_plugin_fiyu_core.core.telemetry import BudgetExceeded
from astrbot_plugin_fiyu_core.core.vision import RecentImage
from test_core import FakeHost, LOGGER, metadata

NOW = 1_800_000_000
URL = "https://example.org/news"
CASES = {
    "group": "今晚一起玩吗",
    "join": "我也想去",
    "correction": "不对，应该是昨天",
    "private": "你还记得我吗",
    "guest": "你好",
    "remember": "记住我喜欢下雨",
    "truncated": "起点" + "长文本" * 600 + "尾部",
    "vision": "看看图",
    "observe": "看看视频",
    "edit": "帮我改图",
    "sticker": "来个表情包",
    "web": "查一下最新新闻",
    "dota": "查一下刀塔7.38版本补丁",
    "tools": "我们上次聊过什么",
    "summary": "我们上次聊过什么",
    "retry": "能再说说吗",
    "budget": "能再说说吗",
    "revoked": "我们上次聊过什么",
    "interrupted": "有结果吗",
}


def encode(value):
    # Keep insertion order, including tool schema keys. Never parse/reformat prompt strings.
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def fixture(case):
    cfg = defaults()
    private = case in ("private", "guest")
    meta = metadata(kind="private" if private else "group")
    cfg["access"].update(mode="active", allowed_groups=["g1"], private_enabled=True,
                         private_open=True, private_users=["alice"] if case == "private" else [])
    cfg["models"]["chat_provider"] = "fixed-chat" if case == "private" else ""
    cfg["memory"].update(enabled=True, explicit_immediate=True)
    cfg["tools"].update(web_enabled=case == "web", contextual_tools=False)
    cfg["dota"]["enabled"] = case == "dota"
    cfg["research"].update(enabled=True, recall_count=2)
    cfg["learning"]["affinity_enabled"] = True
    cfg["reply"].update(max_tool_rounds=1 if case == "summary" else 3, max_tool_calls=4,
                        split_enabled=case != "guest", split_on_newline=True, max_parts=3)
    cfg["social"].update(enabled=case != "guest", relationships_enabled=case != "private",
                         energy_enabled=True, casual_silence=True, negative_examples_count=1,
                         negative_examples=[dict(scene="question", user="今晚一起玩吗",
                                                 avoid="过度解释", prefer="简短回应")])
    cfg["persona"].update(context_chars=460 if case == "truncated" else 5000,
                          extra_prompt="附加约束\n保留分隔", fallback_prompt="备用人格")
    direct = case not in ("join", "correction", "observe")
    rows = [
        dict(seq=i, ts=NOW - age, uid=uid, ref=uid, name=uid, text=text,
             directed=i == 4 and direct, bot=uid == "BOT", explicit=case == "remember",
             image_count=int(i == 4 and case in ("vision", "edit")))
        for i, (age, uid, text) in enumerate([
            (400, "bob", "之前的消息"), (100, "BOT", "上次说到这里"),
            (5, "alice", "补一句"), (0, "alice", CASES[case]),
        ], 1)
    ]
    rows[-1]["identity_refs"] = {"mentioned": ["bob"], "quoted": ["bob"]}
    persona = {"system": "" if case == "guest" else "你是肥鱼。\n按话题聊天。", "examples": [
        {"role": "user", "content": "今晚一起玩吗"}, {"role": "assistant", "content": "好啊"},
    ]}
    batch = [Pending(object(), row, dict(original=row["text"], text=row["text"], images=[],
                                        at_others=False, mention_target="bot" if direct else "unknown",
                                        media_intent=MediaIntent()), persona) for row in rows[-2:]]
    people = [dict(uid=uid, ref=uid, name=uid, aliases=["小" + uid], note="已审核",
                   affinity=5, role="friend", interactions=11, blocked=uid == "hidden")
              for uid in ("bob", "alice", "hidden")]
    return cfg, meta, direct, rows, batch, people


def call(name, key, value, index):
    return dict(tools_call_name=[name], tools_call_args=[{key: value}], tools_call_ids=[f"call-{index}"])


async def capture(case, root):
    cfg, meta, direct, rows, batch, people = fixture(case)
    target = batch[-1]
    state = SessionState(turn=TurnControl("alice", 4))
    host = FakeHost()
    host.media_supported = lambda event, kind: True
    engine = Engine(root, host, LOGGER)
    engine.running = True
    engine.rng.seed(31405)
    engine.config.snapshot = lambda: cfg
    engine.log.emit = Mock()
    engine.log.public_web = Mock()
    engine._dota = SimpleNamespace(aliases={}, quota=SimpleNamespace(shutdown=AsyncMock()))
    requests, events = [], []
    generate = host.generate

    async def record_request(provider, prompt, system, **kwargs):
        # ReplyService appends to history in place after each request.
        requests.append(json.loads(encode(dict(provider=provider, prompt=prompt, system=system, **kwargs))))
        if case == "revoked":
            cfg["access"]["mode"] = "off"
        return await generate(provider, prompt, system, **kwargs)

    async def read(name, *args):
        events.append(["read", name, args])
        if name == "recent_interactions" and case == "edit":
            # The task captured before relationship retrieval must survive a concurrent update.
            target.info.pop("pending_media_task")
        return {
            "recent_bot_messages": [rows[1]],
            "recent_interactions": {"alice": 3},
            "profile_for_reply": {"facts": ["喜欢雨天"]},
            "shared_private_memories": [{"title": "偏好", "gist": "喜欢下雨"}],
            "private_account": ("test" if case == "private" else "",),
        }.get(name)

    async def reserve(*args):
        events.append(["reserve", args])
        if case == "budget" and requests:
            raise BudgetExceeded()
        return "2027-01-15"

    async def record(day, module, provider, estimate, failed, usage, elapsed, scope, failure, **kwargs):
        events.append(["usage", day, module, provider, estimate, failed, usage, scope, kwargs])

    async def execute(specs, name, args, *rest):
        events.append(["execute", name, args, [s["name"] for s in specs]])
        return encode({"tool": name, "value": "模拟证据", "args": args})

    async def prepare(turn_meta, *args, **kwargs):
        turn_meta["_web_turn"].links.add(URL)
        await turn_meta["_web_wait_notice"]()
        return {"status": "partial", "page": {"url": URL, "title": "测试资料"}}

    host.generate = record_request
    engine.store.call = read
    engine.gateway._reserve = reserve
    engine.gateway._record = record
    engine.tools.execute = execute
    engine.web_query.prepare = prepare
    engine.memory.auto_context = AsyncMock(return_value="相关记忆")
    engine.memory.style_context = AsyncMock(return_value="学习表达")
    engine.research.recall = AsyncMock(return_value={"notes": ["研究笔记"]})
    engine.stickers.options = AsyncMock(return_value=([{"id": "s1", "description": "开心"}], True)
                                        if case == "group" else ([], False))
    engine._describe_vision = AsyncMock(return_value=[])
    observations = None
    if case == "vision":
        state.images.append(RecentImage(4, "alice", NOW, object(), "alice"))
        engine._describe_vision.return_value = [{"asset_id": "img-4-1", "message": 4, "text": "山"}]
        target.info["media_input_status"] = [{"kind": "audio", "text": "语音转写"}]
    elif case == "edit":
        target.info["media_intent"] = MediaIntent(kind="image", operation="edit", needs_details=True)
        target.info["pending_media_task"] = WaitingTask(
            "image", "edit", "帮我改图", "", "reference", 3, NOW + 90,
        )
    elif case == "observe":
        observations = [{"asset_id": "vid-4-1", "message": 4, "observation": "海浪"}]
    elif case == "web":
        state.web_links.append(dict(uid="alice", message=3, ts=NOW - 5, url=URL))
        host.responses.append(call("search_web", "query", "新闻", 1))
    elif case in ("tools", "summary", "revoked"):
        host.responses.append(call("recall_memory", "query", "上次", 1))
        if case == "tools":
            host.responses.append(call("recall_memory", "query", "话题", 2))
    elif case in ("retry", "budget"):
        host.responses.append("")
    elif case == "correction":
        target.replan_depth = 1
    elif case == "interrupted":
        state.turn.event.set()
    host.responses.append("模拟回复")
    try:
        with patch("time.time", return_value=NOW), patch("random.choice", random.Random(31405).choice):
            answer = await engine._model_reply(
                meta, cfg, state, batch, target, rows, people, direct=direct,
                media_observations=observations, allow_media_actions=not observations,
            )
        return dict(case=case, requests=requests, events=events, answer=answer,
                    notices=[text for _, text in host.sent], links=list(state.web_links),
                    scene=target.scene, detail=target.detail, cooldown=target.cooldown,
                    energy=[state.energy, state.energy_at], stickers=target.info.get("sticker_choices"))
    finally:
        await engine.stop()


async def snapshots():
    with TemporaryDirectory() as root:
        for case in CASES:
            yield await capture(case, Path(root) / case)


class RequestTests(unittest.IsolatedAsyncioTestCase):
    async def test_model_boundary(self):
        async for row in snapshots():
            case = row["case"]
            with self.subTest(case=case):
                requests = row["requests"]
                count = {"interrupted": 0, "tools": 3, "summary": 2, "web": 2, "retry": 2}.get(case, 1)
                self.assertEqual(len(requests), count)
                self.assertEqual(sum(e[0] == "usage" for e in row["events"]), count)
                if case in ("interrupted", "revoked"):
                    self.assertEqual(row["answer"], "")
                    continue
                if case == "budget":
                    self.assertTrue(row["answer"])
                    self.assertNotEqual(row["answer"], "模拟回复")
                else:
                    self.assertEqual(row["answer"], "模拟回复")
                first = requests[0]
                data = json.loads(first["prompt"])
                self.assertEqual(data["target_message"], 4)
                self.assertEqual(first["provider"], "fixed-chat" if case == "private" else "chat")
                if case == "tools":
                    self.assertTrue(all("recall_memory" in [t["name"] for t in r["tools"]] for r in requests))
                    self.assertEqual([len(r["tool_results"]) for r in requests], [0, 1, 2])
                    self.assertIn("call-2", encode(requests[2]["tool_results"]))
                if case in ("summary", "web"):
                    self.assertEqual(requests[1]["tool_results"], [])
                    self.assertIn("模拟证据", requests[1]["prompt"])
                if case == "guest":
                    self.assertFalse(first["tools"])
                    self.assertFalse(data["related_memories"])
                    self.assertNotIn("reviewed_speaker_profile", data)
                if case == "edit":
                    self.assertEqual(data["pending_media_task"]["request"], "帮我改图")
                if case == "private":
                    self.assertIn("bound_personal_facts", data)
                if case == "truncated":
                    self.assertEqual(len(data["chat"]), 1)
                    self.assertTrue(data["chat"][0]["text"].endswith("尾部"))
                if case == "group":
                    self.assertIn("sticker_candidates", data)
                    self.assertIn("style_counterexamples", data)
                    self.assertEqual([x["role"] for x in first["contexts"]][:2], ["user", "assistant"])
                fields = {"vision": "audio_notice", "observe": "media_observations",
                          "web": "public_evidence", "dota": "dota_evidence", "edit": "media_notice",
                          "remember": "remember_notice", "correction": "turn_notice"}
                if case in fields:
                    self.assertIn(fields[case], data)


async def main():
    async for row in snapshots():
        print(encode(row))


if __name__ == "__main__":
    asyncio.run(main())
