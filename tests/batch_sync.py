"""Scheduling boundaries for single-scope tests using the real ingress and worker."""
from __future__ import annotations

import asyncio
import time
from unittest.mock import patch


async def enqueue_together(engine, *messages) -> None:
    """Let ingress finish the specified group before the chat worker can drain it."""
    ready = asyncio.Event()
    worker = engine._worker

    async def after_ingress(meta, state):
        await ready.wait()
        await worker(meta, state)

    with patch.object(engine, "_worker", after_ingress):
        try:
            for message in messages:
                await engine.on_event(message)
            state, = engine.states.values()
            if len(state.pending) != len(messages) or any(
                p.event is not message for p, message in zip(state.pending, messages)
            ):
                raise AssertionError("Expected the entire group in the real pending queue")
            task = state.worker
        finally:
            ready.set()
    await asyncio.wait_for(task, timeout=3)


async def across_window(engine, first, *following, gap: float) -> list[list[int]]:
    """Observe real dispatch at the first deadline, then keep the follow-up group together."""
    run_batch = engine._run_batch
    batches = []
    dispatched = asyncio.get_running_loop().create_future()
    queued = asyncio.Event()

    async def observe(meta, state, batch, cfg):
        batches.append([p.row["seq"] for p in batch])
        if len(batches) == 1:
            elapsed = time.monotonic() - state.last_arrival
            window = cfg["decision"]["merge_wait_seconds"]
            dispatched.set_result((elapsed, window))
        await run_batch(meta, state, batch, cfg)
        # Do not let a fast first response split the second picture from its question.
        # This gate is downstream of the real timer, dequeue and model calls.
        if len(batches) == 1:
            await queued.wait()

    with patch.object(engine, "_run_batch", observe):
        await engine.on_event(first)
        state, = engine.states.values()
        task = state.worker
        try:
            await asyncio.sleep(gap)
            elapsed, window = await asyncio.wait_for(dispatched, timeout=3)
            for message in following:
                await engine.on_event(message)
        finally:
            queued.set()
        await asyncio.wait_for(task, timeout=3)
    if elapsed < window or gap <= window:
        raise AssertionError(f"Unexpected first batch timing: {elapsed=}, {window=}, {gap=}")
    return batches
