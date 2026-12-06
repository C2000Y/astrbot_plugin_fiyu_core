"""Configuration for the bounded, read-only public web providers."""
from __future__ import annotations

import copy
import math

PROVIDERS = ("tinyfish", "tavily", "exa", "firecrawl", "baidu", "bilibili")
LABELS = {"tinyfish": "TinyFish", "tavily": "Tavily", "exa": "Exa",
          "firecrawl": "Firecrawl", "baidu": "百度", "bilibili": "B 站基础 API"}
AUTO_QUOTA = {"tavily", "firecrawl"}
ROUTES = {
    "search": ["tinyfish", "tavily", "exa", "firecrawl", "baidu"],
    "reddit_search": ["tinyfish", "tavily", "firecrawl", "exa", "baidu"],
    "read": ["tinyfish", "firecrawl", "tavily", "exa"],
    "reddit_read": ["tinyfish", "firecrawl", "tavily", "exa"],
    "bili_basic": ["bilibili", "tinyfish", "firecrawl", "exa"],
    "bili_deep": ["firecrawl", "tinyfish", "exa"],
    "bili_opus": ["firecrawl", "tinyfish", "exa"],
}
ROUTE_LABELS = {"search": "通用搜索", "reddit_search": "Reddit 搜索",
    "read": "通用网页读取", "reddit_read": "Reddit 正文 / 评论",
    "bili_basic": "B 站视频基础", "bili_deep": "B 站视频深度", "bili_opus": "B 站图文 / 专栏"}


def provider_defaults():
    result = {}
    for name in PROVIDERS:
        result[name] = {
            "enabled": True, "credential_source": "auto",
            "quota_mode": "auto" if name in AUTO_QUOTA else "unknown",
            "manual_total": 0.0, "manual_remaining": 0.0, "manual_percent": 100.0,
            "minimum_remaining_percent": 5.0,
            "timeout_seconds": 18 if name == "tinyfish" else 12,
            "minute_limit": 10, "hour_limit": 100, "day_limit": 150,
            "read_minute_limit": 10, "read_hour_limit": 100, "read_day_limit": 150,
            "max_results": 6, "cooldown_seconds": 120,
        }
    # Search and fetch have separate free windows. Zero is an unset local
    # window (not zero remaining); these two documented free ceilings remain
    # enforced even when an administrator supplies higher limits.
    result["tinyfish"].update(minute_limit=30, hour_limit=500, day_limit=0,
        read_minute_limit=150, read_hour_limit=0, read_day_limit=1000)
    result["bilibili"].update(timeout_seconds=8, minute_limit=10,
        hour_limit=60, day_limit=200, read_minute_limit=10,
        read_hour_limit=60, read_day_limit=200, quota_mode="unknown")
    return result


def limits_for(name, settings, operation):
    prefix = "read_" if name == "tinyfish" and operation == "read" else ""
    values = tuple(settings[prefix + key] for key in ("minute_limit", "hour_limit", "day_limit"))
    if name == "tinyfish":
        ceilings = (150, 0, 1000) if operation == "read" else (30, 500, 0)
        values = tuple(min(v, c) if v and c else v or c for v, c in zip(values, ceilings))
    return values


def validate_web(settings):
    defaults = provider_defaults()
    raw = settings["providers"]
    if set(raw) - set(PROVIDERS):
        raise ValueError("联网供应商不在支持列表中")
    for name, values in raw.items():
        if not isinstance(values, dict) or set(values) - set(defaults[name]):
            raise ValueError("联网供应商配置含未知字段：" + name)
        p = {**defaults[name], **values}
        for key, val in p.items():
            if key == "enabled":
                valid = type(val) is bool
            elif key == "credential_source":
                valid = val in ("auto", "astrbot", "local")
            elif key == "quota_mode":
                choices = ("unknown", "manual", "percent") + (("auto",) if name in AUTO_QUOTA else ())
                valid = val in choices
            elif key in ("manual_total", "manual_remaining", "manual_percent", "minimum_remaining_percent"):
                cap = 100 if "percent" in key else 10**9
                valid = type(val) in (int, float) and 0 <= val <= cap and math.isfinite(val)
            elif key == "timeout_seconds":
                valid = type(val) is int and 2 <= val <= 60
            elif key == "max_results":
                valid = type(val) is int and 1 <= val <= 10
            elif key == "cooldown_seconds":
                valid = type(val) is int and 10 <= val <= 86400
            else:
                valid = type(val) is int and 0 <= val <= 100000
            if not valid:
                raise ValueError("联网配置值无效：" + name + "." + key)
        if p["quota_mode"] == "manual" and p["manual_total"] <= 0:
            raise ValueError("手动总额度须大于零：" + name)
        defaults[name] = p
    settings["providers"] = defaults
    configured = settings["routes"]
    if set(configured) - set(ROUTES):
        raise ValueError("联网场景无效")
    routes = copy.deepcopy(ROUTES)
    for key, order in configured.items():
        if (not isinstance(order, list) or len(order)>len(ROUTES[key])
                or any(not isinstance(p, str) or p not in ROUTES[key] for p in order)
                or len(set(order))!=len(order)):
            raise ValueError("场景供应商顺序无效：" + key)
        routes[key] = order
    settings["routes"] = routes
    return settings
