"""Resolve authorized recent media and execute provider-independent operations."""

from __future__ import annotations

import asyncio
import re
from collections import OrderedDict
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from .dashscope_media import DashScopeMedia, duration_seconds, media_format, read_media
from .attachments import recent_pictures, resolve_pictures, has_multi_reference_hint
from .dependencies import use_converters
from .media import MeteredResult
from .media_credentials import MediaCredentials
from .media_input import prepare
from .media_policy import configured_allowance, media_target, speech_characters
from .telemetry import BudgetExceeded, ModelFailure, _model_failure
from .turn_control import cancel_and_join
from .util import clean, contains_dsml, day_key, now, plain_reply_text, unsafe_secret
from .chat_history import ChatHistory

DRAW_REQUEST = re.compile(r"^(?:请|帮我)?\s*(画图|画一张|生成图片|文生图|编辑图片|改图)(?:\s*[:：]\s*|[ \t]+)(.+)$", re.S)
TRANSCRIBE_REQUEST = re.compile(r"^(?:请|帮我)?\s*(?:转文字|语音转文字|转写(?:这条)?语音|转录)(?:\s|[:：。！!？?]|$)")
OMNI_REQUEST = re.compile(r"^(?:请|帮我)?\s*(?:分析视频|分析音频|理解视频|听一下|看看视频|分析这段视频|分析这段音频)(?:\s|[:：。！!？?]|$)")
VOICE_REQUEST = re.compile(r"^(?:请|帮我)?\s*(?:用语音(?:回答|回复|说)|语音回复)(?:\s|[:：。！!？?]|$)")
AUDIO = {"audio/wav", "audio/mpeg"}
VIDEO = {"video/mp4"}
IMAGE = {"image/png", "image/jpeg"}
RECENT_MEDIA_SECONDS = 300


def media_question(info, cfg):
    """Actual accompanying text, not the adapter's media placeholder."""
    value = request_text(info, cfg)
    return re.sub(r"\[(?:语音|音频|视频|文件)(?:消息)?(?:×\d+)?\]", "", value).strip()


@dataclass(frozen=True)
class RecentMedia:
    message: int
    sender: str
    timestamp: float
    kind: str
    component: object
    ordinal: int = 0

    @property
    def asset_id(self):
        return f"{'aud' if self.kind == 'audio' else 'vid'}-{self.message}-{self.ordinal + 1}"


@dataclass(frozen=True)
class Delivery:
    attempted: bool = False
    submitted: int = 0


def request_text(info, cfg):
    text = str(info.get("original") or "").strip()
    for name in sorted(cfg["persona"]["names"], key=len, reverse=True):
        if name and text.startswith(name):
            return text[len(name):].lstrip("，,：: ")
    return text


def explicit_request(info, cfg):
    text = request_text(info, cfg)
    if match := DRAW_REQUEST.match(text):
        prompt = match.group(2).strip().strip("：:").strip()
        if not prompt:
            return None
        count = 1
        if quantity := re.match(r"^(\d{1,3})\s*张\s*[:：]\s*(.+)$", prompt, re.S):
            count, prompt = int(quantity.group(1)), quantity.group(2).strip()
        return "image", prompt, match.group(1) in {"编辑图片", "改图"}, count
    if TRANSCRIBE_REQUEST.match(text):
        return "stt", text, False, 0
    if OMNI_REQUEST.match(text):
        return "omni", text, False, 0
    return None


async def interruptible(operation, interrupted):
    pending = asyncio.create_task(operation)
    signal = asyncio.create_task(interrupted.wait())
    try:
        await asyncio.wait((pending, signal), return_when=asyncio.FIRST_COMPLETED)
        return None if interrupted.is_set() else await pending
    finally:
        await cancel_and_join(pending, signal)


class ConversationMedia:
    def __init__(self, host, store, meter, config, log, dependencies=None):
        self.host, self.store, self.meter, self.config, self.log = host, store, meter, config, log
        self.cache = OrderedDict()
        self.credentials = MediaCredentials(host, config)
        self.dependencies = dependencies
        # Input processing is separate from paid provider concurrency. A long
        # video cannot occupy the slots for short group/private voice messages.
        self.preparation = {"video": asyncio.Semaphore(1), "audio": asyncio.Semaphore(2)}
        self._caption_locks = {}

    def api(self, kind, provider, meta):
        cfg = self.config.snapshot()
        bound = self.credentials.resolve(kind, provider, cfg)
        job = meta.get("job", "")
        def progress(code, **fields):
            self.log.emit("MEDIA", code, scope=meta["scope"], task=kind, job=job,
                          provider=bound.provider, **fields)
        progress("credentials_ready", stage="credentials", source=bound.source, backend="native")
        return bound.model, DashScopeMedia(bound.origin, bound.api_key,
            timeout_seconds=cfg["media"][kind]["timeout_seconds"], progress=progress)

    @asynccontextmanager
    async def _serialize_caption(self, key):
        lock, count = self._caption_locks.get(key, (asyncio.Lock(), 0))
        self._caption_locks[key] = (lock, count + 1)
        try:
            async with lock:
                yield
        finally:
            _, count = self._caption_locks[key]
            if count <= 1:
                self._caption_locks.pop(key, None)
            else:
                self._caption_locks[key] = (lock, count - 1)

    async def caption(self, kind, meta, target, item, question, interrupt, *, before=None, mode="report"):
        """A verified attachment is transcribed only once per active route.

        Auto input and a following explicit request share the result. Neither
        user nor persona nor session is allowed to borrow another one's file.
        """
        if not await self.meter.authorized(kind, meta):
            raise ModelFailure("media_permission_denied")
        if item.sender != meta["uid"] or item.kind not in self.preparation or (kind == "stt" and item.kind != "audio"):
            raise ModelFailure("media_input_missing")
        question = clean(question, 400)
        if contains_dsml(question):
            raise ModelFailure("invalid_response")
        cfg = self.config.snapshot()
        settings = cfg["media"][kind]
        provider = media_target(kind, settings)
        direct = self.credentials.direct(kind, provider, cfg)
        backend = "native" if direct else "astrbot"
        key = (kind, meta["scope"], item.sender, item.message, item.ordinal,
               backend, provider, cfg["media"]["credential_provider"], cfg["media"]["api_origin"],
               f"{mode}:{question}" if kind == "omni" else "")

        def progress(code, **fields):
            self.log.emit("MEDIA", code, scope=meta["scope"], task=kind, job=meta.get("job", ""),
                          provider=provider, backend=backend, asset_ids=[item.asset_id], **fields)

        async def execute():
            async with self._serialize_caption(key):
                if (not await self.meter.authorized(kind, meta)
                        or settings != self.config.snapshot()["media"][kind]):
                    raise ModelFailure("media_permission_denied")
                if (cached := self.cache.get(key)) and cached[0] > now():
                    # Only reuse the original result, not a new provider call.
                    self.cache.move_to_end(key)
                    progress("input_cache_hit", stage="prepare", media_type=item.kind)
                    return cached[1]
                if not settings["max_units"] or not all(configured_allowance(settings, day_key())):
                    raise BudgetExceeded("媒体今日额度未开启")
                native = self.api(kind, provider, meta) if direct else None
                if not direct and hasattr(self.host, "has_media_provider") and not self.host.has_media_provider(kind, provider):
                    raise ModelFailure("provider_unavailable")
                with TemporaryDirectory(prefix="fiyu-input-") as directory:
                    slot = self.preparation[item.kind]
                    try:
                        await asyncio.wait_for(slot.acquire(), timeout=15)
                    except asyncio.TimeoutError:
                        raise ModelFailure("media_job_busy") from None
                    try:
                        work_settings = dict(settings)
                        if kind == "stt":
                            work_settings["audio_max_seconds"] = settings["max_units"]
                        try:
                            with use_converters(self.dependencies.directory(cfg) if self.dependencies else ""):
                                prepared = await asyncio.wait_for(prepare(
                                    self.host, item.component, item.kind, work_settings, Path(directory), progress
                                ), timeout=240 if item.kind == "video" else 120)
                        except asyncio.TimeoutError:
                            raise ModelFailure("media_conversion_failed") from None
                    finally:
                        slot.release()
                    if not await self.meter.authorized(kind, meta):
                        raise ModelFailure("media_permission_denied")

                    async def analyze(live):
                        if kind == "omni":
                            model, api = native
                            args = (model, prepared.data, prepared.mime, question, live["max_units"])
                            extra = {"mode": mode} if mode != "report" else {}
                            if prepared.url:
                                extra["url"] = prepared.url
                            return await api.understand(*args, **extra)
                        if native:
                            model, api = native
                            return await api.transcribe(model, prepared.data, prepared.mime, prepared.seconds)
                        path = prepared.path
                        # Some host providers infer format from file extension.
                        suffix = ".wav" if prepared.mime == "audio/wav" else ".mp3"
                        if path.suffix.lower() != suffix:
                            path = Path(directory) / ("ready" + suffix)
                            path.write_bytes(prepared.data)
                        value = plain_reply_text(clean(await self.host.transcribe(provider, str(path)), 4000))
                        if not value:
                            raise ModelFailure("invalid_response")
                        return MeteredResult(value, prepared.seconds, True)

                    reserve = prepared.seconds if kind == "stt" else settings["max_units"]
                    answer = await self.meter.run(kind, meta, reserve, analyze, before=before,
                                                  expected=settings, backend=backend, interruption=interrupt)
                answer = plain_reply_text(clean(answer, 4000))
                if not answer or contains_dsml(answer):
                    raise ModelFailure("invalid_response")
                if not await self.meter.authorized(kind, meta):
                    return None
                self.cache[key] = (now() + 300, answer)
                if len(self.cache) > 128:
                    self.cache.popitem(last=False)
                return answer

        try:
            answer = await interruptible(execute(), interrupt)
            if answer and cfg["persona"]["history_enabled"]:
                history = ChatHistory(self.store, self.log)
                await history.index_for_chat(
                    meta["scope"], item, item.kind, caption=answer,
                    observation_type="transcript" if kind == "stt" else "model_observation",
                )
            return answer
        except BudgetExceeded:
            self.log.emit("MEDIA", "input_budget", scope=meta["scope"], task=kind, backend=backend)
            raise
        except Exception as exc:
            failure = _model_failure(exc)
            self.log.emit("MEDIA", "input_failed", "WARNING", scope=meta["scope"], task=kind,
                          job=meta.get("job", ""), backend=backend, media_type=item.kind,
                          **failure.log_fields())
            raise failure from None

    async def accept_transcript(self, meta, item, answer):
        if not await self.meter.authorized("stt", meta) or item.sender != meta["uid"]:
            return {"status": "blocked"}
        return await self.store.call("attach_transcript", meta["scope"], item.sender,
                                     item.message, item.ordinal, answer)

    @staticmethod
    def selected_media(state, batch, target):
        """Only attachments from the selected speaker's current batch."""
        eligible = {p.row["seq"] for p in batch if p.row["uid"] == target.row["uid"]
                    and p.row["seq"] <= target.row["seq"] and not p.info["at_others"] and not p.denied}
        return [item for item in state.media if item.message in eligible
                and item.sender == target.row["uid"] and item.timestamp >= now() - RECENT_MEDIA_SECONDS]

    @staticmethod
    def related_audio(state, target, kind, media_type="auto", asset_id=""):
        cutoff = now() - RECENT_MEDIA_SECONDS
        valid = [item for item in state.media
                 if item.sender == target.row["uid"] and item.timestamp >= cutoff
                 and item.message <= target.row["seq"]
                 and (kind == "omni" or item.kind == "audio")]
        if asset_id:
            wanted = str(asset_id).strip()
            for item in valid:
                if item.asset_id == wanted or f"#{item.message}" == wanted:
                    return item
            return None
        if kind == "omni":
            request = target.info.get("original", "")
            if media_type == "video" or media_type == "auto" and "视频" in request:
                valid = [item for item in valid if item.kind == "video"]
            elif media_type == "audio" or media_type == "auto" and "音频" in request:
                valid = [item for item in valid if item.kind == "audio"]
        return valid[-1] if valid else None

    @staticmethod
    def related_pictures(state, target, cfg=None, *, reference_ids=None, multi_hint=False):
        pending = target.info.get("pending_media_task")
        intent = target.info.get("media_intent")
        after = pending.after_seq if pending and intent and intent.followup and pending.waiting_for == "reference" else None
        text_multi = multi_hint or (intent.multi_ref if intent else False) or has_multi_reference_hint(target.info.get("original", ""))
        if not reference_ids and pending and pending.collected_ids:
            # Preserve exact mobile sequential upload order collected across turns.
            ids = list(pending.collected_ids)
            for pic in recent_pictures(state, target, (cfg or {}).get("media", {}).get("reference_seconds", 300), after_seq=after):
                if pic.asset_id not in ids:
                    ids.append(pic.asset_id)
            reference_ids = ids[:4]
        return resolve_pictures(
            state, target, (cfg or {}).get("media", {}).get("reference_seconds", 300),
            after_seq=after, asset_ids=reference_ids, multi_hint=text_multi, max_count=4,
        )

    async def references(self, meta, state, target, interruption, candidates=None):
        candidates = self.related_pictures(state, target, self.config.snapshot()) if candidates is None else candidates
        profiles = await self.store.call("scope_people", meta["scope"])
        blocked = {person["uid"] for person in profiles if person["blocked"]}
        blocked.update(self.config.snapshot()["access"]["blocked_users"])
        result = []
        for image in candidates[:4]:
            if image.source in blocked or interruption.is_set() or not await self.meter.authorized("image", meta):
                continue
            try:
                path = await asyncio.wait_for(self.host.image_file(image.component), timeout=12)
                result.append((image.source, await asyncio.to_thread(read_media, path, IMAGE)))
            except (OSError, asyncio.TimeoutError) as exc:
                self.log.emit("MEDIA", "reference_unreadable", "WARNING", scope=meta["scope"], task="image",
                              turn_id=image.message, asset_ids=[image.asset_id],
                              error_kind="timeout" if isinstance(exc, asyncio.TimeoutError) else "media_download_failed")
                raise ModelFailure("media_download_failed") from None
        return result

    async def draw(self, meta, state, target, prompt, edit, count, interruption, *,
                   before=None, bound_pictures=None, on_confirmed: Callable[[int], None] | None = None):
        if not prompt or len(prompt) > 1000 or contains_dsml(prompt) or unsafe_secret(prompt):
            raise ModelFailure("invalid_response")
        if not self.host.media_supported(target.event, "image") or not await self.meter.authorized("image", meta):
            raise ModelFailure("unsupported_modality")
        if not 1 <= count <= self.config.snapshot()["media"]["image"]["max_units"]:
            raise BudgetExceeded("图片张数超过单次额度")
        references = await self.references(meta, state, target, interruption, bound_pictures) if edit else []
        if edit and not references:
            return None
        if interruption.is_set():
            return None
        settings = self.config.snapshot()["media"]["image"]
        model, api = self.api("image", settings["provider"], meta)

        async def check_sources():
            profiles = await self.store.call("scope_people", meta["scope"])
            blocked = {person["uid"] for person in profiles if person["blocked"]}
            blocked.update(self.config.snapshot()["access"]["blocked_users"])
            if any(source in blocked for source, _ in references):
                raise ModelFailure("provider_unavailable")

        async def generate(live):
            return await api.draw(model, prompt, count, live["size"],
                                         [file for _, file in references])

        generated = await interruptible(self.meter.run(
            "image", meta, count, generate, before=before, expected=settings,
            interruption=interruption, preflight=check_sources if references else None,
        ), interruption)
        if not generated:
            return Delivery()
        return await self.deliver("image", meta, target, generated, interruption, on_confirmed=on_confirmed)

    async def speak(self, meta, target, text, interruption):
        if not self.host.media_supported(target.event, "audio") or contains_dsml(text) or unsafe_secret(text):
            return Delivery()
        text = plain_reply_text(text)
        if not text:
            return Delivery()
        if not await self.meter.authorized("tts", meta):
            raise ModelFailure("media_permission_denied")
        cfg = self.config.snapshot()
        settings = cfg["media"]["tts"]
        provider = media_target("tts", settings)
        direct = self.credentials.direct("tts", provider, cfg)
        native = self.api("tts", provider, meta) if direct else None
        if not direct and hasattr(self.host, "has_media_provider") and not self.host.has_media_provider("tts", provider):
            raise ModelFailure("provider_unavailable")

        async def synthesize(live):
            if native:
                model, api = native
                with use_converters(self.dependencies.directory(cfg) if self.dependencies else ""):
                    return await api.synthesize(model, live["native_voice"], text, stream=live["native_stream"])
            source = await self.host.synthesize(provider, text)
            try:
                data, mime = await asyncio.to_thread(read_media, source, AUDIO)
                with use_converters(self.dependencies.directory(cfg) if self.dependencies else ""):
                    duration = await asyncio.to_thread(duration_seconds, source, data, mime)
                if duration > 60:
                    raise ValueError
            except (OSError, TypeError, ValueError, ModelFailure):
                # Synthesis already ran. The result is unusable but may have incurred a charge.
                raise ModelFailure("invalid_response") from None
            return MeteredResult((data, mime), len(text), True)

        units = speech_characters(text) if direct else len(text)
        audio = await interruptible(self.meter.run("tts", meta, units, synthesize,
            expected=settings, backend="native" if direct else "astrbot", interruption=interruption), interruption)
        if audio is None:
            return Delivery()
        return await self.deliver("tts", meta, target, [audio], interruption)

    async def deliver(self, kind, meta, target, media, interruption, *,
                      on_confirmed: Callable[[int], None] | None = None):
        if interruption.is_set() or not await self.meter.authorized(kind, meta):
            return Delivery()
        format_hint = "image" if kind == "image" else "audio"
        submitted = 0
        attempted = False
        with TemporaryDirectory(prefix="fiyu-media-") as directory:
            for index, item in enumerate(media):
                if interruption.is_set() or not await self.meter.authorized(kind, meta):
                    break
                data, ext = ((item, ".png" if media_format(item) == "image/png" else ".jpg") if kind == "image"
                             else (item[0], ".wav" if item[1] == "audio/wav" else ".mp3"))
                path = Path(directory) / (str(index) + ext)
                path.write_bytes(data)

                async def submit():
                    nonlocal attempted
                    if interruption.is_set() or not self.meter.enabled(kind, meta, self.config.snapshot()):
                        return None
                    attempted = True
                    self.log.emit("MEDIA", "adapter_submit", scope=meta["scope"], task=kind,
                                  job=meta.get("job", ""), stage="deliver", count=index+1)
                    ok = bool(await self.host.send_media(target.event, format_hint, str(path)))
                    # Publish the confirmed prefix before control returns to the waiting job.
                    if ok and on_confirmed is not None:
                        on_confirmed(submitted + 1)
                    return ok

                try:
                    ok = await asyncio.wait_for(submit(), timeout=20)
                    if ok is None:
                        break
                except Exception as exc:
                    self.log.emit("MEDIA", "submission_unknown", "WARNING", scope=meta["scope"],
                                  task=kind, job=meta.get("job", ""), **_model_failure(exc).log_fields())
                    break
                if not ok:
                    self.log.emit("MEDIA", "submission_unknown", "WARNING", scope=meta["scope"], task=kind, job=meta.get("job", ""))
                    break
                submitted += 1
                self.log.emit("MEDIA", "submitted_to_adapter", scope=meta["scope"], task=kind, job=meta.get("job", ""), count=1)
        return Delivery(attempted, submitted)
