"""Administrative group directory; names are metadata, never identity or authority."""
from __future__ import annotations

import re

from .media_policy import MEDIA_LABELS, media_target


GROUP_UMO = re.compile(r"([^:\s]{1,100}):GroupMessage:([^:\s]{1,200})")


def group_ref(umo):
    match = GROUP_UMO.fullmatch(umo) if isinstance(umo, str) else None
    if not match:
        return None
    return {"umo": umo, "kind": "group", "platform_id": match[1], "location": match[2]}


def group_names(row, cfg):
    """Use one priority everywhere, preserving relay commands separately.

    Use a distinct group_display_name field: `display_name` on a membership
    belongs to the PERSON, not the group.
    """
    if row.get("kind") != "group":
        return {}
    umo = row.get("umo", "")
    custom = cfg["access"]["group_labels"].get(umo, "")
    observed = row.get("group_name") or ""
    if observed == row.get("location"):
        observed = ""
    aliases = sorted(alias for alias, target in cfg["relay"]["group_aliases"].items() if target == umo)
    name = custom or observed or (aliases[0] if aliases else "")
    source = "custom" if custom else "platform" if observed else "relay" if aliases else "id"
    return {"group_name": observed, "group_display_name": name,
            "custom_name": custom, "name_source": source, "relay_aliases": aliases}


def session_names(row, cfg):
    names = group_names(row, cfg)
    if names:
        return {**row, **names, "display_name": names["group_display_name"]}
    return dict(row)


def configured_group_refs(cfg):
    """Include explicitly configured full UMOs, without inventing sessions
    for bare OpenIDs whose bot/platform cannot be determined.
    """
    values = [*cfg["access"]["allowed_groups"], *cfg["access"]["group_labels"],
              *cfg["relay"]["group_aliases"].values(), cfg["research"]["session_umo"],
              cfg["budget"]["balance_target_umo"]]
    for binding in cfg["tools"]["kb_bindings"]:
        values.extend(binding["allowed_groups"])
    for kind in MEDIA_LABELS:
        values.extend(cfg["media"][kind]["allowed_groups"])
    return {ref["umo"]: ref for value in values if (ref := group_ref(value))}


def named_directory(directory, cfg):
    rows = [session_names(row, cfg) for row in directory["sessions"]]
    observed = {row["umo"] for row in rows}
    for umo, ref in configured_group_refs(cfg).items():
        if umo not in observed:
            rows.append(session_names({**ref, "platform": "", "last_seen": None, "observed": False}, cfg))
    return {**directory, "sessions": rows}


def group_access(row, cfg):
    access = cfg["access"]
    sources = []
    if access["allow_all_groups"]:
        sources.append("all")
    if row["location"] in access["allowed_groups"]:
        sources.append("raw_id")
    if row["umo"] in access["allowed_groups"]:
        sources.append("umo")
    observed = bool(row.get("observed", True))
    if access["mode"] == "off":
        state = "off"
    elif not observed:
        state = "unobserved"
    elif row.get("platform") not in access["allowed_platforms"]:
        state = "platform_disabled"
    elif not sources:
        state = "unauthorized"
    else:
        state = access["mode"]
    media = []
    for kind, label in MEDIA_LABELS.items():
        settings = cfg["media"][kind]
        listed = row["location"] in settings["allowed_groups"] or row["umo"] in settings["allowed_groups"]
        media.append({"kind": kind, "label": label, "enabled": settings["enabled"],
                      "listed": listed, "authorized": bool(state == "active" and listed
                                                             and settings["enabled"] and media_target(kind, settings))})
    return {"access_state": state, "access_sources": sources, "media": media}


class GroupDirectory:
    def __init__(self, store, config):
        self.store, self.config = store, config

    def list(self, q="", offset=0, limit=50):
        with self.config.lock:
            cfg, revision = self.config.snapshot(), self.config.revision()
        records = self.store.group_summaries()
        observed = {row["umo"] for row in records}
        for umo, ref in configured_group_refs(cfg).items():
            if umo not in observed:
                records.append({**ref, "platform": "", "last_seen": None, "observed": False,
                                "scopes": [], "members": 0, "messages": 0, "memories": 0,
                                "active_memories": 0, "received_today": 0, "replied_today": 0,
                                "replies": 0})
        query = q.strip().casefold()
        result = []
        for row in records:
            row = {**row, **group_names(row, cfg), **group_access(row, cfg)}
            row["scopes"] = [{**scope, "overrides": cfg["sessions"]["overrides"].get(scope["scope"], {})}
                             for scope in row["scopes"]]
            haystack = " ".join([row["umo"], row["group_display_name"], row["group_name"],
                                 *row["relay_aliases"], *(scope["persona"] for scope in row["scopes"])])
            if not query or query in haystack.casefold():
                result.append(row)
        result.sort(key=lambda row: (-(row["last_seen"] or 0), row["umo"]))
        return {"items": result[offset:offset+limit], "total": len(result), "revision": revision}

    def members(self, umo, q="", offset=0, limit=60):
        if not group_ref(umo):
            raise ValueError("需要完整群聊 UMO")
        rows = self.store.group_members(umo, q)
        return {"items": rows[offset:offset+limit], "total": len(rows)}

    def save_label(self, umo, name, revision):
        if not group_ref(umo) or type(name) is not str or len(name.strip()) > 80:
            raise ValueError("需要有效的完整群聊 UMO，且显示名称不超过80字符")
        cfg = self.config.snapshot()
        labels = cfg["access"]["group_labels"]
        if name.strip():
            labels[umo] = name.strip()
        else:
            labels.pop(umo, None)
        # Same revision check and backup mechanism as Config Center. A name
        # change never modifies allowlists, roles, memories or relay commands.
        return self.config.save(cfg, revision)
