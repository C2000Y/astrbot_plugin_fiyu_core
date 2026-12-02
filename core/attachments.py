"""Temporary scope-bound attachments and pending task state.

No new persistent gallery, no arbitrary URLs or cross-user lookups. Sequence
ids and source ownership are immutable; a task binds the inputs it will use.
"""
from __future__ import annotations

from dataclasses import dataclass
from .util import now, clean


@dataclass(frozen=True)
class WaitingTask:
    kind: str
    operation: str
    request: str
    content: str
    waiting_for: str
    after_seq: int
    expires: float

    def context(self):
        return {"kind": self.kind, "operation": self.operation,
                "request": self.request, "content": self.content,
                "waiting_for": self.waiting_for}


def wait_for_task(state, uid, cfg, *, kind, operation, request, waiting_for,
                  after_seq, content=""):
    previous = current_task(state, uid)
    # A slow earlier planning response cannot overwrite a newer request
    # that arrived while the model was thinking.
    if previous and previous.after_seq > after_seq:
        return previous
    task = WaitingTask(kind, operation, clean(request, 1000), clean(content, 1000),
                       waiting_for, after_seq, now() + cfg["media"]["task_wait_seconds"])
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
    """Only own uploads or an explicit quote in the target message."""
    cutoff = now() - seconds
    return [image for image in state.images
            if image.sender == target.row["uid"]
            and image.timestamp >= cutoff
            and image.message <= target.row["seq"]
            and (after_seq is None or image.message > after_seq)
            and (image.source == image.sender or image.message == target.row["seq"])]


def expire_attachments(state, seconds):
    cutoff = now() - seconds
    while state.images and state.images[0].timestamp < cutoff:
        state.images.popleft()
    for uid in list(state.media_clarifications):
        current_task(state, uid)
