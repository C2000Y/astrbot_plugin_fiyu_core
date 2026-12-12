"""Periodic maintenance, learning and external checks run as Engine-owned tasks."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import TYPE_CHECKING

from .clock import app_timezone
from .util import now

if TYPE_CHECKING:
    from .chat_history import ChatHistory
    from .cognition import CognitionService
    from .config import ConfigStore
    from .dota import DotaService
    from .memory import MemoryService
    from .research import ResearchService
    from .stickers import StickerLibrary
    from .store import Store
    from .telemetry import DailyLog


class MaintenanceService:
    def __init__(
        self,
        config: ConfigStore,
        store: Store,
        log: DailyLog,
        history: ChatHistory,
        sticker_library: StickerLibrary,
        is_running: Callable[[], bool],
    ) -> None:
        self.config = config
        self.store = store
        self.log = log
        self.history = history
        self.sticker_library = sticker_library
        self.is_running = is_running
        self.lock = asyncio.Lock()

    async def maintain(self, recycle_sessions: Callable[[dict], None]) -> dict:
        # Manual and scheduled passes cover the same cleanup, including live state.
        if self.lock.locked():
            return {"state": "已经正在维护"}
        async with self.lock:
            cfg = self.config.snapshot()
            changed = await self.store.call("maintenance", cfg)
            await asyncio.to_thread(self.history.cleanup, cfg)
            await asyncio.to_thread(self.sticker_library.cleanup, None if self.config.error else cfg)
            removed = await asyncio.to_thread(self.log.clean_old, cfg["logs"]["retention_days"])
            recycle_sessions(cfg)
            self.log.emit("CORE", "maintenance", logs_removed=removed, **changed)
            return {**changed, "logs_removed": removed}

    async def maintenance_loop(self, maintain: Callable[[], Awaitable[dict]]) -> None:
        last = 0
        while self.is_running():
            if now() - last >= 900:
                try:
                    await maintain()
                    last = now()
                except Exception as exc:
                    self.log.emit(
                        "CORE", "maintenance_failed", "WARNING", exception=type(exc).__name__
                    )
                    # Keep the one-minute retry on the regular 30-second polling clock.
                    last = now() - 840
            await asyncio.sleep(30)

    async def learning_loop(self, memory: MemoryService, cognition: CognitionService) -> None:
        style_at = 0
        embed_at = 0
        profile_at = 0
        while self.is_running():
            try:
                cfg = self.config.snapshot()
                if cfg["access"]["mode"] == "active":
                    await memory.learn_once(cfg)
                    if cfg["learning"]["enabled"] and now() - style_at > 90:
                        style_at = now()
                        await memory.learn_once(cfg, module="style")
                    if now() - embed_at > 90:
                        embed_at = now()
                        await memory.embed_once(cfg)
                    if cfg["memory"].get("profile_auto_enabled") and now() - profile_at > 180:
                        profile_at = now()
                        await cognition.organize_once(cfg)
            except Exception as exc:
                self.log.emit("LEARNING", "loop_error", "WARNING", exception=type(exc).__name__)
            await asyncio.sleep(12)

    async def external_loop(
        self,
        *,
        research: ResearchService,
        get_dota: Callable[[], DotaService],
        balance_due: Callable[[dict], bool],
        web_locked: Callable[[], bool],
        refresh_web: Callable[[dict], asyncio.Task | None],
        foreground_idle: Callable[[], bool],
        start_action: Callable[..., bool],
    ) -> None:
        while self.is_running():
            try:
                cfg = self.config.snapshot()
                dota = cfg["dota"]
                if cfg["access"]["mode"] == "active":
                    settings = cfg["research"]
                    if (
                        settings["enabled"]
                        and settings["daily_topics"]
                        and datetime.now(app_timezone()).hour >= settings["start_hour"]
                        and now() - research.last_check >= 300
                        and not research.lock.locked()
                        and foreground_idle()
                    ):
                        start_action("research_once", automatic=True)
                    await self._schedule_dota(dota, get_dota, start_action)
                    if balance_due(cfg):
                        start_action("balance_check", automatic=True)
                    # Foreground work may have arrived during the Dota check.
                    if (
                        cfg["tools"]["web_enabled"]
                        and cfg["web"]["quota_refresh_minutes"]
                        and not web_locked()
                        and foreground_idle()
                    ):
                        refresh_web(cfg)
            except Exception as exc:
                self.log.emit(
                    "CORE", "external_loop_error", "WARNING", exception=type(exc).__name__
                )
            await asyncio.sleep(45)

    @staticmethod
    async def _schedule_dota(
        cfg: dict, get_dota: Callable[[], DotaService], start_action: Callable[..., bool]
    ) -> None:
        # Preserve lazy construction even when Dota is enabled but no check is due.
        if (
            cfg["enabled"]
            and cfg["auto_sync"]
            and datetime.now(app_timezone()).hour >= cfg["sync_hour"]
            and now() - get_dota().last_sync_attempt > 900
        ):
            get_dota().last_sync_attempt = now()
            if await get_dota().auto_sync_due(cfg):
                start_action("dota_sync", automatic=True)
        if (
            cfg["enabled"]
            and cfg["knowledge_auto_sync"]
            and now() >= get_dota().knowledge.next_attempt
            and not get_dota().knowledge.lock.locked()
        ):
            start_action("dota_knowledge", automatic=True)
        if cfg["enabled"] and cfg["sample_enabled"] and get_dota().public_samples.due():
            start_action("dota_public_collect", automatic=True)
