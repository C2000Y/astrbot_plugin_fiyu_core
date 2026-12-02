"""Typed, deterministic analytics over validated Dota snapshots.

No model-provided expressions or SQL. Column availability depends on the actual
source; never substitute a different segment, zeros or an unrelated snapshot.
"""
from __future__ import annotations

RANK_METRICS = {
    "win_rate": ("rate", "百分点", ("public", "weekly")),
    "picks": ("picks", "次", ("public",)),
    "wins": ("wins", "次", ("public",)),
    "pick_share": ("share", "百分点", ("public",)),
    "pick_rate": ("pick", "百分点", ("weekly",)),
    "ban_rate": ("ban", "百分点", ("weekly",)),
}
TREND_METRICS = {
    "win_rate_change": "win_rate",
    "abs_win_rate_change": "win_rate",
    "pick_rate_change": "pick_rate",
    "ban_rate_change": "ban_rate",
    "pick_share_change": "pick_share",
    "picks_change": "picks",
    "wins_change": "wins",
}


def metric_value(snapshot, key, hid, metric):
    name, _unit, sources = RANK_METRICS[metric]
    if snapshot.source not in sources:
        raise ValueError("所选数据源不提供该排序字段")
    row = snapshot.groups[key][hid]
    if name == "share":
        return row["picks"] / snapshot.quality[key]["total_picks"] * 100
    return row[name] * 100 if name in ("rate", "pick", "ban") else row[name]


def candidate_ids(snapshot, key, *, heroes=None, min_picks=0,
                  min_win_rate=0, max_win_rate=100):
    if (type(min_picks) is not int or min_picks < 0
            or type(min_win_rate) not in (int, float) or type(max_win_rate) not in (int, float)
            or not 0 <= min_win_rate <= max_win_rate <= 100):
        raise ValueError("无效统计筛选条件")
    if min_picks and snapshot.source != "public":
        raise ValueError("此数据源没有绝对样本量，不能筛选最低选取次数")
    ids = set(snapshot.groups[key])
    if heroes:
        if not isinstance(heroes, (list, tuple)) or len(heroes) > 30:
            raise ValueError("英雄筛选最多30项")
        resolved = set()
        for name in heroes:
            row, err = snapshot.index.resolve(name)
            if err:
                raise ValueError("筛选名单有未识别或不明确的英雄")
            resolved.add(row["id"])
        ids &= resolved
    return {hid for hid in ids
            if min_win_rate <= snapshot.rate(hid, key) * 100 <= max_win_rate
            and (not min_picks or snapshot.groups[key][hid]["picks"] >= min_picks)}


def ranking(snapshot, key, order, limit, *, sort_by="win_rate", **filters):
    if sort_by not in RANK_METRICS or snapshot.source not in RANK_METRICS[sort_by][2]:
        return {"error": "当前数据源不支持该排序字段", "available_fields":
                [name for name, spec in RANK_METRICS.items() if snapshot.source in spec[2]]}
    try:
        ids = candidate_ids(snapshot, key, **filters)
    except ValueError as exc:
        return {"error": str(exc)}
    if order not in ("asc", "desc"):
        return {"error": "当前值排序仅支持 asc 或 desc"}
    sign = -1 if order == "desc" else 1
    ranked = sorted(ids, key=lambda hid: (sign * metric_value(snapshot, key, hid, sort_by), hid))
    return {
        "sort_by": sort_by, "order": order, "matched_heroes": len(ids),
        "sort_unit": "次" if sort_by in ("picks", "wins") else "%",
        "ranking": [{**snapshot.row(hid, key),
                     "sort_value": round(metric_value(snapshot, key, hid, sort_by), 4)}
                    for hid in ranked[:limit]],
        **({"metric_note": "选取占比是英雄选取次数占全部英雄选取次数的比例，不是每场登场率。"}
           if sort_by == "pick_share" else {}),
    }


def compare(snapshot, key, old, old_key, hero, limit, order, *,
            sort_by="win_rate_change", heroes=None, min_picks=0,
            min_win_rate=0, max_win_rate=100, min_abs_change=0):
    if sort_by not in TREND_METRICS:
        return {"error": "不支持该变化字段"}
    base = TREND_METRICS[sort_by]
    if snapshot.source not in RANK_METRICS[base][2] or old.source != snapshot.source:
        return {"error": "当前来源不支持所选变化字段",
                "available_fields": [m for m, spec in TREND_METRICS.items()
                                     if snapshot.source in RANK_METRICS[spec][2]]}
    if order not in ("asc", "desc", "both") or (order == "both" and sort_by.startswith("abs_")):
        return {"error": "both 仅用于有正负方向的变化；绝对变化请用 asc/desc"}
    if type(min_abs_change) not in (int, float) or not 0 <= min_abs_change <= 10**12:
        return {"error": "最小绝对变化范围无效"}
    try:
        ids = candidate_ids(snapshot, key, heroes=heroes, min_picks=min_picks,
                            min_win_rate=min_win_rate, max_win_rate=max_win_rate)
        ids &= candidate_ids(old, old_key, min_picks=min_picks)
    except ValueError as exc:
        return {"error": str(exc)}
    if hero:
        item, err = snapshot.index.resolve(hero)
        if err:
            return err
        ids &= {item["id"]}
    if not ids:
        return {"error": "两个时期没有共同且满足筛选条件的有效英雄样本"}
    values = {hid: (metric_value(snapshot, key, hid, base), metric_value(old, old_key, hid, base))
              for hid in ids}
    delta = {hid: current - previous for hid, (current, previous) in values.items()}
    ids = {hid for hid in ids if abs(delta[hid]) >= min_abs_change}

    def records(selected):
        out = []
        for hid in selected[:limit]:
            previous = old.row(hid, old_key)
            current, before = values[hid]
            row = {**snapshot.row(hid, key), "previous_pct": previous["win_rate_pct"],
                   "delta_percentage_points": round((snapshot.rate(hid, key) - old.rate(hid, old_key)) * 100, 2),
                   "current_metric": round(current, 4), "previous_metric": round(before, 4),
                   "metric_change": round(delta[hid], 4),
                   "sort_value": round(abs(delta[hid]) if sort_by.startswith("abs_") else delta[hid], 4)}
            if "picks" in previous:
                row["previous_picks"] = previous["picks"]
            out.append(row)
        return out

    meta = {"compared_heroes": len(ids), "sort_by": sort_by, "order": order,
            "metric_unit": RANK_METRICS[base][1]}
    if base == "pick_share":
        meta["metric_note"] = "选取占比变化，不是每场登场率变化。"
    if order == "both":
        up = sorted((hid for hid in ids if delta[hid] > 0), key=lambda hid: (-delta[hid], hid))
        down = sorted((hid for hid in ids if delta[hid] < 0), key=lambda hid: (delta[hid], hid))
        return {**meta, "rising": records(up), "falling": records(down),
                "rising_count": len(up), "falling_count": len(down)}
    sign = -1 if order == "desc" else 1
    ordered = sorted(ids, key=lambda hid: (sign * (abs(delta[hid]) if sort_by.startswith("abs_") else delta[hid]), hid))
    return {**meta, "rows": records(ordered)}
