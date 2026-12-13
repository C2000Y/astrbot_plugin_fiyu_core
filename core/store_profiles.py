"""Identity profile sources, review, version history and reply visibility."""

from __future__ import annotations

import json

from . import identity
from .util import clean, dump, entity_key, now


class ProfileMixin:
    """Stateless Store methods. Only Store.connection owns commit and rollback."""

    @staticmethod
    def _decode_profile(row):
        if row is None:
            return None
        p = dict(row)
        def load(raw, fallback):
            try:
                val = json.loads(raw) if raw else fallback
                return val if isinstance(val, type(fallback)) else fallback
            except (ValueError, TypeError):
                return fallback
        p["source_ids"] = load(p.get("source_ids"), [])
        p["card"] = load(p.get("card_json"), {})
        p["history"] = load(p.get("history_json"), [])
        p["pending"] = load(p.get("pending_json"), {}) or None
        p["processed_sources"] = load(p.get("processed_sources"), [])
        p["versions"] = load(p.get("versions_json"), [])
        p.setdefault("first_impression", "")
        p.setdefault("last_auto_at", 0)
        p.setdefault("last_attempt_at", 0)
        return p

    def list_profile_candidates(self):
        with self.connection() as db:
            return [dict(r) for r in db.execute(
                "SELECT identity_id, persona FROM identity_relationships ORDER BY identity_id, persona LIMIT 2000"
            )]

    def get_identity_profile(self, gid, persona):
        with self.connection() as db:
            row = db.execute(
                "SELECT * FROM identity_profiles WHERE identity_id=? AND persona=?", (gid, persona)
            ).fetchone()
            return self._decode_profile(row)

    def profile_sources(self, gid, persona, limit=20):
        with self.connection() as db:
            return self._profile_sources(db, gid, persona, limit)

    @staticmethod
    def _profile_sources(db, gid, persona, limit=20):
        rows = [dict(r) for r in db.execute("""SELECT m.id,m.revision,m.kind,m.title,m.gist,m.scope,m.updated,s.umo,p.uid
                FROM memories m
                JOIN identity_memberships im ON im.scope=m.scope AND im.person_ref=m.subject
                JOIN sessions s ON s.scope=m.scope JOIN people p ON p.scope=m.scope AND p.ref=m.subject
                WHERE im.identity_id=? AND s.persona=? AND m.state='active' AND p.blocked=0
                AND (m.kind IN ('core','profile','experience') OR (m.kind='habit' AND p.habit_opt_in=1))
                AND (m.valid_until IS NULL OR m.valid_until>?)
                AND NOT EXISTS(SELECT 1 FROM memory_people mp WHERE mp.memory_id=m.id AND mp.person_ref!=m.subject)
                ORDER BY CASE WHEN m.kind IN ('core','profile') THEN 0 ELSE 1 END,
                         m.importance DESC, m.updated DESC LIMIT ?""", (gid, persona, now(), max(1, min(50, int(limit or 20)))))]
        # Deduplicate materially identical gist entries so repeated facts don't inflate thresholds.
        deduped, seen = [], set()
        for r in rows:
            sig = (r["kind"], entity_key(r["gist"] or r["title"]))
            if sig[1] and sig in seen:
                continue
            seen.add(sig)
            deduped.append(r)
        return deduped

    def save_identity_profile(self, gid, persona, summary, sources, expected=None, *,
                              card=None, first_impression=None, history=None,
                              processed_sources=None, last_auto_at=None,
                              clear_pending=True, reason="manual"):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM identity_relationships WHERE identity_id=? AND persona=?", (gid,persona)).fetchone():
                raise ValueError("未找到该身份的人格关系")
            prior = db.execute("SELECT * FROM identity_profiles WHERE identity_id=? AND persona=?", (gid,persona)).fetchone()
            if expected is not None and expected != (prior["revision"] if prior else 0):
                raise ValueError("认知概述已变化，请刷新后重试")
            if not summary:
                db.execute("DELETE FROM identity_profiles WHERE identity_id=? AND persona=?", (gid,persona))
                return
            valid = {r["id"]: r["revision"] for r in self._profile_sources(db, gid, persona, 50)}
            if any(valid.get(s["id"]) != s["revision"] for s in sources):
                raise ValueError("来源记忆已变化，请重新生成概述")
            prior_dec = self._decode_profile(prior) if prior else None
            versions = list(prior_dec["versions"]) if prior_dec else []
            if prior_dec and prior_dec.get("summary"):
                versions.append({
                    "saved": now(),
                    "reason": clean(reason, 40) or "edit",
                    "summary": prior_dec["summary"],
                    "source_ids": prior_dec["source_ids"],
                    "card": prior_dec["card"],
                    "first_impression": prior_dec["first_impression"],
                    "history": prior_dec["history"],
                })
                versions = versions[-15:]
            final_card = card if card is not None else (prior_dec["card"] if prior_dec else {})
            if first_impression is not None:
                final_first = clean(first_impression, 300)
            else:
                final_first = prior_dec["first_impression"] if prior_dec else ""
            final_history = history if history is not None else (prior_dec["history"] if prior_dec else [])
            final_processed = (
                processed_sources if processed_sources is not None
                else (prior_dec["processed_sources"] if prior_dec else [{"id": s["id"], "revision": s["revision"]} for s in sources])
            )
            final_pending = "" if clear_pending else (prior["pending_json"] if prior else "")
            final_auto_at = last_auto_at if last_auto_at is not None else (prior["last_auto_at"] if prior else 0)
            db.execute("""INSERT INTO identity_profiles(
                identity_id,persona,summary,source_ids,updated,card_json,first_impression,
                history_json,pending_json,processed_sources,last_auto_at,versions_json)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(identity_id,persona) DO UPDATE SET
                summary=excluded.summary,source_ids=excluded.source_ids,updated=excluded.updated,
                card_json=excluded.card_json,first_impression=excluded.first_impression,
                history_json=excluded.history_json,pending_json=excluded.pending_json,
                processed_sources=excluded.processed_sources,last_auto_at=excluded.last_auto_at,
                versions_json=excluded.versions_json,revision=revision+1""",
                (gid, persona, clean(summary, 1600), dump(sources), now(),
                 dump(final_card), final_first, dump(final_history[-30:]), final_pending,
                 dump(final_processed), final_auto_at, dump(versions)))

    def save_pending_profile(self, gid, persona, pending_payload, *, processed_sources=None, last_auto_at=None):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM identity_relationships WHERE identity_id=? AND persona=?", (gid, persona)).fetchone():
                raise ValueError("未找到该身份的人格关系")
            prior = db.execute("SELECT * FROM identity_profiles WHERE identity_id=? AND persona=?", (gid, persona)).fetchone()
            ts = now()
            auto_at = last_auto_at if last_auto_at is not None else ts
            if prior:
                db.execute("""UPDATE identity_profiles SET pending_json=?, processed_sources=?, last_auto_at=?,
                    revision=revision+1 WHERE identity_id=? AND persona=?""",
                    (dump(pending_payload), dump(processed_sources or []), auto_at, gid, persona))
            else:
                db.execute("""INSERT INTO identity_profiles(
                    identity_id,persona,summary,source_ids,updated,pending_json,processed_sources,last_auto_at)
                    VALUES(?,?,?,?,?,?,?,?)""",
                    (gid, persona, "", "[]", ts, dump(pending_payload), dump(processed_sources or []), auto_at))

    def approve_pending_profile(self, gid, persona, expected=None):
        with self.connection() as db:
            row = db.execute("SELECT * FROM identity_profiles WHERE identity_id=? AND persona=?", (gid, persona)).fetchone()
            if not row:
                raise ValueError("未找到待审核认知卡")
            dec = self._decode_profile(row)
            if expected is not None and expected != dec["revision"]:
                raise ValueError("认知卡已变化，请刷新后重试")
            pending = dec.get("pending")
            if not isinstance(pending, dict) or not pending.get("summary"):
                raise ValueError("当前没有待审核的认知卡预览")
            sources = [{"id": s["id"], "revision": s["revision"]} for s in pending.get("sources", [])]
            history = list(dec.get("history") or [])
            if pending.get("change_note"):
                history.append({
                    "at": pending.get("generated_at") or now(),
                    "change": pending["change_note"],
                    "source_ids": [s["id"] for s in sources],
                })
            first = pending.get("first_impression", "")
        self.save_identity_profile(
            gid, persona, pending["summary"], sources, expected,
            card=pending.get("card") or {}, first_impression=first,
            history=history[-30:], processed_sources=pending.get("all_sources") or dec["processed_sources"],
            last_auto_at=dec.get("last_auto_at") or now(), clear_pending=True, reason="approve_pending",
        )

    def reject_pending_profile(self, gid, persona, expected=None):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT revision FROM identity_profiles WHERE identity_id=? AND persona=?", (gid, persona)).fetchone()
            if not prior:
                raise ValueError("未找到认知卡记录")
            if expected is not None and expected != prior[0]:
                raise ValueError("认知卡已变化，请刷新后重试")
            db.execute("UPDATE identity_profiles SET pending_json='', revision=revision+1 WHERE identity_id=? AND persona=?",
                       (gid, persona))

    def rollback_identity_profile(self, gid, persona, expected=None):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM identity_profiles WHERE identity_id=? AND persona=?", (gid, persona)).fetchone()
            if not row:
                raise ValueError("未找到认知卡记录")
            dec = self._decode_profile(row)
            if expected is not None and expected != dec["revision"]:
                raise ValueError("认知卡已变化，请刷新后重试")
            versions = list(dec.get("versions") or [])
            if not versions:
                raise ValueError("没有可回退的历史版本")
            prev = versions.pop()
            db.execute("""UPDATE identity_profiles SET summary=?, source_ids=?, card_json=?,
                first_impression=?, history_json=?, versions_json=?, updated=?, revision=revision+1
                WHERE identity_id=? AND persona=?""",
                (clean(prev.get("summary", ""), 1600), dump(prev.get("source_ids", [])),
                 dump(prev.get("card", {})), clean(prev.get("first_impression", ""), 300),
                 dump(prev.get("history", [])), dump(versions), now(), gid, persona))

    def mark_profile_attempt(self, gid, persona, at=None):
        ts = now() if at is None else at
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM identity_relationships WHERE identity_id=? AND persona=?", (gid, persona)).fetchone():
                return
            prior = db.execute("SELECT 1 FROM identity_profiles WHERE identity_id=? AND persona=?", (gid, persona)).fetchone()
            if prior:
                db.execute("UPDATE identity_profiles SET last_attempt_at=? WHERE identity_id=? AND persona=?", (ts, gid, persona))
            else:
                db.execute("""INSERT INTO identity_profiles(identity_id,persona,summary,source_ids,updated,last_attempt_at)
                    VALUES(?,?,'','[]',?,?)""", (gid, persona, ts, ts))

    def profile_for_reply(self, scope, ref, blocked_uids=(), allowed_uids=(), platforms=()):
        """An approved summary is usable only if every cited fact remains
        visible here. Cross-group and unshared private evidence cannot leak
        through a global identity's derived summary.
        """
        with self.connection() as db:
            own=identity.affiliation(db,scope,ref)
            if not own:
                return ""
            profile=db.execute("SELECT * FROM identity_profiles WHERE identity_id=? AND persona=?",
                               (own["identity_id"],own["persona"])).fetchone()
            if not profile or not profile["summary"]:
                return ""
            dec = self._decode_profile(profile)
            sources = dec["source_ids"]
            if not sources:
                return ""
            sharing={r["identity_id"] for r in identity.bound_accounts(db,own["identity_id"]) if r["share_private"]}
            if sharing:
                sharing.add(own["identity_id"])
            current=identity.account_for_scope(db,scope)
            for source in sources:
                fact=db.execute("""SELECT m.*,s.platform,s.platform_id,s.kind session_kind,p.uid,p.blocked,p.habit_opt_in
                    FROM memories m JOIN sessions s ON s.scope=m.scope
                    JOIN people p ON p.scope=m.scope AND p.ref=m.subject
                    JOIN identity_memberships im ON im.scope=m.scope AND im.person_ref=m.subject
                    WHERE m.id=? AND im.identity_id=? AND s.persona=?
                    AND NOT EXISTS(SELECT 1 FROM memory_people mp WHERE mp.memory_id=m.id AND mp.person_ref!=m.subject)""",
                    (source["id"],own["identity_id"],own["persona"])).fetchone()
                if (not fact or fact["revision"]!=source["revision"] or fact["state"]!="active"
                    or fact["kind"] not in ("profile","core","experience","habit")
                    or (fact["kind"]=="habit" and not fact["habit_opt_in"])
                    or fact["blocked"] or fact["uid"] in blocked_uids
                    or fact["valid_until"] is not None and fact["valid_until"]<=now()):
                    return ""
                if fact["scope"] != scope and not (current in sharing and fact["session_kind"]=="private"
                    and fact["kind"] in ("profile","core")
                    and fact["uid"] in allowed_uids and fact["platform"] in platforms
                    and identity.global_id(fact["platform"],fact["platform_id"],fact["uid"]) in sharing):
                    return ""
            from .cognition import compact_cognition_for_reply
            return compact_cognition_for_reply(dec)
