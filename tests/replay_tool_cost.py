"""Count synthetic requests at the actual host and WebTransport boundaries."""
from __future__ import annotations

import asyncio
import csv
import json
import random
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from astrbot_plugin_fiyu_core.core.reply_prompt import CHAT_RULES
from astrbot_plugin_fiyu_core.core.telemetry import BudgetExceeded
from astrbot_plugin_fiyu_core.core.web_content import links_from_text
from test_reply_requests import (Engine, FakeHost, LOGGER, NOW, SessionState,
                                 TurnControl, call, encode, fixture)
from test_v0311 import OPUS, REDDIT, opus_result, search_result, video_result
from s2scenarios import CALLS, CASES, HISTORY, PICTURES, VIDEO, WARM


def estimate(text):
    # Same weights as util.conservative_tokens, without per-field overhead.
    chinese = sum("\u2e80" <= c <= "\u9fff" for c in text)
    return 2 * chinese + (len(text) - chinese + 2) // 3


def components(request):
    data = json.loads(request["prompt"])
    prefix, sep, rules = request["system"].partition(CHAT_RULES)
    parts = dict(system=sep + rules if sep else prefix,
                 persona=(prefix if sep else "") + encode(request["contexts"] or []),
                 history="", memory="", tools="", results="", question="", fixed="")
    if request["tools"]:
        parts["tools"] = encode(request["tools"])
    if request["tool_results"]:
        parts["results"] = encode(request["tool_results"])
    for k, v in data.items():
        bucket = "fixed"
        if k in ("participants", "related_memories", "style_examples", "reviewed_speaker_profile",
                 "public_research_notes", "bound_personal_facts"):
            bucket = "memory"
        elif k in ("behavior", "style_counterexamples"):
            bucket = "persona"
        elif k == "chat":
            bucket = "history"
        elif k in ("target_text", "message", "question"):
            bucket = "question"
        elif k in ("tool_evidence", "public_evidence", "dota_evidence", "evidence", "image_descriptions"):
            bucket = "results"
        parts[bucket] += encode({k: v})
    return parts


class Transport:
    def __init__(self, case):
        self.case = case
        self.calls = []

    async def request(self, provider, operation, value, key, timeout, limit=6):
        self.calls.append((provider, operation, value))
        if self.case == "timeout":
            raise asyncio.TimeoutError()
        if operation == "search":
            return search_result(REDDIT) if "reddit" in value.lower() else search_result()
        if provider == "bilibili":
            video = video_result()
            video["data"].update(bvid=VIDEO.split("/")[-2], desc="作者官网 example.org https://example.org/")
            if self.case == "conflict":
                video["data"]["desc"] += " 另一个官网 example.net https://example.net/"
            return video
        if value == OPUS and provider == "firecrawl":
            return opus_result()
        return {"results": [{"url": value, "title": "公开资料", "text": "合成原文用于核对字段。"}]}


async def replay(case, root, *, question=None, setup=None, script=None):
    cfg, meta, direct, rows, batch, people = fixture(
        "private" if case == "private" else "join" if case == "group" else "group")
    cfg["tools"].update(web_enabled=case != "disabled", contextual_tools=True)
    cfg["dota"]["enabled"] = True
    cfg["persona"]["history_enabled"] = True
    cfg["tools"].update(kb_enabled=True, kb_bindings=[
        dict(alias="docs", name="docs", description="测试手册", allow_private=False, allowed_groups=["g1"])])
    cfg["models"].update(vision_provider="vision", web_query_provider="aux")
    cfg["reply"]["image_enabled"] = True
    cfg["web"]["query_helper_calls"] = 1
    host = FakeHost()
    engine = Engine(root, host, LOGGER)
    engine.running = True
    engine.rng.seed(31405)
    engine.config.snapshot = lambda: cfg
    engine.log.emit = Mock()
    engine.log.public_web = Mock()
    engine.media_actions.ready = lambda kind, *_: kind in ("image", "tts")
    engine.media_actions.inputs_ready = lambda *_: True
    engine._dota = SimpleNamespace(aliases={"heroes": {"luna": ["露娜", "月骑"],
                                                         "medusa": ["美杜莎"]}},
                                   quota=SimpleNamespace(shutdown=AsyncMock()))
    transport = engine.web.transport = Transport(case)
    for name in ("tinyfish", "firecrawl"):
        engine.web.credentials.set(name, "fixture-only-" + name)
    target = batch[-1]
    state = SessionState(turn=TurnControl("alice", 4))
    text = CASES[case] if question is None else question
    if case != "named":
        rows[1]["text"] = "好呀"
    rows[-1]["text"] = text
    rows[-2]["text"] = HISTORY.get(case, "今天很开心")
    target.info.update(original=text, text=text, query_signal=(
        "required" if case in ("signal", "offline", "memory", "ocr", "private_query") else "none"))
    images = []
    if case in PICTURES:
        count = 2 if case == "compare" else 1
        rows[-1]["image_count"] = count if case != "detail" else 0
        images = [dict(asset_id=f"img-4-{i+1}", message=4, text="合成地标") for i in range(
            rows[-1]["image_count"])]
    engine._describe_vision = AsyncMock(return_value=images)
    engine.memory.auto_context = AsyncMock(return_value="" if case == "missing" else "共同经历")
    engine.memory.style_context = AsyncMock(return_value="学习表达")
    engine.research.recall = AsyncMock(return_value={"notes": ["合成资料"]})
    engine.stickers.options = AsyncMock(return_value=([], False))
    for url in links_from_text(text):
        state.web_links.append(dict(uid="alice", message=4, ts=NOW, url=url))
    requests, reserves, executed, events = [], [], [], []
    lookups = []
    for operation in ("search", "read"):
        original = getattr(engine.web, operation)

        async def lookup(*args, _run=original, **kwargs):
            result = await _run(*args, **kwargs)
            lookups.append(result.get("cache_hit", False))
            return result

        setattr(engine.web, operation, lookup)
    generate = host.generate
    original_call = engine.tools._call
    first = None

    async def read(name, *args):
        return {"private_account": ("",), "recent_bot_messages": [rows[1]],
                "recent_interactions": {"alice": 3}}.get(name)

    async def reserve(module, amount, *_):
        reserves.append((module, amount))
        if case == "budget":
            raise BudgetExceeded()
        return "2027-01-15"

    async def invoke(name, args, *rest):
        executed.append(name)
        if name in ("search_web", "read_web"):
            return await original_call(name, args, *rest)
        if case == "missing":
            return {"results": []}
        return {"fixture": name, "scope": meta["scope"], "value": "合成证据"}

    async def model(provider, prompt, system, **kw):
        nonlocal first
        req = json.loads(encode(dict(provider=provider, prompt=prompt, system=system, **kw)))
        requests.append(req)
        names = [s["name"] for s in kw["tools"] or []]
        step = sum(r["provider"] != "aux" for r in requests)
        response = "模拟回复"
        if provider == "aux":
            response = '{"needed":false}'
        elif script:
            response = script(step, req) or response
        elif case == "cancel":
            state.turn.event.set()
        elif case in CALLS and (step == 1 or case == "repeat" and step == 2):
            spec = CALLS[case]
            if spec[0] in names:
                response = call(*spec, step)
                if case == "revoked":
                    cfg["dota"]["enabled"] = False
            elif case in ("expand", "revoked") and "query_dota_hero" in names:
                response = call("query_dota_hero", "hero", "月骑", step)
        elif case in ("expand", "revoked") and step == 2 and "query_dota_hero" in names and not executed:
            response = call("query_dota_hero", "hero", "月骑", step)
        host.responses.append(response)
        result = await generate(provider, prompt, system, **kw)
        req["output"] = response
        if provider != "aux" and result.completion_text and not state.turn.event.is_set():
            first = time.perf_counter()
        return result

    engine.store.call = read
    engine.gateway._reserve = reserve
    engine.gateway._record = AsyncMock()
    engine.tools._call = invoke
    host.generate = model
    try:
        if setup:
            setup(engine, cfg, state, batch)
        with patch("time.time", return_value=NOW), patch("random.choice", random.Random(31405).choice):
            if case in WARM:
                state.web_links.append(dict(uid="alice", message=2, ts=NOW-20, url=VIDEO))
                if case == "pin":
                    state.web_links.append(dict(uid="alice", message=3, ts=NOW-5, url=OPUS))
                warm = await engine.web.read(dict(meta, shared_links=[VIDEO]), cfg, VIDEO)
                assert warm.get("page"), warm
                transport.calls.clear()
                lookups.clear()
                engine.log.emit.reset_mock()
            start = time.perf_counter()
            try:
                answer = await engine._model_reply(meta, cfg, state, batch, target, rows, people, direct)
            except BudgetExceeded:
                if case != "budget":
                    raise
                answer = "budget"
            end = time.perf_counter()
        events = [c.args[1] for c in engine.log.emit.call_args_list if len(c.args) >= 2]
        return dict(case=case, requests=requests, reserves=reserves, executed=executed,
                    expansions=events.count("expanded"), answer=answer, http=transport.calls,
                    misses=lookups.count(False), hits=events.count("cache_hit"), first_ms=round((first-start)*1000, 3) if first else "",
                    turn_ms=round((end-start)*1000, 3))
    finally:
        await engine.stop()


def measurements(row):
    seen = set()
    for i, req in enumerate(row["requests"] or [None]):
        parts = components(req) if req else dict.fromkeys(
            "system persona history memory tools results question fixed".split(), "")
        weights = {k: estimate(v) for k, v in parts.items()}
        repeated = sum(weights[k] for k, v in parts.items() if (k, v) in seen)
        seen.update(parts.items())
        names = [s["name"] for s in req["tools"] or []] if req else []
        module, reserve = row["reserves"][i]
        yield dict(case=row["case"], question_text=CASES[row["case"]], request=i+1 if req else 0,
                   module=module, main=int(bool(req) and module == "reply"),
                   aux=int(bool(req) and module != "reply"), mounted=len(names), names="|".join(names),
                   **weights, input_est=sum(weights.values()), repeat_subset=repeated,
                   output_est=estimate(encode(req["output"])) if req else 0, reserve_attempt=reserve,
                   executed=len(row["executed"]) if not i else 0,
                   calls="|".join(row["executed"]) if not i else "",
                   expanded=row["expansions"] if not i else 0,
                   mock_http=len(row["http"]) if not i else 0, cache_hit=row["hits"] if not i else 0,
                   cache_miss=row["misses"] if not i else 0,
                   first_ms=row["first_ms"] if not i else "", turn_ms=row["turn_ms"] if not i else "")


async def main():
    with TemporaryDirectory() as root:
        writer = None
        for case in CASES:
            row = await replay(case, Path(root) / case)
            for line in measurements(row):
                if not writer:
                    writer = csv.DictWriter(sys.stdout, list(line), lineterminator="\n")
                    writer.writeheader()
                writer.writerow(line)


if __name__ == "__main__":
    asyncio.run(main())
