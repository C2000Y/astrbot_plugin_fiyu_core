"""Independent, cancellable media jobs. Chat turns never wait for image polling."""
from __future__ import annotations

import asyncio
import json
import uuid
from collections import deque
from dataclasses import dataclass, field

from .interaction import fallback_reply
from .media_actions import DEFINITIONS, CANCEL_MEDIA
from .media_policy import media_target
from .access import allowed
from .telemetry import BudgetExceeded, ModelFailure, _model_failure
from .util import normalized, now


# Keep cancellation cleanup within one SQLite busy timeout, even on repeated stop.
ACCOUNTING_GRACE_SECONDS = 10


@dataclass
class MediaJob:
    id: str
    scope: str
    uid: str
    kind: str
    provider: str
    backend: str
    started: float = field(default_factory=now)
    status: str = "queued"
    interruption: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None
    reason: str = ""
    source_seq: int = 0

    def public(self):
        return {"job": self.id, "scope": self.scope[:12], "kind": self.kind,
                "provider": self.provider, "backend": self.backend, "status": self.status, "reason": self.reason,
                "started": self.started}


class MediaJobs:
    def __init__(self, conversation, meter, config, interactions, log):
        self.conversation, self.meter, self.config = conversation, meter, config
        self.interactions, self.log = interactions, log
        self.active = {}
        self.recent = deque(maxlen=30)

    def overview(self):
        return [j.public() for j in self.active.values()] + list(reversed(self.recent))

    def has_scope(self, scope):
        return any(job.scope == scope for job in self.active.values())

    def cancel(self, scope, uid, text, *, seq=None):
        job = self.active.get((scope, uid))
        if not job or (seq is not None and seq <= job.source_seq) or not CANCEL_MEDIA.fullmatch(text.strip()):
            return False
        job.interruption.set()
        self.log.emit("MEDIA", "cancel_requested", scope=scope, task=job.kind, job=job.id)
        return True

    def schedule(self, action, meta, state, target, cfg, spawn, send, record, *,
                 input_item=None, ordinary=False, on_observation=None):
        definition = DEFINITIONS.get(action.name)
        if not definition:
            return None
        key = meta["scope"], meta["uid"]
        # One active task per requester and bounded queue per instance.
        if key in self.active or len(self.active) >= 24:
            return None
        provider = media_target(definition.kind, cfg["media"][definition.kind])
        backend = "native" if self.conversation.credentials.direct(definition.kind, provider, cfg) else "astrbot"
        job = MediaJob(uuid.uuid4().hex[:12], *key, definition.kind, provider, backend,
                       source_seq=target.row["seq"])
        asset_ids = []
        if definition.operation == "caption" and input_item is None:
            # Bind the actual earlier attachment at scheduling time. A new
            # message arriving while the job waits cannot replace its source.
            input_item = self.conversation.related_audio(
                state, target, definition.kind,
                action.args.get("media_type", "auto"),
                asset_id=action.args.get("asset_id", ""),
            )
        if definition.operation == "caption" and input_item is not None:
            asset_ids = [input_item.asset_id]
        if definition.operation == "edit":
            input_item = tuple(self.conversation.related_pictures(
                state, target, cfg,
                reference_ids=action.args.get("reference_ids"),
                multi_hint=bool(action.args.get("multi_ref")),
            )[:4])
            asset_ids = [pic.asset_id for pic in input_item]
            self.log.emit("MEDIA", "reference_bound", scope=job.scope, job=job.id, task="image",
                          count=len(input_item), input_count=len(input_item),
                          asset_ids=asset_ids, turn_id=target.row["seq"])
        self.active[key] = job
        self.log.emit("MEDIA", "job_queued", scope=job.scope, task=job.kind,
                      provider=job.provider, backend=job.backend, job=job.id,
                      turn_id=target.row["seq"], asset_ids=asset_ids,
                      mode=action.args.get("detail", ""))
        operation = self._run(
            job, definition, action.args, {**meta, "job": job.id}, state, target, cfg,
            send, record, input_item, ordinary, on_observation,
        )
        task = None
        try:
            task = spawn(operation, "media")
        finally:
            # A failed or refused spawn never transferred ownership to a task.
            if task is None:
                operation.close()
                if self.active.get(key) is job:
                    self.active.pop(key)
        if task is None:
            return None
        job.task = task

        def completed(done):
            # Cancellation before the first coroutine step bypasses _run's finally.
            if done is job.task and job.status == "queued" and done.cancelled():
                self._finish(job)

        task.add_done_callback(completed)
        return job

    def _finish(self, job: MediaJob) -> None:
        if job.interruption.is_set() or job.status in ("preparing", "queued", "running"):
            job.status = "cancelled"
        key = job.scope, job.uid
        if self.active.get(key) is job:
            self.active.pop(key)
        self.recent.append(job.public())
        self.log.emit("MEDIA", "job_finished", scope=job.scope, task=job.kind, job=job.id,
                      status=job.status, reason=job.reason, backend=job.backend)

    async def _record_images(self, job: MediaJob, operation, *, cancelling: bool) -> None:
        """Join the one ledger write even when the job is cancelled mid-commit."""
        writer = asyncio.create_task(operation)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + ACCOUNTING_GRACE_SECONDS if cancelling else None
        cancellation = None
        try:
            while not writer.done():
                timeout = None if deadline is None else max(0, deadline - loop.time())
                try:
                    done, _ = await asyncio.wait({writer}, timeout=timeout)
                except asyncio.CancelledError as exc:
                    cancellation = exc
                    if deadline is None:
                        deadline = loop.time() + ACCOUNTING_GRACE_SECONDS
                    continue
                if not done:
                    self.log.emit("MEDIA", "accounting_timeout", "WARNING", scope=job.scope,
                                  task=job.kind, job=job.id)
                    writer.cancel()
                    await asyncio.gather(writer, return_exceptions=True)
                    return
            writer.result()
        finally:
            if cancellation is not None:
                raise cancellation

    async def _run(self, job, definition, args, meta, state, target, cfg, send, record,
                   input_item, ordinary, on_observation=None):
        kind = definition.kind
        interrupt = job.interruption
        settings = cfg["media"][kind]
        delivered = False
        inputs_ready = False
        observe_mode = kind == "omni" and args.get("detail") == "observe" and on_observation is not None

        async def text(value):
            if value and not interrupt.is_set():
                return await send(meta, state, target, value, self.config.snapshot(),
                                  ordinary, model_reply=True, interruption=interrupt)
            return False

        async def status(reason, supplied=""):
            if interrupt.is_set() or ordinary:
                return
            live = self.config.snapshot()
            if live["access"]["mode"] != "active" or not allowed(meta, live):
                return
            person = await self.meter.store.call("person", meta["scope"], meta["uid"])
            if interrupt.is_set() or (person and person["blocked"]):
                return
            try:
                value = await asyncio.wait_for(self.interactions.render(
                    meta, target.persona, reason, kind=kind, supplied=supplied,
                    seed=target.row["seq"],
                    task=definition.feedback(args, inputs_ready=inputs_ready)), timeout=16)
            except asyncio.TimeoutError:
                value = fallback_reply(self.config.snapshot(), reason, seed=target.row["seq"])
            await text(value)

        async def before():
            nonlocal inputs_ready
            inputs_ready = True
            job.status = "running"
            if (definition.long_running and not ordinary and not observe_mode
                    and self.config.snapshot()["media"]["acknowledge_long_tasks"]):
                self.log.emit("MEDIA", "acknowledging", scope=job.scope, task=kind,
                              job=job.id, stage="acknowledge")
                await status("started", args.get("ack", ""))
            if interrupt.is_set():
                raise asyncio.CancelledError

        try:
            job.status = "preparing"
            self.log.emit("MEDIA", "job_started", scope=job.scope, task=kind, job=job.id,
                          provider=job.provider, backend=job.backend, stage="prepare")
            if interrupt.is_set():
                return
            authorized = await self.meter.authorized(kind, meta)
            if interrupt.is_set():
                return
            if not authorized:
                raise ModelFailure("media_permission_denied")
            if settings != self.config.snapshot()["media"][kind]:
                raise ModelFailure("provider_unavailable")
            if definition.operation in ("draw", "edit"):
                confirmed = 0

                def progress(parts: int) -> None:
                    nonlocal confirmed
                    confirmed = parts

                try:
                    delivery = await self.conversation.draw(
                        meta, state, target, args["prompt"], definition.operation == "edit",
                        args.get("count", 1), interrupt, before=before, on_confirmed=progress,
                        bound_pictures=input_item if definition.operation == "edit" else None,
                    )
                except asyncio.CancelledError:
                    if confirmed:
                        await self._record_images(job, record(meta, state, target, confirmed, cfg),
                                                  cancelling=True)
                    raise
                if delivery and delivery.submitted:
                    delivered = True
                    await self._record_images(job, record(meta, state, target, delivery.submitted, cfg),
                                              cancelling=False)
                elif interrupt.is_set():
                    return
                elif delivery is None and definition.operation == "edit":
                    raise ModelFailure("image_input_missing")
                elif delivery and delivery.attempted:
                    raise ModelFailure("submission_unknown")
                elif await self.meter.authorized(kind, meta):
                    raise ModelFailure("invalid_response")
            elif definition.operation == "caption":
                item = input_item
                if item is None:
                    self.log.emit("MEDIA", "input_missing", scope=job.scope, task=kind, job=job.id,
                                  stage="prepare", count=0)
                    raise ModelFailure("media_input_missing")
                answer = await self.conversation.caption(
                    kind, meta, target, item,
                    args.get("question", ""), interrupt, before=before,
                    mode="observe" if observe_mode else "report",
                )
                if interrupt.is_set():
                    return
                if answer:
                    if kind == "stt":
                        result = await self.conversation.accept_transcript(meta, item, answer)
                        if result["status"] == "denied":
                            self.log.emit("MEDIA", "transcript_denied", scope=job.scope, task=kind, job=job.id)
                            delivered = await text(result["reply"])
                        elif result["status"] == "ok":
                            delivered = await text("语音转写：" + answer)
                        elif result["status"] == "missing":
                            raise ModelFailure("media_input_missing")
                    elif await self.meter.authorized(kind, meta):
                        person = await self.meter.store.call("person", meta["scope"], meta["uid"])
                        try:
                            keywords = json.loads(person["deny_keywords"]) if person else []
                        except (ValueError, TypeError):
                            keywords = []
                        if any(normalized(k) in normalized(answer) for k in keywords if k):
                            self.log.emit("MEDIA", "analysis_denied", scope=job.scope, task=kind, job=job.id)
                            if not ordinary:
                                delivered = await text(person["deny_reply"] or "这个我就不回答啦。")
                        elif observe_mode:
                            delivered = await on_observation(
                                meta, state, target, item, answer, self.config.snapshot(), ordinary, interrupt
                            )
                        else:
                            delivered = await text(answer)
                elif not interrupt.is_set() and await self.meter.authorized(kind, meta):
                    raise ModelFailure("invalid_response")
            elif definition.operation == "speak":
                job.status = "running"
                answer = args["text"]
                delivery = await self.conversation.speak(meta, target, answer, interrupt)
                if delivery and delivery.submitted:
                    delivered = True
                    await record(meta, state, target, delivery.submitted, cfg, spoken=answer)
                    if settings["text_with_audio"]:
                        await text(answer)
                elif delivery and delivery.attempted:
                    raise ModelFailure("submission_unknown")
                elif not interrupt.is_set() and settings["fallback_text"]:
                    delivered = await text(answer)
                elif not interrupt.is_set():
                    raise ModelFailure("invalid_response")
            else:
                raise ModelFailure("unsupported_modality")
            job.status = "succeeded" if delivered else "cancelled"
        except BudgetExceeded:
            job.reason, job.status = "budget", "failed"
            await status("budget")
        except asyncio.CancelledError:
            job.status = "cancelled"
            raise
        except Exception as exc:
            failure = _model_failure(exc)
            job.reason = failure.category
            job.status = "unknown" if failure.category in ("submission_unknown", "media_result_unknown") or (
                job.status == "running" and failure.category in ("timeout", "invalid_response", "unknown")) else "failed"
            self.log.emit("MEDIA", "request_failed", "WARNING", scope=job.scope, task=kind, job=job.id,
                          **failure.log_fields())
            if kind == "tts" and settings.get("fallback_text") and failure.category != "submission_unknown":
                await text(args["text"])
            else:
                await status(failure.category)
        finally:
            self._finish(job)
