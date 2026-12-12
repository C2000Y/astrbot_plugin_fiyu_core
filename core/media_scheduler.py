"""Admit media actions, match waiting inputs and hand ready work to MediaJobs."""
from __future__ import annotations

from typing import Awaitable, Callable

from .attachments import WaitingTask, current_task, wait_for_task
from .conversation_media import RecentMedia, request_text
from .interaction import fallback_reply
from .media_actions import DEFINITIONS, MediaIntent
from .media_jobs import MediaJobs
from .session_state import Pending, SessionState
from .tool_contracts import DeferredAction
from .turn_control import interrupted


class MediaScheduler:
    """Use the job owner's authorization and input services before starting a job."""

    def __init__(
        self, jobs: MediaJobs, *, spawn: Callable, send: Callable[..., Awaitable[bool]],
        record: Callable[..., Awaitable[None]], on_observation: Callable[..., Awaitable[bool]],
    ):
        self.jobs = jobs
        self.spawn = spawn
        self.send = send
        self.record = record
        self.on_observation = on_observation

    def bind_queued_attachment(self, state: SessionState, target: Pending, task: WaitingTask) -> bool:
        """Match uploads arriving during planning without replacing the real adapter event."""
        matched = False
        for item in state.pending:
            if (item.row["uid"] != target.row["uid"] or item.row["seq"] <= task.after_seq
                    or item.denied or item.info["at_others"]):
                continue
            existing = item.info.get("media_intent") or MediaIntent()
            if existing.inquiry or existing.kind and not existing.followup:
                continue
            supplied = (
                task.waiting_for == "reference" and bool(item.info["images"])
                or task.waiting_for in ("audio", "video") and any(
                    k == task.waiting_for for k, _ in item.info.get("media", ())
                )
            )
            if not supplied:
                continue
            item.row["directed"] = True
            item.info["media_intent"] = MediaIntent(task.kind, followup=True, operation=task.operation)
            item.info["pending_media_task"] = task
            item.info["direct_reason"] = "media_followup"
            matched = True
        if matched:
            self.jobs.log.emit("MEDIA", "attachment_matched", scope=target.row["scope"],
                               task=task.kind, turn_id=target.row["seq"])
        return matched

    @staticmethod
    def _valid(state, uid, target, turn, waiting):
        # Neither a released turn nor a newer upload may be claimed by a stale await.
        return (
            state.turn is turn and not interrupted(state)
            and target.row["seq"] > state.media_cancelled_before.get(uid, 0)
            and current_task(state, uid) is waiting
        )

    async def _notice(self, meta, state, target, cfg, reason, waiting, **kwargs):
        turn = state.turn
        notice = await self.jobs.interactions.render(meta, target.persona, reason, **kwargs)
        if self._valid(state, meta["uid"], target, turn, waiting):
            await self.send(meta, state, target, notice, cfg, False, model_reply=True)

    async def _await_media(self, args, meta, state, target, cfg):
        definition = DEFINITIONS[args["operation"]]
        task = wait_for_task(
            state, meta["uid"], cfg, kind=definition.kind, operation=definition.operation,
            request=request_text(target.info, cfg) or args["request_quote"],
            waiting_for=args["wait_for"], after_seq=target.row["seq"],
            content=args["content"], expected_count=args.get("expected_count", 1),
        )
        if self.bind_queued_attachment(state, target, task):
            return
        details = {"edit": "edit_details", "draw": "draw_details"}
        reason = {
            "reference": "image_input_missing",
            "audio": "media_input_missing",
            "video": "media_input_missing",
            "details": details.get(definition.operation, "media_details"),
        }[args["wait_for"]]
        await self._notice(
            meta, state, target, cfg, reason, task, kind=definition.kind,
            task=definition.feedback({"prompt": args["content"]}, inputs_ready=False),
        )

    async def _await_recording(self, definition, args, meta, state, target, cfg, ordinary):
        kind = definition.kind
        request = request_text(target.info, cfg)
        audio = kind == "stt" or args.get("media_type") == "audio" or (
            "视频" not in request and any(word in request for word in ("音频", "语音", "录音"))
        )
        waiting = "audio" if audio else "video"
        task = wait_for_task(
            state, meta["uid"], cfg, kind=kind, operation="caption", request=request,
            waiting_for=waiting, after_seq=target.row["seq"], content=args.get("question", ""),
        )
        if self.bind_queued_attachment(state, target, task):
            return
        self.jobs.log.emit("MEDIA", "awaiting_input", scope=meta["scope"], task=kind,
                           status=waiting, turn_id=target.row["seq"])
        if not ordinary:
            await self._notice(
                meta, state, target, cfg, "media_input_missing", task, kind=kind,
                task=definition.feedback(args, inputs_ready=False),
            )

    async def _await_reference(self, action, meta, state, target, cfg):
        if not self.jobs.meter.enabled("image", meta, cfg):
            reason = "media_permission_denied"
        else:
            task = wait_for_task(
                state, meta["uid"], cfg, kind="image", operation="edit",
                request=request_text(target.info, cfg), waiting_for="reference",
                after_seq=target.row["seq"], content=action.args["prompt"],
            )
            if self.bind_queued_attachment(state, target, task):
                return
            reason = "image_input_missing"
            self.jobs.log.emit("MEDIA", "awaiting_input", scope=meta["scope"], task="image",
                               status="reference", turn_id=target.row["seq"])
        await self._notice(
            meta, state, target, cfg, reason, current_task(state, meta["uid"]), kind="image",
            task=DEFINITIONS[action.name].feedback(action.args, inputs_ready=False),
        )

    async def schedule(
        self, action: DeferredAction, meta: dict, state: SessionState, target: Pending, cfg: dict,
        *, input_item: RecentMedia | None = None, ordinary: bool = False,
    ) -> None:
        if interrupted(state) or target.row["seq"] <= state.media_cancelled_before.get(meta["uid"], 0):
            return
        pending = target.info.get("pending_media_task")
        live_task = current_task(state, meta["uid"])
        if pending and (not live_task or live_task.after_seq != pending.after_seq):
            return
        if live_task and live_task.after_seq > target.row["seq"]:
            return
        definition = DEFINITIONS.get(action.name)
        kind = definition.kind if definition else DEFINITIONS[action.args["operation"]].kind
        turn = state.turn
        authorized = await self.jobs.meter.authorized(kind, meta)
        if not self._valid(state, meta["uid"], target, turn, live_task):
            return
        if authorized:
            # The previous lookup may have completed before a concurrent block.
            person = await self.jobs.meter.store.call("person", meta["scope"], meta["uid"])
            if not self._valid(state, meta["uid"], target, turn, live_task):
                return
            authorized = not (person and person["blocked"])
        if not authorized or not self.jobs.meter.enabled(kind, meta, self.jobs.config.snapshot()):
            state.media_clarifications.pop(meta["uid"], None)
            if not ordinary:
                await self.send(meta, state, target, fallback_reply(cfg, "media_permission_denied"), cfg, False)
            return
        if action.name == "await_media":
            await self._await_media(action.args, meta, state, target, cfg)
            return
        if definition.operation == "caption" and input_item is None:
            input_item = self.jobs.conversation.related_audio(
                state, target, kind, action.args.get("media_type", "auto"),
                asset_id=action.args.get("asset_id", ""),
            )
            if input_item is None:
                await self._await_recording(definition, action.args, meta, state, target, cfg, ordinary)
                return
        if action.name == "edit_image" and not self.jobs.conversation.related_pictures(
                state, target, cfg, reference_ids=action.args.get("reference_ids")):
            await self._await_reference(action, meta, state, target, cfg)
            return

        observe = definition.kind == "omni" and action.args.get("detail") == "observe"
        job = self.jobs.schedule(
            action, meta, state, target, cfg, self.spawn, self.send, self.record,
            input_item=input_item, ordinary=ordinary,
            on_observation=self.on_observation if observe else None,
        )
        if job:
            state.media_clarifications.pop(meta["uid"], None)
        elif not ordinary:
            await self._notice(meta, state, target, cfg, "media_job_busy", live_task)
