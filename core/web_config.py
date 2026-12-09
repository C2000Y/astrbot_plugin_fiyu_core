"""Configuration for the bounded, read-only public web providers."""
from __future__ import annotations

import copy
import math
import re
from urllib.parse import urlsplit

PROVIDERS = ("tinyfish", "tavily", "exa", "firecrawl", "baidu", "bilibili")
LABELS = {"tinyfish": "TinyFish", "tavily": "Tavily", "exa": "Exa",
          "firecrawl": "Firecrawl", "baidu": "百度", "bilibili": "B 站基础 API"}
AUTO_QUOTA = {"tavily", "firecrawl"}
QUOTA_HOSTS = {
    "tinyfish": {"api.search.tinyfish.ai", "api.fetch.tinyfish.ai"},
    "exa": {"api.exa.ai"}, "baidu": {"qianfan.baidubce.com"},
}
EXA_TYPES = ("auto", "lite", "deep-lite", "deep")
QUERY_LIMITS = {
    "quick": {"searches": 1, "reads": 1, "requests": 3, "seconds": 25, "evidence_tokens": 1500},
    "standard": {"searches": 2, "reads": 2, "requests": 5, "seconds": 60, "evidence_tokens": 3000},
    "deep": {"searches": 4, "reads": 4, "requests": 8, "seconds": 90, "evidence_tokens": 6000},
}
QUERY_FIELD_LIMITS = {
    "searches": (1, 8), "reads": (1, 8), "requests": (1, 12),
    "seconds": (5, 120), "evidence_tokens": (400, 12000),
}


def valid_quota_url(name, value):
    if not isinstance(value, str) or len(value) > 300:
        return False
    try:
        url = urlsplit(value)
        return (url.scheme == "https" and url.netloc in QUOTA_HOSTS.get(name, ())
                and not url.query and not url.fragment
                and bool(re.fullmatch(r"/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*/?", url.path))
                and value == url.geturl())
    except ValueError:
        return False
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
            "manual_reset_days": 0,
        }
        if name in QUOTA_HOSTS:
            result[name].update(quota_url="", quota_auth="native", quota_total_path="",
                                quota_used_path="", quota_remaining_path="", quota_interval=60)
        if name == "exa":
            result[name]["search_type"] = "auto"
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
                choices = ("unknown", "manual", "percent") + (("auto",) if name in AUTO_QUOTA or name in QUOTA_HOSTS else ())
                valid = val in choices
            elif key == "search_type":
                valid = val in EXA_TYPES
            elif key == "quota_url":
                valid = val == "" or valid_quota_url(name, val)
            elif key == "quota_auth":
                valid = val in ("native", "bearer", "api_key")
            elif key.endswith("_path"):
                valid = isinstance(val, str) and len(val) <= 120 and (not val or bool(
                    re.fullmatch(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+){0,7}", val)))
            elif key == "quota_interval":
                valid = type(val) is int and 1 <= val <= 1440
            elif key == "manual_reset_days":
                valid = type(val) is int and 0 <= val <= 90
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
        if p["quota_mode"] == "auto" and name in QUOTA_HOSTS and not (
                p["quota_url"] and p["quota_total_path"]
                and (p["quota_used_path"] or p["quota_remaining_path"])):
            raise ValueError("自定义额度需 HTTPS 地址、总次数和已用或剩余次数字段：" + name)
        defaults[name] = p
    tiers = settings["query_limits"]
    limits = QUERY_FIELD_LIMITS
    if set(tiers) - set(QUERY_LIMITS):
        raise ValueError("查询档位无效")
    rules = copy.deepcopy(QUERY_LIMITS)
    for name, fields in tiers.items():
        if (not isinstance(fields, dict) or any(key not in limits or type(val) is not int
                or not limits[key][0] <= val <= limits[key][1] for key, val in fields.items())):
            raise ValueError("查询档位上限无效：" + name)
        rules[name].update(fields)
    settings["query_limits"] = rules
    texts = settings["ack_texts"]
    if len(texts) > 20 or any(not isinstance(s, str) or not 1 <= len(s.strip()) <= 80 for s in texts):
        raise ValueError("等待提示需为最多20条、每条1–80字的文本")
    settings["ack_texts"] = list(dict.fromkeys(s.strip() for s in texts))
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
