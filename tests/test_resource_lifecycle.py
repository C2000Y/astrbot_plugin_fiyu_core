"""Keep references alive so implicit SQLite collection cannot hide leaks."""
import asyncio
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from astrbot_plugin_fiyu_core.core.config import ConfigStore, defaults
from astrbot_plugin_fiyu_core.core.opendota_quota import OpenDotaQuota, QuotaExceeded
from astrbot_plugin_fiyu_core.core.stickers import StickerLibrary
from astrbot_plugin_fiyu_core.core.store import Store
from astrbot_plugin_fiyu_core.core.web import WebLedger


class ResourceTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_quota_closes_after_commit_denial_and_rollback(self):
        connect = sqlite3.connect
        handles = []

        def capture(*args, **kwargs):
            db = connect(*args, **kwargs)
            self.addCleanup(db.close)
            handles.append(db)
            return db

        cfg = defaults()["dota"]
        cfg["api_minute_limit"] = 2
        with patch.object(sqlite3, "connect", capture):
            quota = OpenDotaQuota(self.root)
            quota.observe(200, {"X-Rate-Limit-Remaining-Minute": "5"})
            quota.reserve(cfg, "first")
            with patch.object(quota, "_set", side_effect=RuntimeError), self.assertRaises(RuntimeError):
                quota.reserve(cfg, "rolled-back")
            quota.reserve(cfg, "second")
            with self.assertRaises(QuotaExceeded):
                quota.reserve(cfg, "denied")
            state = quota.status(cfg)
        self.assertEqual(state["windows"]["minute"]["used"], 2)
        self.assertEqual(state["server"]["remaining_minute"][0], 3)
        self.assertTrue(handles)
        for db in handles:
            with self.assertRaises(sqlite3.ProgrammingError):
                db.execute("SELECT 1")

    def test_web_and_sticker_transaction_exit(self):
        for ledger, transaction in ((WebLedger, "db"), (StickerLibrary, "connection")):
            with self.subTest(ledger=ledger):
                instance = ledger(self.root)
                open_db = getattr(instance, transaction)
                with open_db() as committed:
                    self.addCleanup(committed.close)
                    committed.execute("CREATE TABLE probe(n INTEGER)")
                    committed.execute("INSERT INTO probe VALUES (1)")
                with self.assertRaises(asyncio.CancelledError), open_db() as cancelled:
                    self.addCleanup(cancelled.close)
                    cancelled.execute("INSERT INTO probe VALUES (2)")
                    raise asyncio.CancelledError
                with closing(sqlite3.connect(instance.path)) as reader:
                    self.assertEqual(reader.execute("SELECT * FROM probe").fetchall(), [(1,)])
                for db in (committed, cancelled):
                    with self.assertRaises(sqlite3.ProgrammingError):
                        db.execute("SELECT 1")
                instance.path.unlink()

    def test_store_closes_if_setup_fails(self):
        class BrokenSetup(sqlite3.Connection):
            def execute(self, sql, *args):
                if sql.startswith("PRAGMA foreign_keys"):
                    raise sqlite3.OperationalError("setup")
                return super().execute(sql, *args)

        path = self.root / "store.sqlite3"
        store = Store(path)
        db = BrokenSetup(path)
        self.addCleanup(db.close)
        with patch.object(sqlite3, "connect", return_value=db):
            with self.assertRaisesRegex(sqlite3.OperationalError, "setup"), store.connection():
                self.fail("setup must fail before yield")
        with self.assertRaises(sqlite3.ProgrammingError):
            db.execute("SELECT 1")

    def test_config_failure_preserves_bytes_revision_and_backup(self):
        config = ConfigStore(self.root)
        initial = config.path.read_bytes()
        revision = config.revision()
        changed = config.snapshot()
        changed["access"]["mode"] = "observe"
        for failure in ("fsync", "replace"):
            with self.subTest(failure=failure), patch.object(os, failure, side_effect=PermissionError):
                with self.assertRaises(PermissionError):
                    config.save(changed, revision)
            self.assertEqual(config.path.read_bytes(), initial)
            self.assertEqual(config.revision(), revision)
            self.assertFalse(list(self.root.glob(".fiyu-*.tmp")))
        backup = config.backups()[0]
        self.assertEqual((config.backup_dir / backup).read_bytes(), initial)
        config.save(changed, revision)
        saved = config.path.read_bytes()
        self.assertNotEqual(initial, saved)
        with patch.object(os, "replace", side_effect=PermissionError), self.assertRaises(PermissionError):
            config.restore(backup, config.revision())
        self.assertEqual(config.path.read_bytes(), saved)
        self.assertEqual(ConfigStore(self.root).snapshot(), changed)
        config.restore(backup, config.revision())
        self.assertEqual(json.loads(config.path.read_bytes()), json.loads(initial))
        self.assertEqual(ConfigStore(self.root).snapshot(), config.snapshot())
