"""Token pools by call purpose, independent of the selected model vendor.

The old reply variants remain historical accounting categories only. Keeping
classification at this boundary allows the existing usage table to survive an
upgrade without rewriting or losing today's already consumed budget.
"""
from __future__ import annotations

REPLY_MODULES = ("reply", "reply_casual", "reply_deep")
POOL_FIELDS = {"chat": "chat_daily_tokens", "auxiliary": "aux_daily_tokens"}
POOL_LABELS = {"chat": "主聊天", "auxiliary": "辅助任务"}


def budget_pool(module):
    return "chat" if module in REPLY_MODULES else "auxiliary"


def pool_used(usage, pool):
    return sum(tokens for module, tokens in usage.get("module_tokens", {}).items()
               if budget_pool(module) == pool)


def legacy_split(total):
    """Keep the prior finite limit, allocating 80% to conversations.

    0 is unlimited, -1 disables a pool. The one-token corner case must not
    inadvertently make either pool unlimited.
    """
    if total == 0:
        return 0, 0
    if total == 1:
        return 1, -1
    main = min(total - 1, max(1, total * 4 // 5))
    return main, total - main


def budget_snapshot(settings, usage, reservations=None):
    reservations = reservations or {}
    result = {}
    for pool, field in POOL_FIELDS.items():
        used = pool_used(usage, pool)
        reserved = int(reservations.get(pool, 0))
        limit = settings[field]
        result[pool] = {
            "used": used, "limit": limit, "reserved": reserved,
            "remaining": None if limit == 0 else max(0, limit - used - reserved),
            "disabled": limit < 0,
            "exhausted": limit < 0 or (limit > 0 and used + reserved >= limit),
            "background_paused": pool == "auxiliary" and (limit < 0 or (
                limit > 0 and used + reserved >= limit * settings["soft_ratio"])),
        }
    return result
