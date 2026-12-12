"""Observe TEST-01 with an unmodified monotonic clock and no message bodies."""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import unittest
from contextlib import ExitStack
from unittest.mock import patch

from astrbot_plugin_fiyu_core.core.engine import Engine
from astrbot_plugin_fiyu_core.core.store import Store
from test_core import FakeHost
from test_v027_decision import DecisionTests
from test_v027_vision import VisionStrategyTests


SAME_BATCH = [
    (DecisionTests, "test_other_mentions_remain_ordinary_candidates"),
    (VisionStrategyTests, "test_balanced_reuses_captions_for_duplicate_content_and_reply"),
]
CROSS_WINDOW = [
    (DecisionTests, "test_other_mentions_across_merge_window"),
    (VisionStrategyTests, "test_duplicate_pictures_across_merge_window"),
]


class Timeline:
    """Observe a single isolated test in this process, using the worker's clock."""

    def __init__(self):
        self.origin = time.monotonic()
        self.events = []
        self.tasks = {}

    def ms(self, tick):
        return round(1000 * (tick - self.origin), 3)

    def mark(self, event, **details):
        task = asyncio.current_task()
        number = self.tasks.setdefault(task, len(self.tasks) + 1)
        self.events.append(dict(ms=self.ms(time.monotonic()), task=number, event=event, **details))

    def observe(self, stack):
        on_event, worker, run_batch = Engine.on_event, Engine._worker, Engine._run_batch
        store_call, generate = Store.call, FakeHost.generate

        async def receive(engine, message):
            self.mark("arrival")
            await on_event(engine, message)
            # In these fixtures on_event returns without yielding after enqueue.
            for state in engine.states.values():
                if state.pending and state.pending[-1].event is message:
                    self.mark("queued", seq=state.pending[-1].row["seq"],
                              enqueued_ms=self.ms(state.last_arrival))
                    break

        async def store(db, name, *args, **kwargs):
            if name == "event_count" and args[-1] == "received":
                self.mark("received_count_start")
                result = await store_call(db, name, *args, **kwargs)
                self.mark("received_count_end")
                return result
            if name != "ingest":
                return await store_call(db, name, *args, **kwargs)
            self.mark("ingest_start", count_received=kwargs.get("count_received", False))
            result = await store_call(db, name, *args, **kwargs)
            self.mark("ingest_end", received_committed=bool(
                kwargs.get("count_received") and result and not result.get("blocked")))
            return result

        async def consume(engine, meta, state):
            self.mark("worker_enter")
            try:
                await worker(engine, meta, state)
            finally:
                self.mark("worker_exit")

        async def batch(engine, meta, state, items, cfg):
            d = cfg["decision"]
            # No per-scope overrides or expiring attention windows in TEST-01.
            attention = time.time() < state.attention_until
            wait = d["merge_wait_seconds"]
            if attention:
                wait = max(wait, d["attention_merge_seconds"])
            self.mark("batch", seqs=[p.row["seq"] for p in items],
                      idle_deadline_ms=self.ms(state.last_arrival + wait),
                      max_wait_ms=6000 if attention else 1000 * d["merge_max_wait_seconds"])
            try:
                await run_batch(engine, meta, state, items, cfg)
            finally:
                self.mark("batch_end")

        async def model(host, provider, *args, **kwargs):
            self.mark("model", provider=provider)
            return await generate(host, provider, *args, **kwargs)

        for owner, method, wrapper in (
            (Engine, "on_event", receive), (Engine, "_worker", consume),
            (Engine, "_run_batch", batch), (Store, "call", store), (FakeHost, "generate", model),
        ):
            stack.enter_context(patch.object(owner, method, wrapper))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--same-only", action="store_true", help="Also works with pre-TEST-01 tests")
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("rounds must be positive")
    cases = SAME_BATCH if args.same_only else SAME_BATCH + CROSS_WINDOW
    failures = 0
    for iteration in range(1, args.rounds + 1):
        for case, method in cases:
            trace = Timeline()
            with ExitStack() as stack:
                trace.observe(stack)
                result = unittest.TextTestRunner(stream=sys.stderr, verbosity=0).run(case(method))
            ok = result.wasSuccessful() and not result.skipped
            failures += int(not ok)
            print(json.dumps(dict(round=iteration, case=method, ok=ok, events=trace.events)), flush=True)
    return int(failures > 0)


if __name__ == "__main__":
    sys.exit(main())
