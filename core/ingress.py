"""Classify and record inbound messages, then prepare their session context."""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Callable

from . import reply_policy
from .access import private_whitelisted, trusted_features
from .attachments import (DONE_SENDING_RE, current_task, expire_attachments,
                          recent_pictures, wait_for_task)
from .conversation_media import (RECENT_MEDIA_SECONDS, VOICE_REQUEST, RecentMedia,
                                 explicit_request, request_text)
from .decision import has_signal
from .diagnostics import emit_ingress, turn_trace
from .media_actions import CANCEL_MEDIA, MediaIntent, media_intent
from .session_state import Pending, SessionState
from .stickers import explicit_request as sticker_requested
from .turn_control import IngressReceipt, instruction_for
from .util import clean, entity_key, normalized, now
from .vision import RecentImage
from .web_content import links_from_text, public_url

if TYPE_CHECKING:
    from .chat_history import ChatHistory
    from .media import MediaGateway
    from .stickers import StickerService
    from .store import Store
    from .telemetry import DailyLog


REMEMBER_RE = re.compile(r"记住|记得我|别忘了|不要忘记|请记下|记一下|记好了|牢记")


@dataclass(frozen=True)
class StoredMessage:
    """The inserted row and addressing decisions needed after deduplication."""
    row: dict
    directed: bool
    name_hit: bool
    denied: str


class MessageIngress:
    def __init__(self, store: Store, media: MediaGateway, history: ChatHistory,
                 stickers: StickerService, log: DailyLog):
        self.store = store
        self.media = media
        self.history = history
        self.stickers = stickers
        self.log = log

    async def ingest(self, meta: dict, state: SessionState, cfg: dict, info: dict,
                     person: dict | None, *, active: bool, incoming: list | tuple,
                     receipt: IngressReceipt | None = None) -> StoredMessage | None:
        """Resolve addressing before Store.ingest performs the single deduplication check."""
        scope = meta["scope"]
        if not info["directed"] and info.get("unverified_quotes"):
            # The official adapter may deliver the quoted text without an author ID.
            # Only infer a reply when a recent, unambiguous text matches our own submitted message.
            recent = await self.store.call("context", scope, 50)
            for quote in info["unverified_quotes"]:
                qkey = entity_key(quote)
                if len(qkey) < 6:
                    continue
                matches = [r for r in recent if entity_key(r["text"]) == qkey]
                if matches and all(r["bot"] for r in matches):
                    info["directed"] = True
                    info["direct_reason"] = "quote_text_match"
                    break
        denied = ""
        name_hit = any(
            normalized(n) in normalized(info["original"])
            for n in cfg["persona"]["names"]
            if n.strip()
        )
        # Confirmed third-party addressing never upgrades a name mention or a
        # textual quotation into a direct bot request. A real bot @ remains valid.
        if info["at_others"] and not (info.get("directed") and info.get("direct_reason") == "at"):
            info["directed"] = False
        if person:
            try:
                keywords = json.loads(person["deny_keywords"])
            except ValueError:
                keywords = []
            if any(normalized(k) in normalized(info["text"]) for k in keywords if k):
                denied = person["deny_reply"] or "这个我就不回答啦。"
        directed = bool(
            info["directed"] or (info["poke"] and cfg["decision"]["poke_reply"])
        )
        if info["poke"] and not cfg["decision"]["poke_reply"]:
            directed = False
        if cfg["decision"]["name_mode"] == "force" and name_hit and not info["at_others"] and not directed:
            directed = True
            info["direct_reason"] = "name"
        if info["poke"] and not cfg["decision"]["poke_reply"]:
            return None
        if active and not info["at_others"] and not denied:
            directed = self._media_direction(meta, state, cfg, info, incoming, directed, name_hit)
        payload = self._payload(cfg, info, active, directed, name_hit, denied)
        # Classify only admitted, unrestricted input. Use the same sanitized
        # text as the stored inbound row, before yielding to the writer.
        if receipt and not denied:
            instruction = instruction_for(clean(payload["text"], 1800), cfg)
            if instruction == "stop" or cfg["interrupt"]["supplement_enabled"]:
                receipt.instruction = instruction
        try:
            row = await self.store.call("ingest", meta, payload, count_received=True,
                                        sequence=receipt.sequence if receipt else None)
        except Exception as exc:
            emit_ingress(self.log, "CHAT", "ingest_failed", "WARNING", scope=scope, stage="ingress",
                          exception=type(exc).__name__)
            raise
        if not row:
            emit_ingress(self.log, "CHAT", "duplicate_message", "DEBUG", scope=scope)
            return None
        if row.get("blocked"):
            return None
        return StoredMessage(row, directed, name_hit, denied)

    def _media_direction(self, meta, state, cfg, info, incoming, directed, name_hit):
        scope = meta["scope"]
        sticker_turn = sticker_requested(info["text"]) and not info["images"] and not incoming
        prior = None if sticker_turn else current_task(state, info["uid"])
        details = prior and prior.waiting_for == "details" and not info["images"] and not incoming
        intent = MediaIntent() if sticker_turn else media_intent(
            info, cfg, prior.kind if details else "", prior.operation if details else "",
        )
        # The next actual attachment from the requester is a continuation,
        # not an unrelated ordinary image/audio message.
        if prior and not CANCEL_MEDIA.fullmatch(request_text(info, cfg)):
            supplied = (prior.waiting_for == "reference" and bool(info["images"])
                or prior.waiting_for in ("audio", "video") and any(k == prior.waiting_for for k, _ in incoming))
            done_sending = (prior.waiting_for == "reference" and bool(prior.collected_ids)
                            and bool(DONE_SENDING_RE.fullmatch(request_text(info, cfg))))
            if (supplied or done_sending) and not intent.kind:
                intent = MediaIntent(prior.kind, followup=True, operation=prior.operation,
                                     expected_count=prior.expected_count,
                                     multi_ref=prior.expected_count > 1 or len(prior.collected_ids) > 1)
                info["pending_media_task"] = prior
                info["direct_reason"] = "media_followup"
                if done_sending:
                    info["media_done_sending"] = True
            elif intent.followup:
                info["pending_media_task"] = prior
        info["media_intent"] = intent
        media_request = explicit_request(info, cfg)
        if ((media_request and self.media.enabled(media_request[0], meta, cfg))
                or (VOICE_REQUEST.match(request_text(info, cfg)) and self.media.enabled("tts", meta, cfg))):
            directed = True
            info["direct_reason"] = "media_request"
        elif (intent.kind or intent.inquiry) and (directed or name_hit or intent.followup):
            # Addressed media requests are not ordinary read-air samples.
            directed = True
            info["direct_reason"] = "media_intent"
        if directed and (intent.kind or intent.inquiry):
            emit_ingress(self.log, "MEDIA", "intent_detected", scope=scope, task=intent.kind or "inquiry",
                status="clarify" if intent.needs_details else "inquiry" if intent.inquiry else "direct",
                platform=meta["platform"], session_kind=meta["kind"], count=len(incoming),
                components=info.get("media_components", []))
        return directed

    @staticmethod
    def _payload(cfg, info, active, directed, name_hit, denied):
        explicit = bool(
            cfg["memory"]["enabled"]
            and cfg["memory"]["explicit_immediate"]
            and (info["kind"] == "group" or cfg["memory"]["capture_private"] and private_whitelisted(info, cfg))
            and (directed or (name_hit and not info["at_others"] and reply_policy.vocative(info, cfg)))
            and REMEMBER_RE.search(info["original"])
        )
        capture = (
            active
            and cfg["memory"]["enabled"]
            and (info["kind"] == "group" or cfg["memory"]["capture_private"] and private_whitelisted(info, cfg))
            and not denied
        )
        learning = (
            active
            and cfg["learning"]["enabled"]
            and info["kind"] == "group"
            and not denied
        )

        def visible_ids(field):
            if denied:
                return []
            return [uid for uid in info.get(field, []) if uid not in cfg["access"]["blocked_users"]]

        return dict(
            ext_id=info["ext_id"],
            uid=info["uid"],
            name=info["name"],
            avatar_url=info.get("avatar_url", "") if not denied else "",
            mentioned_uids=visible_ids("mentioned_uids"),
            quoted_uids=visible_ids("quoted_uids"),
            text="[受限请求]" if denied else info["text"],
            ts=now(),
            directed=directed,
            image_count=0 if denied else len(info["images"]),
            explicit=explicit and not denied,
            memory_done=not capture,
            style_done=not learning,
        )

    async def prepare(self, stored: StoredMessage, event: object, info: dict, persona: dict,
                      meta: dict, state: SessionState, cfg: dict, *, active: bool,
                      incoming: list | tuple, archive: Callable[[RecentImage], None],
                      receipt: IngressReceipt | None = None) -> Pending | None:
        """Prepare session state under the committed message's trace."""
        row, denied = stored.row, stored.denied
        directed, name_hit = stored.directed, stored.name_hit
        scope = meta["scope"]
        emit_ingress(self.log, "CHAT", "message_received", scope=scope, platform=meta["platform"],
                      session_kind=meta["kind"], directed=directed, images=row["image_count"],
                      media_count=len(incoming) if not denied else 0, has_text=bool(info["text"] and not denied))
        if not denied and cfg["tools"]["web_enabled"] and trusted_features(meta, cfg):
            try:
                self._remember_links(state, info, row)
            except Exception as exc:
                emit_ingress(self.log, "CHAT", "link_index_failed", "WARNING", scope=scope,
                              stage="ingress", exception=type(exc).__name__)
        if meta["kind"] == "group" and not denied and has_signal(row):
            try:
                state.traffic.record(time.monotonic(), row["uid"])
            except Exception as exc:
                emit_ingress(self.log, "CHAT", "traffic_record_failed", "WARNING", scope=scope,
                             stage="ingress", exception=type(exc).__name__)
        if denied and not (directed or (name_hit and not info["at_others"])):
            emit_ingress(self.log, "DECISION", "user_rule_silence", scope=scope, status="local_skip")
            return None
        expire_attachments(state, cfg["media"]["reference_seconds"])
        if not await self._attachments(meta, state, cfg, info, stored, persona, incoming, archive, receipt):
            return None
        info["name_hit"] = name_hit
        bot_at = info.get("direct_reason") == "at" and directed
        info.setdefault("mention_target", "other" if info["at_others"] else "bot" if bot_at else "unknown")
        emit_ingress(self.log, "DECISION", "addressing", "DEBUG", scope=scope, turn_id=row["seq"],
                      mention_target=info["mention_target"], name_hit=name_hit,
                      mention_verified=bool(info.get("mention_verified", False)), directed=directed)
        pending = Pending(event, row, info, persona, denied, trace=turn_trace.get())
        self._update_waiting(meta, state, cfg, pending, active, directed)
        return pending

    @staticmethod
    def _remember_links(state, info, row):
        supplied = info.get("web_links")
        if supplied is None:
            supplied = links_from_text(info.get("original", ""))
        urls = dict.fromkeys(u for raw in supplied if (u := public_url(raw)))
        for url in list(urls)[:8]:
            state.web_links.append({"message": row["seq"], "uid": row["uid"], "ts": row["ts"], "url": url})

    async def _attachments(self, meta, state, cfg, info, stored, persona, incoming, archive, receipt) -> bool:
        scope = meta["scope"]
        row, denied, directed = stored.row, stored.denied, stored.directed
        retain = not denied and cfg["persona"]["history_enabled"] and trusted_features(meta, cfg)
        images = []
        if info["images"] and not denied:
            senders = info.get("image_senders", [row["uid"]] * len(info["images"]))
            for ordinal, (component, source) in enumerate(zip(info["images"], senders)):
                pic = RecentImage(row["seq"], row["uid"], row["ts"], component, source, ordinal=ordinal)
                indexed = retain and await self.history.index_for_chat(scope, pic, "image")
                images.append((pic, indexed))

        stt_allowed = not denied and self.media.enabled("stt", meta, cfg)
        omni_allowed = not denied and self.media.enabled("omni", meta, cfg)
        media = []
        for ordinal, (kind, component) in enumerate(incoming[:4]):
            item = RecentMedia(row["seq"], row["uid"], row["ts"], kind, component, ordinal)
            if retain:
                await self.history.index_for_chat(scope, item, kind)
            if omni_allowed or (kind == "audio" and stt_allowed):
                media.append(item)

        # Indexing may have yielded to a stop. From here through waiting-state
        # updates and admission there is no further suspension.
        if receipt and receipt.stopped_parent:
            code = "explicit_stop" if receipt.instruction == "stop" else "late_supplement_stopped"
            emit_ingress(self.log, "INTERRUPT", code, scope=scope, turn_id=row["seq"],
                         related_turn_id=receipt.stopped_parent)
            return False

        # Publish live references together. Cancellation during indexing must not leave
        # half a message in the session or schedule an archive for an unindexed image.
        state.images.extend(pic for pic, _ in images)
        while state.media and state.media[0].timestamp < now() - RECENT_MEDIA_SECONDS:
            state.media.popleft()
        state.media.extend(media)
        for pic, indexed in images:
            try:
                if indexed:
                    archive(pic)
                elif not retain:
                    self.stickers.offer(meta, pic, persona, cfg)
            except Exception as exc:
                code = "archive_schedule_failed" if indexed else "sticker_offer_failed"
                emit_ingress(self.log, "MEDIA", code, "WARNING", scope=scope, stage="ingress",
                              asset_ids=[pic.asset_id], exception=type(exc).__name__)
        if images:
            emit_ingress(self.log, "MEDIA", "image_received", scope=scope, stage="ingress",
                          count=len(info["images"]), input_count=len(info["images"]),
                          cached=len(state.images), turn_id=row["seq"],
                          asset_ids=[pic.asset_id for pic, _ in images])
        if incoming or any(c in ("Record", "Video", "File") for c in info.get("media_components", [])):
            emit_ingress(self.log, "MEDIA", "input_received", scope=scope, stage="ingress",
                platform=meta["platform"], session_kind=meta["kind"],
                components=info.get("media_components", []), count=len(incoming),
                input_count=len(incoming),
                audio_count=sum(kind == "audio" for kind, _ in incoming),
                video_count=sum(kind == "video" for kind, _ in incoming),
                cached=len(media), directed=directed, at_others=info["at_others"],
                stt_allowed=bool(stt_allowed), omni_allowed=bool(omni_allowed),
                turn_id=row["seq"], asset_ids=[item.asset_id for item in media])

        return True

    def _update_waiting(self, meta, state, cfg, pending, active, directed):
        scope = meta["scope"]
        row, info, denied = pending.row, pending.info, pending.denied
        if row["seq"] <= state.media_cancelled_before.get(row["uid"], 0):
            return
        if active and directed and not denied and not info["at_others"]:
            intent = info.get("media_intent") or MediaIntent()
            prior_task = info.get("pending_media_task")
            if prior_task:
                # The lookup preceded SQLite and indexing. Only the same live request
                # can still accept this upload, possibly with more parts collected.
                live = current_task(state, row["uid"])
                if not live or live.after_seq != prior_task.after_seq:
                    return
                prior_task = info["pending_media_task"] = live
            # Collect multi-turn sequential mobile uploads when waiting for >1 reference image.
            if (prior_task and prior_task.waiting_for == "reference"
                    and prior_task.expected_count > 1 and info["images"]):
                collected = list(prior_task.collected_ids)
                for pic in recent_pictures(
                        state, pending, cfg["media"]["reference_seconds"], after_seq=prior_task.after_seq):
                    if pic.asset_id not in collected:
                        collected.append(pic.asset_id)
                updated_task = replace(prior_task, collected_ids=tuple(collected[:4]),
                                       expires=now() + cfg["media"]["task_wait_seconds"])
                state.media_clarifications[row["uid"]] = updated_task
                info["pending_media_task"] = updated_task
                if len(updated_task.collected_ids) < updated_task.expected_count:
                    info["media_collecting"] = True
                    emit_ingress(self.log, "MEDIA", "reference_collected", scope=scope, task="image",
                                  turn_id=row["seq"], input_count=len(updated_task.collected_ids),
                                  asset_ids=list(updated_task.collected_ids))
            # Prepare the waiting state at ingress, before the next separate
            # QQ attachment event can arrive or an earlier turn starts.
            if intent.kind and not intent.inquiry and self.media.enabled(intent.kind, meta, cfg):
                waiting = intent.awaiting or ("details" if intent.needs_details else "")
                if intent.operation == "edit" and not waiting and not intent.followup and not recent_pictures(
                        state, pending, cfg["media"]["reference_seconds"]):
                    waiting = "reference"
                if waiting:
                    explicit = explicit_request(info, cfg)
                    content = explicit[1] if explicit and not intent.needs_details and not intent.awaiting else ""
                    task = wait_for_task(state, row["uid"], cfg, kind=intent.kind, operation=intent.operation,
                        request=request_text(info, cfg), waiting_for=waiting, after_seq=row["seq"],
                        content=content, expected_count=intent.expected_count)
                    info["pending_media_task"] = task
                    emit_ingress(self.log, "MEDIA", "awaiting_input", scope=scope, task=intent.kind, status=waiting,
                                  turn_id=row["seq"], count=task.expected_count)
        cancelling = CANCEL_MEDIA.fullmatch(request_text(info, cfg))
        if active and not denied and not info["at_others"] and cancelling:
            uid = info["uid"]
            waiting = state.media_clarifications.get(uid)
            if waiting and waiting.after_seq >= row["seq"]:
                waiting = None
            if waiting:
                state.media_clarifications.pop(uid)
            state.media_cancelled_before[uid] = max(
                state.media_cancelled_before.get(uid, 0), row["seq"],
            )
            while len(state.media_cancelled_before) > 80:
                state.media_cancelled_before.pop(next(iter(state.media_cancelled_before)))
            if waiting:
                info["media_cancelled"] = True
                emit_ingress(self.log, "MEDIA", "waiting_cancelled", scope=scope, task=waiting.kind, turn_id=row["seq"])
