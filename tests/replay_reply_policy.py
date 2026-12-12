"""Emit comparable JSON lines for a source tree selected by PYTHONPATH.

Use this same script and fixtures for both revisions (see docs/TESTING.md).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import random
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from astrbot_plugin_fiyu_core.core import engine as engine_module
from astrbot_plugin_fiyu_core.core.config import defaults
from astrbot_plugin_fiyu_core.core.engine import Engine, SessionState
from test_core import LOGGER, FakeHost, metadata
from test_v0314_decisions import NOW, judgment, message


def scenario(rng: random.Random, index: int, tick: float) -> tuple:
    pick = rng.choice
    cfg = defaults()
    cfg["access"].update(mode="active", allowed_groups=["g1"])
    cfg["decision"].update(
        enabled=index % 9 != 0, name_mode=pick(["smart", "smart", "ignore"]),
        continuation_seconds=pick([0, 105, 105, 105]),
        ordinary_check_probability=pick([0, 0.35, 0.5, 1]),
        max_replies_per_minute=3, max_unsolicited_replies=2, dynamic_enabled=index % 2 == 0,
    )
    cfg["social"]["energy_enabled"] = index % 3 != 0
    state = SessionState(
        last_reply=NOW - pick([0, 11, 12, 200, 300]),
        attention_until=NOW + pick([-200, -21, -20, -19, -1, 0, 1, 15, 90]),
    )
    state.replies.extend(NOW - x for x in [61, 60, 40, 1][:rng.randrange(5)])
    state.unsolicited.extend(NOW - x for x in [301, 300, 1][:rng.randrange(4)])
    for offset in range(index % 18):
        state.traffic.record(tick - offset, pick(["blocked", "a", "b", "c"]))

    batch = []
    for seq in range(1, index % 4 + 2):
        named = rng.random() < 0.25
        batch.append(message(
            seq, uid=pick(["alice", "bob"]), named=named,
            text="肥鱼，你看" if named else pick(["来打刀塔", "嗯", "今晚来吗"]),
            directed=rng.random() < 0.12, poke=rng.random() < 0.13, depth=int(rng.random() < 0.04),
            other=rng.random() < 0.20, age=pick([1, 1, 15, 45, 46]),
        ))
    return cfg, state, batch


async def replay(root: Path, *, control: str | None = None) -> None:
    engine = Engine(root, FakeHost(), LOGGER)
    engine.running = True
    meta = metadata()
    rng = random.Random(31404)

    async def context(*args):
        return [p.row for p in batch], [{"uid": "blocked", "blocked": True}]

    async def store(*args, **kwargs):
        # Omit synthetic message UUIDs. Preserve all decision usage and counter calls.
        if args[0] in ("event_count", "record_decision_usage"):
            events.append((args, kwargs))

    async def vision(*args, **kwargs):
        nonlocal wall
        wall += vision_delay
        return []

    async def judge(*args, **kwargs):
        nonlocal wall
        wall += judge_delay
        request = json.loads(args[2])
        events.append(("payload", request, args[3]))
        return judgment(chosen or request["new_ids"][0], intent=intent, confidence=confidence)

    async def respond(meta, state, batch, target, cfg, rows, people, direct):
        events.append(("selected", target.row["seq"], direct))
        if medium:
            await engine._record_media_submission(meta, state, target, 1, cfg)
        else:
            await engine._send(meta, state, target, "回复", cfg, not direct, status_ack=ack)

    async def observe(*args):
        events.append("observe")

    engine._safe_context = context
    engine.log.emit = lambda *args, **kwargs: events.append([args, kwargs])
    engine.store.call = store
    engine.config.snapshot = lambda: cfg
    engine._observe_vision = observe
    engine._decision_vision = vision
    engine.gateway.generate = judge
    engine._respond = respond
    # Keep asyncio's own monotonic clock running normally.
    timer = SimpleNamespace(monotonic=lambda: tick)
    try:
        with patch("time.time", side_effect=lambda: wall), patch.object(engine_module, "time", timer):
            for index in range(2048):
                events = []
                engine.rng.seed(index)
                wall = NOW
                tick = 500.0 + index
                cfg, state, batch = scenario(rng, index, tick)
                # CHAT-08 controls change only the gap gate or the known origin of last_reply.
                if control == "no-gap":
                    cfg["decision"]["unsolicited_gap_seconds"] = 0
                elif control == "prior-ordinary":
                    state.last_ordinary_reply = state.last_reply
                chosen = rng.choice([0, 0, 0, batch[-1].row["seq"]])
                confidence = rng.choice([0.61, 0.62, 0.98, 0.98])
                intent = rng.choice(["", "requested", "joining", "correction"])
                vision_delay = rng.choice([0, 0, 1])
                judge_delay = rng.choice([0, 0, 1])
                medium = index % 13 == 0
                ack = index % 11 == 0
                await engine._handle_batch(meta, state, batch, cfg)
                result = {
                    "case": index, "events": events,
                    "targets": [(p.row["seq"], p.info, p.scene, p.detail, p.replan_depth) for p in batch],
                    "state": asdict(state), "next_random": engine.rng.random(),
                }
                print(json.dumps(result, sort_keys=True, ensure_ascii=False, default=list))
    finally:
        await engine.stop()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--control", choices=["no-gap", "prior-ordinary"])
    args = parser.parse_args()
    with TemporaryDirectory() as directory:
        asyncio.run(replay(Path(directory), control=args.control))
