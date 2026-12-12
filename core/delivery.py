"""Adapter submission and bookkeeping. Acceptance cannot prove client receipt."""
from __future__ import annotations

import asyncio
import uuid
from random import Random
from typing import Callable

from . import reply_policy
from .access import allowed, private_whitelisted
from .config import ConfigStore
from .interaction import fallback_reply
from .session_state import Pending, SessionState
from .stickers import StickerService, extract_choice
from .store import Store
from .telemetry import DailyLog
from .turn_control import interrupted
from .util import (
    contains_dsml, entity_key, limit_reply, now, plain_reply_text,
    qq_literal_ordered_lists, split_reply,
)


class SubmissionLedger:
    """Text parts commit separately. A reply updates social state once."""

    def __init__(self, store: Store, log: DailyLog):
        self.store = store
        self.log = log

    async def text_part(self, meta: dict, cfg: dict, part: str, accepted_at: float) -> None:
        await self.store.call("ingest", meta, dict(
            ext_id="bot-" + uuid.uuid4().hex, uid="BOT",
            name=next(iter(cfg["persona"]["names"]), "肥鱼"), text=part, ts=accepted_at, bot=True,
            memory_done=not cfg["memory"]["enabled"] or (
                meta["kind"] == "private"
                and (not cfg["memory"]["capture_private"] or not private_whitelisted(meta, cfg))
            ),
            style_done=True,
        ), count_submission=True)

    async def finish_text(
        self, meta: dict, state: SessionState, target: Pending, cfg: dict,
        ordinary: bool, content: str, accepted: list[str], planned: int,
    ) -> None:
        scope, uid = meta["scope"], target.row["uid"]
        turn_id = target.row["seq"]
        t = now()
        if reply_policy.update_attention(state, cfg, target, ordinary, t):
            await self.store.call("event_count", scope, "decision_attention_replies")
        submitted = content if len(accepted) == planned else "\n".join(accepted)
        reply_policy.record_submission(state, cfg, uid, submitted, t, ordinary=ordinary)
        try:
            await self.store.call("event_count", scope, "replied")
            if cfg["social"]["relationships_enabled"]:
                await self.store.call("interaction", scope, uid, t)
        except Exception as exc:
            self.log.emit("REPLY", "accounting_failed", "WARNING", scope=scope,
                          turn_id=turn_id, exception=type(exc).__name__)

    async def sticker(self, meta: dict, cfg: dict) -> None:
        await self.store.call("ingest", meta, dict(
            ext_id="sticker-" + uuid.uuid4().hex, uid="BOT",
            name=next(iter(cfg["persona"]["names"]), "肥鱼"), text="[表情包]",
            ts=now(), bot=True, image_count=1, memory_done=True, style_done=True,
        ), count_submission=True)

    async def media(
        self, meta: dict, state: SessionState, target: Pending, parts: int, cfg: dict,
        *, spoken: str = "",
    ) -> None:
        sent_at = now()
        scope, uid = meta["scope"], target.row["uid"]
        history = ("[语音回复] " + plain_reply_text(spoken)) if spoken else "[图片回复]"
        reply_policy.record_submission(state, cfg, uid, history, sent_at, ordinary=False)
        try:
            await self.store.call("event_count", scope, "replied")
            await self.store.call("event_count", scope, "sent_parts", parts)
            await self.store.call("ingest", meta, dict(
                ext_id="bot-" + uuid.uuid4().hex, uid="BOT",
                name=next(iter(cfg["persona"]["names"]), "肥鱼"), text=history, ts=sent_at,
                bot=True, memory_done=True, style_done=True,
            ))
            if cfg["social"]["relationships_enabled"]:
                await self.store.call("interaction", scope, uid, sent_at)
        except Exception as exc:
            self.log.emit("MEDIA", "accounting_failed", "WARNING", scope=scope,
                          exception=type(exc).__name__)


class ReplySender:
    """One signal per send, one live access check per part."""

    def __init__(
        self, host, config: ConfigStore, store: Store, log: DailyLog, rng: Random,
        ledger: SubmissionLedger, *, is_running: Callable[[], bool],
        monotonic: Callable[[], float],
    ):
        self.host = host
        self.config = config
        self.store = store
        self.log = log
        self.rng = rng
        self.ledger = ledger
        self.is_running = is_running
        self.monotonic = monotonic

    async def with_sticker(
        self, meta: dict, state: SessionState, target: Pending, reply: str,
        cfg: dict, ordinary: bool, stickers: StickerService, choice: str | None,
    ) -> None:
        sent = await self.send(meta, state, target, reply, cfg, ordinary, model_reply=True)
        if sent and choice and target.info.get("reply_complete") and not interrupted(state):
            automatic = target.info["sticker_choices"][choice]
            if await stickers.submit(
                meta, target, choice, automatic,
                is_open=lambda: self.is_running() and not interrupted(state),
            ):
                await self.ledger.sticker(meta, cfg)

    async def _gap(self, r, signal):
        delay = self.rng.uniform(r["gap_min"], r["gap_max"])
        if delay and signal:
            try:
                await asyncio.wait_for(signal.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass
        elif delay:
            await asyncio.sleep(delay)

    async def _stop_reason(self, meta, uid, cancelled):
        if cancelled():
            return "interrupted"
        person = await self.store.call("person", meta["scope"], uid)
        live = self.config.snapshot()
        if (not self.is_running() or live["access"]["mode"] != "active"
                or not allowed({**meta, "uid": uid}, live)):
            return "access_changed"
        if cancelled():
            return "interrupted"
        if person and person["blocked"]:
            return "blocked"
        return ""

    def _prepare_text(self, meta, target, text, cfg, ordinary, model_reply, cancelled):
        content = plain_reply_text(extract_choice(text, ())[0] if model_reply else text)
        if model_reply and contains_dsml(content):
            self.log.emit("REPLY", "tool_protocol_blocked_at_send", "WARNING",
                          scope=meta["scope"], turn_id=target.row["seq"], chars=len(content))
            if ordinary:
                return ""
            content = fallback_reply(cfg)
        if meta["platform"] in ("qq_official", "qq_official_webhook"):
            content = qq_literal_ordered_lists(content)
        if not content or cancelled():
            self.log.emit("REPLY", "not_submitted", scope=meta["scope"], turn_id=target.row["seq"],
                          status="cancelled" if cancelled() else "empty")
            return ""
        return content

    async def send(
        self, meta: dict, state: SessionState, target: Pending, text: str,
        cfg: dict, ordinary: bool, *, model_reply: bool = False,
        interruption: asyncio.Event | None = None, status_ack: bool = False,
    ) -> bool:
        r = cfg["reply"]
        signal = interruption if interruption is not None else (state.turn.event if state.turn else None)

        def cancelled():
            return bool(signal and signal.is_set())

        if not status_ack:
            target.info["reply_complete"] = False
        content = self._prepare_text(meta, target, text, cfg, ordinary, model_reply, cancelled)
        if not content:
            return False
        original_chars = len(content)
        content = limit_reply(content, r["max_reply_chars"])
        if (
            ordinary
            and entity_key(content) == entity_key(state.last_text)
            and now() - state.last_reply < 120
        ):
            self.log.emit(
                "CHAT", "duplicate_reply_silent", "DEBUG", scope=meta["scope"]
            )
            return False
        on_newline = model_reply and r["split_enabled"] and r["split_on_newline"]
        parts = (
            split_reply(content, r["split_chars"], r["max_parts"], on_newline=on_newline)
            if r["split_enabled"]
            else [content]
        )
        scope, uid = meta["scope"], target.row["uid"]
        turn_id = target.row["seq"]
        accepted = []
        started = self.monotonic()
        status = "complete"
        stage = "access_check"
        try:
            for i, part in enumerate(parts):
                if i:
                    await self._gap(r, signal)
                stage = "access_check"
                reason = await self._stop_reason(meta, uid, cancelled)
                if reason:
                    status = reason
                    break
                stage = "send"
                if not await asyncio.wait_for(self.host.send(target.event, part), timeout=30):
                    status = "adapter_declined"
                    break
                accepted.append(part)
                accepted_at = now()
                # Later parts can stall or fail. Only a confirmed ordinary part restarts the gap.
                if ordinary and not status_ack:
                    state.last_ordinary_reply = accepted_at
                self.log.emit("REPLY", "part_submitted", "DEBUG", scope=scope, turn_id=turn_id,
                              part=i + 1, chars=len(part), elapsed_ms=round((self.monotonic() - started) * 1000))
                stage = "history"
                await self.ledger.text_part(meta, cfg, part, accepted_at)
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        except Exception as exc:
            status = "adapter_unconfirmed" if stage == "send" else stage + "_failed"
            self.log.emit("REPLY", stage + "_failed", "WARNING", scope=scope, turn_id=turn_id,
                          part=i + 1, exception=type(exc).__name__)
        finally:
            sent = len(accepted)
            if not status_ack:
                target.info["reply_complete"] = sent == len(parts) and status == "complete"
            self.log.emit("REPLY", "submitted_to_adapter" if sent else "submission_stopped",
                          scope=scope, turn_id=turn_id, planned=len(parts), parts=sent,
                          part_chars=[len(p) for p in parts], status=status,
                          newlines=content.count("\n"), on_newline=on_newline, target=r["split_chars"],
                          truncated=original_chars > r["max_reply_chars"],
                          elapsed_ms=round((self.monotonic() - started) * 1000))
            if status == "interrupted":
                self.log.emit("INTERRUPT", "unsent_cancelled", scope=scope, turn_id=turn_id,
                              sent=sent, remaining=len(parts) - sent)
            if sent and status_ack:
                self.log.emit("WEB", "ack_submitted", scope=scope, turn_id=turn_id, parts=sent)
            if sent and not status_ack:
                await self.ledger.finish_text(meta, state, target, cfg, ordinary, content, accepted, len(parts))
        return bool(accepted)
