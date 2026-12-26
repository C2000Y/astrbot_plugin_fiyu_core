"""Isolated files, no downloads or external providers."""
import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from astrbot_plugin_fiyu_core.host import AstrHost
from astrbot_plugin_fiyu_core.core.media_input import locate
from astrbot_plugin_fiyu_core.core.telemetry import ModelFailure
from test_v030_media import PNG, sound


class LocalInputs(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cache = self.root / "cache"
        self.cache.mkdir()
        self.host = AstrHost(None)
        self.host.media_roots = lambda component: (self.cache,)

    async def image(self, path):
        async def convert():
            return str(path)
        return await self.host.image_file(SimpleNamespace(file=str(path), convert_to_file_path=convert))

    async def locate(self, value):
        return await locate(self.host, SimpleNamespace(file=value), self.root, 100000, Mock())

    async def test_image_must_decode_in_cache(self):
        for path, data in ((self.root / "outside.png", PNG), (self.cache / "wrong.png", sound()),
                           (self.cache / "partial.png", PNG[:24])):
            path.write_bytes(data)
            with self.assertRaises(ModelFailure):
                await self.image(path)

    async def test_snapshot_survives_original_replacement(self):
        path = self.cache / "合法 图片.png"
        path.write_bytes(PNG)
        copy = await self.image(path)
        path.write_bytes(b"changed")
        self.assertEqual(Path(copy).read_bytes(), PNG)
        audio = self.cache / "audio.wav"
        audio.write_bytes(sound())
        result = await self.locate(audio.as_uri())
        audio.write_bytes(b"changed")
        second = await self.locate(audio.as_uri())
        self.assertNotEqual(second.path, result.path)
        self.assertEqual(second.path.read_bytes(), b"changed")
        self.assertEqual(result.path.read_bytes(), sound())

    async def test_rejects_outside_paths_and_links(self):
        other = self.root / "cache-other"
        other.mkdir()
        wav = other / "audio.wav"
        wav.write_bytes(sound())
        link = self.cache / "directory"
        if os.name == "nt":
            subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(link), str(other)],
                           check=True, capture_output=True)
        else:
            link.symlink_to(other, target_is_directory=True)
        hard = self.cache / "copy.wav"
        os.link(wav, hard)
        for value in (str(wav), wav.as_uri(), str(link / wav.name), str(hard),
                      str(self.cache / ".." / other.name / wav.name), "file://server/path.wav",
                      r"C:relative.wav", r"\\?\C:\fixture.wav", str(hard) + ":stream"):
            with self.subTest(value=value), self.assertRaises(ModelFailure):
                await self.locate(value)

    async def test_remote_resolution_cannot_return_foreign_file(self):
        path = self.root / "outside.png"
        path.write_bytes(PNG)

        async def convert():
            return str(path)

        with self.assertRaises(ModelFailure):
            await self.host.image_file(SimpleNamespace(url="https://example.invalid/image",
                                                       convert_to_file_path=convert))

    async def test_sdk_cache_and_adapter_specific_directory(self):
        from astrbot.api.message_components import Image
        from test_astrbot4293 import NativeTests
        from astrbot_plugin_fiyu_core.core.chat_history import LocalImage

        image = self.cache / "image.png"
        image.write_bytes(PNG)
        external = Image.fromFileSystem(image)
        host = AstrHost(None, self.root)
        with patch.dict(os.environ, FIYU_ONEBOT_MEDIA_DIR=str(self.cache)), patch(
                "astrbot.core.utils.astrbot_path.get_astrbot_temp_path",
                return_value=str(self.root / "host-cache")):
            qq = host.info(NativeTests.event([external], platform="qq_official"))
            with self.assertRaises(ModelFailure):
                await host.image_file(qq["images"][0])
            onebot = host.info(NativeTests.event([external], platform="aiocqhttp"))
            snapshot = await host.image_file(onebot["images"][0])
            self.assertEqual(Path(snapshot).read_bytes(), PNG)
            with self.assertRaises(ModelFailure):
                await host.image_file(LocalImage(str(image)))
            host.archive.mkdir()
            saved = host.archive / "history.png"
            saved.write_bytes(PNG)
            archived = await host.image_file(LocalImage(str(saved)))
            self.assertEqual(Path(archived).read_bytes(), PNG)
        with patch("astrbot.core.utils.astrbot_path.get_astrbot_temp_path", return_value=str(self.cache)):
            cached = await host.image_file(external)
            self.assertEqual(Path(cached).read_bytes(), PNG)
