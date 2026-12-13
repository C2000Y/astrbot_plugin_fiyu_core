"""Statistics snapshot selection, foreground refresh and per-source recovery."""

from __future__ import annotations

import asyncio
import json
import os
import re
from datetime import date, timedelta
from pathlib import Path

import aiohttp

from .dota_aliases import hero_index
from .dota_snapshots import (
    BRACKETS, HERO_LIST_URL, PUBLIC_SEGMENTS, PUBLIC_STATS_URL, SOURCES,
    InvalidStatsFormat, StatsSnapshot, WinRateSnapshot,
)
from .research_sources import HTTPFailure
from .util import atomic_json, clean, day_key, now, parse_time, read_json, stamp

STATS_SYNC_INTERVAL = 900
STATS_MANUAL_INTERVAL = 60
STATS_FAILURES = {
    "timeout", "network_error", "http_error", "invalid_json", "invalid_structure",
    "roster_unavailable", "storage_error", "interrupted", "unknown",
}
SNAP_RE = re.compile(r"^\d{8}\.json$")


async def write_stats_json(path, value):
    # A cancelled task must not release its sync lock while the disk write is active.
    worker = asyncio.create_task(asyncio.to_thread(atomic_json, path, value))
    try:
        await asyncio.shield(worker)
    except asyncio.CancelledError:
        await asyncio.gather(worker, return_exceptions=True)
        raise


def rows_at(payload, key):
    rows = payload.get("result", {}).get("data", {}).get(key)
    if not isinstance(rows, list):
        raise ValueError(f"Valve 缺少 {key} 数据")
    return rows


def external_path(value):
    # AstrBot's Windows file picker can return /C:/... rather than C:/....
    if os.name == "nt" and re.match(r"^/[A-Za-z]:[/\\]", value):
        value = value[1:]
    return Path(value)


class StatsSyncMixin:
    """Operate on DotaService's single set of paths, locks and caches.

    sync_lock serializes manual and automatic refresh. stats_lock protects
    snapshot selection and publication, also used by foreground queries.
    The service supplies _fetch, the shared quota and the catalog fallback.
    """

    def _load_sync_state(self):
        try:
            saved = read_json(self.sync_state_path)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            self.log.emit("DOTA", "sync_state_read_failed", "WARNING")
            return {}
        if not isinstance(saved, dict):
            return {}
        state = {}
        for source in SOURCES:
            entry = saved.get(source)
            if not isinstance(entry, dict):
                continue
            times = {
                key: value for key in ("last_attempt", "last_manual", "retry_after")
                if type(value := entry.get(key)) in (int, float) and 0 <= value <= 253402214399
            }
            kind = entry.get("failure_kind")
            if isinstance(kind, str) and kind in STATS_FAILURES:
                times.update(failure_kind=kind, reason=clean(entry.get("reason"), 160, urls=True))
                failures = entry.get("failures")
                times["failures"] = failures if type(failures) is int and 1 <= failures <= 8 else 1
            success = entry.get("success_date")
            if isinstance(success, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", success):
                times["success_date"] = success
            state[source] = times
        return state

    async def _save_sync_state(self):
        try:
            await write_stats_json(self.sync_state_path, self.sync_state)
        except OSError:
            self.log.emit("DOTA", "sync_state_write_failed", "WARNING")

    def _pending_sources(self, existing, at, *, force=False, manual=False):
        pending = []
        today = day_key(at)
        for source, snapshot in existing.items():
            health = self.sync_state.get(source, {})
            verified_today = snapshot and snapshot.day == today
            if force:
                pending.append(source)
            elif manual:
                last_manual = health.get("last_manual")
                if ((not verified_today or health.get("failure_kind") or
                     isinstance(snapshot, StatsSnapshot) and snapshot.partial)
                    and (last_manual is None or at >= last_manual + STATS_MANUAL_INTERVAL)):
                    pending.append(source)
            elif not verified_today and at >= health.get("retry_after", 0):
                pending.append(source)
        return pending

    async def auto_sync_due(self, cfg):
        if self.sync_lock.locked():
            return False
        return bool(self._pending_sources(await self._existing(cfg), now()))

    def _paths(self, cfg, day=None, source="matchups", complete=False):
        roots = [self.source_dirs[source]]
        if source == "matchups" and not complete:
            roots.append(self.partial_matchup_dir)
        if source == "matchups" and cfg["existing_snapshots_dir"]:
            roots.append(external_path(cfg["existing_snapshots_dir"]))
        paths = []
        for root in roots:
            try:
                if not root.is_dir():
                    continue
                candidates = (
                    [root / (day.replace("-", "") + ".json")]
                    if day
                    else [p for p in root.glob("*.json") if SNAP_RE.fullmatch(p.name)]
                )
                for path in candidates:
                    try:
                        stat = path.stat()
                        if path.is_file() and stat.st_size <= 32 * 1024 * 1024:
                            paths.append((path.name, stat.st_mtime, path))
                    except OSError:
                        continue
            except OSError:
                continue
        return [
            p for _, __, p in sorted(
                paths, key=lambda x: (x[0], x[2].parent != self.partial_matchup_dir, x[1]), reverse=True
            )
        ]

    def _load_stats(self, cfg, day=None, source="matchups", complete=False):
        candidates = self._paths(cfg, day, source, complete)
        if not complete:
            candidates = candidates[: (8 if day is None else 4)]
        best = None
        for path in candidates:
            if best and path.stem != best.day.replace("-", ""):
                break
            try:
                signature = (
                    source,
                    str(path.resolve()),
                    path.stat().st_mtime_ns,
                    path.stat().st_size,
                )
                if signature in self.cached_stats:
                    obj = self.cached_stats[signature]
                else:
                    payload = read_json(path)
                    obj = self._validate_snapshot(source, payload)
                    if path.stem != obj.day.replace("-", "") or obj.day > day_key():
                        continue
                    self.cached_stats[signature] = obj
                    while len(self.cached_stats) > 15:
                        self.cached_stats.pop(next(iter(self.cached_stats)))
                if source != "matchups" or not obj.partial:
                    return obj
                if not complete and (not best or obj.integrity()["valid_pairs"] > best.integrity()["valid_pairs"]):
                    best = obj
            except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
                continue
        return best

    def _validate_snapshot(self, source, payload):
        if source == "matchups":
            return StatsSnapshot(payload, self.aliases["heroes"])
        return WinRateSnapshot(payload, self.aliases["heroes"], source=source)

    async def latest(self, cfg, day=None, source="matchups"):
        async with self.stats_lock:
            return await asyncio.to_thread(self._load_stats, cfg, day, source)

    async def _foreground_public(self, cfg, turn_cache):
        """Refresh only heroStats through the existing quota/cache gate.

        Reuse the validated result (including a fallback) across a chat
        turn, not the last daily snapshot as the default source.
        """
        if turn_cache is not None and "public" in turn_cache:
            self.log.emit("DOTA", "foreground_stats_reused", "DEBUG", source="public")
            return turn_cache["public"]
        prior = await self.latest(cfg, source="public")
        try:
            data = await self._fetch(PUBLIC_STATS_URL, cfg)
            # Reuse a validated roster; no unrelated Valve calls or sampling.
            existing = {"public": prior}
            if prior is None or prior.raw.get("roster_source") == PUBLIC_STATS_URL:
                existing["matchups"] = await self.latest(cfg)
            heroes, roster_source = await asyncio.to_thread(self._choose_roster, None, existing, {"public": data})
            # If the verified roster is older than a newly added hero, accept
            # only an API superset (never a partial response with missing IDs).
            if isinstance(data,list):
                ids = {h["id"] for h in heroes}
                api_ids = {r.get("id") for r in data if isinstance(r,dict) and type(r.get("id")) is int}
                if ids < api_ids:
                    additions = [{"id":r["id"],"name":r["name"],"name_loc":r["localized_name"],
                                  "name_english_loc":r["localized_name"]}
                                 for r in data if isinstance(r,dict) and type(r.get("id")) is int and r["id"] not in ids]
                    heroes, roster_source = [*heroes,*additions], PUBLIC_STATS_URL
            cached = self.quota.cache.get(PUBLIC_STATS_URL)
            observed = stamp(cached[0]-30 if cached and cached[1] is data else now())
            validated = await asyncio.to_thread(self._new_snapshot, "public", data, heroes, roster_source, observed[:10], observed)
            # Preserve daily history, never replace newer data with an older
            # cached response arriving late.
            async with self.stats_lock:
                latest = await asyncio.to_thread(self._load_stats, cfg, validated.day, "public")
                if latest is None or (parse_time(latest.raw.get("observed_at_china", latest.day)) or 0) <= (parse_time(observed) or 0):
                    try:
                        await write_stats_json(self.source_dirs["public"] / (validated.day.replace("-", "") + ".json"), validated.raw)
                    except OSError:
                        self.log.emit("DOTA", "foreground_stats_storage_failed", "WARNING", source="public")
            result = (validated, "online", "")
            self.log.emit("DOTA", "foreground_stats_ok", source="public", heroes=len(validated.index.by_id))
        except Exception as error:
            stage = "fetch" if isinstance(error, (HTTPFailure, aiohttp.ClientError, OSError, TimeoutError)) else "validation"
            kind, reason, _ = self._sync_failure(error, stage)
            fallback = await self.latest(cfg, source="public") or prior
            result = (fallback, "snapshot_fallback", kind)
            self.log.emit("DOTA", "foreground_stats_fallback", source="public", status=kind, reason=reason)
        if turn_cache is not None:
            turn_cache["public"] = result
        return result

    async def _existing(self, cfg):
        def load():
            snapshots = {source: self._load_stats(cfg, source=source) for source in SOURCES}
            matchup = snapshots["matchups"]
            complete = self._load_stats(cfg, complete=True) if not matchup or matchup.partial else matchup
            self.last_complete_matchup_date = complete.day if complete else None
            return snapshots

        async with self.stats_lock:
            return await asyncio.to_thread(load)

    def _source_state(self, source, snapshot, state=None):
        health = self.sync_state.get(source, {})
        failure_kind = health.get("failure_kind")
        if not state:
            if failure_kind:
                state = "同步失败，保留旧数据" if snapshot else "同步失败，无已校验数据"
            else:
                state = "已读取快照" if snapshot else "无已校验数据"
        info = {
            "state": state,
            "date": snapshot.day if snapshot else None,
            "success_date": snapshot.day if snapshot else health.get("success_date"),
        }
        if snapshot:
            info.update(heroes=len(snapshot.index.by_id), stale=snapshot.day != day_key())
            if isinstance(snapshot, StatsSnapshot):
                info.update(**snapshot.integrity(), last_complete_date=self.last_complete_matchup_date)
                if snapshot.partial and state != "同步中":
                    if snapshot.day == day_key():
                        info["state"] = "今日已同步，部分配对缺失"
                    elif not failure_kind:
                        info["state"] = "已读取快照，部分配对缺失"
            if isinstance(snapshot, WinRateSnapshot):
                info["partitions"] = len(snapshot.groups)
                if snapshot.source == "public":
                    info["available_brackets"] = [i for i in BRACKETS if str(i) in snapshot.groups]
                    info["weighted_win_rate_pct"] = snapshot.quality["pub"]["weighted_win_rate_pct"]
        if health.get("last_attempt"):
            info["last_attempt"] = stamp(health["last_attempt"])
        if failure_kind:
            info.update(failure_kind=failure_kind, reason=health.get("reason", ""))
        at = now()
        retry_after = health.get("retry_after", 0)
        if retry_after > at:
            info["next_attempt"] = stamp(retry_after)
        if "last_manual" in health and health["last_manual"] + STATS_MANUAL_INTERVAL > at:
            info["next_manual_attempt"] = stamp(health["last_manual"] + STATS_MANUAL_INTERVAL)
        return info

    @staticmethod
    def _sync_overview(states, updated=()):
        if any(s.get("failure_kind") for s in states.values()):
            available = any(s["date"] and not s.get("failure_kind") for s in states.values())
            return "部分同步成功" if updated or available else "同步失败"
        if any(s.get("partial") for s in states.values()):
            return "部分配对缺失"
        if updated:
            return "同步成功"
        if all(s["date"] == day_key() for s in states.values()):
            return "今日快照已存在"
        return "已读取快照" if any(s["date"] for s in states.values()) else "未同步"

    async def status(self, cfg):
        # The management page can still be opened during a slow refresh.
        if self.sync_lock.locked():
            return self.last_status
        existing = await self._existing(cfg)
        if self.sync_lock.locked():
            return self.last_status
        states = {k: self._source_state(k, s) for k, s in existing.items()}
        return {"state": self._sync_overview(states), "sources": states}

    def _choose_roster(self, roster_data, existing, fetched):
        try:
            heroes = rows_at(roster_data, "heroes")
            hero_index(heroes, self.aliases["heroes"])
            return heroes, HERO_LIST_URL
        except (ValueError, TypeError, KeyError, AttributeError):
            pass
        # Keep independent sources usable when the Valve roster endpoint is down.
        # Prefer a previously verified Valve roster, then OpenDota's own roster.
        candidates = sorted(
            (s for s in existing.values() if s),
            key=lambda s: (s.raw.get("roster_source") != PUBLIC_STATS_URL, s.day),
            reverse=True,
        )
        for s in candidates:
            if s.raw.get("roster_source") != PUBLIC_STATS_URL:
                return s.raw["heroes"], s.raw.get("roster_source", HERO_LIST_URL)
        try:
            catalog = self.catalog_cache or read_json(self.catalog_path)
            heroes = catalog["heroes"]
            hero_index(heroes, self.aliases["heroes"])
            return heroes, HERO_LIST_URL
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            pass
        public = fetched.get("public")
        if isinstance(public, list):
            try:
                heroes = [
                    {
                        "id": r["id"], "name": r["name"],
                        "name_loc": r["localized_name"],
                        "name_english_loc": r["localized_name"],
                    }
                    for r in public
                ]
                hero_index(heroes, self.aliases["heroes"])
                return heroes, PUBLIC_STATS_URL
            except (ValueError, KeyError, TypeError, AttributeError):
                pass
        if candidates:
            return candidates[0].raw["heroes"], PUBLIC_STATS_URL
        raise ValueError("没有可用于校验统计的完整英雄名单")

    def _new_snapshot(self, source, data, heroes, roster_source, day, observed):
        payload = {
            "schema": 1,
            "source": SOURCES[source],
            "observed_date": day,
            "observed_at_china": observed,
            "heroes": heroes,
            "roster_source": roster_source,
        }
        if source == "matchups":
            payload["ranked_hero_data"] = data.get("ranked_hero_data")
        elif source == "weekly":
            payload["hero_stats"] = data.get("heroes")
        else:
            if not isinstance(data, list):
                raise ValueError("OpenDota 必须返回英雄数组")
            keys = {
                "id", "name",
                *(f"{segment}_{field}" for segment in PUBLIC_SEGMENTS for field in ("pick", "win")),
            }
            # No need to persist unrelated hero attributes or duplicate trend arrays.
            payload["hero_stats"] = [{k: v for k, v in r.items() if k in keys} for r in data]
        snapshot = self._validate_snapshot(source, payload)
        if isinstance(snapshot, StatsSnapshot):
            payload["matchup_quality"] = {
                **snapshot.integrity(), "ranks": snapshot.coverage, "unknown_pairs": snapshot.unknown_pairs,
            }
        return snapshot

    @staticmethod
    def _sync_failure(error, stage):
        if stage == "roster":
            return "roster_unavailable", "没有可用于校验统计的完整英雄名单", True
        if stage == "storage":
            return "storage_error", "写入快照失败", False
        if isinstance(error, InvalidStatsFormat):
            return "invalid_structure", str(error), True
        if stage == "validation":
            # Validator messages are generated locally, without response fields.
            reason = clean(str(error), 160, urls=True) if isinstance(error, ValueError) else "统计结构或记录不完整"
            return "invalid_structure", reason, True
        if isinstance(error, HTTPFailure):
            transient = error.status in (408, 429) or 500 <= error.status <= 599
            return "http_error", f"统计接口 HTTP {error.status}", not transient
        if isinstance(error, (json.JSONDecodeError, UnicodeError)):
            return "invalid_json", "统计接口返回无效 JSON", True
        if isinstance(error, (asyncio.TimeoutError, TimeoutError)):
            return "timeout", "统计接口请求超时", False
        if isinstance(error, (aiohttp.ClientError, OSError)):
            return "network_error", "统计接口连接或传输失败", False
        return "unknown", "统计接口请求失败", False

    def _mark_sync_failed(self, source, kind, reason, structural):
        health = self.sync_state[source]
        failures = min(8, health.get("failures", 0) + 1) if health.get("failure_kind") == kind else 1
        base, limit = (4 * 3600, 24 * 3600) if structural else (STATS_SYNC_INTERVAL, 2 * 3600)
        health.update(failure_kind=kind, reason=reason, failures=failures,
                      retry_after=now() + min(limit, base * 2 ** (failures - 1)))

    async def sync(self, cfg, force=False, *, manual=False):
        async with self.sync_lock:
            started = self.last_sync_attempt = now()
            today = day_key(started)
            existing = await self._existing(cfg)
            pending = self._pending_sources(existing, started, force=force, manual=manual)
            for source in pending:
                health = self.sync_state.setdefault(source, {})
                health["last_attempt"] = started
                # Record a short hold before starting network I/O, in case the process stops.
                health["retry_after"] = max(health.get("retry_after", 0), started + STATS_SYNC_INTERVAL)
                if manual:
                    health["last_manual"] = started
            states = {
                k: self._source_state(k, s, "同步中" if k in pending else
                                      "今日快照已存在" if s and s.day == today and
                                      not self.sync_state.get(k, {}).get("failure_kind") else None)
                for k, s in existing.items()
            }
            if not pending:
                self.last_status = {"state": self._sync_overview(states), "sources": states}
                return self.last_status
            self.last_status = {"state": "同步中", "sources": states}
            updated = []
            remaining = set(pending)
            try:
                await self._save_sync_state()
                results = await asyncio.gather(
                    self._fetch(HERO_LIST_URL, cfg),
                    *(self._fetch(SOURCES[k], cfg) for k in pending),
                    return_exceptions=True,
                )
                fetched = dict(zip(pending, results[1:]))
                roster_error = None
                try:
                    heroes, roster_source = await asyncio.to_thread(
                        self._choose_roster, results[0], existing, fetched
                    )
                except ValueError as e:
                    roster_error = e
                observed = stamp()
                observed_day = observed[:10]
                for source in pending:
                    stage = "fetch"
                    try:
                        data = fetched[source]
                        if isinstance(data, BaseException):
                            raise data
                        stage = "roster"
                        if roster_error:
                            raise roster_error
                        stage = "validation"
                        validated = await asyncio.to_thread(
                            self._new_snapshot, source, data, heroes, roster_source, observed_day, observed
                        )
                        stage = "storage"
                        # Only a validated payload replaces this source's snapshot.
                        async with self.stats_lock:
                            partial = isinstance(validated, StatsSnapshot) and validated.partial
                            directory = self.partial_matchup_dir if partial else self.source_dirs[source]
                            await write_stats_json(
                                directory / (validated.day.replace("-", "") + ".json"),
                                validated.raw,
                            )
                            for key in list(self.cached_stats):
                                if key[0] == source:
                                    self.cached_stats.pop(key)
                    except Exception as e:
                        kind, reason, structural = self._sync_failure(e, stage)
                        self._mark_sync_failed(source, kind, reason, structural)
                        states[source] = self._source_state(source, existing[source])
                        self.log.emit(
                            "DOTA", "sync_failed", "WARNING", task=source, status=kind,
                            reason=reason, exception=type(e).__name__,
                            retry_after=int(self.sync_state[source]["retry_after"]),
                        )
                    else:
                        health = self.sync_state[source]
                        for key in ("failure_kind", "reason", "retry_after", "failures"):
                            health.pop(key, None)
                        health["success_date"] = validated.day
                        previous = existing[source]
                        if source == "matchups" and not partial:
                            self.last_complete_matchup_date = validated.day
                        if partial and previous and previous.day == validated.day and not previous.partial:
                            states[source] = self._source_state(source, previous, "今日快照已存在")
                        else:
                            states[source] = self._source_state(source, validated, "同步成功")
                        updated.append(source)
                        self.log.emit("DOTA", "sync_partial" if partial else "sync_ok",
                                      task=source, heroes=len(validated.index.by_id))
                    remaining.discard(source)
            except asyncio.CancelledError:
                for source in remaining:
                    health = self.sync_state[source]
                    if not health.get("failure_kind"):
                        health.update(failure_kind="interrupted", reason="统计同步中断", failures=1)
                    states[source] = self._source_state(source, existing[source])
                raise
            finally:
                self.last_status = {"state": self._sync_overview(states, updated), "sources": states}
                await self._save_sync_state()
            if updated:
                try:
                    await asyncio.to_thread(self._prune, cfg, updated)
                except OSError:
                    self.log.emit("DOTA", "snapshot_cleanup_failed", "WARNING")
            return self.last_status

    def _prune(self, cfg, sources):
        cutoff = (
            date.fromisoformat(day_key())
            - timedelta(days=cfg["snapshot_retention_days"] - 1)
        ).strftime("%Y%m%d")
        # A successful refresh of another source must not delete the only
        # usable fallback snapshot of a source that is still failing.
        directories = [self.source_dirs[source] for source in sources if source != "matchups"]
        if "matchups" in sources:
            directories.append(self.partial_matchup_dir)
            if not self.last_status["sources"]["matchups"].get("partial"):
                # A same-day full snapshot may have been retained from before
                # the refresh. Prune older complete data only with full data available.
                directories.append(self.snap_dir)
        for directory in directories:
            for p in directory.iterdir():
                if (
                    SNAP_RE.fullmatch(p.name)
                    and p.stem < cutoff
                    and p.is_file()
                    and not p.is_symlink()
                ):
                    p.unlink(missing_ok=True)
