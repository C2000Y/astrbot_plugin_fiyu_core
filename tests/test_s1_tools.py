import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from astrbot_plugin_fiyu_core.core import dependencies as deps
from astrbot_plugin_fiyu_core.core.config import ConfigStore


class TrustedTools(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.config = ConfigStore(self.root)
        self.manager = deps.DependencyManager(self.root, self.config, Mock())
        self.directory = self.root / "manual"
        self.directory.mkdir()
        self.env = {}
        for name in deps.TOOLS:
            data = ("MZfixture" + name).encode()
            self.path(name).write_bytes(data)
            self.env[f"FIYU_{name.upper()}_SHA256"] = hashlib.sha256(data).hexdigest()
            self.env[f"FIYU_{name.upper()}_VERSION"] = "7.1"
        self.patch = patch.dict(os.environ, self.env)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        cfg = self.config.snapshot()
        cfg["media"]["ffmpeg_directory"] = str(self.directory)
        self.config.save(cfg, self.config.revision())

    def path(self, name):
        return self.directory / (name + (".exe" if os.name == "nt" else ""))

    def test_replace_then_restore_without_overwrite(self):
        path = self.path("ffmpeg")
        original = path.read_bytes()
        with patch("subprocess.run", return_value=Mock(stdout="ffmpeg version 7.1 fixture")) as run:
            self.assertEqual(deps.tool_path("ffmpeg", self.directory), str(path))
            run.reset_mock()
            path.write_bytes(b"MZsubstituted")
            self.assertIsNone(deps.tool_path("ffmpeg", self.directory))
            run.assert_not_called()
            self.assertEqual(path.read_bytes(), b"MZsubstituted")
            path.write_bytes(original)
            self.assertEqual(deps.tool_path("ffmpeg", self.directory), str(path))

    def test_version_mismatch_and_missing_pin(self):
        with patch("subprocess.run", return_value=Mock(stdout="ffmpeg version 6.0 fixture")):
            self.assertIsNone(deps.tool_path("ffmpeg", self.directory))
            self.assertEqual(self.manager.status()["status"], "failed")
        os.environ.pop("FIYU_FFMPEG_SHA256")
        with patch("shutil.which", return_value=str(self.path("ffmpeg"))):
            self.assertIsNone(deps.tool_path("ffmpeg", ""))

    def test_invalid_managed_install_never_falls_back(self):
        cfg = self.config.snapshot()
        cfg["media"]["ffmpeg_directory"] = ""
        self.manager.managed.mkdir(parents=True)
        (self.manager.managed / "verified.sha256").write_text("broken")
        with patch("shutil.which", return_value=str(self.path("ffmpeg"))) as fallback:
            status = self.manager.status(cfg)
            self.assertFalse(status["ffmpeg"])
            self.assertTrue(status["message"])
            fallback.assert_not_called()
