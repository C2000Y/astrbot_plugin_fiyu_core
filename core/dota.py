"""Dota service composition, HTTP access and tool-facing queries."""

from __future__ import annotations

import asyncio
import json
import re
from datetime import date, timedelta
from pathlib import Path

import aiohttp

from .dota_details import (PATCH, ATTRIBUTES, NUM_FIELDS, ability_type, filter_mechanic,
                           hero_result, named_abilities, render_numbers, specials_of,
                           talents_of, with_english_names)
from .dota_knowledge import (KnowledgeStore, api_rows, latest_patch, patch_key,
                             patch_history, validate_detail, validate_roster)
from .dota_matches import DotaMatches, PATCHES, TEAMS
from .dota_public import PublicSamples, PUBLIC_MATCHES
from .opendota_quota import OpenDotaQuota
from .research_sources import HTTPFailure, PRO_LIST
from .util import (
    atomic_json,
    bounded_io,
    clean,
    day_key,
    dump,
    entity_key,
    html_text,
    now,
    parse_time,
    read_json,
    stamp,
)

# Preserve the core.dota import surface used by tools, fixtures and older callers.
from .dota_aliases import ALIAS_FILE, AliasIndex, hero_index, key_of, require_int
from .dota_snapshots import (
    BASE, BRACKETS, HERO_LIST_URL, MAX_BALANCE_ERROR_PP, PUBLIC_SEGMENTS,
    PUBLIC_STATS_URL, SOURCES, STATS_URL, WEEKLY_STATS_URL,
    InvalidStatsFormat, StatsSnapshot, WinRateSnapshot, check_balance, fraction,
    indexed_rows, snapshot_header,
)
from .dota_sync import (
    SNAP_RE, STATS_FAILURES, STATS_MANUAL_INTERVAL, STATS_SYNC_INTERVAL,
    StatsSyncMixin, external_path, rows_at, write_stats_json,
)


def fit_stats_payload(data, maximum):
    # All numeric fields are validated public statistics, not text containing
    # personal IDs. Scrub string values only and truncate whole records, never
    # change a count or slice through a decimal/JSON object.
    def scrub(value):
        if isinstance(value, str):
            return clean(value, 500, urls=True)
        if isinstance(value, dict):
            return {key: scrub(item) for key, item in value.items()}
        if isinstance(value, list):
            return [scrub(item) for item in value]
        return value

    out = scrub(data)
    if len(dump(out)) <= maximum:
        return out
    out["truncated"] = True
    # Keep both sides of a trend query useful when the character budget is tight.
    if isinstance(out.get("rising"), list) and isinstance(out.get("falling"), list):
        while len(dump(out)) > maximum:
            candidates = [k for k in ("rising", "falling") if len(out[k]) > 1]
            if not candidates:
                break
            out[max(candidates, key=lambda k: len(out[k]))].pop()
    for key in ("series", "ranking", "rows", "hero_rows", "candidates"):
        rows = out.get(key)
        if isinstance(rows, list):
            while len(rows) > 1 and len(dump(out)) > maximum:
                if key=="rows" and all(isinstance(r,dict) and "phase" in r for r in rows):
                    counts={phase:sum(r["phase"]==phase for r in rows) for phase in {r["phase"] for r in rows}}
                    phase=max(counts,key=counts.get)
                    if counts[phase]>1:
                        rows.pop(max(i for i,r in enumerate(rows) if r["phase"]==phase))
                        continue
                rows.pop()
            if key == "rows" and "purchase_count" in out and "offset" in out:
                next_offset = out["offset"] + len(rows)
                out["next_offset"] = next_offset if next_offset < out["purchase_count"] else None
    if len(dump(out)) > maximum and "matchup" in out:
        out["matchup"] = {"error": "字符预算不足，请单独查询对抗统计"}
    if len(dump(out)) <= maximum:
        return out
    return {
        "source": out.get("source"),
        "snapshot_date": out.get("snapshot_date"),
        "error": "统计结果的完整记录和口径说明超过字符预算，请缩小查询范围或提高 tool_result_chars。",
    }


class DotaService(StatsSyncMixin):
    def __init__(self, root: Path, config, log):
        self.root = root
        self.config = config
        self.log = log
        self.snap_dir = root / "snapshots"
        self.partial_matchup_dir = root / "partial_matchups"
        self.last_complete_matchup_date = None
        self.source_dirs = {
            "matchups": self.snap_dir,
            "public": root / "public_stats",
            "weekly": root / "weekly_stats",
        }
        self.detail_dir = root / "detail"
        self.catalog_path = root / "catalog.json"
        for directory in self.source_dirs.values():
            directory.mkdir(parents=True, exist_ok=True)
        self.partial_matchup_dir.mkdir(parents=True, exist_ok=True)
        self.detail_dir.mkdir(parents=True, exist_ok=True)
        self.aliases = read_json(ALIAS_FILE)
        self.stats_lock = asyncio.Lock()
        self.sync_lock = asyncio.Lock()
        self.catalog_lock = asyncio.Lock()
        self.detail_lock = asyncio.Lock()
        self.cached_stats = {}
        self.catalog_cache = None
        self.md_cache = None
        self.catalog_retry_after = 0
        self.detail_retry = {}
        self.last_status = {"state": "未同步", "sources": {}}
        self.last_sync_attempt = 0
        self.sync_state_path = root / "stats_sync_state.json"
        self.sync_state = self._load_sync_state()
        self.knowledge = KnowledgeStore(self, root / "knowledge", log)
        self.matches = DotaMatches(root, lambda url, cfg: self._fetch(url, cfg), log)
        self.quota = OpenDotaQuota(root,self.log)
        self.public_samples = PublicSamples(root, lambda url,cfg:self._fetch(url,cfg), log)

    async def _fetch(self, url, cfg):
        if url.startswith("https://api.opendota.com/api/"):
            return await self.quota.fetch(url, cfg, lambda:self._request(url,cfg))
        return await self._request(url,cfg)

    async def _request(self, url, cfg):
        # Only fixed Valve/OpenDota endpoints, never a model-supplied URL or credential.
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=cfg["network_timeout"])
        ) as client:
            async with client.get(
                url,
                allow_redirects=False,
                headers={"User-Agent": "FiyuCore/0.1 (Dota data reader)"},
            ) as response:
                if url.startswith("https://api.opendota.com/api/"):
                    await bounded_io(self.quota.observe, response.status, dict(getattr(response, "headers", {})))
                if response.status != 200:
                    raise HTTPFailure(response.status)
                data = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    data.extend(chunk)
                    if len(data) > 32 * 1024 * 1024:
                        raise InvalidStatsFormat("接口数据过大")
                result = json.loads(data)
                list_endpoint = url.split("?",1)[0] in (PUBLIC_STATS_URL, PRO_LIST, PATCHES, PUBLIC_MATCHES,TEAMS) or bool(re.fullmatch(
                    r"https://api\.opendota\.com/api/(?:heroes/[1-9]\d{0,3}|teams/[1-9]\d{0,10})/matches", url
                ))
                if not isinstance(result, list if list_endpoint else dict):
                    raise InvalidStatsFormat("统计接口 JSON 根节点类型错误")
                return result

    async def stats(
        self,
        cfg,
        action,
        *,
        hero="",
        other="",
        rank=None,
        bracket=None,
        rank_chunk=None,
        week=None,
        previous_week=None,
        include_matchup=False,
        matchup_rank=None,
        limit=10,
        order="desc",
        mode="counters",
        days=None,
        observed_date="",
        previous_date="",
        sort_by="",
        heroes=None,
        min_picks=0,
        min_win_rate=0,
        max_win_rate=100,
        min_abs_change=0,
        foreground=False,
        turn_cache=None,
    ):
        limit = max(1, min(30, int(limit)))
        if order not in ("desc", "asc", "both") or order == "both" and action != "trends":
            return {"error": "order 必须为 desc 或 asc；趋势另支持 both"}
        if observed_date:
            try:
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", observed_date):
                    raise ValueError("日期格式错误")
                observed_date = date.fromisoformat(observed_date).isoformat()
            except ValueError:
                return {"error": "日期必须为 YYYY-MM-DD"}
        if action == "matchups":
            if bracket is not None or rank_chunk is not None or week is not None:
                return {"error": "对抗数据使用独立 Valve rank=0..6；不能自动映射 OpenDota 段位或周统计分组。"}
            return await self._matchups(cfg, hero, other, rank, mode, limit, observed_date)
        # `rank` used to be a raw Valve index in these internal tools. Preserve
        # explicitly supplied legacy arguments, but never apply default_rank to
        # ordinary hero win rates. The new tools expose rank_chunk separately.
        if rank is not None:
            if rank_chunk is not None and rank_chunk != rank:
                return {"error": "rank 与 rank_chunk 冲突"}
            rank_chunk = rank
        if bracket is not None and (type(bracket) is not int or bracket not in BRACKETS):
            return {"error": "OpenDota bracket 必须为 1..8"}
        if rank_chunk is not None and (type(rank_chunk) is not int or rank_chunk not in range(7)):
            return {"error": "Valve rank_chunk 必须为 0..6"}
        if bracket is not None and rank_chunk is not None:
            return {"error": "只能选择一种统计口径：OpenDota bracket 或 Valve rank_chunk"}
        if rank_chunk is None and (week is not None or previous_week is not None):
            return {"error": "week 和 previous_week 仅用于指定 Valve rank_chunk 的周统计"}
        if week is not None and (type(week) is not int or not 1 <= week <= 8):
            return {"error": "Valve week 必须为 1..8"}
        if rank_chunk is None:
            source = "public"
            key = str(bracket) if bracket is not None else "pub"
        else:
            source = "weekly"
            key = (rank_chunk, week if week is not None else 1)
        query_meta = {}
        if foreground and source == "public" and not observed_date:
            s, query_source, failure = await self._foreground_public(cfg, turn_cache)
            query_meta = {"query_source": query_source, "query_note":
                "本轮在线刷新（可能复用30秒内已获取的响应）；仍为滚动统计。" if query_source == "online" else
                "在线刷新未成功，使用最近已校验快照；注意抓取日期。"}
            if failure:
                query_meta["refresh_error"] = failure
        else:
            s = await self.latest(cfg, observed_date or None, source)
        if not s:
            reply = {
                "source": SOURCES[source],
                **query_meta,
                "error": "无该来源的已校验统计快照。请在管理页同步 Dota 统计。旧 Valve 对抗快照不是英雄总体胜率。",
            }
            if observed_date:
                reply["requested_snapshot_date"] = observed_date
            if action == "compare" and (include_matchup or matchup_rank is not None):
                reply["matchup"] = await self._matchups(cfg, hero, other, matchup_rank, mode, limit, observed_date)
            return reply
        meta = {**s.meta(key), **query_meta}
        if key not in s.groups:
            if source == "weekly":
                meta["available_weeks"] = sorted(w for r, w in s.groups if r == rank_chunk)
            else:
                meta["available_brackets"] = [i for i in BRACKETS if str(i) in s.groups]
            reply = {**meta, "error": "所选统计口径无有效样本，不是 0% 胜率。不能自动换成其他段位或数据来源。"}
            if action == "compare" and (include_matchup or matchup_rank is not None):
                reply["matchup"] = await self._matchups(cfg, hero, other, matchup_rank, mode, limit, observed_date)
            return reply
        if action == "ranking":
            from .dota_query import ranking
            return {**meta, **ranking(s, key, order, limit, sort_by=sort_by or "win_rate",
                heroes=heroes, min_picks=min_picks, min_win_rate=min_win_rate, max_win_rate=max_win_rate)}
        if action == "trends":
            if source == "weekly":
                if days is not None or previous_date:
                    return {**meta, "error": "Valve 周统计请用 week/previous_week 原始周索引，不传 days。"}
                previous_week = key[1] + 1 if previous_week is None else previous_week
                if type(previous_week) is not int or not 1 <= previous_week <= 8 or previous_week == key[1]:
                    return {**meta, "error": "previous_week 需为 1..8 且不同于 week"}
                previous_key = (rank_chunk, previous_week)
                old = s
                comparison = {
                    "previous_week": previous_week,
                    "comparison_note": "同一抓取快照的两个原始周索引之差；变化单位见 metric_unit。具体日期范围及版本未核实。",
                }
            else:
                if previous_date:
                    if days is not None:
                        return {**meta, "error": "previous_date 与 days 二选一"}
                    try:
                        before = date.fromisoformat(previous_date)
                        if before.isoformat() != previous_date or before >= date.fromisoformat(s.day):
                            raise ValueError
                        past = before.isoformat()
                    except (TypeError, ValueError):
                        return {**meta, "error": "previous_date 应为早于当前快照的 YYYY-MM-DD"}
                else:
                    days = 7 if days is None else days
                    if type(days) is not int or not 1 <= days <= 180:
                        return {**meta, "error": "历史间隔需为 1..180 天"}
                    past = (date.fromisoformat(s.day) - timedelta(days=days)).isoformat()
                old = await self.latest(cfg, past, source)
                previous_key = key
                comparison = {
                    "previous_date": past,
                    "comparison_note": "同一来源、同一口径的两个日快照之差，单位见 metric_unit。不是该时间段实际比赛统计；可能跨版本。",
                }
            if not old or previous_key not in old.groups:
                return {**meta, **comparison, "error": "缺少同口径的历史样本，不能比较；不拿旧对抗数据补充。"}
            result = self._compare_periods(s, key, old, previous_key, hero, limit, order,
                sort_by=sort_by or "win_rate_change", heroes=heroes, min_picks=min_picks,
                min_win_rate=min_win_rate, max_win_rate=max_win_rate, min_abs_change=min_abs_change)
            if source == "weekly" and hero and "error" not in result:
                a, _ = s.index.resolve(hero)
                result["series"] = []
                for w in range(1, 9):
                    row = s.row(a["id"], (rank_chunk, w))
                    result["series"].append({
                        "week": w,
                        **{k: v for k, v in row.items() if k not in ("id", "name", "english")},
                    })
            return {**meta, **comparison, "previous_quality": old.quality[previous_key], **result}
        a, err = s.index.resolve(hero)
        if err:
            return err
        aid = a["id"]
        if action == "hero":
            return {**meta, "hero": s.row(aid, key)}
        if action == "compare":
            b, err = s.index.resolve(other)
            if err:
                return err
            ar, br = s.rate(aid, key), s.rate(b["id"], key)
            result = {
                **meta,
                "first": s.row(aid, key),
                "second": s.row(b["id"], key),
                "difference_percentage_points": round((ar - br) * 100, 2) if ar is not None and br is not None else None,
            }
            if include_matchup or matchup_rank is not None:
                # Provenance stays nested; own win rates and conditional pair
                # statistics may represent different samples or rank groups.
                result["matchup"] = await self._matchups(cfg, hero, other, matchup_rank, mode, limit, observed_date)
            return result
        return {"error": "未知统计操作"}

    @staticmethod
    def _compare_periods(s, key, old, previous_key, hero, limit, order, **options):
        from .dota_query import compare
        return compare(s, key, old, previous_key, hero, limit, order, **options)

    async def _matchups(self, cfg, hero, other, rank, mode, limit, observed_date):
        rank = cfg["default_rank"] if rank is None else rank
        if type(rank) is not int or rank not in range(7):
            return {"error": "Valve 对抗 rank 必须为 0..6"}
        if mode not in ("counters", "favored", "allies"):
            return {"error": "无效对抗排序方式"}
        s = await self.latest(cfg, observed_date or None, "matchups")
        if not s:
            return {"source": STATS_URL, "error": "无已校验的对抗快照。请同步或配置旧对抗快照目录。"}
        if rank not in s.ranks:
            return {"source": STATS_URL, "error": "该对抗 rank 无数据"}
        meta = s.meta(rank, cfg["rank_labels"])
        a, err = s.index.resolve(hero)
        if err:
            return {**meta, **err}
        aid = a["id"]
        if other:
            b, err = s.index.resolve(other)
            if err:
                return {**meta, **err}
            enemy, ally = s.pair(aid, b["id"], rank)
            return {
                **meta,
                "first": s.index.label(aid),
                "second": s.index.label(b["id"]),
                "first_vs_second_pct": enemy,
                "same_team_pct": ally,
                "pair_status": "partial" if enemy is None or ally is None else "complete",
                **({"data_note": "本快照、该 rank 的缺失指标无数据。可明确指定旧抓取日另查。"}
                   if enemy is None or ally is None else {}),
            }
        return {
            **meta,
            "hero": s.index.label(aid),
            "mode": mode,
            "rows": s.related(aid, rank, mode, limit),
            "hero_coverage": s.hero_coverage[rank][aid],
            "available_pairs": s.hero_coverage[rank][aid][
                "valid_ally_pairs" if mode == "allies" else "valid_enemy_pairs"
            ],
            "metric_explanation": "counters 按对阵胜率由低到高；favored 由高到低；allies 按同队胜率由高到低。",
        }

    async def match_hero(self, cfg, name):
        current = await self.latest(cfg, source="public") or await self.latest(cfg)
        if current:
            return current.index.resolve(name)
        catalog = await self.catalog(cfg)
        if not catalog or not catalog.get("heroes"):
            return None, {"error": "没有已校验的英雄名单，无法核对英雄"}
        return AliasIndex(catalog["heroes"], self.aliases["heroes"]).resolve(name)

    async def pro_matches(self, cfg, *, hero="", **options):
        if hero:
            row, error = await self.match_hero(cfg, hero)
            if error:
                return error
            options["hero_id"] = row["id"]
        # Prefer a locally validated localized roster; the visible BP needs
        # no extra OpenDota request just to resolve names.
        current=await self.latest(cfg,source="public") or await self.latest(cfg)
        index=current.index if current else None
        if index is None:
            catalog=self.catalog_cache
            if not catalog and self.catalog_path.is_file():
                try:
                    catalog=await asyncio.to_thread(read_json,self.catalog_path)
                except (OSError,ValueError):
                    catalog=None
            if isinstance(catalog,dict) and catalog.get("heroes"):
                index=AliasIndex(catalog["heroes"],self.aliases["heroes"])
        return await self.matches.pro(cfg, index=index, **options)

    async def item_builds(self, cfg, hero, **options):
        row, error = await self.match_hero(cfg, hero)
        if error:
            return error
        return await self.matches.item_builds(cfg, {
            "id": row["id"], "name": row["display"], "english": row["english"],
        }, item_aliases=self.aliases["items"], **options)

    async def public_lane_stats(self, cfg, *, hero="", **options):
        current = await self.latest(cfg, source="public") or await self.latest(cfg)
        if current:
            index = current.index
        else:
            catalog = await self.catalog(cfg)
            if not catalog or not catalog.get("heroes"):
                return {"error":"没有已校验的英雄名单"}
            index = AliasIndex(catalog["heroes"], self.aliases["heroes"])
        if hero:
            row, error = index.resolve(hero)
            if error:
                return error
            options["hero_id"] = row["id"]
        catalog=await asyncio.to_thread(self.matches.cached_item_catalog) if options.get("items") else {}
        result = self.public_samples.query(cfg,index,item_catalog={r["key"]:r for r in catalog.values()},
                                         item_aliases=self.aliases["items"],**options)
        if type(result.get("patch_id")) is int:
            name = self.matches.cached_patch_name(result["patch_id"])
            if name:
                result["patch"] = name
        return result

    async def catalog(self, cfg):
        async with self.catalog_lock:
            current = self.catalog_cache
            if not current and self.catalog_path.is_file():
                try:
                    current = await asyncio.to_thread(read_json, self.catalog_path)
                except Exception:
                    current = None
                self.catalog_cache = current
            today = day_key()
            current = dict(current) if isinstance(current, dict) else {}
            if current.get("date"):
                for k in ("patch", "heroes", "items"):
                    if current.get(k):
                        current.setdefault(k + "_date", current["date"])
            if all(
                current.get(k + "_date", current.get("date")) == today
                and current.get(k)
                for k in ("patch", "heroes", "items")
            ) and now()-current.get("patch_checked_at",0) < 3600 and (
                not self.knowledge.checked_patch or current.get("patch")==self.knowledge.checked_patch
            ) and all(current.get(k+"_patch")==current.get("patch") for k in ("heroes","items")):
                return current
            if now() < self.catalog_retry_after:
                return current or None
            p, heroes, items = await asyncio.gather(
                self._fetch(BASE + "patchnoteslist?language=english", cfg),
                self._fetch(BASE + "herolist?language=schinese", cfg),
                self._fetch(BASE + "itemlist?language=schinese", cfg),
                return_exceptions=True,
            )
            fresh = 0
            patch = ""
            if isinstance(p, dict):
                try:
                    patch = latest_patch(p)
                    current.update(patch=patch, patch_date=today, patch_checked_at=now())
                    self.knowledge.checked_patch = patch
                    self.knowledge.checked_at = current["patch_checked_at"]
                    fresh += 1
                except (ValueError, KeyError, TypeError):
                    pass
            for k, payload, element, minimum in (
                ("heroes", heroes, "heroes", 100),
                ("items", items, "itemabilities", 200),
            ):
                if not isinstance(payload, dict):
                    continue
                try:
                    rows = validate_roster(api_rows(payload, element), "hero" if k=="heroes" else "item")
                    current[k] = rows
                    current[k + "_date"] = today
                    current[k + "_patch"] = patch
                    fresh += 1
                except (ValueError, KeyError, TypeError):
                    pass
            if fresh:
                # Each roster and the patch have their own observation date: partial refreshes are not mislabeled as current.
                current.pop("date", None)
                current.setdefault("patch", "unknown")
                self.catalog_cache = current
                try:
                    await asyncio.to_thread(atomic_json, self.catalog_path, current)
                except OSError:
                    self.log.emit("DOTA", "catalog_cache_write_failed", "WARNING")
            if fresh < 3:
                self.catalog_retry_after = now() + 300
            return current or None

    async def _detail(self, cfg, cat, which, row):
        identity = int(row["id"])
        patch = cat.get("patch", "unknown")
        patch_hint = str(patch)
        roster_key = "heroes" if which=="hero" else "items"
        if (not PATCH.fullmatch(str(patch)) or cat.get(roster_key+"_patch")!=patch
            or now()-cat.get("patch_checked_at",0)>3600
            or self.knowledge.checked_patch and self.knowledge.checked_patch!=patch):
            patch = "unknown"
        cache = self.detail_dir / f"{which}-{identity}-{patch}.json"
        async with self.detail_lock:
            prior = None
            candidates=[cache]
            if patch_hint!=patch and PATCH.fullmatch(patch_hint):
                candidates.append(self.detail_dir/f"{which}-{identity}-{patch_hint}.json")
            for candidate in candidates:
                if not candidate.is_file():
                    continue
                try:
                    saved = await asyncio.to_thread(read_json,candidate)
                    validate_detail(saved["data"],row,which,strict=False)
                    if type(saved.get("fetched")) not in (int,float):
                        raise ValueError("缓存时间无效")
                    if not prior or saved["fetched"]>prior["fetched"]:
                        prior=saved
                    if (candidate==cache and saved.get("observed_patch")==patch and
                        now() - saved["fetched"] < cfg["detail_ttl_hours"] * 3600):
                        return saved
                except Exception:
                    continue
            cache_key = (which, identity, patch)
            if self.detail_retry.get(cache_key, 0) > now():
                return prior
            try:
                key = "hero_id" if which == "hero" else "item_id"
                endpoint = "herodata" if which == "hero" else "itemdata"
                raw = await self._fetch(
                    BASE + f"{endpoint}?{key}={identity}&language=schinese", cfg
                )
                values = api_rows(raw, "heroes" if which == "hero" else "items")
                if len(values) != 1:
                    raise ValueError("官方详情与目录 ID 不匹配")
                wrapper = {"fetched": now(), "data": validate_detail(values[0],row,which,strict=False),
                           "observed_patch":patch}
                await asyncio.to_thread(atomic_json, cache, wrapper)
                self.detail_retry.pop(cache_key, None)
                return wrapper
            except Exception:
                self.detail_retry[cache_key] = now() + 300
                if len(self.detail_retry) > 256:
                    self.detail_retry.pop(next(iter(self.detail_retry)))
                return prior

    def _md_lookup(self, path, name, skill="", item=False):
        if not path:
            return None
        p = external_path(path)
        if p.is_dir():
            p = p / "Dota2-Heroes.md"
        if not p.is_file() or p.stat().st_size > 24 * 1024 * 1024:
            return None
        signature = (str(p), p.stat().st_mtime_ns)
        if not self.md_cache or self.md_cache[0] != signature:
            text = p.read_text(encoding="utf-8-sig")
            chunks = []
            for chunk in re.split(r"(?m)(?=^## Dota 2 )", text):
                first = chunk.splitlines()[0] if chunk else ""
                if not first.startswith("## Dota 2 "):
                    continue
                parts = first[3:].split(" · ")
                if len(parts) != 3:
                    continue
                is_item = "物品 ID " in chunk[:700]
                title = parts[2] if is_item else parts[1]
                names = re.split(r"，又称|[（）、]", title)
                keys = {entity_key(x) for x in names if entity_key(x)}
                chunks.append((is_item, keys, parts, chunk[:5000]))
            self.md_cache = (signature, chunks)
        results = [
            (parts, c)
            for is_item, keys, parts, c in self.md_cache[1]
            if is_item == item
            and entity_key(name) in keys
            and (not skill or entity_key(skill) in entity_key(parts[-1]))
        ]
        entities = {x[0][2 if item else 1] for x in results}
        if len(entities) > 1:
            return {
                "error": "旧资料中有多个匹配项",
                "candidates": sorted(entities)[:10],
            }
        if not results:
            return None
        out = {
            "source": "本地旧版 Dota2-Heroes.md",
            "patch": results[0][0][0],
            "note": "本地资料可能落后于当前版本，未核实实时状态；有的技能仅有数值，不能据此补造效果描述。",
            "entries": [c for _, c in results][:12],
        }
        if not item and not skill:
            out["abilities"] = [
                parts[-1]
                for parts, _ in results
                if parts[-1] not in ("基础资料", "天赋树")
            ]
            out["entries"] = [
                c[:1200] for parts, c in results if parts[-1] == "基础资料"
            ]
        return out

    def _known_version(self):
        current = self.knowledge.checked_patch
        if current:
            return current, self.knowledge.checked_at
        cat = self.catalog_cache or {}
        return cat.get("patch",""), cat.get("patch_checked_at",0)

    async def _current_version(self, cfg):
        patch, at = self._known_version()
        if not PATCH.fullmatch(str(patch)) or now()-at>3600:
            await self.catalog(cfg)
            patch, at = self._known_version()
        return (patch if PATCH.fullmatch(str(patch)) else ""), at

    def _snapshot_index(self, snapshot):
        kind = snapshot["kind"]
        return AliasIndex(snapshot["roster"], self.aliases["heroes" if kind=="hero" else "items"], hero=kind=="hero")

    def _item_result(self, idx, row, detail, view="full", all_details=None):
        r = detail or {}
        result = {**idx.label(row["id"]), "code":row["name"]}
        tier = row.get("neutral_item_tier")
        if row["key"].startswith("enhancement_"):
            result["category"] = "中立附魔（可用层级未核实）"
        elif row["key"].startswith("recipe_"):
            result["category"] = "合成图纸"
        elif type(tier) is int and 0 <= tier < 10:
            result["category"] = f"中立物品，第{tier + 1}级（Valve字段）"
        elif row["key"] in ("aegis","cheese","refresher_shard","roshans_banner"):
            result["category"] = "肉山掉落类目录（当前获取状态待核实）"
        elif row.get("is_innate"):
            result["category"] = "英雄专属物品"
        else:
            result["category"] = "Valve 目录物品（当前获取状态以版本为准）"
        result["cost_gold"] = r.get("item_cost")
        result["detail_available"] = bool(detail)
        if r:
            result["effects"] = render_numbers(r,view)
            for key in ("item_initial_charges","item_stock_max","item_stock_time","item_quality","item_neutral_tier"):
                if key in r:
                    result[key] = r[key]
        else:
            result["detail_note"] = "仅目录记录，官方未返回可用详情；不能推断价格、效果或可购买状态。"
        recipe = row if row["key"].startswith("recipe_") else idx.by_key.get("recipe_"+row["key"])
        if recipe:
            result["recipes"] = [
                [idx.label(h)["name"] if h in idx.by_id else "未知物品ID "+str(h)
                 for h in entry.get("items", [])]
                for entry in recipe.get("recipes", []) if isinstance(entry,dict)
            ]
            if all_details:
                price = all_details.get(str(recipe["id"]), {}).get("item_cost")
                if price is not None:
                    result["recipe_cost_gold"] = price
        return result

    def _from_snapshot(self, snapshot, cfg, name, current, at, skill="", section="summary", view="full", offset=0, limit=15):
        idx = self._snapshot_index(snapshot)
        row, err = idx.resolve(name)
        header = self.knowledge.header(snapshot,current,at)
        if err:
            return {**header,**err}
        detail = snapshot["details"].get(str(row["id"]))
        if snapshot["kind"] == "hero":
            detail=with_english_names(detail,snapshot.get("ability_names_en",{}))
            return {**header,"hero":idx.label(row["id"]),**hero_result(detail,cfg,skill,section,view,offset,limit)}
        return {**header,**self._item_result(idx,row,detail,view,snapshot["details"])}

    async def _entity_detail(self, cfg, kind, name, patch="", skill="", section="summary", view="full", offset=0, limit=15):
        requested_patch = ""
        if patch:
            patch = str(patch).strip().lower()
            if not PATCH.fullmatch(patch):
                return {"error":"补丁格式应如 7.42 或 7.42a"}
            snapshot = await self.knowledge.get(kind,patch)
            current, at = self._known_version()
            if snapshot:
                return self._from_snapshot(snapshot,cfg,name,current,at,skill,section,view,offset,limit)
            current, at = await self._current_version(cfg)
            if patch != current or now()-at>3600:
                # Do not substitute today's detail for a requested historical patch.
                return {"error":"没有该补丁的已发布完整资料快照；历史详情不能靠当前接口重建。可查版本公告。",
                        "patch":patch,"available_versions":await asyncio.to_thread(self.knowledge.versions,kind)}
            requested_patch = patch
        current, at = await self._current_version(cfg)
        if current:
            snapshot = await self.knowledge.get(kind,current)
            if snapshot:
                return self._from_snapshot(snapshot,cfg,name,current,at,skill,section,view,offset,limit)
        if not requested_patch and (not current or now()-at>3600):
            # Failed patch check: a previously verified snapshot is a more
            # useful fallback than repeating slow unversioned requests.
            snapshot = await self.knowledge.get(kind)
            if snapshot:
                result=self._from_snapshot(snapshot,cfg,name,current,at,skill,section,view,offset,limit)
                if not result.get("error"):
                    return result
        cat = await self.catalog(cfg)
        roster_key = "heroes" if kind=="hero" else "items"
        if kind=="hero" and (not cat or not cat.get("heroes")):
            stats = await self.latest(cfg) or await self.latest(cfg,source="public") or await self.latest(cfg,source="weekly")
            if stats:
                cat = {**(cat or {}),"heroes_date":stats.day,"heroes":stats.raw["heroes"]}
        err = None
        if cat and cat.get(roster_key):
            current, at = self._known_version()
            idx = AliasIndex(cat[roster_key],self.aliases[roster_key],hero=kind=="hero")
            row, err = idx.resolve(name)
            if row:
                detail = await self._detail(cfg,cat,kind,row)
                if detail or kind=="item" and row["key"].startswith("recipe_"):
                    fetched = detail.get("fetched") if detail else None
                    observed_patch = detail.get("observed_patch","unknown") if detail else cat.get("patch","unknown")
                    header = {
                        "catalog_patch":observed_patch, "current_patch":current or None,
                        "catalog_patch_date":cat.get("patch_date"),
                        "catalog_date":cat.get(roster_key+"_date"),
                        "detail_fetched":stamp(fetched) if fetched else None,
                        "stale":not current or observed_patch!=current or now()-at>3600
                            or not fetched or now()-fetched>cfg["detail_ttl_hours"]*3600,
                        "source":BASE+("herodata?hero_id=" if kind=="hero" else "itemdata?item_id=")+str(row["id"])+"&language=schinese",
                        "note":"按需详情，补丁为抓取附近的目录观察值（非已核验完整版本快照）；升级原始字段不自动相加。",
                    }
                    if requested_patch and (observed_patch!=requested_patch or header["stale"]):
                        return {"error":"未取得该精确补丁的可核实详情；请等待完整资料同步。",
                                "patch":requested_patch}
                    r=detail["data"] if detail else None
                    if kind=="hero":
                        return {**header,"hero":idx.label(row["id"]),**hero_result(r,cfg,skill,section,view,offset,limit)}
                    return {**header,**self._item_result(idx,row,r,view)}
            elif err and err.get("candidates"):
                return err  # An ambiguous real ID must not become a legacy text guess.
        if requested_patch:
            return err or {"error":"该补丁的详情暂时未取得，不能使用其他版本冒充。","patch":requested_patch}
        old = await self.knowledge.get(kind)
        if old:
            result = self._from_snapshot(old,cfg,name,current,at,skill,section,view,offset,limit)
            if not result.get("error"):
                result["note"] += " 当前详情未取得，使用最近已发布版本。"
                result["stale"] = True
                return result
        fallback = await asyncio.to_thread(self._md_lookup,cfg["existing_catalog_md"],name,skill,kind=="item")
        return fallback or err or {"error":"无法获取官方详情。稍后重试，或配置旧本地目录。"}

    async def hero(self, cfg, name, skill="", *, patch="", section="summary", view="full", offset=0, limit=15):
        return await self._entity_detail(cfg,"hero",name,patch,skill,section,view,offset,limit)

    async def item(self, cfg, name, *, patch="", view="full"):
        return await self._entity_detail(cfg,"item",name,patch,view=view)

    async def mechanics(self, cfg, *, kind="hero_ability", hero="", patch="", limit=15, offset=0, **filters):
        if kind not in ("hero_ability","item","any") or hero and kind!="hero_ability":
            return {"error":"请明确查询英雄技能或物品；hero 筛选仅用于英雄技能。"}
        meaningful = set(filters)-{"include_upgrades"}
        if not meaningful and not hero:
            return {"error":"至少需要一项机制、属性、数值条件或英雄。"}
        kinds = ("hero","item") if kind=="any" else (("hero",) if kind=="hero_ability" else ("item",))
        current, at = self._known_version() if patch else await self._current_version(cfg)
        if patch:
            versions = [str(patch).lower()]
            if not PATCH.fullmatch(versions[0]):
                return {"error":"无效补丁版本"}
        else:
            available = await asyncio.gather(*(asyncio.to_thread(self.knowledge.versions,k) for k in kinds))
            common = set(available[0]).intersection(*available[1:])
            versions = sorted(common,key=patch_key,reverse=True)
            if current in common:
                versions.remove(current)
                versions.insert(0,current)
        snapshots = []
        for version in versions:
            loaded = await asyncio.gather(*(self.knowledge.get(k,version) for k in kinds))
            if all(loaded):
                snapshots = loaded
                break
        if not snapshots:
            return {"error":"条件查询需要同一补丁已验收的完整目录。请在管理中心同步 Dota 资料，不能用部分数据冒充全英雄。",
                    "patch":patch or current,"sync":await self.knowledge.status()}
        header = self.knowledge.header(snapshots[0],current,at)
        # All rows considered by the filter belong to one exact published patch.
        def search():
            records, counts = [], {"heroes":0,"abilities":0,"items":0,"item_metadata_only":0}
            for s in snapshots:
                idx = self._snapshot_index(s)
                rows = list(idx.by_id.values())
                if s["kind"]=="hero" and hero:
                    row, err = idx.resolve(hero)
                    if err:
                        return err
                    rows = [row]
                counts["item_metadata_only"] += len(s["unavailable"])
                for row in sorted(rows,key=lambda r:r["id"]):
                    detail = s["details"].get(str(row["id"]))
                    if not detail:
                        continue
                    if s["kind"]=="hero":
                        counts["heroes"] += 1
                        abilities = [a for a in named_abilities(detail) if ability_type(a)!="hidden"]
                        counts["abilities"] += len(abilities)
                    else:
                        abilities = [detail]
                        counts["items"] += 1
                    for a in abilities:
                        if not a.get("name_loc") or a.get("name","").startswith("item_recipe_"):
                            continue
                        found=filter_mechanic(a,filters)
                        if found:
                            if s["kind"]=="hero":
                                found["hero"]=idx.label(row["id"])
                            else:
                                found["item"]=idx.label(row["id"])
                            records.append(found)
            selected=records[offset:offset+limit]
            return {"matches":selected,"matched":len(records),"offset":offset,
                    "next_offset":offset+len(selected) if offset+len(selected)<len(records) else None,
                    "coverage":counts,"filters":filters}
        result = await asyncio.to_thread(search)
        return {**header,**result,
                "quality":"description_candidates" if filters.get("effect") else "structured_fields",
                "mechanics_note":"全部条件 AND；冷却/施法距离按最高提供基础等级，不含天赋/升级。官方字段不代表全部子效果；文本标签是有原文依据的候选，可能漏判或误判，不保证穷尽实战机制。"}

    async def _patch_entity(self, cfg, kind, name, patch="", extra_snapshot=None):
        snapshot = await self.knowledge.get(kind,patch) if patch else None
        if snapshot:
            idx = self._snapshot_index(snapshot)
            row, err = idx.resolve(name)
            if row or err.get("candidates"):
                return row,idx,err
        if extra_snapshot:
            idx = self._snapshot_index(extra_snapshot)
            row, err = idx.resolve(name)
            if row or err.get("candidates"):
                return row,idx,err
        cat = await self.catalog(cfg)
        key = "heroes" if kind=="hero" else "items"
        if cat and cat.get(key):
            idx=AliasIndex(cat[key],self.aliases[key],hero=kind=="hero")
            row,err=idx.resolve(name)
            return row,idx,err
        return None,None,{"error":"缺少可用于解析名称的官方目录"}

    @staticmethod
    def _changes(before, after, kind):
        if not before or not after:
            return [{"field":"entity","before":"存在" if before else "无详情","after":"存在" if after else "无详情"}]
        fields = (*NUM_FIELDS,"desc_loc","notes_loc","scepter_loc","shard_loc","damage","immunity","dispellable",
                  "behavior","target_team","target_type","max_level","type","ability_is_innate",
                  "ability_has_scepter","ability_has_shard","ability_is_granted_by_scepter",
                  "ability_is_granted_by_shard","item_cost","item_neutral_tier")
        changes=[]
        def diff_row(b,a,code,keys):
            for field in keys:
                if b.get(field)!=a.get(field):
                    changes.append({"code":code,"field":field,"before":b.get(field),"after":a.get(field)})
            bs={s["name"]:s for s in specials_of(b)}
            aa={s["name"]:s for s in specials_of(a)}
            for key in sorted(set(bs)|set(aa)):
                if bs.get(key)!=aa.get(key):
                    changes.append({"code":code,"field":"special_values."+key,"before":bs.get(key),"after":aa.get(key)})
        if kind=="item":
            diff_row(before,after,after.get("name"),fields)
        else:
            diff_row(before,after,after.get("name"),ATTRIBUTES)
            a,b = ({x["name"]:x for x in named_abilities(obj)} for obj in (after,before))
            for code in sorted(set(a)|set(b)):
                if code not in a or code not in b:
                    changes.append({"code":code,"field":"ability",
                                    "before":html_text(b[code].get("name_loc")) if code in b else None,
                                    "after":html_text(a[code].get("name_loc")) if code in a else None})
                else:
                    diff_row(b[code],a[code],code,fields)
            x,y=talents_of(before),talents_of(after)
            if x!=y:
                changes.append({"code":after.get("name"),"field":"talents","before":x,"after":y})
        return changes

    async def patch_changes(self,cfg,*,patch="",hero="",item="",from_patch="",offset=0,limit=15,view="overview"):
        if hero and item:
            return {"error":"请分别查询单个英雄或物品"}
        if not patch or patch=="latest":
            patch, at=await self._current_version(cfg)
            if not patch or now()-at>3600:
                return {"error":"暂时无法核实最新补丁号，请指定版本。"}
        patch=str(patch).lower()
        if not PATCH.fullmatch(patch) or (from_patch and from_patch != "previous" and
                                        not PATCH.fullmatch(str(from_patch).lower())):
            return {"error":"补丁格式应如 7.42 或 7.42a"}
        kind="hero" if hero else "item"
        name=hero or item
        if from_patch == "previous" and name:
            try:
                official = patch_history(await self._fetch(BASE+"patchnoteslist?language=english", cfg))
                from_patch = official[official.index(patch) + 1]
            except (ValueError, IndexError, aiohttp.ClientError, OSError, asyncio.TimeoutError):
                return {"patch": patch, "error": "Valve 版本目录无法核实该补丁的前一版，可指定精确补丁。"}
        if from_patch:
            if not name:
                return {"error":"跨版数值对比请指定一个英雄或物品"}
            from_patch=from_patch.lower()
            before,after=await asyncio.gather(self.knowledge.get(kind,from_patch),self.knowledge.get(kind,patch))
            if not before or not after:
                return {"error":"需要两个精确补丁的完整快照；不能从当前资料反推旧数值。可分别查版本公告。",
                        "from_patch":from_patch,"patch":patch,
                        "available_versions":await asyncio.to_thread(self.knowledge.versions,kind)}
            row,idx,err=await self._patch_entity(cfg,kind,name,patch,before)
            if err:
                return err
            code=row["name"]
            def find(s):
                match=next((r for r in s["roster"] if r["name"]==code),None)
                return s["details"].get(str(match["id"])) if match else None
            changes=await asyncio.to_thread(self._changes,find(before),find(after),kind)
            return {"patch":patch,"from_patch":from_patch,"entity":idx.label(row["id"]),
                    "source":"两个已验收的 Valve 版本快照字段差异","offset":offset,"total":len(changes),
                    "changes":changes[offset:offset+limit],"next_offset":offset+limit if offset+limit<len(changes) else None,
                    "note":"字段差异并非官方改动清单；不保证包括所有运行时机制。"}
        notes=await self.knowledge.notes(cfg,patch)
        if not notes:
            return {"error":"未取得这个补丁的可解析官方公告（中文/英文及本地备用）。请稍后重试或检查本地 JSON。",
                    "patch":patch}
        header={"patch":patch,"source":notes["source"],"published_date":notes.get("published_date"),
                "note":"指定补丁的公告，不等于完整历史数据。未列出的细节不能据此推断。"}
        if name:
            key="heroes" if kind=="hero" else "items"
            if not notes["sections"].get(key):
                return {**header,"error":"已获得公告，但对应栏目未提供，不能认定没有改动。"}
            row,idx,err=await self._patch_entity(cfg,kind,name,patch)
            if err:
                return {**header,**err}
            groups=notes["hero_notes" if kind=="hero" else "item_notes"]
            keys=(str(row["id"]),row["name"],row["key"])
            lines=next((groups[k] for k in keys if k in groups),[])
            if kind=="hero" and lines:
                snapshot=await self.knowledge.get("hero",patch)
                if snapshot:
                    ability_names={a.get("id"):html_text(a.get("name_loc"))
                        for a in named_abilities(snapshot["details"].get(str(row["id"]),{}))}
                    lines=[{**x,**({"ability":ability_names[x["ability_id"]]} if x.get("ability_id") in ability_names else {})} for x in lines]
            header["entity"]=idx.label(row["id"])
        else:
            if view not in ("overview", "general", "heroes", "items", "all"):
                return {**header, "error": "未知公告视图"}
            header.update(affected_heroes=len(notes["hero_notes"]),affected_items=len(notes["item_notes"]),
                          sections=notes["sections"], view=view)
            if view == "general":
                if not notes["sections"].get("general"):
                    return {**header, "error": "这份公告未提供通用改动栏目。"}
                lines = [*notes["general"]]
            else:
                from .dota_knowledge import patch_overview
                indexes = {}
                # Name catalogs only; they do not prove values for this patch.
                for entity_kind, cat_key in (("hero", "heroes"), ("item", "items")):
                    if view not in ("overview", "all", cat_key):
                        continue
                    snapshot = await self.knowledge.get(entity_kind, patch) or await self.knowledge.get(entity_kind)
                    if snapshot:
                        indexes[entity_kind] = self._snapshot_index(snapshot)
                    elif self.catalog_cache and self.catalog_cache.get(cat_key):
                        indexes[entity_kind] = AliasIndex(self.catalog_cache[cat_key], self.aliases[cat_key], hero=entity_kind=="hero")
                    elif entity_kind == "hero":
                        old = await self.latest(cfg, source="public")
                        if old:
                            indexes[entity_kind] = old.index
                lines = patch_overview(notes, indexes, view)
                if view == "overview" or view == "all":
                    header["general"] = notes["general"][:min(limit, 10)]
                    header["general_total"] = len(notes["general"])
                header["note"] += " 每个实体最多显示3条原文摘要；可指定英雄/物品查完整明细。按改动条数排列方便浏览，不代表强度或因果排名。"
                if not lines and not notes["general"] and not any(notes["sections"].values()):
                    return {**header, "error": "该公告没有可用栏目"}
        return {**header,"changes":lines[offset:offset+limit],"offset":offset,"total":len(lines),
                "next_offset":offset+limit if offset+limit<len(lines) else None}
