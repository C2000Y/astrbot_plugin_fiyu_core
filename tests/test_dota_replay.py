"""Offline R5-B characterization. Only the HTTP transport and clock are simulated."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import test_v023
from test_core import fixture, public_fixture, weekly_fixture
from test_v030_dota_partial import matchup_fixture

from astrbot_plugin_fiyu_core.core.config import defaults
from astrbot_plugin_fiyu_core.core.dota import (
    AliasIndex, DotaService, HERO_LIST_URL, PUBLIC_STATS_URL, SOURCES, STATS_URL,
    WEEKLY_STATS_URL, fit_stats_payload,
)
from astrbot_plugin_fiyu_core.core.opendota_quota import QuotaExceeded, request_scope
from astrbot_plugin_fiyu_core.core.util import atomic_json, day_key


def files(root):
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*.json"))}


class Response:
    def __init__(self, data, status=200, headers=None):
        self.status = status
        self.headers = headers or {}
        self.content = self
        self.data = data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def iter_chunked(self, size):
        raw = self.data if isinstance(self.data, bytes) else json.dumps(self.data).encode()
        for start in range(0, len(raw), size):
            yield raw[start:start + size]


class DotaReplayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.at = datetime.fromisoformat("2026-11-25T22:00:00+08:00").timestamp()
        clock = patch("time.time", lambda: self.at)
        clock.start()
        self.addCleanup(clock.stop)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cfg = defaults()["dota"]
        self.requests = []
        self.replies = {}
        self.snapshot = {}
        self.service = self.reopen()
        # Exercise the real URL selection, quota, JSON decoder and error classification.
        client = patch("aiohttp.ClientSession")
        self.session = client.start()
        self.addCleanup(client.stop)
        self.session.return_value.__aenter__.return_value.get = self.get

    def get(self, url, **options):
        self.requests.append((url, options))
        reply = self.replies[url]
        if isinstance(reply, Exception):
            raise reply
        return reply

    def reopen(self):
        return DotaService(self.root / "dota", None, test_v023.SimpleLog())

    def tearDown(self):
        s = self.service
        self.assertFalse(s.sync_lock.locked() or s.stats_lock.locked())
        self.assertFalse(s.quota.inflight)
        for url, options in self.requests:
            self.assertIn(url, self.replies)
            self.assertFalse(options["allow_redirects"])
        for call in self.session.call_args_list:
            self.assertEqual(call.kwargs["timeout"].total, self.cfg["network_timeout"])
        with closing(sqlite3.connect(s.quota.path)) as db:
            reservations = db.execute("SELECT ts,background,url FROM requests ORDER BY rowid").fetchall()
        self.snapshot.update(requests=self.requests, files=files(self.root), reservations=reservations,
                             quota=s.quota.status(self.cfg), health=s.sync_state,
                             cache=[(key[0], Path(key[1]).name, key[3], value.day)
                                    for key, value in s.cached_stats.items()])

    def responses(self):
        matrix = fixture(day_key())
        for group in matrix["ranked_hero_data"]:
            row = group["hero_data"][0]
            row["enemy_win_rate"][2] = row["ally_win_rate"][2] = 5000
        heroes = matrix["heroes"]
        self.replies.update({
            HERO_LIST_URL: Response({"result": {"data": {"heroes": heroes}}}),
            STATS_URL: Response(matrix),
            PUBLIC_STATS_URL: Response(public_fixture(heroes=heroes)["hero_stats"]),
            WEEKLY_STATS_URL: Response({"heroes": weekly_fixture(heroes=heroes)["hero_stats"]}),
        })

    def seed(self, source, data):
        path = self.service.source_dirs[source] / (data["observed_date"].replace("-", "") + ".json")
        atomic_json(path, data)
        return path

    async def query(self, action="ranking", **kwargs):
        result = await self.service.stats(self.cfg, action, **kwargs)
        self.snapshot.setdefault("queries", []).append(result)
        return result

    async def test_aliases_and_ambiguity(self):
        self.seed("public", public_fixture())
        idx = (await self.service.latest(self.cfg, source="public")).index
        self.snapshot["names"] = [idx.resolve(k) for k in ("紫猫", "Void Spirit", "126", "测试英雄", "不存在")]
        self.assertEqual([row[0]["id"] for row in self.snapshot["names"][:3]], [126] * 3)
        self.assertEqual(len(self.snapshot["names"][3][1]["candidates"]), 12)
        items = AliasIndex([dict(id=i, name="item_" + k, name_loc="同名")
                            for i, k in [(2, "blink"), (1, "recipe_blink")]],
                           self.service.aliases["items"], hero=False)
        self.snapshot["items"] = [items.resolve(k) for k in ("同名", "跳刀", "跳刀图纸")]
        self.assertEqual([v["id"] for v in self.snapshot["items"][0][1]["candidates"]], [1, 2])
        self.assertEqual(self.snapshot["items"][2][0]["id"], 1)

    async def test_ranking_segments_ties_and_budget(self):
        self.seed("public", public_fixture())
        self.seed("weekly", weekly_fixture())
        top = await self.query(limit=4)
        low = await self.query(limit=3, order="asc")
        self.assertEqual([r["id"] for r in top["ranking"]], [2, 3, 4, 5])
        self.assertEqual([r["id"] for r in low["ranking"]], [1, 3, 4])
        self.assertEqual((await self.query(bracket=1))["ranking"][0]["id"], 126)
        self.assertEqual((await self.query(bracket=8))["quality"]["sampled_heroes"], 0)
        self.assertEqual((await self.query(min_picks=3001))["ranking"], [])
        self.assertIn("error", await self.query(rank_chunk=1, bracket=1))
        await self.query(sort_by="pick_share")
        weekly = await self.query(rank_chunk=0, limit=30)
        bounded = fit_stats_payload(weekly, 1250)
        self.assertTrue(bounded["truncated"])
        self.assertEqual(bounded["ranking"], weekly["ranking"][:len(bounded["ranking"])])
        self.snapshot["bounded"] = bounded

    async def test_periods_and_conditional_rates(self):
        self.seed("public", public_fixture())
        self.seed("public", public_fixture(day_key(), shift=20))
        self.seed("weekly", weekly_fixture(day_key()))
        self.seed("matchups", fixture(day_key()))
        result = await self.query("trends", hero="斧王", previous_date="2026-11-20")
        self.assertEqual(result["rows"][0]["delta_percentage_points"], 2)
        weeks = await self.query("trends", hero="紫猫", rank_chunk=0, week=1, previous_week=2)
        self.assertEqual(weeks["rows"][0]["delta_percentage_points"], 1)
        pair = await self.query("compare", hero="紫猫", other="敌法", include_matchup=True)
        self.assertEqual(pair["first"]["win_rate_pct"], 50)
        self.assertEqual(pair["matchup"]["first_vs_second_pct"], 58)
        for mode in ("counters", "favored", "allies"):
            await self.query("matchups", hero="敌法", mode=mode, rank=0, limit=3)

    async def test_lane_samples_keep_patch_and_missing_data_separate(self):
        self.seed("public", public_fixture())
        s = self.service
        for mid, version, lane in [(1, 60, 2), (2, None, 2), (3, 59, 2), (4, 60, None)]:
            players = [dict(hero_id=i+1, side="radiant" if i < 5 else "dire",
                            lane_role=lane if i == 0 else 1,
                            purchases=[dict(item_key="blink", time_seconds=1000)]) for i in range(10)]
            s.public_samples.data["matches"].append(dict(
                match_id=mid, start_time=self.at, patch_id=version, avg_rank_tier=75,
                ranked_verified=True, game_mode=22, lobby_type=7, radiant_win=True, lineup=players))
        lane = await s.public_lane_stats(self.cfg, hero="敌法", min_games=1)
        items = await s.public_lane_stats(self.cfg, hero="敌法", items=True, min_games=1)
        self.assertEqual((lane["patch_id"], lane["rows"][0]["games"], lane["missing_lane_matches"]), (60, 1, 1))
        self.assertEqual(items["rows"][0]["games"], 2)
        self.snapshot.update(lane=lane, items=items)

    async def test_legacy_and_partial_selection(self):
        old = self.root / "legacy"
        self.cfg["existing_snapshots_dir"] = str(old)
        atomic_json(old / "20261124.json", matchup_fixture("2026-11-24"))
        before = files(old)
        s = self.service
        atomic_json(s.partial_matchup_dir / "20261125.json", matchup_fixture(partial=True))
        partial = await self.query("matchups", hero="107", other="155", rank=0)
        self.assertIsNone(partial["first_vs_second_pct"])
        self.snapshot["partial"] = await s.status(self.cfg)
        self.assertEqual(s.last_complete_matchup_date, "2026-11-24")
        self.seed("matchups", matchup_fixture())
        full = await self.query("matchups", hero="107", other="155", rank=0)
        self.assertEqual(full["first_vs_second_pct"], 53.1)
        self.service = self.reopen()
        historic = await self.query("matchups", hero="107", other="155", rank=0, observed_date="2026-11-24")
        self.assertTrue(historic["stale"])
        self.assertEqual(files(old), before)

    async def test_snapshot_cache_and_corrupt_latest(self):
        s = self.service
        self.seed("public", public_fixture())
        path = self.seed("public", public_fixture(day_key()))
        latest = await s.latest(self.cfg, source="public")
        self.assertIs(latest, await s.latest(self.cfg, source="public"))
        path.write_bytes(b"{")
        fallback = await self.query(limit=1)
        self.assertEqual(fallback["snapshot_date"], "2026-11-20")
        self.assertTrue(fallback["stale"])
        self.assertIn("error", await self.query(observed_date=day_key()))

    async def test_knowledge_versions_mechanics_and_ambiguous_skills(self):
        # Reuse the existing synthetic Valve endpoint fixture, including both complete versions.
        k = test_v023.KnowledgeTests()
        await k.asyncSetUp()
        self.addAsyncCleanup(k.asyncTearDown)
        await k.finish()
        hero = await k.svc.hero(k.cfg, "敌法", "大招")
        item = await k.svc.item(k.cfg, "跳刀")
        k.cfg["skill_aliases"] = {"antimage_blink": ["位移"], "antimage_counterspell": ["位移"]}
        ambiguous = await k.svc.hero(k.cfg, "敌法", "位移")
        mechanics = await k.svc.mechanics(k.cfg, ability_type="ultimate", pierces_debuff_immunity=True)
        notes = await k.svc.patch_changes(k.cfg, hero="敌法", patch="7.42")
        k.patch = "7.42a"
        await k.finish()
        diff = await k.svc.patch_changes(k.cfg, hero="敌法", patch=k.patch, from_patch="7.42")
        self.assertEqual(hero["ability"]["code"], "antimage_mana_void")
        self.assertEqual(item["cost_gold"], 2250)
        self.assertEqual(len(ambiguous["abilities"]), 2)
        self.assertEqual(mechanics["matched"], 1)
        self.assertEqual(notes["total"], 3)
        change = next(v for v in diff["changes"] if v["field"] == "special_values.percent_damage_per_burn")
        self.assertEqual((change["before"]["values_float"], change["after"]["values_float"]), ([65], [70]))
        self.snapshot.update(hero=hero, item=item, ambiguous=ambiguous, mechanics=mechanics,
                             notes=notes, diff=diff, knowledge_files=files(k.root), endpoints=k.requests)

    async def test_auto_manual_serialization(self):
        self.responses()
        s = self.service
        entered, resume, manual = asyncio.Event(), asyncio.Event(), asyncio.Event()
        fetch = s._fetch
        roster_done = asyncio.Event()

        async def blocked(url, cfg):
            # Hold the independent public request until the mock roster returns.
            # Otherwise its quota thread races resume, changing the byte trace.
            if url == HERO_LIST_URL:
                entered.set()
                await resume.wait()
                try:
                    return await fetch(url, cfg)
                finally:
                    roster_done.set()
            if url == PUBLIC_STATS_URL:
                await asyncio.wait_for(roster_done.wait(), 5)
            return await fetch(url, cfg)

        async def refresh():
            manual.set()
            return await s.sync(self.cfg, manual=True)

        with patch.object(s, "_fetch", blocked):
            auto = asyncio.create_task(s.sync(self.cfg))
            try:
                await asyncio.wait_for(entered.wait(), 5)
                pending = asyncio.create_task(refresh())
                await asyncio.wait_for(manual.wait(), 5)
                self.assertFalse(pending.done())
                self.assertFalse(await s.auto_sync_due(self.cfg))
                self.assertEqual((await s.status(self.cfg))["state"], "同步中")
            finally:
                resume.set()
            first, second = await asyncio.gather(auto, pending)
        self.assertEqual(first["state"], "同步成功")
        self.assertEqual(second["state"], "今日快照已存在")
        self.assertCountEqual([url for url, _ in self.requests], self.replies)
        self.assertFalse(await s.auto_sync_due(self.cfg))
        urls = [url for url, _ in self.requests]
        self.assertLess(urls.index(HERO_LIST_URL), urls.index(PUBLIC_STATS_URL))
        self.snapshot.update(auto=first, manual=second)

    async def test_partial_sync_backoff_restart_and_recovery(self):
        self.responses()
        prior = self.seed("weekly", weekly_fixture())
        original = prior.read_bytes()
        good = self.replies[WEEKLY_STATS_URL]
        self.replies[WEEKLY_STATS_URL] = Response({"heroes": []})
        partial = await self.service.sync(self.cfg)
        self.assertEqual(partial["state"], "部分同步成功")
        self.assertEqual(partial["sources"]["weekly"]["failure_kind"], "invalid_structure")
        self.service = s = self.reopen()
        self.assertFalse(await s.auto_sync_due(self.cfg))
        failed = await s.sync(self.cfg, manual=True)
        self.assertEqual(s.sync_state["weekly"]["failures"], 2)
        self.assertEqual(prior.read_bytes(), original)
        self.replies[WEEKLY_STATS_URL] = good
        await s.sync(self.cfg, manual=True)
        self.assertEqual(len(self.requests), 6)
        self.at += 60
        recovered = await s.sync(self.cfg, manual=True)
        self.assertEqual(recovered["state"], "同步成功")
        self.assertEqual(len(self.requests), 8)
        self.snapshot.update(partial=partial, failed=failed, recovered=recovered)

    async def test_failed_sync_and_server_pause(self):
        self.seed("public", public_fixture())
        self.replies = {HERO_LIST_URL: TimeoutError(), PUBLIC_STATS_URL: Response([], 429, {"Retry-After": "120"}),
                        WEEKLY_STATS_URL: Response(b"{"), STATS_URL: TimeoutError()}
        result = await self.service.sync(self.cfg)
        self.assertEqual(result["state"], "同步失败")
        self.assertEqual([result["sources"][k]["failure_kind"] for k in SOURCES],
                         ["http_error", "invalid_json", "timeout"])
        self.service = self.reopen()
        self.assertFalse(await self.service.auto_sync_due(self.cfg))
        old = await self.query(foreground=True, turn_cache={}, limit=1)
        self.assertEqual(old["query_source"], "snapshot_fallback")
        self.assertEqual(old["snapshot_date"], "2026-11-20")
        self.assertEqual(len(self.requests), 4)
        self.assertEqual(self.service.quota.status(self.cfg)["server"]["paused_until"], self.at + 120)
        self.snapshot["sync"] = result

    async def test_write_failure_keeps_history(self):
        self.responses()
        target = self.seed("public", public_fixture(day_key(), shift=10))
        old = target.read_bytes()
        replace = os.replace

        def fail_one(src, dst):
            if dst == target:
                raise OSError("synthetic write failure")
            replace(src, dst)

        with patch("os.replace", fail_one):
            result = await self.service.sync(self.cfg, force=True)
        self.assertEqual(result["sources"]["public"]["failure_kind"], "storage_error")
        self.assertEqual(target.read_bytes(), old)
        self.assertFalse(list(self.root.rglob("*.tmp")))
        self.assertEqual((await self.query(limit=1))["ranking"][0]["win_rate_pct"], 57)
        self.snapshot["sync"] = result

    async def test_turn_cache_and_response_expiry(self):
        self.responses()
        cache = {}
        first = await self.query(foreground=True, turn_cache=cache, limit=1)
        self.assertEqual(first["query_source"], "online")
        await self.query(foreground=True, turn_cache=cache, bracket=1)
        self.at += 29
        await self.query(foreground=True, turn_cache={}, limit=1)
        self.assertEqual(len(self.requests), 1)
        self.at += 1
        self.replies[PUBLIC_STATS_URL] = Response({"heroes": []})
        fallback = await self.query(foreground=True, turn_cache={}, limit=1)
        self.assertEqual(fallback["refresh_error"], "invalid_structure")
        self.assertEqual(fallback["ranking"], first["ranking"])
        self.assertEqual(len(self.requests), 2)

    async def test_quota_foreground_reserve_during_background(self):
        s = self.service
        self.cfg.update(api_hour_limit=2, background_hour_percent=50, foreground_reserve_percent=50)
        entered, resume = asyncio.Event(), asyncio.Event()
        background = "https://api.opendota.com/api/publicMatches"
        self.replies[PUBLIC_STATS_URL] = Response(public_fixture()["hero_stats"])

        async def sample():
            entered.set()
            await resume.wait()
            return []

        with request_scope(5, background=True):
            sampling = asyncio.create_task(s.quota.fetch(background, self.cfg, sample))
            try:
                await asyncio.wait_for(entered.wait(), 5)
                with self.assertRaises(QuotaExceeded) as rejected:
                    await s.quota.fetch(background + "?page=2", self.cfg, sample)
                self.snapshot["rejected"] = rejected.exception.reason
                with request_scope(5):
                    foreground = await self.query(foreground=True, turn_cache={}, limit=1)
                    self.assertEqual(foreground["query_source"], "online")
            finally:
                resume.set()
                await sampling
        counts = s.quota.status(self.cfg)["windows"]["hour"]
        self.assertEqual((counts["used"], counts["background"], counts["foreground"]), (2, 1, 1))

    async def test_cancelled_sync_reopens_in_cooldown(self):
        self.responses()
        entered = asyncio.Event()
        s = self.service

        async def blocked(url, cfg):
            entered.set()
            await asyncio.Future()

        with patch.object(s, "_fetch", blocked):
            task = asyncio.create_task(s.sync(self.cfg))
            await asyncio.wait_for(entered.wait(), 5)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertFalse(s.sync_lock.locked() or s.stats_lock.locked())
        self.service = self.reopen()
        self.assertFalse(await self.service.auto_sync_due(self.cfg))
        self.assertEqual([self.service.sync_state[k]["failure_kind"] for k in SOURCES], ["interrupted"] * 3)
