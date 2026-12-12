"""Pending learning batches and expression evidence. mark_done joins the caller transaction."""

from __future__ import annotations

import hashlib
import json
import re

from .util import clean, dump, entity_key, normalized, now


class LearningMixin:
    """Stateless Store methods. Only Store.connection owns commit and rollback."""

    def pending(
        self, module: str, count: int, max_age: int, min_count=1, urgent=False
    ) -> list[dict]:
        col = {"memory": "memory_done", "style": "style_done"}[module]
        with self.connection() as db:
            where = f"m.{col}=0" + (
                " AND m.bot=0 AND s.kind='group'" if module == "style" else ""
            )
            rows = db.execute(
                f"""SELECT m.scope, COUNT(*) n, MIN(m.ts) oldest, MAX(m.explicit) urgent
                FROM messages m JOIN sessions s ON s.scope=m.scope WHERE {where}
                GROUP BY m.scope HAVING COUNT(*)>=? OR (COUNT(*)>=? AND MIN(m.ts)<=?) OR (? AND MAX(m.explicit)=1)
                ORDER BY urgent DESC, oldest ASC LIMIT 200""",
                (count, min_count, now() - max_age, int(urgent)),
            )
            return [dict(r) for r in rows]

    def learning_queue(self):
        """Same row/age criteria as pending(), without reading message text."""
        with self.connection() as db:
            result = []
            for module, condition in (("memory","m.memory_done=0"),
                                      ("style","m.style_done=0 AND m.bot=0 AND s.kind='group'")):
                rows = db.execute(f"""SELECT s.*, COUNT(m.seq) n, MIN(m.ts) oldest,
                    MAX(m.explicit) urgent, SUM(CASE WHEN m.bot=0 THEN 1 ELSE 0 END) user_count
                    FROM sessions s JOIN messages m ON m.scope=s.scope WHERE {condition}
                    GROUP BY s.scope ORDER BY oldest""")
                for row in rows:
                    r = dict(row)
                    last = db.execute("SELECT value FROM kv WHERE key=?",
                                      ("learning_last:" + module + ":" + r["scope"],)).fetchone()
                    r.update(module=module, last_success=json.loads(last[0]) if last else None)
                    result.append(r)
            return result

    def batch(self, scope: str, module: str, count: int, max_chars: int) -> list[dict]:
        col = {"memory": "memory_done", "style": "style_done"}[module]
        with self.connection() as db:
            extra = " AND bot=0" if module == "style" else ""
            rows = db.execute(
                f"SELECT * FROM messages WHERE scope=? AND {col}=0{extra} ORDER BY seq LIMIT ?",
                (scope, count),
            )
            out = []
            size = 0
            for row in rows:
                n = len(row["text"]) + len(row["name"]) + 100
                if out and size + n > max_chars:
                    break
                out.append(dict(row))
                size += n
            return out

    def mark_done(self, db, module: str, ids: list[int]) -> None:
        if ids:
            col = {"memory": "memory_done", "style": "style_done"}[module]
            db.executemany(
                f"UPDATE messages SET {col}=1 WHERE seq=?", ((n,) for n in ids)
            )

    def commit_styles(self, scope: str, styles: list[dict], ids: list[int], auto=False, *, min_batches=None):
        with self.connection() as db:
            for s in styles:
                # Legacy/manual import keeps previously documented semantics.
                status = "approved" if auto and min_batches is None and s["confidence"] >= 0.92 else "pending"
                norm = entity_key(s["pattern"])
                if min_batches is not None:
                    sources=sorted(set(s.get("source_ids",[])) & set(ids))
                    if not sources:
                        continue
                    verified=db.execute("SELECT seq FROM messages WHERE scope=? AND bot=0 AND seq IN ("+
                        ",".join("?" for _ in sources)+")",(scope,*sources)).fetchall()
                    if len(verified)!=len(sources):
                        continue
                old = db.execute("SELECT * FROM styles WHERE scope=? AND kind=? AND norm=?",
                                 (scope,s["kind"],norm)).fetchone()
                db.execute(
                    """INSERT INTO styles(scope,kind,pattern,norm,meaning,example,confidence,status,created,updated)
                    VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(scope,kind,norm) DO NOTHING""",
                    (
                        scope,
                        s["kind"],
                        s["pattern"],
                        norm,
                        s["meaning"],
                        s["example"],
                        s["confidence"],
                        status,
                        now(),
                        now(),
                    ),
                )
                item = db.execute("SELECT * FROM styles WHERE scope=? AND kind=? AND norm=?",
                                  (scope,s["kind"],norm)).fetchone()
                if min_batches is None:
                    if old:
                        db.execute("UPDATE styles SET count=count+1,updated=? WHERE id=?", (now(), item["id"]))
                    continue
                sources=sorted(set(s.get("source_ids",[])) & set(ids))
                if not sources or any(db.execute("SELECT 1 FROM style_evidence_messages WHERE style_id=? AND message_id=?",
                        (item["id"],seq)).fetchone() for seq in sources):
                    continue
                # STYLE-01: Repeated identical message text must not accumulate duplicate batches.
                src_texts = [
                    re.sub(r"\d+","#",entity_key(r[0]))[:1200] for r in db.execute(
                        "SELECT text FROM messages WHERE seq IN (" + ",".join("?" for _ in sources) + ")",
                        sources,
                    )
                ]
                prev_texts = {
                    re.sub(r"\d+","#",entity_key(r[0]))[:1200] for r in db.execute(
                        "SELECT m.text FROM style_evidence_messages e JOIN messages m ON m.seq=e.message_id WHERE e.style_id=?",
                        (item["id"],),
                    )
                }
                from difflib import SequenceMatcher
                if src_texts and all(t in prev_texts or any(len(t)>=7 and len(old)>=7 and
                    SequenceMatcher(None,t,old,autojunk=False).ratio()>=.90 for old in prev_texts)
                    for t in src_texts if t):
                    continue
                signature = hashlib.sha256(dump(sources).encode()).hexdigest()
                inserted = db.execute("""INSERT OR IGNORE INTO style_batch_evidence
                    VALUES(?,?,?,?,?,?)""", (item["id"],signature,s["learning_value"],
                    s["evidence_kind"],s["meaning"],s["confidence"])).rowcount
                if inserted:
                    db.executemany("INSERT INTO style_evidence_messages VALUES(?,?)",
                                   ((item["id"],seq) for seq in sources))
                    if s.get("verified_version")==2:
                        db.execute("INSERT OR IGNORE INTO style_verified_v2 VALUES(?,?,?,?)",
                            (item["id"],signature,clean(s.get("learning_reason"),240),int(bool(s.get("explicit_definition")))))
                if inserted and old:
                    db.execute("UPDATE styles SET count=count+1,updated=? WHERE id=?", (now(),item["id"]))
                # Require independent supporting batches and consistent meaning;
                # don't overwrite an administrator's rejection or approval.
                evidence = db.execute("""SELECT e.* FROM style_batch_evidence e
                    JOIN style_verified_v2 v ON v.style_id=e.style_id AND v.signature=e.signature
                    WHERE e.style_id=?""", (item["id"],)).fetchall()
                if (auto and item["status"]=="pending" and len(evidence)>=min_batches
                    and all(e["confidence"]>=0.92 and e["value"]>=0.85 and normalized(e["meaning"])==normalized(item["meaning"]) for e in evidence)):
                    db.execute("UPDATE styles SET status='approved',revision=revision+1 WHERE id=? AND status='pending'", (item["id"],))
            self.mark_done(db, "style", ids)

    def list_styles(self, scope="", q="", status="", offset=0, limit=100) -> list[dict]:
        filt = []
        args = []
        if scope:
            filt.append("scope=?")
            args.append(scope)
        if status:
            filt.append("status=?")
            args.append(status)
        if q:
            filt.append("(pattern LIKE ? OR meaning LIKE ?)")
            args.extend([f"%{q}%"] * 2)
        where = " WHERE " + " AND ".join(filt) if filt else ""
        with self.connection() as db:
            return [
                dict(r)
                for r in db.execute(
                    """SELECT styles.*,
                    (SELECT MAX(e.value) FROM style_batch_evidence e WHERE e.style_id=styles.id) learning_value,
                    (SELECT COUNT(*) FROM style_batch_evidence e WHERE e.style_id=styles.id) verified_batches,
                    (SELECT COUNT(*) FROM style_verified_v2 v WHERE v.style_id=styles.id) verified_v2_batches,
                    (SELECT v.reason FROM style_verified_v2 v WHERE v.style_id=styles.id ORDER BY v.rowid DESC LIMIT 1) learning_reason,
                    (SELECT e.evidence_kind FROM style_batch_evidence e WHERE e.style_id=styles.id ORDER BY e.rowid DESC LIMIT 1) evidence_kind FROM styles"""
                    + where
                    + " ORDER BY updated DESC LIMIT ? OFFSET ?",
                    (*args, limit, offset),
                )
            ]

    def edit_style(self, sid: int, data: dict, action="save"):
        with self.connection() as db:
            old = db.execute("SELECT * FROM styles WHERE id=?", (sid,)).fetchone()
            if old is None:
                raise ValueError("表达模式不存在")
            if action == "delete":
                db.execute("DELETE FROM styles WHERE id=?", (sid,))
                return
            snapshot = dict(old)
            if action == "undo":
                ver = db.execute(
                    "SELECT * FROM style_versions WHERE style_id=? ORDER BY version_id DESC LIMIT 1",
                    (sid,),
                ).fetchone()
                if not ver:
                    raise ValueError("没有可回滚的版本")
                data = json.loads(ver["snapshot"])
                db.execute(
                    "DELETE FROM style_versions WHERE version_id=?",
                    (ver["version_id"],),
                )
            else:
                db.execute(
                    "INSERT INTO style_versions(style_id,saved,snapshot) VALUES(?,?,?)",
                    (sid, now(), dump(snapshot)),
                )
            status = data.get("status", old["status"])
            if status not in ("pending", "approved", "rejected"):
                raise ValueError("审核状态无效")
            pattern = clean(data.get("pattern", old["pattern"]), 100)
            meaning = clean(data.get("meaning", old["meaning"]), 300)
            example = clean(data.get("example", old["example"]), 240)
            if not entity_key(pattern) or not meaning:
                raise ValueError("表达及含义不能为空")
            db.execute(
                "UPDATE styles SET pattern=?,norm=?,meaning=?,example=?,status=?,revision=revision+1,updated=? WHERE id=?",
                (pattern, entity_key(pattern), meaning, example, status, now(), sid),
            )
