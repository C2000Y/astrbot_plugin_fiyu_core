"""Main database bootstrap, pre-upgrade snapshot and restart recovery."""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from typing import Callable

from . import identity
from .personality import legacy_title
from .util import now

SCHEMA_VERSION = 7

DDL = """
CREATE TABLE IF NOT EXISTS sessions (
 scope TEXT PRIMARY KEY, platform TEXT NOT NULL, platform_id TEXT NOT NULL,
 kind TEXT NOT NULL, location TEXT NOT NULL, persona TEXT NOT NULL, umo TEXT NOT NULL,
 last_seen REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_umo ON sessions(umo);
CREATE TABLE IF NOT EXISTS observed_group_names (
 umo TEXT PRIMARY KEY, name TEXT NOT NULL, last_seen REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS people (
 scope TEXT NOT NULL, uid TEXT NOT NULL, ref TEXT NOT NULL, name TEXT NOT NULL,
 display_name TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
 role TEXT NOT NULL DEFAULT 'member', affinity INTEGER NOT NULL DEFAULT 50,
 blocked INTEGER NOT NULL DEFAULT 0, deny_keywords TEXT NOT NULL DEFAULT '[]',
 deny_reply TEXT NOT NULL DEFAULT '这个我就不回答啦。', last_seen REAL NOT NULL,
 PRIMARY KEY(scope,uid), UNIQUE(scope,ref), FOREIGN KEY(scope) REFERENCES sessions(scope)
);
CREATE TABLE IF NOT EXISTS person_aliases (
 scope TEXT NOT NULL, person_ref TEXT NOT NULL, alias TEXT NOT NULL,
 kind TEXT NOT NULL CHECK(kind IN ('observed','display','imported','manual')),
 first_seen REAL NOT NULL, last_seen REAL NOT NULL,
 PRIMARY KEY(scope,person_ref,alias,kind),
 FOREIGN KEY(scope,person_ref) REFERENCES people(scope,ref) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS alias_scope_name ON person_aliases(scope,alias);
CREATE TABLE IF NOT EXISTS messages (
 seq INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT NOT NULL, ext_id TEXT NOT NULL,
 uid TEXT NOT NULL, ref TEXT NOT NULL, name TEXT NOT NULL, text TEXT NOT NULL,
 ts REAL NOT NULL, directed INTEGER NOT NULL DEFAULT 0, bot INTEGER NOT NULL DEFAULT 0,
 image_count INTEGER NOT NULL DEFAULT 0, explicit INTEGER NOT NULL DEFAULT 0,
 memory_done INTEGER NOT NULL DEFAULT 0, style_done INTEGER NOT NULL DEFAULT 0,
 identity_refs TEXT NOT NULL DEFAULT '{}',
 UNIQUE(scope,ext_id), FOREIGN KEY(scope) REFERENCES sessions(scope)
);
CREATE INDEX IF NOT EXISTS msg_scope_seq ON messages(scope,seq);
CREATE INDEX IF NOT EXISTS msg_pending_mem ON messages(memory_done,scope,seq);
CREATE INDEX IF NOT EXISTS msg_pending_style ON messages(style_done,scope,seq);
CREATE TABLE IF NOT EXISTS chat_assets (
 scope TEXT NOT NULL, asset_id TEXT NOT NULL, message INTEGER NOT NULL,
 uid TEXT NOT NULL, source TEXT NOT NULL, kind TEXT NOT NULL, ts REAL NOT NULL,
 path TEXT NOT NULL DEFAULT '', size INTEGER NOT NULL DEFAULT 0,
 status TEXT NOT NULL DEFAULT 'placeholder', caption TEXT NOT NULL DEFAULT '',
 observation_type TEXT NOT NULL DEFAULT '',
 PRIMARY KEY(scope,asset_id), FOREIGN KEY(message) REFERENCES messages(seq) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS asset_scope_message ON chat_assets(scope,message);
CREATE TABLE IF NOT EXISTS memories (
 id INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT NOT NULL, subject TEXT NOT NULL,
 kind TEXT NOT NULL, topic_key TEXT NOT NULL, title TEXT NOT NULL,
 full_text TEXT NOT NULL, gist TEXT NOT NULL, trace TEXT NOT NULL,
 importance INTEGER NOT NULL, confidence REAL NOT NULL,
 clarity TEXT NOT NULL DEFAULT 'vivid', state TEXT NOT NULL DEFAULT 'active',
 pinned INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL, updated REAL NOT NULL,
 last_recalled REAL, recall_count INTEGER NOT NULL DEFAULT 0, valid_until REAL,
 source_ids TEXT NOT NULL DEFAULT '[]', evidence TEXT NOT NULL DEFAULT '[]',
 revision INTEGER NOT NULL DEFAULT 1, archived_at REAL,
 FOREIGN KEY(scope) REFERENCES sessions(scope)
);
CREATE INDEX IF NOT EXISTS mem_scope ON memories(scope,state,subject,kind,updated);
CREATE UNIQUE INDEX IF NOT EXISTS mem_unique ON memories(scope,subject,kind,topic_key);
CREATE UNIQUE INDEX IF NOT EXISTS mem_scoped_id ON memories(id,scope);
CREATE TABLE IF NOT EXISTS memory_people (
 memory_id INTEGER NOT NULL, scope TEXT NOT NULL, person_ref TEXT NOT NULL,
 PRIMARY KEY(memory_id,person_ref),
 FOREIGN KEY(memory_id,scope) REFERENCES memories(id,scope) ON DELETE CASCADE,
 FOREIGN KEY(scope,person_ref) REFERENCES people(scope,ref) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS mem_people_scope_ref ON memory_people(scope,person_ref,memory_id);
CREATE TABLE IF NOT EXISTS memory_versions (
 version_id INTEGER PRIMARY KEY AUTOINCREMENT, memory_id INTEGER NOT NULL,
 saved REAL NOT NULL, reason TEXT NOT NULL, snapshot TEXT NOT NULL,
 FOREIGN KEY(memory_id) REFERENCES memories(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS vectors (
 memory_id INTEGER PRIMARY KEY, fingerprint TEXT NOT NULL, revision INTEGER NOT NULL,
 vector TEXT NOT NULL, FOREIGN KEY(memory_id) REFERENCES memories(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS styles (
 id INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT NOT NULL, kind TEXT NOT NULL,
 pattern TEXT NOT NULL, norm TEXT NOT NULL, meaning TEXT NOT NULL, example TEXT NOT NULL,
 confidence REAL NOT NULL, status TEXT NOT NULL, count INTEGER NOT NULL DEFAULT 1,
 created REAL NOT NULL, updated REAL NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
 UNIQUE(scope,kind,norm), FOREIGN KEY(scope) REFERENCES sessions(scope)
);
CREATE INDEX IF NOT EXISTS style_scope ON styles(scope,status,kind);
CREATE TABLE IF NOT EXISTS style_batch_evidence (
 style_id INTEGER NOT NULL, signature TEXT NOT NULL, value REAL NOT NULL,
 evidence_kind TEXT NOT NULL, meaning TEXT NOT NULL, confidence REAL NOT NULL,
 PRIMARY KEY(style_id,signature), FOREIGN KEY(style_id) REFERENCES styles(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS style_evidence_messages (
 style_id INTEGER NOT NULL, message_id INTEGER NOT NULL,
 PRIMARY KEY(style_id,message_id), FOREIGN KEY(style_id) REFERENCES styles(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS style_verified_v2 (
 style_id INTEGER NOT NULL, signature TEXT NOT NULL, reason TEXT NOT NULL,
 explicit_definition INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(style_id,signature),
 FOREIGN KEY(style_id,signature) REFERENCES style_batch_evidence(style_id,signature) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS style_versions (
 version_id INTEGER PRIMARY KEY AUTOINCREMENT, style_id INTEGER NOT NULL,
 saved REAL NOT NULL, snapshot TEXT NOT NULL,
 FOREIGN KEY(style_id) REFERENCES styles(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS daily_events (
 day TEXT NOT NULL, scope TEXT NOT NULL, kind TEXT NOT NULL, n INTEGER NOT NULL,
 PRIMARY KEY(day,scope,kind)
);
CREATE TABLE IF NOT EXISTS usage (
 day TEXT NOT NULL, module TEXT NOT NULL, provider TEXT NOT NULL,
 calls INTEGER NOT NULL DEFAULT 0, failures INTEGER NOT NULL DEFAULT 0,
 input_other INTEGER NOT NULL DEFAULT 0, input_cached INTEGER NOT NULL DEFAULT 0,
 output INTEGER NOT NULL DEFAULT 0, estimated INTEGER NOT NULL DEFAULT 0,
 elapsed_ms INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(day,module,provider)
);
CREATE TABLE IF NOT EXISTS image_cache (
 cache_key TEXT PRIMARY KEY, description TEXT NOT NULL, ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS private_usage (
 day TEXT NOT NULL, account_id TEXT NOT NULL, tokens INTEGER NOT NULL DEFAULT 0,
 calls INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(day,account_id)
);
CREATE TABLE IF NOT EXISTS relationship_days (
 scope TEXT NOT NULL, person_ref TEXT NOT NULL, day TEXT NOT NULL, turns INTEGER NOT NULL DEFAULT 1,
 PRIMARY KEY(scope,person_ref,day),
 FOREIGN KEY(scope,person_ref) REFERENCES people(scope,ref) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS habit_observations (
 scope TEXT NOT NULL, person_ref TEXT NOT NULL, topic_key TEXT NOT NULL,
 activity TEXT NOT NULL, category TEXT NOT NULL, period TEXT NOT NULL,
 day TEXT NOT NULL, source_seq INTEGER NOT NULL, signal TEXT NOT NULL, confidence REAL NOT NULL,
 PRIMARY KEY(scope,person_ref,topic_key,day),
 FOREIGN KEY(scope,person_ref) REFERENCES people(scope,ref) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS habit_days ON habit_observations(day);
CREATE TABLE IF NOT EXISTS research_runs (
 id INTEGER PRIMARY KEY AUTOINCREMENT, persona TEXT NOT NULL, day TEXT NOT NULL,
 started REAL NOT NULL, finished REAL, state TEXT NOT NULL, source TEXT NOT NULL DEFAULT '',
 topic TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT '', tokens INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS research_day ON research_runs(day,started);
CREATE TABLE IF NOT EXISTS research_notes (
 id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER NOT NULL UNIQUE, persona TEXT NOT NULL,
 source TEXT NOT NULL, topic TEXT NOT NULL, topic_key TEXT NOT NULL, evidence_key TEXT NOT NULL,
 facts TEXT NOT NULL, opinion TEXT NOT NULL, sources TEXT NOT NULL,
 created REAL NOT NULL, expires REAL NOT NULL, state TEXT NOT NULL DEFAULT 'active',
 FOREIGN KEY(run_id) REFERENCES research_runs(id)
);
CREATE INDEX IF NOT EXISTS research_persona ON research_notes(persona,state,created);
CREATE TABLE IF NOT EXISTS relay_jobs (
 id INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT NOT NULL, uid TEXT NOT NULL,
 request_seq INTEGER NOT NULL, day TEXT NOT NULL, alias TEXT NOT NULL, target_umo TEXT NOT NULL,
 target_scope TEXT NOT NULL, body TEXT NOT NULL, status TEXT NOT NULL,
 created REAL NOT NULL, expires REAL NOT NULL, finished REAL,
 UNIQUE(scope,request_seq), FOREIGN KEY(scope) REFERENCES sessions(scope)
);
CREATE INDEX IF NOT EXISTS relay_scope_day ON relay_jobs(scope,uid,day);
"""


def initialize(
    db: sqlite3.Connection,
    path: Path,
    *,
    backfill_identity: Callable[[sqlite3.Connection], None],
    record_alias: Callable[[sqlite3.Connection, str, str, str, str, float], None],
) -> None:
    """Run on Store's open connection. Both identity hooks must use that same transaction."""
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version not in (0, 1, 2, 3, 4, 5, 6, SCHEMA_VERSION):
        raise ValueError(f"不支持的 Fiyu 数据库版本：{version}")
    db.execute("PRAGMA journal_mode=WAL")
    if version in (1, 2, 3, 4, 5, 6):
        # Snapshot committed pages, including WAL. Failure stops the upgrade.
        backup_dir = path.parent / "upgrade_backups"
        backup_dir.mkdir(exist_ok=True)
        prefix = {1:"v0.1.0-",2:"v0.1.2-",3:"v0.2.0-",4:"v0.3.4-",5:"v0.3.5-",6:"v0.3.6-"}[version]
        tag = "v0.3.7" if version == 6 else ("v0.3.6" if version == 5 else ("v0.3.5" if version == 4 else "v0.2.1"))
        folder = Path(tempfile.mkdtemp(prefix=prefix, dir=backup_dir))
        with closing(sqlite3.connect(folder / f"fiyu-before-{tag}.sqlite3")) as backup:
            db.backup(backup)
            if backup.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("升级前数据库备份校验失败")
        if (path.parent/"config.json").is_file():
            shutil.copy2(path.parent/"config.json",folder/f"config-before-{tag}.json")
    # executescript commits an existing transaction, so BEGIN belongs inside it.
    db.executescript("BEGIN IMMEDIATE;\n" + DDL + identity.DDL)
    if version < 3:
        columns = {r[1] for r in db.execute("PRAGMA table_info(messages)")}
        if "identity_refs" not in columns:
            db.execute("ALTER TABLE messages ADD COLUMN identity_refs TEXT NOT NULL DEFAULT '{}'")
        if version < 2:
            backfill_identity(db)
        columns = {r[1] for r in db.execute("PRAGMA table_info(people)")}
        for col, definition in (
            ("interactions", "INTEGER NOT NULL DEFAULT 0"),
            ("last_interaction", "REAL NOT NULL DEFAULT 0"),
            ("familiarity_override", "TEXT NOT NULL DEFAULT 'auto'"),
            ("habit_opt_in", "INTEGER NOT NULL DEFAULT 0"),
            ("habit_since", "REAL NOT NULL DEFAULT 0"),
        ):
            if col not in columns:
                db.execute(f"ALTER TABLE people ADD COLUMN {col} {definition}")
        # Only retire the role label; preserve affinity, IDs, links and all original prose.
        db.execute("UPDATE people SET role='friend' WHERE role='owner'")
        for p in db.execute("SELECT scope,uid,ref,name,display_name FROM people").fetchall():
            if legacy_title(p["display_name"]):
                record_alias(db,p["scope"],p["ref"],p["display_name"],"imported",now())
                db.execute("UPDATE people SET display_name='' WHERE scope=? AND uid=?", (p["scope"], p["uid"]))
        for a in db.execute("SELECT * FROM person_aliases WHERE kind='manual'").fetchall():
            if legacy_title(a["alias"]):
                record_alias(db,a["scope"],a["person_ref"],a["alias"],"imported",a["first_seen"])
                record_alias(db,a["scope"],a["person_ref"],a["alias"],"imported",a["last_seen"])
                db.execute("DELETE FROM person_aliases WHERE scope=? AND person_ref=? AND alias=? AND kind='manual'",
                           (a["scope"],a["person_ref"],a["alias"]))
    if version < 4:
        identity.backfill(db)
    if version < 6:
        prof_cols = {r[1] for r in db.execute("PRAGMA table_info(identity_profiles)")}
        for col, definition in (
            ("card_json", "TEXT NOT NULL DEFAULT '{}'"),
            ("first_impression", "TEXT NOT NULL DEFAULT ''"),
            ("history_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("pending_json", "TEXT NOT NULL DEFAULT ''"),
            ("processed_sources", "TEXT NOT NULL DEFAULT '[]'"),
            ("last_auto_at", "REAL NOT NULL DEFAULT 0"),
            ("last_attempt_at", "REAL NOT NULL DEFAULT 0"),
            ("versions_json", "TEXT NOT NULL DEFAULT '[]'"),
        ):
            if col not in prof_cols:
                db.execute(f"ALTER TABLE identity_profiles ADD COLUMN {col} {definition}")
    if version < SCHEMA_VERSION:
        if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise ValueError("数据库身份关联升级校验失败")
        db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
    # Uncertain network submissions are never automatically retried after restart.
    db.execute("UPDATE relay_jobs SET status='unknown',body='',finished=? WHERE status='sending'", (now(),))
    db.execute("UPDATE relay_jobs SET status='cancelled',body='',finished=? WHERE status='drafting'", (now(),))
    db.execute("UPDATE research_runs SET state='interrupted',finished=?,reason='实例重启' WHERE state='running'", (now(),))
