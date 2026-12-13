"""In-memory Valve matchups and Valve/OpenDota win rates for one observation date."""

from __future__ import annotations

import math
from datetime import date

from .dota_aliases import hero_index, require_int
from .util import day_key

BASE = "https://www.dota2.com/datafeed/"
STATS_URL = "https://www.dota2.com/webapi/IDOTA2Plus/GetPlusHeroAllyAndEnemyData/v001"
PUBLIC_STATS_URL = "https://api.opendota.com/api/heroStats"
WEEKLY_STATS_URL = "https://www.dota2.com/webapi/IDOTA2Plus/GetPlusStatsData/v001"
HERO_LIST_URL = BASE + "herolist?language=schinese"
SOURCES = {"public": PUBLIC_STATS_URL, "weekly": WEEKLY_STATS_URL, "matchups": STATS_URL}
BRACKETS = {
    1: "先锋 Herald",
    2: "卫士 Guardian",
    3: "中军 Crusader",
    4: "统帅 Archon",
    5: "传奇 Legend",
    6: "万古流芳 Ancient",
    7: "超凡入圣 Divine",
    8: "冠绝一世 Immortal",
}
MAX_BALANCE_ERROR_PP = 0.5
PUBLIC_SEGMENTS = ("pub", *(str(i) for i in BRACKETS))


class InvalidStatsFormat(ValueError):
    """Structural failure with a diagnostic containing only validated metadata."""


def snapshot_header(payload, index, source):
    return {
        "snapshot_date": date.fromisoformat(payload["observed_date"]).isoformat(),
        "observed_at": str(payload.get("observed_at_china") or payload["observed_date"]),
        "source": source,
        "covered_heroes": len(index.by_id),
        "stale": payload["observed_date"] != day_key(),
    }


class StatsSnapshot:
    """Valve matchup data only; also reads the legacy PowerShell snapshots.

    The endpoint's raw `win_rate` is NOT a hero's ordinary public win rate.
    Deliberately do not expose it as a baseline, ranking, or hero statistic.
    """

    def __init__(self, payload: dict, aliases: dict, *, strict=True):
        self.raw = payload
        if payload.get("source") != STATS_URL:
            raise ValueError("来源标识不是 Valve 官方统计")
        self.day = date.fromisoformat(payload["observed_date"]).isoformat()
        self.observed = str(payload.get("observed_at_china") or self.day)
        heroes = payload.get("heroes", [])
        groups = payload.get("ranked_hero_data", [])
        if not isinstance(groups, list):
            raise InvalidStatsFormat("对抗分组缺失或不是列表")
        self.index = hero_index(heroes, aliases, minimum=100 if strict else 2)
        ids = sorted(self.index.by_id)
        roster = set(ids)
        self.ranks = {}
        self.coverage = {}
        self.hero_coverage = {}
        self.unknown_pairs = {}
        for group in groups:
            if not isinstance(group, dict):
                raise InvalidStatsFormat("对抗分组记录无效")
            rank = require_int(group.get("rank"), 0, 6)
            if rank in self.ranks:
                raise InvalidStatsFormat(f"对抗分组 rank {rank} 重复")
            raw_rows = group.get("hero_data", [])
            if not isinstance(raw_rows, list) or len(raw_rows) != len(ids):
                count = len(raw_rows) if isinstance(raw_rows, list) else "缺失或非列表"
                raise InvalidStatsFormat(f"对抗 rank {rank} 英雄列表异常（{count}，应为 {len(ids)}）")
            indexed = {}
            for r in raw_rows:
                if not isinstance(r, dict):
                    raise InvalidStatsFormat(f"对抗 rank {rank} 英雄记录无效")
                hid = require_int(r.get("hero_id"), 1, 2000)
                if hid not in roster or hid in indexed:
                    raise InvalidStatsFormat(f"对抗 rank {rank} 英雄 ID {hid} 不在名单中或重复")
                first = require_int(r.get("first_other_hero_id"), 1, 2001)
                width = ids[-1] - hid
                empty = None if width else []
                enemy = r.get("enemy_win_rate", empty)
                ally = r.get("ally_win_rate", empty)
                if (
                    first != hid + 1
                    or not isinstance(enemy, list)
                    or not isinstance(ally, list)
                    or len(enemy) != len(ally)
                    or len(enemy) > width
                    or (len(enemy) < width and (not enemy or hid + len(enemy) not in roster))
                ):
                    enemy_len = len(enemy) if isinstance(enemy, list) else "非列表"
                    ally_len = len(ally) if isinstance(ally, list) else "非列表"
                    raise InvalidStatsFormat(
                        f"对阵 rank {rank} 英雄 {hid} 数组异常（起始 {first}，应为 {hid + 1}；"
                        f"对抗 {enemy_len}、同队 {ally_len}，应各有 {width} 项）"
                    )
                if any(type(x) is not int or not 0 <= x <= 10000 for x in enemy + ally):
                    raise InvalidStatsFormat(f"对阵 rank {rank} 英雄 {hid} 数组值无效")
                if any(a or b for i, (a, b) in enumerate(zip(enemy, ally), first) if i not in roster):
                    raise InvalidStatsFormat(f"对阵 rank {rank} 英雄 {hid} 的非英雄 ID 槽存在非零值")
                indexed[hid] = {
                    "first": first,
                    "enemy": enemy,
                    "ally": ally,
                }
            self.ranks[rank] = indexed
            self._measure_coverage(rank, ids, strict)
        if strict and set(self.ranks) != set(range(7)):
            missing = ", ".join(str(i) for i in range(7) if i not in self.ranks)
            raise InvalidStatsFormat(f"对抗分组不完整（缺少 rank {missing}）")
        self.partial = any(group["missing_pairs"] for group in self.coverage.values())

    def _measure_coverage(self, rank, ids, strict):
        length = len(ids) - 1
        heroes = {
            hid: dict(expected_pairs=length, valid_pairs=0, valid_enemy_pairs=0, valid_ally_pairs=0)
            for hid in ids
        }
        totals = dict(expected_pairs=len(ids) * length // 2, valid_pairs=0,
                      valid_enemy_pairs=0, valid_ally_pairs=0, tail_missing_pairs=0,
                      zero_unknown_pairs=0)
        unknown = []
        for pos, a in enumerate(ids):
            row = self.ranks[rank][a]
            for b in ids[pos + 1:]:
                i = b - row["first"]
                omitted = i >= len(row["enemy"])
                enemy, ally = (False, False) if omitted else (bool(row["enemy"][i]), bool(row["ally"][i]))
                if not (enemy and ally):
                    totals["tail_missing_pairs" if omitted else "zero_unknown_pairs"] += 1
                    unknown.append({"first_id": a, "second_id": b, "enemy_unknown": not enemy,
                                    "ally_unknown": not ally, "reason": "omitted_tail" if omitted else "zero"})
                for counts in (totals, heroes[a], heroes[b]):
                    counts["valid_pairs"] += enemy and ally
                    counts["valid_enemy_pairs"] += enemy
                    counts["valid_ally_pairs"] += ally
        for counts in (totals, *heroes.values()):
            possible, valid = counts["expected_pairs"], counts["valid_pairs"]
            counts["missing_pairs"] = possible - valid
            counts["coverage_pct"] = round(100 * valid / possible, 4)
        for hid, counts in heroes.items():
            if strict and counts["valid_pairs"] * 100 < length * 95:
                raise InvalidStatsFormat(f"对抗 rank {rank} 英雄 {hid} 有效配对不足 95%"
                                         f"（{counts['valid_pairs']}/{length}）")
        if strict and totals["valid_pairs"] * 100 < totals["expected_pairs"] * 95:
            raise InvalidStatsFormat(f"对抗 rank {rank} 有效配对不足 95%")
        self.coverage[rank] = totals
        self.hero_coverage[rank] = heroes
        self.unknown_pairs[rank] = unknown

    def integrity(self):
        possible = sum(group["expected_pairs"] for group in self.coverage.values())
        valid = sum(group["valid_pairs"] for group in self.coverage.values())
        return dict(partial=self.partial, expected_pairs=possible, valid_pairs=valid,
                    missing_pairs=possible - valid, coverage_pct=round(100 * valid / possible, 4) if possible else 0)

    def pair(self, a, b, rank):
        if a == b:
            return None, None
        rows = self.ranks[rank]
        low = min(a, b)
        high = max(a, b)
        r = rows[low]
        i = high - r["first"]
        if i >= len(r["enemy"]):
            return None, None
        enemy = r["enemy"][i]
        ally = r["ally"][i]
        return (
            (None if enemy == 0 else (10000 - enemy if a > b else enemy) / 100),
            None if ally == 0 else ally / 100,
        )

    def meta(self, rank, labels):
        return {
            **snapshot_header(self.raw, self.index, STATS_URL),
            "scope": "Valve 对抗/同队统计（非总体胜率）",
            "rank": rank,
            "partial": self.partial,
            "rank_coverage": self.coverage[rank],
            "rank_label": labels.get(str(rank), f"rank={rank}（段位未核实）"),
            "note": "仅对抗/同队条件胜率；准确统计窗口、样本量及 rank 映射未核实。原始 win_rate 不作英雄自身胜率；统计关系不是因果克制。",
        }

    def related(self, a, rank, mode, limit):
        entries = []
        for b in self.ranks[rank]:
            if b == a:
                continue
            enemy, ally = self.pair(a, b, rank)
            val = ally if mode == "allies" else enemy
            if val is None:
                continue
            entries.append(
                {
                    **self.index.label(b),
                    "hero_win_vs_pct": enemy,
                    "ally_win_pct": ally,
                    "metric_pct": val,
                }
            )
        entries.sort(key=lambda r: r["metric_pct"], reverse=mode != "counters")
        return entries[:limit]


def indexed_rows(rows, id_key, expected):
    if not isinstance(rows, list):
        raise ValueError("统计英雄记录不是列表")
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("统计英雄记录无效")
        hid = require_int(row.get(id_key), 1, 2000)
        if hid in result:
            raise ValueError("统计英雄 ID 重复")
        result[hid] = row
    if set(result) != expected:
        raise ValueError("统计英雄名单与目录不一致")
    return result


def fraction(value):
    if type(value) not in (int, float) or not 0 <= value <= 1:
        raise ValueError("Valve 周统计百分比必须为 0..1 的比例")
    return float(value)


def check_balance(rate, scope):
    # In a complete ordinary 5v5 match pool, 5 of the 10 hero picks win.
    # Weight by picks, not the unweighted average of hero win rates.
    # Deliberately NOT applied to the matchup endpoint's conditional statistics.
    pct = rate * 100
    if abs(pct - 50) > MAX_BALANCE_ERROR_PP:
        raise ValueError(f"{scope} 加权胜率 {pct:.2f}% 偏离 50%，拒绝异常快照")
    return round(pct, 5)


class WinRateSnapshot:
    """A self-contained, validated public or weekly hero-performance snapshot."""

    def __init__(self, payload, aliases, *, source):
        if source not in ("public", "weekly") or payload.get("source") != SOURCES[source]:
            raise ValueError("英雄胜率来源标识不匹配")
        self.raw = payload
        self.source = source
        self.day = date.fromisoformat(payload["observed_date"]).isoformat()
        self.index = hero_index(payload.get("heroes"), aliases)
        self.groups = {}
        self.quality = {}
        if source == "public":
            self._parse_public(payload.get("hero_stats"))
        else:
            self._parse_weekly(payload.get("hero_stats"))

    def _parse_public(self, rows):
        indexed = indexed_rows(rows, "id", set(self.index.by_id))
        for hid, row in indexed.items():
            if row.get("name") != self.index.by_id[hid]["name"]:
                raise ValueError("OpenDota 英雄 ID 对应的内部名称与目录不一致")
        for segment in PUBLIC_SEGMENTS:
            pick_key, win_key = segment + "_pick", segment + "_win"
            if segment != "pub" and not any(
                pick_key in r or win_key in r for r in indexed.values()
            ):
                continue  # A completely absent bracket is unavailable, not 0%.
            records = {}
            for hid, row in indexed.items():
                picks = require_int(row.get(pick_key), 0, 10**12)
                wins = require_int(row.get(win_key), 0, picks)
                if picks:
                    records[hid] = {"rate": wins / picks, "picks": picks, "wins": wins}
            if not records:
                if segment == "pub":
                    raise ValueError("OpenDota 公开样本为空")
                continue  # In particular, 8_pick/8_win can be all zero.
            if segment == "pub" and len(records) < 0.95 * len(indexed):
                raise ValueError("OpenDota 公开样本的有效英雄覆盖不足95%")
            total = sum(r["picks"] for r in records.values())
            wins = sum(r["wins"] for r in records.values())
            weighted = check_balance(wins / total, f"OpenDota {segment}")
            self.groups[segment] = records
            self.quality[segment] = {
                "sampled_heroes": len(records),
                "total_picks": total,
                "total_wins": wins,
                "weighted_win_rate_pct": weighted,
            }

    def _parse_weekly(self, rows):
        expected = set(self.index.by_id)
        indexed = indexed_rows(rows, "hero_id", expected)
        buckets = {}
        for hid, row in indexed.items():
            chunks = row.get("hero_data_per_chunk")
            if not isinstance(chunks, list):
                raise ValueError("Valve 周统计分组缺失")
            ranks = set()
            for chunk in chunks:
                if not isinstance(chunk, dict):
                    raise ValueError("Valve 周统计分组无效")
                rank = require_int(chunk.get("rank_chunk"), 0, 6)
                if rank in ranks:
                    raise ValueError("重复 rank_chunk")
                ranks.add(rank)
                weeks = chunk.get("week_data")
                if not isinstance(weeks, list):
                    raise ValueError("Valve 周统计 week_data 缺失")
                seen = set()
                for row_w in weeks:
                    if not isinstance(row_w, dict):
                        raise ValueError("Valve 周统计记录无效")
                    week = require_int(row_w.get("week"), 1, 8)
                    if week in seen:
                        raise ValueError("重复 week")
                    seen.add(week)
                    win = fraction(row_w.get("win_percent"))
                    pick = fraction(row_w.get("pick_percent"))
                    ban = fraction(row_w.get("ban_percent"))
                    buckets.setdefault((rank, week), {})[hid] = {
                        "rate": win, "pick": pick, "ban": ban
                    }
        if set(buckets) != {(rank, week) for rank in range(7) for week in range(1, 9)}:
            raise ValueError("Valve 的 7 个分组、8 个周索引不完整")
        for key, records in buckets.items():
            if set(records) != expected:
                raise ValueError(f"Valve 周统计 {key} 英雄名单不完整")
            total = math.fsum(r["pick"] for r in records.values())
            if not total:
                continue
            if not 9.5 <= total <= 10.5:
                raise ValueError(f"Valve 周统计 {key} 的选取率总和异常（{total * 100:.2f}%）")
            weighted = check_balance(
                math.fsum(r["rate"] * r["pick"] for r in records.values()) / total,
                f"Valve 周统计 {key}",
            )
            self.groups[key] = {hid: r for hid, r in records.items() if r["pick"] > 0}
            self.quality[key] = {
                "sampled_heroes": len(self.groups[key]),
                "total_pick_rate_pct": round(total * 100, 3),
                "weighted_win_rate_pct": weighted,
            }
        if not self.groups:
            raise ValueError("Valve 没有有效周统计样本")

    def rate(self, hid, key):
        return self.groups.get(key, {}).get(hid, {}).get("rate")

    def row(self, hid, key):
        row = self.groups.get(key, {}).get(hid)
        if not row:
            return {**self.index.label(hid), "win_rate_pct": None, "note": "该英雄无有效样本"}
        out = {**self.index.label(hid), "win_rate_pct": round(row["rate"] * 100, 2)}
        if self.source == "public":
            out.update(picks=row["picks"], wins=row["wins"])
        else:
            out.update(
                pick_rate_pct=round(row["pick"] * 100, 2),
                ban_rate_pct=round(row["ban"] * 100, 2),
            )
        return out

    def ranked(self, key, order, limit):
        rows = self.groups[key]
        # Sort on the unrounded ratios, consistently resolving ties by ID.
        direction = -1 if order == "desc" else 1
        ids = sorted(rows, key=lambda hid: (direction * rows[hid]["rate"], hid))
        return [self.row(hid, key) for hid in ids[:limit]]

    def meta(self, key):
        info = snapshot_header(self.raw, self.index, SOURCES[self.source])
        if self.source == "public":
            info.update(
                scope=("OpenDota 公开比赛样本（总体，非全段位天梯全集）"
                       if key == "pub" else f"OpenDota 段位字段 {key}：{BRACKETS[int(key)]}"),
                note="按 wins/picks 计算百分比；total_picks 为英雄选取总次数，非比赛总场次。快照日期为抓取日，接口为滚动统计，并非当日比赛或严格当前补丁样本；不代表全部比赛，不与 Valve 分组混用。",
            )
            if key != "pub":
                info["bracket"] = int(key)
                if key in ("7", "8"):
                    info["bracket_note"] = "按接口原始字段统计；字段8无样本时无法确认独立冠绝一世胜率，也不保证字段7是纯超凡入圣样本。"
        else:
            info.update(
                scope="Valve 官方英雄周统计",
                rank_chunk=key[0],
                week=key[1],
                note="rank_chunk 段位映射、week 的准确起止日期未核实；默认 week=1 是推定最近索引。百分比由 0..1 的比例乘 100，不是对抗胜率；绝对场次未提供。",
            )
        info["quality"] = self.quality.get(key, {"sampled_heroes": 0})
        if self.raw.get("roster_source") == PUBLIC_STATS_URL:
            info["roster_note"] = "Valve 名单暂不可用；与 OpenDota 返回的英雄名单核对，英雄名可能为英文。"
        if key in self.groups and len(self.groups[key]) < len(self.index.by_id):
            info["coverage_note"] = "部分英雄无样本，排名只包含有有效样本的英雄。"
        return info
