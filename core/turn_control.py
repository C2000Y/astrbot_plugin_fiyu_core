"""One selected reply per scope. The worker owns the batch and drives all awaits."""
from __future__ import annotations

import asyncio
import re
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Iterator, Sequence

if TYPE_CHECKING:
    from .session_state import Pending, SessionState
    from .telemetry import DailyLog
    from .web import WebTurn


@dataclass
class TurnControl:
    uid: str
    seq: int
    replan_depth: int = 0
    action: str = ""
    event: asyncio.Event = field(default_factory=asyncio.Event)
    web_turn: WebTurn | None = None


_STOP = re.compile(
    r"(?:等等|等一下|等会儿|等我说完|先别说|先别发|别说了|别发了|停一下|停|算了|不用回答了|不用查了)"
    r"[。！!，,~～\s]*"
)
_SUPPLEMENT = re.compile(
    r"^(?:等等[，,：: ]|等一下[，,：: ]|我说的是|不对[，,：: ]|不是[，,：: ]|我补充|补充一下|刚才说错了|刚刚说错了)"
)


def interrupted(state: SessionState) -> bool:
    return bool(state.turn and state.turn.event.is_set())


def interrupt(state: SessionState, pending: Pending, cfg: dict, log: DailyLog) -> str:
    """Apply an arrival synchronously, before admission or during the queued scan."""
    turn = state.turn
    row = pending.row
    if (not cfg["interrupt"]["enabled"] or not turn or pending.denied
            or row["uid"] != turn.uid or row["seq"] <= turn.seq):
        return ""

    text = str(row["text"]).strip()
    for name in sorted(cfg["persona"]["names"], key=len, reverse=True):
        if text.startswith(name):
            text = text[len(name):].lstrip(" ，,：:、")
            break

    if _STOP.fullmatch(text):
        turn.action = "stop"
        turn.event.set()
        state.pending = deque(p for p in state.pending if p.replan_parent != turn.seq)
        log.emit("INTERRUPT", "explicit_stop", scope=row["scope"], turn_id=row["seq"],
                 related_turn_id=turn.seq)
        return "stop"

    if (_SUPPLEMENT.match(text) and cfg["interrupt"]["supplement_enabled"]
            and turn.replan_depth < 1 and turn.action != "stop"):
        turn.action = "supplement"
        turn.event.set()
        pending.replan_depth = turn.replan_depth + 1
        pending.replan_parent = turn.seq
        if turn.web_turn is not None:
            pending.info["_web_turn"] = turn.web_turn
        log.emit("INTERRUPT", "supplement", scope=row["scope"], turn_id=row["seq"],
                 related_turn_id=turn.seq)
        return "supplement"
    return ""


@contextmanager
def active_turn(state: SessionState, batch: Sequence[Pending], target: Pending,
                cfg: dict, log: DailyLog) -> Iterator[TurnControl]:
    """Bind only after target authorization. The batch tail fences late arrivals."""
    uid = target.row["uid"]
    depth = max((p.replan_depth for p in batch if p.row["uid"] == uid), default=0)
    target.replan_depth = max(target.replan_depth, depth)
    turn = TurnControl(uid, batch[-1].row["seq"], target.replan_depth)
    state.turn = turn
    try:
        # Decision work can yield before a turn exists. A stop can prune this deque.
        for item in list(state.pending):
            if interrupt(state, item, cfg, log) == "stop":
                state.pending = deque(p for p in state.pending if p is not item)
        yield turn
    finally:
        if state.turn is turn:
            state.turn = None


async def cancel_and_join(*tasks: asyncio.Future) -> None:
    """Reap owned operation and signal tasks, including on parent cancellation."""
    for task in tasks:
        if not task.done():
            task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
