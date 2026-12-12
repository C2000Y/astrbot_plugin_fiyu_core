"""One selected reply per scope. The worker owns the batch and drives all awaits."""
from __future__ import annotations

import asyncio
import re
from collections import deque
from concurrent.futures import Future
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
    stop_seq: int = 0
    # The batch tail fences interruptions. Only the selected request owns its wait.
    target_seq: int = 0
    followup_origin: int = 0
    supplement_origin: int = 0


@dataclass(eq=False)
class IngressReceipt:
    """One live ingress. Only the scalar sequence crosses the SQLite thread boundary."""
    uid: str
    sequence: Future[int] = field(default_factory=Future)
    instruction: str = ""
    stopped_parent: int = 0


@contextmanager
def track_ingress(state: SessionState, uid: str, enabled: bool) -> Iterator[IngressReceipt | None]:
    if not enabled:
        yield None
        return
    item = IngressReceipt(uid)
    state.inflight.add(item)
    try:
        yield item
    finally:
        state.inflight.discard(item)


_STOP = re.compile(
    r"(?:等等|等一下|等会儿|等我说完|先别说|先别发|别说了|别发了|停一下|停|算了|不用回答了|不用查了)"
    r"[。！!，,~～\s]*"
)
_SUPPLEMENT = re.compile(
    r"^(?:等等[，,：: ]|等一下[，,：: ]|我说的是|不对[，,：: ]|不是[，,：: ]|我补充|补充一下|刚才说错了|刚刚说错了)"
)


def interrupted(state: SessionState) -> bool:
    return bool(state.turn and state.turn.event.is_set())


def instruction_for(text: str, cfg: dict) -> str:
    text = str(text).strip()
    for name in sorted(cfg["persona"]["names"], key=len, reverse=True):
        if text.startswith(name):
            text = text[len(name):].lstrip(" ，,：:、")
            break

    if _STOP.fullmatch(text):
        return "stop"
    return "supplement" if _SUPPLEMENT.match(text) else ""


def _claim_stops(state: SessionState, turn: TurnControl, seq: int) -> int:
    """Bind committed stops to this turn before another turn can receive them."""
    for receipt in state.inflight:
        if (receipt.uid != turn.uid or receipt.instruction != "stop"
                or receipt.stopped_parent or not receipt.sequence.done()):
            continue
        number = receipt.sequence.result()
        if number > turn.seq:
            seq = min(seq, number)
            receipt.stopped_parent = turn.seq
    return seq


def _stop(state: SessionState, turn: TurnControl, seq: int, cfg: dict) -> None:
    turn.action = "stop"
    turn.event.set()
    if turn.stop_seq:
        return

    # Decide the boundary before discarding anything. A committed stop can
    # be waiting on either side of admission while the decision model runs.
    seq = _claim_stops(state, turn, seq)
    for item in state.pending:
        row = item.row
        if (turn.seq < row["seq"] < seq and row["uid"] == turn.uid and not item.denied
                and instruction_for(row["text"], cfg) == "stop"):
            seq = row["seq"]
    turn.stop_seq = seq
    waiting = state.media_clarifications.get(turn.uid)
    if waiting and waiting.after_seq < seq:
        origin = waiting.after_seq
        owns_wait = origin == (turn.target_seq or turn.seq) or (
            origin > 0 and origin in (turn.followup_origin, turn.supplement_origin)
        )
        # A stop may be scanned before its supplement during active_turn.
        if not owns_wait and not turn.replan_depth and cfg["interrupt"]["supplement_enabled"]:
            owns_wait = any(
                item.row["uid"] == turn.uid and not item.denied
                and item.row["seq"] == origin and origin > turn.seq
                and instruction_for(item.row["text"], cfg) == "supplement"
                for item in state.pending
            )
        if owns_wait:
            state.media_clarifications.pop(turn.uid)

    if turn.replan_depth:
        return

    for receipt in state.inflight:
        if (receipt.uid == turn.uid and receipt.instruction == "supplement"
                and not receipt.stopped_parent and receipt.sequence.done()
                and turn.seq < receipt.sequence.result() < seq):
            receipt.stopped_parent = turn.seq

    kept = deque()
    for item in state.pending:
        row = item.row
        if item.replan_parent == turn.seq:
            if row["seq"] < seq:
                continue
            # A stop can itself arrive late. Undo this turn's provisional association.
            item.replan_depth = 0
            item.replan_parent = 0
            if item.info.get("_web_turn") is turn.web_turn:
                item.info.pop("_web_turn", None)
        elif (turn.seq < row["seq"] < seq and row["uid"] == turn.uid and not item.denied
              and cfg["interrupt"]["supplement_enabled"] and instruction_for(row["text"], cfg) == "supplement"):
            # The decision-time queue snapshot can contain the stop before its supplement.
            continue
        kept.append(item)
    state.pending = kept


def interrupt(state: SessionState, pending: Pending, cfg: dict, log: DailyLog) -> str:
    """Apply an arrival synchronously, before admission or during the queued scan."""
    turn = state.turn
    row = pending.row
    if (not cfg["interrupt"]["enabled"] or not turn or pending.denied
            or row["uid"] != turn.uid or row["seq"] <= turn.seq):
        return ""

    instruction = instruction_for(row["text"], cfg)
    if instruction == "stop":
        _stop(state, turn, row["seq"], cfg)
        log.emit("INTERRUPT", "explicit_stop", scope=row["scope"], turn_id=row["seq"],
                 related_turn_id=turn.seq)
        return "stop"

    if (instruction == "supplement" and cfg["interrupt"]["supplement_enabled"]
            and turn.replan_depth < 1 and turn.action != "stop"):
        turn.action = "supplement"
        turn.event.set()
        pending.replan_depth = turn.replan_depth + 1
        pending.replan_parent = turn.seq
        waiting = state.media_clarifications.get(turn.uid)
        if waiting and waiting.after_seq == row["seq"]:
            # The pending queue can evict this message before a later stop.
            turn.supplement_origin = waiting.after_seq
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
    prior = target.info.get("pending_media_task")
    turn = TurnControl(
        uid, batch[-1].row["seq"], target.replan_depth, target_seq=target.row["seq"],
        followup_origin=prior.after_seq if prior and prior.after_seq <= target.row["seq"] else 0,
    )
    state.turn = turn
    try:
        # Decision work can yield before a turn exists. A stop can prune this deque.
        for item in list(state.pending):
            if interrupt(state, item, cfg, log) == "stop":
                state.pending = deque(p for p in state.pending if p is not item)
        yield turn
    finally:
        if state.turn is turn:
            # Repeats can also commit while the interrupted model is winding down.
            if turn.stop_seq:
                _claim_stops(state, turn, turn.stop_seq)
            state.turn = None


async def cancel_and_join(*tasks: asyncio.Future) -> None:
    """Reap owned operation and signal tasks, including on parent cancellation."""
    for task in tasks:
        if not task.done():
            task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
