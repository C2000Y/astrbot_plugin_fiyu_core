"""Synchronous selection and serialization of model-visible conversation data."""
from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .personality import familiarity, legacy_reference, scene_for
from .routing import focus_text
from .store import compact_person, message_identity_refs
from .util import stamp
from .web_content import kind_for

if TYPE_CHECKING:
    from .session_state import Pending


@dataclass(frozen=True)
class ReplyFocus:
    """The selected message and its local topic, before any asynchronous retrieval."""

    ids: list[int]
    current: str
    text: str
    topic: str
    scene: str
    detail: str
    intent: str

    @property
    def requested(self) -> bool:
        return self.intent == "requested"


def select_focus(batch: list[Pending], target: Pending, rows: list[dict], direct: bool) -> ReplyFocus:
    ids = [p.row["seq"] for p in batch]
    current = target.row["ref"]
    text = target.row["text"]
    topic = focus_text(text, rows, target.row, ids)
    scene, detail = scene_for(text, target.scene, target.detail)
    if direct or (target.info.get("reply_intent") == "requested" and not target.info["at_others"]):
        intent = "requested"
    elif target.info.get("reply_intent") == "correction" or scene == "correction":
        intent = "correction"
    else:
        intent = "joining"

    # An elliptical lookup may inherit the topic, but never the invitation.
    focus_scene, _ = scene_for(topic)
    if scene in ("casual", "banter", "question") and topic != text and focus_scene in ("game", "technical"):
        scene = focus_scene
    if intent != "requested":
        detail = "short"
    return ReplyFocus(ids, current, text, topic, scene, detail, intent)


def related_refs(row: dict, people: list[dict], blocked: list[str]) -> list[str]:
    links = message_identity_refs(row)
    deny = {p["ref"] for p in people if p["blocked"] or p["uid"] in blocked}
    return list(dict.fromkeys(ref for values in links.values() for ref in values if ref not in deny))


def shared_links(
    links: Iterable[dict], row: dict, rows: list[dict], ids: list[int],
    people: list[dict], blocked: list[str],
) -> list[dict]:
    blocked_uids = {p["uid"] for p in people if p["blocked"]} | set(blocked)
    visible = {r["seq"] for r in rows} | set(ids)
    index = []
    for entry in links:
        seq = entry["message"]
        if entry["uid"] in blocked_uids or seq not in visible or seq > row["seq"]:
            continue
        if seq not in ids and not 0 <= row["ts"] - entry["ts"] <= 180:
            continue
        url = entry["url"]
        if not any(s["url"] == url for s in index):
            index.append({"message": seq, "url": url, "kind": kind_for(url)})
    return index[-8:]


def participants(
    cfg: dict, relevant: list[str], by_ref: dict, recent_interactions: dict,
) -> list[dict]:
    """Fit aliases to one shared budget in speaker priority order."""
    social = cfg["social"]
    known = []
    alias_budget = 320
    for ref in relevant:
        p = by_ref.get(ref)
        if not p or p["blocked"] or p["uid"] in cfg["access"]["blocked_users"]:
            continue
        entry = compact_person(p)
        if "aliases" in entry:
            fitted = []
            for alias in entry["aliases"]:
                if len(alias) + 3 <= alias_budget:
                    fitted.append(alias)
                    alias_budget -= len(alias) + 3
            if fitted:
                entry["aliases"] = fitted
            else:
                del entry["aliases"]
        entry["speaker"] = entry.pop("ref")
        if social["relationships_enabled"]:
            entry.update(familiarity(p, recent_interactions.get(ref, 0)))
        elif p["role"] == "friend":
            entry["relationship"] = "熟悉"
        if p["note"] and not legacy_reference(p["note"]):
            entry["note"] = p["note"]
        if cfg["learning"]["affinity_enabled"]:
            entry["affinity"] = p["affinity"]
        known.append(entry)
    return known[:15]


def build_context(
    focus: ReplyFocus, session_type: str, target_seq: int, batch: list[Pending],
    rows: list[dict], context_chars: int, *, transcript: Callable[..., str],
    participants: list[dict], memories: str, style: str, vision: list[dict], links: list[dict],
) -> dict:
    """Keep the original transcript budget and insertion order of the prompt JSON."""
    data = {
        "time": stamp(),
        "session_type": session_type,
        "target_message": target_seq,
        "target_text": focus.text,
        "reply_intent": focus.intent,
        "current_speaker": focus.current,
        "participants": participants,
        "chat": json.loads(transcript(
            rows, context_chars, batch_ids=focus.ids, timing=True,
            addressing={p.row["seq"]: p.info.get("mention_target", "unknown") for p in batch},
        )),
        "related_memories": memories,
        "style_examples": style,
        "image_descriptions": vision,
    }
    if links:
        data["shared_links"] = links
        data["web_notice"] = "分享索引中的 URL 尚未读取。只有当前问题确实需要了解其内容时调用 read_web；不要凭链接假装看过。"
    return data
