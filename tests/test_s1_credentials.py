import gc
import json
import logging
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from astrbot_plugin_fiyu_core.core.config import ConfigStore
from astrbot_plugin_fiyu_core.core.telemetry import DailyLog
from astrbot_plugin_fiyu_core.core.web import WebService


class Credentials(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(gc.collect)
        self.root = Path(temp.name)
        self.cfg = ConfigStore(self.root)
        self.log = DailyLog(self.root / "logs", self.cfg, logging.getLogger("test"))
        self.key = "synthetic-value-for-tests"
        self.path = self.root / "web_credentials.json"
        self.path.write_text(json.dumps({"exa": self.key}))
        self.web = WebService(self.root, object(), None, self.cfg, self.log)

    def test_legacy_rotation_and_offline_restore(self):
        settings = self.cfg.snapshot()["web"]
        local = self.web.credentials
        self.assertEqual(local.all(settings)["exa"], (self.key, "local"))
        backup = self.root / "backup"
        backup.mkdir()
        shutil.copy2(self.path, backup / self.path.name)
        local.set("exa", "rotated-fixture")
        self.assertEqual(local.all(settings)["exa"][0], "rotated-fixture")
        self.assertNotIn(self.key, self.path.read_text())
        if os.name != "nt":
            self.assertEqual(self.path.stat().st_mode & 0o077, 0)
        with patch("astrbot_plugin_fiyu_core.core.credential_protection.restrict_file",
                   side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                local.set("exa", "failed-update")
        self.assertEqual(local.all(settings)["exa"][0], "rotated-fixture")
        self.assertNotIn("failed-update", self.path.read_text())
        local.set("exa", "")
        self.assertEqual(local.all(settings)["exa"][1], "missing")
        shutil.copy2(backup / self.path.name, self.path)
        restored = WebService(self.root, object(), None, self.cfg, self.log)
        self.assertEqual(restored.credentials.all(settings)["exa"][0], self.key)

    def test_external_key_never_written_or_echoed(self):
        with patch.dict(os.environ, FIYU_WEB_EXA_KEY="managed-fixture"):
            value, source = self.web.credentials.all(self.cfg.snapshot()["web"])["exa"]
            self.assertEqual((value, source), ("managed-fixture", "environment"))
            self.assertNotIn(value, self.path.read_text())
            self.assertNotIn(value, json.dumps(self.web.status(self.cfg.snapshot())))
            self.assertNotIn(value, json.dumps(self.cfg.info()))

    def test_projection_log_and_preserving_unchanged_fields(self):
        cfg = self.cfg.snapshot()
        cfg["persona"]["extra_prompt"] = "Authorization: Bearer " + self.key
        info = self.cfg.save(cfg, self.cfg.revision())
        self.assertNotIn(self.key, json.dumps(info))
        info["config"]["logs"]["retention_days"] = 12
        self.cfg.save(info["config"], info["revision"])
        self.assertEqual(self.cfg.snapshot()["persona"], cfg["persona"])
        self.log.emit("WEB", "fixture", reason="X-API-Key: " + self.key, provider=self.key)
        self.assertNotIn(self.key, json.dumps(list(self.log.recent)))
        self.assertNotIn(self.key, next(self.log.path.glob("*.jsonl")).read_text(encoding="utf8"))

    def test_common_formats_and_controls(self):
        from astrbot_plugin_fiyu_core.core.credential_protection import redact
        for n, (source, expected) in enumerate(json.loads(
                Path(__file__).with_name("credential_cases.json").read_text(encoding="utf8"))):
            with self.subTest(case=n):
                self.assertEqual(redact(source), expected)
                self.assertEqual(redact(expected), expected)

    def test_config_and_log_boundaries(self):
        cfg = self.cfg.snapshot()
        prompt = ("Authorization: Basic fakedata==\nCookie: a=one; b=two\n"
                  "password='private phraseFixture'\n正常内容")
        cfg["persona"]["extra_prompt"] = prompt
        preview = self.cfg.validate_preview(cfg)
        saved = self.cfg.save(cfg, self.cfg.revision())
        self.log.emit("WEB", "test", reason=prompt, provider="password='private phraseFixture'")
        for value in (preview, saved, self.cfg.info(), self.log.list(), list(self.log.recent),
                      next(self.log.path.glob("*.jsonl")).read_text(encoding="utf8")):
            text = str(value)
            self.assertNotRegex(text, r"fakedata|b=two|phraseFixture")
            self.assertIn("正常内容", text)
        self.cfg.save(saved["config"], saved["revision"])
        self.assertEqual(self.cfg.snapshot()["persona"]["extra_prompt"], prompt)
        saved["config"]["persona"]["extra_prompt"] += "changed"
        with self.assertRaises(ValueError):
            self.cfg.validate_preview(saved["config"])

    def restart(self):
        self.cfg = ConfigStore(self.root)
        self.log = DailyLog(self.root / "logs", self.cfg, logging.getLogger("test"))
        self.web = WebService(self.root, object(), None, self.cfg, self.log)

    def test_rotation_history_restore_and_search(self):
        cfg = self.cfg.snapshot()
        prompt = "前" + self.key + "suffix 正常文本 synthetic-value-for-testX"
        cfg["persona"]["extra_prompt"] = prompt
        first = self.cfg.save(cfg, self.cfg.revision())
        self.assertNotIn(self.key, str(first))
        self.log.emit("WEB", "start")
        history = next(self.log.path.glob("*.jsonl"))
        with history.open("a", encoding="utf8") as f:
            f.write(json.dumps({"code":"legacy", "reason":prompt}) + "\n")
        self.web.credentials.set("exa", "next-fixture")
        rotated = self.cfg.info()
        self.assertNotIn(self.key, str(rotated))
        self.assertIn("synthetic-value-for-testX", str(rotated))
        self.assertEqual(rotated["config"], first["config"])
        self.cfg.save(first["config"], first["revision"])
        self.assertEqual(self.cfg.snapshot()["persona"]["extra_prompt"], prompt)
        self.web.credentials.set("exa", "")
        self.restart()
        self.assertNotIn(self.key, str(self.cfg.info()))
        self.assertNotIn(self.key, str(self.log.list()))
        self.assertEqual(self.log.list(q=self.key)["items"], [])
        self.assertTrue(self.log.list(q="正常文本")["items"])
        self.assertIn(self.key, history.read_text(encoding="utf8"))
        self.cfg.save(cfg | {"persona": dict(cfg["persona"], extra_prompt="普通对照")}, self.cfg.revision())
        restored = self.cfg.restore(self.cfg.backups()[0], self.cfg.revision())
        self.assertNotIn(self.key, str(restored))
        self.assertEqual(self.cfg.snapshot()["persona"]["extra_prompt"], prompt)
        for p in self.root.glob("*.json"):
            if p != self.cfg.path:
                self.assertNotIn(self.key, p.read_text(encoding="utf8"))

    def test_environment_switch_and_errors(self):
        cfg = self.cfg.snapshot()
        external = "managed-example-value"
        with patch.dict(os.environ, FIYU_WEB_EXA_KEY=external):
            self.assertEqual(self.web.credentials.all(cfg["web"])["exa"][1], "environment")
            cfg["persona"]["extra_prompt"] = " ".join([external, self.key, "keep"])
            self.cfg.save(cfg, self.cfg.revision())
        self.restart()
        self.assertEqual(self.web.credentials.all(cfg["web"])["exa"][1], "local")
        self.assertNotIn(external, str(self.cfg.info()))
        self.assertNotIn(external, str(self.cfg.validate_preview(cfg)))
        self.assertNotIn(external, str(self.cfg.share(cfg)))
        self.assertIn("keep", str(self.cfg.share(cfg)))
        self.log.emit("WEB", "test", reason="old " + external)
        self.assertNotIn(external, str(self.log.recent))
        for check in (self.cfg.validate_preview, lambda c: self.cfg.save(c, self.cfg.revision())):
            with self.assertRaises(ValueError) as caught:
                check({**cfg, external: 1})
            self.assertNotIn(external, str(caught.exception))

    def test_index_failure_is_closed_without_overwriting(self):
        path = self.root / "credential_history.json"
        path.write_text("invalid")
        self.restart()
        with self.assertRaises(ValueError):
            self.cfg.info()
        with self.assertRaises(ValueError):
            self.web.credentials.set("exa", "new-fixture-value")
        self.log.emit("WEB", "test", reason=self.key)
        self.assertNotIn(self.key, str(self.log.recent))
        self.assertEqual(path.read_text(), "invalid")
        self.assertEqual(json.loads(self.path.read_text())["exa"], self.key)

    def test_common_prefix_after_rotation(self):
        prompt = self.key + " keep"
        self.web.credentials.set("exa", self.key[:10])
        self.assertEqual(self.cfg.share(prompt), "[凭据已隐藏] keep")

    def test_diagnostic_fields_before_clean_and_truncation(self):
        from astrbot_plugin_fiyu_core.core.diagnostics import TurnTrace, trace_turn
        cfg = self.cfg.snapshot()
        cfg["logs"]["public_web_details"] = True
        self.cfg.save(cfg, self.cfg.revision())
        self.web.credentials.set("exa", "")
        self.web.credentials.set("exa", "synthetic-old")
        self.web.credentials.set("exa", "")
        with trace_turn(TurnTrace(1, True)):
            self.log.public_web("fixture", scope="test",
                                query="test Authorization: Basic Zm9vOmJhcg==",
                                rows=[{"snippet": "Cookie: a=left; b=right",
                                       "title": "字" * 90 + "synthetic-old"}],
                                evidence={"page":{"body":"password='sample wordFixture'"}})
        row = self.log.recent[-1]
        self.assertIn("test", row["query"])
        self.assertIn("字" * 90, row["results"][0]["title"])
        self.assertNotRegex(str(row), r"Zm9v|right|synthetic|wordFixture")

    def test_share_rejects_sensitive_object_names(self):
        self.web.credentials.set("exa", "")
        with self.assertRaises(ValueError):
            self.cfg.share({"a":[{self.key:"ok"}]})
        self.assertEqual(self.cfg.share({"ordinary":{"daily_tokens":50}}), {"ordinary":{"daily_tokens":50}})

    def test_new_branch_cannot_persist_hidden_markers(self):
        from astrbot_plugin_fiyu_core.core.credential_protection import MASK, preserve_hidden
        with self.assertRaises(ValueError):
            preserve_hidden({"new":[{"item":MASK}]}, {})
