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
