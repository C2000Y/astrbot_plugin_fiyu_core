"""Bounded admission and coalescing for one session, without task ownership."""
from __future__ import annotations

from collections import deque
from typing import TYPE_CHECKING, Awaitable, Callable

from .diagnostics import emit_ingress
from .session_state import Pending, SessionState

if TYPE_CHECKING:
    from .telemetry import DailyLog


def enqueue(state: SessionState, pending: Pending, limit: int, *, scope: str,
            log: DailyLog, monotonic: Callable[[], float]) -> bool:
    """Mutate the queue without yielding. Rejected rows stay in SQLite history."""
    if len(state.pending) >= limit:
        idx = next(
            (n for n, item in enumerate(state.pending)
             if not item.row["directed"] and not item.replan_depth),
            None,
        )
        if idx is None and not pending.row["directed"] and not pending.replan_depth:
            emit_ingress(log, "CHAT", "queue_full_ordinary", scope=scope)
            return False
        if idx is None:
            state.pending.popleft()
        else:
            del state.pending[idx]
        emit_ingress(log, "CHAT", "queue_overflow", "WARNING", scope=scope)
    state.pending.append(pending)
    state.last_arrival = monotonic()
    return True


async def collect_batch(state: SessionState, decision: dict, *, clock: Callable[[], float],
                        monotonic: Callable[[], float],
                        sleep: Callable[[float], Awaitable[None]]) -> list[Pending]:
    """Only the session worker drains pending. Recheck arrivals after each wake."""
    first = monotonic()
    while len(state.pending) < decision["max_batch_messages"]:
        attention = clock() < state.attention_until
        quiet = decision["merge_wait_seconds"]
        if attention:
            quiet = max(quiet, decision["attention_merge_seconds"])
        remaining = min(
            quiet - (monotonic() - state.last_arrival),
            (6 if attention else decision["merge_max_wait_seconds"]) - (monotonic() - first),
        )
        if remaining <= 0:
            break
        await sleep(remaining)

    # Async storage can invert enqueue order. Sort the entire queue before slicing.
    state.pending = deque(sorted(state.pending, key=lambda p: p.row["seq"]))
    count = min(len(state.pending), decision["max_batch_messages"])
    return [state.pending.popleft() for _ in range(count)]
