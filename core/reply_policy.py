"""Synchronous reply decisions. Only the supplied session and messages are mutated."""
from __future__ import annotations

import re
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from .decision import Activity, Judgment, has_signal
from .personality import energy_value, interested
from .util import now

if TYPE_CHECKING:
    from .session_state import Pending, SessionState


def admit_private_request(queue: deque, limit: int, tick: float) -> bool:
    """Private requests use monotonic time and expire at exactly one minute."""
    while queue and tick - queue[0] >= 60:
        queue.popleft()
    if len(queue) >= limit:
        return False
    queue.append(tick)
    return True


def attention_cooldown(state: SessionState, cfg: dict, t: float | None = None) -> float:
    d = cfg["decision"]
    t = now() if t is None else t
    if d["continuation_seconds"] and state.attention_until and t >= state.attention_until:
        return max(0, state.attention_until + d.get("attention_cooldown_seconds", 20) - t)
    return 0


def reply_limit(state: SessionState, cfg: dict, direct: bool, at: float) -> str:
    """Expire both windows even on a direct request or a hard-limit rejection."""
    d = cfg["decision"]
    while state.replies and at - state.replies[0] > 60:
        state.replies.popleft()
    while state.unsolicited and at - state.unsolicited[0] > d["unsolicited_window_seconds"]:
        state.unsolicited.popleft()
    if len(state.replies) >= d["max_replies_per_minute"]:
        return "hard_rate_limit"
    if direct:
        return ""
    if attention_cooldown(state, cfg, at):
        return "attention_cooldown"
    if len(state.unsolicited) >= d["max_unsolicited_replies"]:
        return "ordinary_density_limit"
    # CHAT-08: direct and media submissions also update last_reply in R2.
    if at - state.last_reply < d["unsolicited_gap_seconds"]:
        return "ordinary_gap"
    return ""


def is_stale(batch: Sequence[Pending], cfg: dict, at: float) -> bool:
    # Freshness follows the batch tail, even if the selected message is older.
    return at - batch[-1].row["ts"] > cfg["decision"]["stale_seconds"]


def batch_filter(
    state: SessionState, cfg: dict, batch: Sequence[Pending], target: Pending | None = None,
    *, clock: Callable[[], float] = now,
) -> tuple[bool, str]:
    """Return direct status and the first blocking reason before or after judging."""
    if target is None:
        # A smart name may be an invitation. Check the actual intent after judging.
        direct = any(solicited(cfg, p) or name_candidate(cfg, p) for p in batch)
    else:
        direct = solicited(cfg, target)
    limit = reply_limit(state, cfg, direct, clock())
    if not limit and not direct and is_stale(batch, cfg, clock()):
        limit = "stale_batch"
    return direct, limit


def vocative(info: dict, cfg: dict) -> bool:
    """Addressing hint for responses from older judges that omit intent."""
    text = str(info.get("original") or "")
    suffix = r"(?:[，,：:、\s]+|(?:你|请|帮我|怎么|如何|能不能|查一下|说说|在吗|记住|记得|记一下))"
    return any(re.search(re.escape(name) + suffix, text) for name in cfg["persona"]["names"] if name)


def name_candidate(cfg: dict, pending: Pending) -> bool:
    return bool(
        not pending.info["at_others"]
        and pending.info["name_hit"]
        and cfg["decision"]["name_mode"] == "smart"
    )


def solicited(cfg: dict, pending: Pending) -> bool:
    if pending.row["directed"] or pending.replan_depth:
        return True
    if not name_candidate(cfg, pending):
        return False
    intent = pending.info.get("reply_intent")
    return intent == "requested" or (not intent and vocative(pending.info, cfg))


@dataclass(frozen=True)
class DecisionPlan:
    """A local result (direct/skip) or the reason to ask the read-air judge."""

    mode: Literal["direct", "skip", "attention", "named", "sampled"]
    target: Pending | None = None
    reason: str = ""
    activity: Activity | None = None

    def visible_targets(self, batch: Sequence[Pending], visible_ids: set[int]) -> dict[int, Pending]:
        # A smart name alone cannot waive sampling for a separate third-party message.
        return {
            p.row["seq"]: p for p in batch
            if p.row["seq"] in visible_ids and (self.mode != "named" or not p.info["at_others"])
        }


def select_candidate(
    state: SessionState, batch: Sequence[Pending], cfg: dict, *,
    kind: str, people: Sequence[dict] | None, draw: Callable[[], float],
    monotonic: Callable[[], float], clock: Callable[[], float] = now,
) -> DecisionPlan:
    """Resolve local priority before any model work. Only ordinary batches draw."""
    d = cfg["decision"]
    direct = [p for p in batch if p.row["directed"] or p.replan_depth]
    if direct:
        selected = next((p for p in reversed(direct) if not p.info["poke"]), direct[-1])
        reason = "supplement" if selected.replan_depth else selected.info["direct_reason"]
        return DecisionPlan("direct", target=selected, reason=reason)

    named = [p for p in batch if name_candidate(cfg, p)]
    # Preserve the per-candidate clock reads and short-circuit at the first open window.
    continuation = any(
        d["continuation_seconds"] > 0 and clock() < state.attention_until for _ in batch
    )
    if not named and not d["enabled"]:
        return DecisionPlan("skip", reason="read_air_disabled")
    if continuation:
        return DecisionPlan("attention")
    if named:
        return DecisionPlan("named")
    if attention_cooldown(state, cfg, clock()):
        return DecisionPlan("skip", reason="attention_cooldown")
    if is_stale(batch, cfg, clock()):
        return DecisionPlan("skip", reason="stale_batch")
    if not any(has_signal(p.row) for p in batch):
        return DecisionPlan("skip", reason="empty_chatter")

    probability = d["ordinary_check_probability"]
    social = cfg["social"]
    if 0 < probability < 1 and social["enabled"] and social["energy_enabled"]:
        energy = energy_value(state, social, at=clock())
        boost = 0.12 if interested(social, " ".join(p.row["text"] for p in batch)) else 0
        probability *= min(1.0, 0.65 + energy * 0.5 + boost)
    activity = None
    if kind == "group" and d["dynamic_enabled"]:
        excluded = set(cfg["access"]["blocked_users"])
        excluded.update(p["uid"] for p in people or () if p["blocked"])
        activity = state.traffic.sample(d, probability, monotonic(), excluded)
        probability = activity.probability
    elif state.traffic.latest is not None:
        state.traffic.reset_sampling()
    if draw() < probability:
        return DecisionPlan("sampled", activity=activity)
    return DecisionPlan("skip", reason="ordinary_sample_skipped", activity=activity)


def resolve_judgment(
    targets: dict[int, Pending], judgment: Judgment, cfg: dict,
) -> tuple[Pending | None, str]:
    """Bind intent only to an offered, selected message."""
    target = targets.get(judgment.target)
    intent = judgment.intent
    if not target:
        return None, intent
    if target.info["at_others"] and intent == "requested":
        intent = "joining"
    if not intent:
        addressed = name_candidate(cfg, target) and vocative(target.info, cfg)
        intent = "requested" if addressed else "joining"
    target.info["reply_intent"] = intent
    target.info["query_signal"] = judgment.query_signal
    return target, intent


def update_attention(
    state: SessionState, cfg: dict, target: Pending, ordinary: bool, at: float,
) -> bool:
    """Return whether the caller must count a continuation before recording the reply."""
    if not ordinary or (
        not target.info["at_others"]
        and at >= state.attention_until
        and not target.info.get("attention_candidate")
    ):
        state.attention_until = at + cfg["decision"]["continuation_seconds"]
    elif target.info.get("attention_candidate"):
        state.attention_replies += 1
        return True
    return False


def record_submission(
    state: SessionState, cfg: dict, uid: str, text: str, at: float, *, ordinary: bool,
    clock: Callable[[], float] = now,
) -> None:
    """Update shared rate history for accepted text or media, excluding wait notices."""
    state.last_reply = at
    state.last_target = uid
    state.last_text = text
    state.replies.append(at)
    if ordinary:
        state.unsolicited.append(at)
    # Accounting can yield between the submission and this separate energy tick.
    energy_value(state, cfg["social"], at=clock(), spent=1)
