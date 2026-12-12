"""Store contract on synthetic SQLite databases, also runnable against the prior tree."""
from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import threading
import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from astrbot_plugin_fiyu_core.core.chat_history import ChatHistory
from astrbot_plugin_fiyu_core.core.config import defaults
from astrbot_plugin_fiyu_core.core.identity import global_id
from astrbot_plugin_fiyu_core.core.media import MediaLedger
from astrbot_plugin_fiyu_core.core.store import Store
from astrbot_plugin_fiyu_core.core.telemetry import BudgetExceeded
from astrbot_plugin_fiyu_core.core.util import day_key, scope_key

AT = 1_750_000_000.0


def session(group="a"):
    return dict(scope=scope_key(group, "group", group, "fish"), platform=group,
                platform_id=group, kind="group", location=group, persona="fish",
                umo=f"{group}:GroupMessage:{group}")


def message(key="m"):
    return dict(uid="user", name="青", text="合成文本", ts=AT, ext_id=key)


def fact(row):
    return dict(scope=row["scope"], subject=row["ref"], kind="core", topic_key="book",
                title="阅读", full_text="爱看小说", gist="看书", trace="书", importance=70,
                confidence=.92, pinned=False, participant_refs=[row["ref"]],
                source_ids=[row["seq"]], evidence=[dict(n=row["seq"], speaker=row["ref"],
                                                        text=row["text"])],
                created=AT, valid_until=None)


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class StoreTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        clock = patch("time.time", return_value=AT)
        clock.start()
        self.addCleanup(clock.stop)
        self.path = Path(tmp.name) / "fiyu.sqlite3"
        self.store = Store(self.path)
        self.meta = session()
        self.scope = self.meta["scope"]
        self.snapshot = {}

    def state(self, path=None, version=7):
        with closing(sqlite3.connect(path or self.path)) as db:
            self.assertEqual(db.execute("PRAGMA quick_check").fetchall(), [("ok",)])
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], version)
            schema = db.execute("SELECT type,name,tbl_name,sql FROM sqlite_master "
                                "WHERE type!='trigger' ORDER BY type,name").fetchall()
            layout, tables = {}, {}
            for kind, name, _, _ in schema:
                if kind == "index":
                    layout[name] = db.execute(f'PRAGMA index_xinfo("{name}")').fetchall()
                if kind == "table":
                    layout[name] = [db.execute(f'PRAGMA {op}("{name}")').fetchall()
                                    for op in ("table_info", "foreign_key_list", "index_list")]
                    rows = db.execute(f'SELECT * FROM "{name}"').fetchall()
                    tables[name] = [len(rows), digest(sorted(rows, key=repr))]
            return dict(schema=digest([schema, layout]), version=version, tables=tables)

    def fail_write(self, stage, operation, *args, **kwargs):
        before = self.state()
        with self.store.connection() as db:
            db.execute(f"CREATE TRIGGER fault BEFORE {stage} BEGIN SELECT RAISE(ABORT,'fixture'); END")
        try:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "fixture") as failure:
                operation(*args, **kwargs)
            self.assertEqual(self.state(), before)
            self.snapshot[stage] = [type(failure.exception).__name__, str(failure.exception), digest(before)]
        finally:
            with self.store.connection() as db:
                db.execute("DROP TRIGGER fault")

    def test_schema_backup_restore(self):
        clean = self.state()
        self.snapshot["new"] = clean
        self.store.ingest(self.meta, message())
        config = self.path.with_name("config.json")
        config.write_bytes(b'{"fixture":true}')
        with self.store.connection() as db:
            db.execute("DROP TABLE chat_assets")
            db.execute("PRAGMA user_version=6")
        old = self.state(version=6)
        upgraded = Store(self.path)
        self.assertEqual(upgraded.context(self.scope, 1)[0]["ext_id"], "m")
        self.snapshot["upgrade"] = self.state()
        self.assertEqual(self.snapshot["upgrade"]["schema"], clean["schema"])
        backup = next(self.path.parent.glob("upgrade_backups/*/*.sqlite3"))
        self.assertEqual(next(backup.parent.glob("*.json")).read_bytes(), config.read_bytes())
        self.assertEqual(self.state(backup, 6), old)
        with closing(sqlite3.connect(backup)) as src, closing(sqlite3.connect(self.path)) as dst:
            src.backup(dst)
        self.assertEqual(self.state(version=6), old)
        Store(self.path)
        self.assertEqual(self.state(), self.snapshot["upgrade"])

    def test_unknown_version_and_migration_rollback(self):
        with self.store.connection() as db:
            db.execute("DROP TABLE chat_assets")
            db.execute("PRAGMA user_version=8")
        old = self.state(version=8)
        with self.assertRaises(ValueError) as failure:
            Store(self.path)
        self.snapshot["rejected"] = str(failure.exception)
        self.assertEqual(self.state(version=8), old)
        self.store.claim_research("fish", 1, 1)
        with self.store.connection() as db:
            db.execute("PRAGMA user_version=6")
            db.execute("CREATE TRIGGER fault BEFORE UPDATE ON research_runs "
                       "BEGIN SELECT RAISE(ABORT,'restart'); END")
        before = self.state(version=6)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "restart"):
            Store(self.path)
        self.assertEqual(self.state(version=6), before)
        with self.store.connection() as db:
            db.execute("DROP TRIGGER fault")
        self.assertEqual(Store(self.path).research_runs()[0]["state"], "interrupted")
        self.snapshot["restart"] = self.state()

    def test_ingest_rollback_and_dedup(self):
        seq = Future()
        for table in ("identity_memberships", "messages", "daily_events"):
            self.fail_write("INSERT ON " + table, self.store.ingest, self.meta, message(),
                            count_received=True, sequence=seq)
            self.assertFalse(seq.done())
        row = self.store.ingest(self.meta, message(), count_received=True, sequence=seq)
        self.assertEqual(row["seq"], seq.result(0))
        self.assertIsNone(self.store.ingest(self.meta, message(), count_received=True))
        self.assertEqual(self.store.totals()["today"], {"received": 1})
        self.snapshot.update(row=row, state=self.state())

    def test_identity_and_history(self):
        s = self.store
        row = s.ingest(self.meta, message())
        s.ingest(self.meta, dict(message("later"), name="小青", ts=AT + 1))
        s.ingest(session("b"), message())
        s.interaction(self.scope, "user")
        history = ChatHistory(s)
        item = SimpleNamespace(asset_id="img", message=row["seq"], sender="user", timestamp=AT)
        history.index(self.scope, item, "image")
        history.update(self.scope, "img", caption="书架", observation_type="vision")
        source, target = (global_id(key, key, "user") for key in ("a", "b"))
        s.add_private_usage(day_key(), source, 17)
        self.fail_write("UPDATE ON person_identities", s.link_identity, source, target)
        s.link_identity(source, target)
        self.assertEqual(s.canonical_id(source), target)
        self.assertEqual(s.private_usage_today(day_key(), target), (17, 17))
        self.assertEqual(s.resolve_people(self.scope, "青")[0]["ref"], row["ref"])
        self.snapshot.update(people=s.scope_people(self.scope), identities=s.list_identities(),
                             history=s.context(self.scope, 10), linked=self.state())
        s.link_identity(source, target, unlink=True)
        self.assertEqual(s.canonical_id(source), source)
        self.snapshot["unlinked"] = self.state()

    def test_memory_profile_and_vectors(self):
        s = self.store
        row = s.ingest(self.meta, message())
        gid = global_id("a", "a", "user")
        args = ([fact(row)], [(self.scope, row["ref"], 1)], [row["seq"]])
        for stage in ("INSERT ON memory_people", "UPDATE OF memory_done ON messages"):
            self.fail_write(stage, s.commit_memory, *args)
        mid, = s.commit_memory(*args)
        sources = s.profile_sources(gid, "fish")
        self.assertEqual([r["id"] for r in sources], [mid])
        s.save_identity_profile(gid, "fish", "阅读", sources)
        s.save_pending_profile(gid, "fish", dict(summary="读书", sources=sources))
        revision = s.get_identity_profile(gid, "fish")["revision"]
        s.approve_pending_profile(gid, "fish", revision)
        profile = s.get_identity_profile(gid, "fish")
        self.assertEqual(profile["summary"], "读书")
        with self.assertRaises(ValueError):
            s.save_identity_profile(gid, "fish", "冲突", sources, revision)
        vectors = ("dim", 0, 2, "fixture", [(mid, sources[0]["revision"], [0.5, 0.5])])
        self.fail_write("INSERT ON kv", s.save_embedding_batch, *vectors)
        self.assertEqual(s.save_embedding_batch(*vectors), 1)
        self.snapshot.update(profile=profile, sources=sources, saved=self.state())
        edited = dict(fact(row), full_text="爱看科幻小说")
        self.fail_write("UPDATE ON memories", s.manual_memory, edited, mid)
        self.assertEqual(s.manual_memory(edited, mid), mid)
        self.snapshot.update(versions=s.memory_versions(mid), edited=self.state())
        self.assertTrue(s.delete_memory(mid))
        self.assertFalse(s.delete_memory(mid))
        self.snapshot["deleted"] = self.state()

    def test_style_evidence_and_completion(self):
        s = self.store
        row = s.ingest(self.meta, message())
        ids = [row["seq"]]
        style = dict(kind="phrase", pattern="慢慢来", meaning="别急", example="慢慢来呀",
                     learning_value=.9, evidence_kind="example", confidence=.96, source_ids=ids)
        self.snapshot.update(queue=s.learning_queue(), pending=s.pending("style", 1, 0),
                             batch=s.batch(self.scope, "style", 5, 2000))
        self.fail_write("UPDATE OF style_done ON messages", s.commit_styles, self.scope,
                        [style], ids, min_batches=2)
        s.commit_styles(self.scope, [style], ids, min_batches=2)
        self.assertFalse(s.pending("style", 1, 0))
        self.assertTrue(s.pending("memory", 1, 0))
        self.assertEqual(self.state()["tables"]["style_batch_evidence"][0], 1)
        self.snapshot.update(styles=s.list_styles(), saved=self.state())

    def test_usage_media_and_maintenance(self):
        s = self.store
        s.ingest(self.meta, message(), count_received=True)
        day = day_key()
        args = (day, "chat", "fixture", False, 12, 3, 5, False, 9, "account")
        self.fail_write("INSERT ON private_usage", s.add_usage, *args)
        s.add_usage(*args)
        s.add_usage(*args)
        self.assertEqual(s.usage_today(day)["tokens"], 40)
        s.record_decision_usage(self.scope, "fast", input_other=3, output=5)
        ledger = MediaLedger(s)
        reserve = (day, "image", "fixture", self.scope, 2, (2, 2))
        key = ledger.reserve(*reserve)
        with self.assertRaises(BudgetExceeded):
            ledger.reserve(*reserve)
        self.fail_write("INSERT ON kv", ledger.finish, day, key, 2, "success", 1, False)
        ledger.finish(day, key, 2, "success", 1, False)
        self.snapshot.update(usage=s.usage_rows(), private=s.private_usage_rows(day),
                             totals=s.totals(), decisions=s.decision_usage(), media=ledger.overview(1),
                             before=self.state())
        self.fail_write("DELETE ON usage", s.maintenance, defaults(), AT + 400 * 86400)
        result = s.maintenance(defaults(), AT + 400 * 86400)
        self.assertEqual(result["raw_removed"], 1)
        self.assertFalse(s.usage_rows())
        self.snapshot.update(result=result, after=self.state())

    def test_publish_after_commit_before_unlock(self):
        entered, release = threading.Event(), threading.Event()

        class Publication(Future):
            def set_result(self, value):
                entered.set()
                if not release.wait(5):
                    raise TimeoutError("publication")
                super().set_result(value)

        seq = Publication()
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.store.ingest, self.meta, message(), sequence=seq, count_received=True)
            try:
                self.assertTrue(entered.wait(5))
                acquired = self.store.lock.acquire(blocking=False)
                if acquired:
                    self.store.lock.release()
                self.assertFalse(acquired)
                second = pool.submit(self.store.ingest, self.meta, message("next"))
                # A separate reader must already see both writes without using Store.lock.
                with closing(sqlite3.connect(self.path)) as db:
                    self.assertEqual(db.execute("SELECT seq FROM messages").fetchall(), [(1,)])
                    self.assertEqual(db.execute("SELECT kind,n FROM daily_events").fetchall(), [("received", 1)])
            finally:
                release.set()
            self.assertEqual(first.result()["seq"], seq.result(0))
            self.assertEqual(second.result()["seq"], 2)
        self.snapshot.update(seq=seq.result(), state=self.state())

    async def test_scoped_duplicate_race(self):
        s = self.store
        inputs = [session(key) for key in ("a", "b") * 6]
        results = await asyncio.gather(*(s.call("ingest", m, message(), count_received=True) for m in inputs))
        winners = [r for r in results if r]
        self.assertEqual(sorted(r["seq"] for r in winners), [1, 2])
        self.assertCountEqual([r["scope"] for r in winners], [self.scope, session("b")["scope"]])
        for row in winners:
            self.assertEqual([r["seq"] for r in s.context(row["scope"], 5)], [row["seq"]])
        self.assertEqual(s.totals()["today"], {"received": 2})
        # The winning thread per group is unspecified. Compare keys and sequence set separately.
        self.snapshot.update(keys=sorted((r["scope"], r["ext_id"]) for r in winners),
                             seq=sorted(r["seq"] for r in winners), totals=s.totals(),
                             counts={k: v[0] for k, v in self.state()["tables"].items()})

    async def test_cancel_while_writer_contends(self):
        s = self.store
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        seq = Future()
        original = s._ingest

        def signal(*args):
            loop.call_soon_threadsafe(started.set)
            return original(*args)

        with patch.object(s, "_ingest", signal), closing(sqlite3.connect(self.path)) as blocker:
            blocker.execute("BEGIN IMMEDIATE")
            task = asyncio.create_task(s.call("ingest", self.meta, message(), sequence=seq, count_received=True))
            try:
                await asyncio.wait_for(started.wait(), 5)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertFalse(seq.done())
            finally:
                blocker.rollback()
            # Cancellation of the waiter cannot unwind an already running worker thread.
            self.assertEqual(await asyncio.wait_for(asyncio.wrap_future(seq), 5), 1)
        self.assertIsNone(await s.call("ingest", self.meta, message(), count_received=True))
        self.assertEqual(s.totals()["today"], {"received": 1})
        self.snapshot.update(seq=seq.result(), state=self.state())
