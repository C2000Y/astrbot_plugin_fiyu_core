"""Single session/actor access policy for routing, learning and media.

An identity association is never an access grant. Permissions still use
the actual adapter account and the actual session of the current event.
"""
from __future__ import annotations


def actor(meta):
    return meta.get("uid",meta.get("location",""))


def private_whitelisted(meta,cfg):
    return meta["kind"]=="private" and actor(meta) in cfg["access"]["private_users"]


def trusted_features(meta,cfg):
    """Open-private guests get text conversation, not private capabilities."""
    return meta["kind"]!="private" or private_whitelisted(meta,cfg)


def session_managed(meta,cfg):
    access=cfg["access"]
    if access["mode"]=="off" or meta["platform"] not in access["allowed_platforms"]:
        return False
    if meta["platform"]=="weixin_oc" and meta["kind"]!="private":
        return False
    if meta["kind"]=="private":
        return access["private_enabled"] and (access["private_open"] or private_whitelisted(meta,cfg))
    if meta["kind"]=="group":
        return (access["allow_all_groups"] or meta["location"] in access["allowed_groups"]
                or meta["umo"] in access["allowed_groups"])
    return False


def allowed(meta,cfg):
    return session_managed(meta,cfg) and actor(meta) not in cfg["access"]["blocked_users"]
