"""Temporary scope-bound attachments and pending task state.

No new persistent gallery, no arbitrary URLs or cross-user lookups. Sequence
ids and source ownership are immutable; a task binds the inputs it will use.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from .util import now, clean, stamp

MULTI_REF_RE = re.compile(
    r"两张|2张|三张|3张|四张|4张|多张|这几张|这些图|每张|"
    r"图\s*[1234一二三四]|第[1234一二三四]张|上一张.*下一张|前一张.*后一张|"
    r"动作参考|角色参考|人物参考|姿势参考|构图参考|结合.*图|融合.*图|合并.*图"
)
COUNT_HINT_RE = re.compile(r"([234两二三四])\s*张")
COUNT_MAP = {"2": 2, "两": 2, "二": 2, "3": 3, "三": 3, "4": 4, "四": 4}
DONE_SENDING_RE = re.compile(
    r"^(?:发完了|传完了|就这些|就这[几两三四234]?张|好了|可以画了|开始画吧|开始吧|齐了)[。！!~～\s]*$"
)


def expected_reference_count(text):
    match = COUNT_HINT_RE.search(str(text or ""))
    if match:
        return COUNT_MAP.get(match.group(1), 1)
    if re.search(r"动作参考.*角色参考|角色参考.*动作参考|图\s*1.*图\s*2|图一.*图二|第一张.*第二张", str(text or "")):
        return 2
    return 1


def has_multi_reference_hint(text):
    return bool(MULTI_REF_RE.search(str(text or "")))


@dataclass(frozen=True)
class WaitingTask:
    kind: str
    operation: str
    request: str
    content: str
    waiting_for: str
    after_seq: int
    expires: float
    expected_count: int = 1
    collected_ids: tuple[str, ...] = ()

    def context(self):
        out = {"kind": self.kind, "operation": self.operation,
               "request": self.request, "content": self.content,
               "waiting_for": self.waiting_for}
        if self.expected_count > 1:
            out["expected_count"] = self.expected_count
        if self.collected_ids:
            out["collected_asset_ids"] = list(self.collected_ids)
        return out


def wait_for_task(state, uid, cfg, *, kind, operation, request, waiting_for,
                  after_seq, content="", expected_count=1, collected_ids=()):
    previous = current_task(state, uid)
    # A slow earlier planning response cannot overwrite a newer request
    # that arrived while the model was thinking.
    if previous and previous.after_seq > after_seq:
        return previous
    task = WaitingTask(
        kind, operation, clean(request, 1000), clean(content, 1000),
        waiting_for, after_seq, now() + cfg["media"]["task_wait_seconds"],
        max(1, min(4, int(expected_count or 1))),
        tuple(dict.fromkeys(str(x) for x in (collected_ids or ()) if x))[:4],
    )
    state.media_clarifications[uid] = task
    # Bound the number of unfinished tasks even in very large groups.
    while len(state.media_clarifications) > 80:
        state.media_clarifications.pop(next(iter(state.media_clarifications)))
    return task


def current_task(state, uid):
    task = state.media_clarifications.get(uid)
    if task and task.expires > now():
        return task
    state.media_clarifications.pop(uid, None)
    return None


def recent_pictures(state, target, seconds=300, *, after_seq=None):
    """Only own uploads or an explicit quote in the target message, in arrival order."""
    cutoff = now() - seconds
    pictures = [
        image for image in state.images
        if image.sender == target.row["uid"]
        and image.timestamp >= cutoff
        and image.message <= target.row["seq"]
        and (after_seq is None or image.message > after_seq)
        and (image.source == image.sender or image.message == target.row["seq"])
    ]
    return sorted(pictures, key=lambda pic: (pic.message, pic.ordinal))


def resolve_pictures(state, target, seconds=300, *, after_seq=None, asset_ids=None,
                     multi_hint=False, max_count=4):
    """Resolve authorized reference pictures preserving exact order.

    - Explicit asset_ids: pick only matching own/quoted pictures in requested order.
    - Pending multi-turn wait (after_seq set): pick all images uploaded after after_seq in arrival order.
    - Explicit multi-image hint in text: pick recent own/quoted images in arrival order.
    - Default single edit: pick the latest attachment message's images so older unrelated photos are never mixed in.
    """
    eligible = recent_pictures(state, target, seconds, after_seq=after_seq)
    if not eligible:
        return []
    if asset_ids:
        by_id = {pic.asset_id: pic for pic in eligible}
        by_msg = {}
        for pic in eligible:
            by_msg.setdefault(f"#{pic.message}", []).append(pic)
        chosen = []
        seen = set()
        for raw_id in asset_ids:
            key = str(raw_id or "").strip()
            if key in by_id and by_id[key].identity() not in seen:
                chosen.append(by_id[key])
                seen.add(by_id[key].identity())
            elif key in by_msg:
                for pic in by_msg[key]:
                    if pic.identity() not in seen:
                        chosen.append(pic)
                        seen.add(pic.identity())
            if len(chosen) >= max_count:
                break
        return chosen[:max_count]
    if after_seq is not None or multi_hint:
        return eligible[-max_count:]
    latest = max(pic.message for pic in eligible)
    return [pic for pic in eligible if pic.message == latest][-max_count:]


def session_assets(state, target, cfg, people, described_ids=()):
    """Build a bounded, scope-isolated index of recent real session assets for the chat model."""
    blocked = {p["uid"] for p in people if p["blocked"]} | set(cfg["access"]["blocked_users"])
    ref_by_uid = {p["uid"]: p["ref"] for p in people}
    intent = target.info.get("media_intent")
    img_window = (cfg["media"]["reference_seconds"] if intent and intent.kind == "image"
                  else cfg["reply"]["image_lookback_seconds"])
    now_ts = now()
    latest_seq = target.row["seq"]
    described = set(described_ids)
    assets = []
    for pic in sorted(state.images, key=lambda p: (p.message, p.ordinal)):
        if (pic.timestamp < now_ts - img_window or pic.message > latest_seq
                or pic.sender in blocked or pic.source in blocked):
            continue
        assets.append({
            "asset_id": pic.asset_id,
            "message": pic.message,
            "type": "image",
            "sender": ref_by_uid.get(pic.sender, ""),
            "own": pic.sender == target.row["uid"],
            "time": stamp(pic.timestamp),
            "described": pic.asset_id in described or pic.message in described,
            "available": True,
        })
    for item in sorted(state.media, key=lambda m: (m.message, m.ordinal)):
        if item.timestamp < now_ts - 300 or item.message > latest_seq or item.sender in blocked:
            continue
        assets.append({
            "asset_id": item.asset_id,
            "message": item.message,
            "type": item.kind,
            "sender": ref_by_uid.get(item.sender, ""),
            "own": item.sender == target.row["uid"],
            "time": stamp(item.timestamp),
            "available": True,
        })
    return assets[-16:]


def expire_attachments(state, seconds):
    cutoff = now() - seconds
    while state.images and state.images[0].timestamp < cutoff:
        state.images.popleft()
    for uid in list(state.media_clarifications):
        current_task(state, uid)
