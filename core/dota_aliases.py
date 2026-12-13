"""Hero roster validation and scoped hero/item name resolution."""

from __future__ import annotations

import re
from pathlib import Path

from .util import entity_key, html_text

ALIAS_FILE = Path(__file__).resolve().parents[1] / "assets" / "dota-aliases.json"


def require_int(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError("统计返回了无效整数")
    return value


def key_of(row, hero=True):
    prefix = "npc_dota_hero_" if hero else "item_"
    name = str(row.get("name") or "")
    return name.removeprefix(prefix)


class AliasIndex:
    def __init__(self, rows: list[dict], aliases: dict, hero=True):
        self.by_id = {}
        self.by_key = {}
        self.lookup = {}
        for row in rows:
            if type(row.get("id")) is not int or row["id"] <= 0:
                continue
            key = key_of(row, hero)
            local = html_text(row.get("name_loc") or row.get("name_english_loc") or key)
            english = html_text(row.get("name_english_loc") or key.replace("_", " "))
            item = {**row, "display": local, "english": english, "key": key}
            self.by_id[row["id"]] = item
            self.by_key[key] = item
            names = [
                local,
                english,
                key,
                row.get("name"),
                str(row["id"]),
                *aliases.get(key, []),
            ]
            if not hero and key.startswith("enhancement_"):
                names.extend([local + "附魔", english + " Enchantment"])
            for val in names:
                n = entity_key(val)
                if n:
                    self.lookup.setdefault(n, set()).add(row["id"])
        if not hero:
            for key, item in self.by_key.items():
                if not key.startswith("recipe_"):
                    continue
                product = self.by_key.get(key.removeprefix("recipe_"))
                if not product:
                    continue
                for name in [
                    product["display"],
                    product["english"],
                    *aliases.get(product["key"], []),
                ]:
                    for suffix in ("图纸", " recipe"):
                        self.lookup.setdefault(entity_key(name + suffix), set()).add(
                            item["id"]
                        )

    def resolve(self, name):
        normalized = entity_key(name)
        ids = self.lookup.get(normalized, set())
        if len(ids) == 1:
            return self.by_id[next(iter(ids))], None
        if not ids and len(normalized) >= 2:
            ids = {
                i
                for k, values in self.lookup.items()
                if normalized in k
                for i in values
            }
            if len(ids) == 1:
                return self.by_id[next(iter(ids))], None
        options = [self.label(i) for i in sorted(ids)[:12]]
        return None, {
            "error": "名称不明确，请指定完整名称" if options else "未找到该英雄/物品",
            "query": str(name)[:80],
            "candidates": options,
        }

    def label(self, id):
        r = self.by_id.get(id, {})
        return {
            "id": id,
            "name": r.get("display", str(id)),
            "english": r.get("english", ""),
        }


def hero_index(rows, aliases, *, minimum=100):
    # Match the full current hero roster by ID, never by display name or position.
    if not isinstance(rows, list) or len(rows) < minimum:
        raise ValueError("英雄名单不完整")
    ids, names = set(), set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("无效英雄记录")
        hid = require_int(row.get("id"), 1, 2000)
        name = row.get("name")
        if (
            hid in ids
            or not isinstance(name, str)
            or not re.fullmatch(r"npc_dota_hero_[a-z0-9_]+", name)
            or name in names
        ):
            raise ValueError("英雄名单 ID 或代码异常")
        ids.add(hid)
        names.add(name)
    return AliasIndex(rows, aliases)
