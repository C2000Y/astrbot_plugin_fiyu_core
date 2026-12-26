"""Offline v0.3.4 regressions. Only synthetic audio/video; no live API charges."""
from __future__ import annotations

import asyncio
import base64
import copy
import json
import shutil
import struct
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase, skipUnless
from unittest.mock import AsyncMock, Mock, patch

from astrbot_plugin_fiyu_core.core.config import ConfigError, defaults, validate
from astrbot_plugin_fiyu_core.core.dashscope_media import DashScopeMedia, SPEECH
from astrbot_plugin_fiyu_core.core.media import MeteredResult, media_permission
from astrbot_plugin_fiyu_core.core.media_credentials import MediaCredentials
from astrbot_plugin_fiyu_core.core.media_ingress import (
    Attachment, collect_media, component_sources, is_bot_mention, qq_url, media_kind,
)
from astrbot_plugin_fiyu_core.core.media_input import (
    check_silk_packets, checked_size, download_attachment, inspect_media, prepare,
)
from astrbot_plugin_fiyu_core.core.media_policy import INLINE_BYTES, MIB, media_target
from astrbot_plugin_fiyu_core.core.telemetry import BudgetExceeded, ModelFailure
from test_core import add_message, event, metadata
import test_v030_media as previous

CDN = "https://qqbot.ugcimg.cn/fixture.mp4?temporary=fixture%2Fsignature"
VOICE_CDN = "https://multimedia.nt.qq.com.cn/fixture?temporary=fixture%2B"
ORIGIN = "https://maas.qianwenaiapi.com"
ASR = "fun-asr-flash-2026-06-15"
VOICE = "cosyvoice-v3.5-flash-vd-bailian-" + "a" * 32


class RecordFixture:
    def __init__(self, path="", url=""):
        self.path, self.url, self.file = path, url, path or url


class VideoFixture:
    def __init__(self, path="", url=""):
        self.path, self.url, self.file = path, url, path or url


class FileFixture:
    def __init__(self, name, url="", path=""):
        self.name, self.file_, self.url = name, path, url

    @property
    def file(self):
        raise AssertionError("File.file may initiate synchronous download")


class IngressTests(TestCase):
    def collect(self, messages, raw=None, platform="qq_official"):
        return collect_media(messages, raw, platform, record_type=RecordFixture,
            video_type=VideoFixture, file_type=FileFixture)

    def test_actual_official_virtual_at_is_not_another_user(self):
        for platform in ("qq_official", "qq_official_webhook"):
            self.assertTrue(is_bot_mention(platform, "qq_official", "unknown_selfid"))
            self.assertFalse(is_bot_mention(platform, "real-user", "unknown_selfid"))
        self.assertFalse(is_bot_mention("aiocqhttp", "qq_official", "bot"))
        self.assertTrue(is_bot_mention("aiocqhttp", "bot", "bot"))

    def test_file_mime_fallback_and_raw_object_without_duplicate(self):
        local_wav = RecordFixture(path="/actual/adapter/voice.wav")
        raw = SimpleNamespace(attachments=[
            SimpleNamespace(content_type="audio/amr", filename="attachment", url=VOICE_CDN),
            {"content_type": "video/mp4", "filename": "attachment", "url": CDN},
        ])
        result = self.collect([local_wav, FileFixture("attachment", CDN)], raw)
        self.assertEqual([k for k, _ in result], ["audio", "video"])
        self.assertIn("/actual/adapter/voice.wav", component_sources(result[0][1]))
        self.assertIn(VOICE_CDN, component_sources(result[0][1]))
        self.assertEqual(component_sources(result[1][1]), (CDN,))
        self.assertNotIn("signature", repr(result[1][1]))

    def test_actual_file_extension_and_raw_data_fallback(self):
        file = FileFixture("clip.mp4", CDN)
        self.assertEqual(self.collect([file]), [("video", file)])
        video = VideoFixture(url=CDN)
        self.assertEqual(self.collect([video]), [("video", video)])
        result = self.collect([], SimpleNamespace(raw_data={"attachments": [
            {"contentType": "audio/ogg", "url": VOICE_CDN},
        ]}))
        self.assertEqual(result, [("audio", Attachment("audio", (VOICE_CDN,), "qq_attachment"))])

    def test_untrusted_or_nested_sources_not_materialized(self):
        bad = "https://qqbot.ugcimg.cn.invalid/record.wav"
        result = self.collect([], {"attachments": [{"content_type": "audio/wav", "url": bad}]})
        self.assertEqual(component_sources(result[0][1]), ())
        self.assertEqual(self.collect([], {"reply": {"attachments": [
            {"content_type": "audio/wav", "url": VOICE_CDN}]}}), [])
        self.assertEqual(self.collect(["请读 " + VOICE_CDN]), [])
        for invalid in (bad, "https://localhost/file", "file:///tmp/file", "https://user@qqbot.ugcimg.cn/x",
                        "https://qqbot.ugcimg.cn:81/a", "https://qqbot.ugcimg.cn/x#fragment"):
            self.assertFalse(qq_url(invalid))
        self.assertEqual(qq_url(CDN.replace("https://", "")), CDN)
        self.assertEqual(media_kind("audio/wav", "attachment"), "audio")
        self.assertEqual(media_kind("application/octet-stream", "clip.MP4"), "video")


class BackendConfigTests(TestCase):
    def test_legacy_route_is_preserved_without_source_mutation(self):
        old = {"media": {"stt": {"enabled": True, "provider": "Qwen/" + ASR},
                         "tts": {"enabled": True, "provider": "host-tts"}}}
        original = copy.deepcopy(old)
        cfg = validate(old)
        self.assertEqual(old, original)
        self.assertEqual(cfg["media"]["stt"]["backend"], "auto")
        self.assertEqual(cfg["media"]["tts"]["backend"], "astrbot")
        host = SimpleNamespace(media_provider_catalog=lambda: [
            {"id": "Qwen/" + ASR, "model": ASR, "origin": ORIGIN},
        ], media_provider_key=lambda _: "fixture-key")
        credentials = MediaCredentials(host, SimpleNamespace(snapshot=lambda: cfg))
        self.assertTrue(credentials.direct("stt", media_target("stt", cfg["media"]["stt"]), cfg))
        self.assertEqual(credentials.describe("stt", cfg)["selection"], "Qwen/" + ASR)
        cfg["media"]["stt"]["backend"] = "astrbot"
        self.assertFalse(credentials.direct("stt", "Qwen/" + ASR, cfg))
        cfg["media"]["stt"].update(backend="native", native_provider="Qwen/" + ASR, provider="host-stt")
        self.assertTrue(credentials.direct("stt", media_target("stt", cfg["media"]["stt"]), cfg))
        self.assertEqual(validate(cfg)["media"]["stt"]["provider"], "host-stt")

    def test_native_tts_credential_binding_and_voice_id(self):
        cfg = defaults()
        cfg["media"]["tts"].update(enabled=True, backend="native", provider="keep-host",
            native_provider="Qwen/chat", native_voice=VOICE)
        cfg = validate(cfg)
        chosen = "https://workspace-fixture.cn-beijing.maas.aliyuncs.com"
        key = Mock(return_value="fixture-not-a-real-key")
        host = SimpleNamespace(media_provider_catalog=lambda: [
            {"id": "Qwen/chat", "model": "qwen-flash", "origin": chosen},
            {"id": "Other", "model": "cosyvoice-v3.5-flash", "origin": ORIGIN},
        ], media_provider_key=key)
        credentials = MediaCredentials(host, SimpleNamespace(snapshot=lambda: cfg))
        result = credentials.resolve("tts", media_target("tts", cfg["media"]["tts"]), cfg)
        self.assertEqual((result.provider, result.model, result.origin), ("Qwen/chat", "cosyvoice-v3.5-flash", chosen))
        key.assert_called_once_with("Qwen/chat")
        self.assertNotIn(result.api_key, repr(result))
        self.assertEqual(credentials.describe("tts", cfg)["backend"], "native")
        self.assertNotIn(result.api_key, json.dumps(credentials.describe("tts", cfg)))
        cfg["media"]["tts"]["native_provider"] = "absent"
        with self.assertRaises(ModelFailure):
            credentials.resolve("tts", "cosyvoice-v3.5-flash", cfg)
        cfg["media"]["tts"]["native_voice"] = ""
        with self.assertRaises(ConfigError):
            validate(cfg)
        cfg["media"]["tts"]["native_voice"] = "sk-fixture-not-key"
        with self.assertRaises(ConfigError):
            validate(cfg)
        cfg["media"]["tts"].update(backend="astrbot", native_voice=VOICE)
        self.assertEqual(validate(cfg)["media"]["tts"]["provider"], "keep-host")

    def test_video_limits_and_private_permission_remain_separate(self):
        cfg = defaults()
        self.assertEqual(cfg["media"]["omni"]["video_max_mb"], 150)
        self.assertEqual(cfg["media"]["omni"]["video_max_seconds"], 60)
        self.assertEqual(cfg["media"]["omni"]["video_resolution"], 480)
        cfg["media"]["omni"]["video_max_mb"] = 301
        with self.assertRaises(ConfigError):
            validate(cfg)
        cfg["media"]["omni"].update(video_max_mb=150, video_resolution=720, enabled=True, allow_private=True)
        cfg["access"].update(mode="active", private_enabled=True, private_users=["alice"])
        self.assertTrue(media_permission("omni", metadata("alice", "private"), validate(cfg)))
        self.assertFalse(media_permission("omni", metadata("bob", "private", uid="bob"), validate(cfg)))


class FakeResponse:
    def __init__(self, chunks, *, status=200, length=None):
        self.status, self.content_length = status, length
        self.content = self
        self.chunks = chunks

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def iter_chunked(self, _):
        for block in self.chunks:
            yield block

    def __aiter__(self):
        return self.iter_chunked(65536)


class FakeSession(FakeResponse):
    def __init__(self, response):
        super().__init__([])
        self.get = Mock(return_value=response)
        self.post = Mock(return_value=response)


def make_video(path, duration=1, mb=0):
    """Valid MP4 with a synthetic AAC track; optional sparse MP4 free box."""
    subprocess.run([
        "ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=12",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000", "-t", str(duration),
        "-threads", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
        "-movflags", "+faststart", str(path),
    ], check=True, timeout=20, capture_output=True)
    if mb:
        with path.open("r+b") as handle:
            handle.seek(0, 2)
            padding = mb * MIB - handle.tell()
            if padding > 8:
                handle.write(struct.pack(">I4s", padding, b"free"))
                handle.truncate(mb * MIB)


HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


class PreparationTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.work = self.root / "work"
        self.work.mkdir()
        self.settings = defaults()["media"]["omni"]
        self.progress = Mock()
        self.host = SimpleNamespace(media_sources=lambda x: (str(x),), media_roots=lambda _: (self.root,))

    @skipUnless(HAS_FFMPEG, "requires local ffmpeg and ffprobe")
    async def test_70mb_movie_is_compressed_and_entire_audio_track_retained(self):
        path = self.root / "movie.mp4"
        make_video(path, duration=2, mb=70)
        self.assertEqual(path.stat().st_size, 70 * MIB)
        result = await prepare(self.host, path, "video", self.settings, self.work, self.progress)
        self.assertTrue(result.compressed)
        self.assertLessEqual(len(result.data), INLINE_BYTES)
        self.assertEqual(result.size, 70 * MIB)
        original, converted = await inspect_media(path, "video"), await inspect_media(result.path, "video")
        self.assertTrue(original.audio and converted.audio)
        self.assertLessEqual(abs(original.seconds - converted.seconds), 0.35)
        self.assertLessEqual(abs(original.audio_seconds - converted.audio_seconds), 0.35)
        self.assertEqual(path.stat().st_size, 70 * MIB)
        self.assertEqual(result.url, "")

    @skipUnless(HAS_FFMPEG, "requires local ffmpeg and ffprobe")
    async def test_eligible_url_is_verified_without_base64_or_transcode(self):
        path = self.root / "movie.mp4"
        make_video(path, mb=10)

        async def download(url, destination, cap):
            self.assertEqual(url, CDN)
            self.assertEqual(cap, 150 * MIB)
            shutil.copyfile(path, destination)

        with patch("astrbot_plugin_fiyu_core.core.media_input.download_attachment", side_effect=download) as fetch:
            with patch("astrbot_plugin_fiyu_core.core.media_input.read_inline", side_effect=AssertionError("unneeded base64")):
                result = await prepare(self.host, CDN, "video", self.settings, self.work, self.progress)
            fetch.assert_awaited_once()
        self.assertEqual(result.url, CDN)
        self.assertEqual(result.data, b"")
        self.assertEqual(result.size, 10 * MIB)
        self.assertNotIn(CDN, str(self.progress.mock_calls))

    @skipUnless(HAS_FFMPEG, "requires local ffmpeg and ffprobe")
    async def test_duration_and_disabled_compression_fail_before_provider(self):
        path = self.root / "movie.mp4"
        make_video(path, duration=2, mb=8)
        self.settings["video_max_seconds"] = 1
        with self.assertRaises(ModelFailure) as ctx:
            await prepare(self.host, path, "video", self.settings, self.work, self.progress)
        self.assertEqual(ctx.exception.category, "media_duration_limit")
        self.settings.update(video_max_seconds=60, video_compress=False)
        with self.assertRaises(ModelFailure) as ctx:
            await prepare(self.host, path, "video", self.settings, self.work, self.progress)
        self.assertEqual(ctx.exception.category, "media_size_limit")

    async def test_original_150mb_boundary_and_untrusted_sources(self):
        path = self.root / "large.mp4"
        with path.open("wb") as handle:
            handle.truncate(150 * MIB)
        self.assertEqual(checked_size(path, 150 * MIB), 150 * MIB)
        with path.open("r+b") as handle:
            handle.truncate(150 * MIB + 1)
        with self.assertRaises(ModelFailure) as ctx:
            await prepare(self.host, path, "video", self.settings, self.work, self.progress)
        self.assertEqual(ctx.exception.category, "media_size_limit")
        for url in ("http://127.0.0.1/audio", "https://arbitrary.invalid/voice.wav"):
            with self.assertRaises(ModelFailure) as ctx:
                await prepare(self.host, url, "audio", self.settings, self.work, self.progress)
            self.assertEqual(ctx.exception.category, "media_source_unavailable")

    async def test_stream_download_honors_length_and_actual_body(self):
        for response, reason in [
            (FakeResponse([b"a"], length=9), "media_size_limit"),
            (FakeResponse([b"abc", b"def"], length=None), "media_size_limit"),
            (FakeResponse([], status=302), "media_download_failed"),
        ]:
            session = FakeSession(response)
            path = self.work / "download"
            with patch("astrbot_plugin_fiyu_core.core.media_input.aiohttp.ClientSession", return_value=session):
                with self.assertRaises(ModelFailure) as ctx:
                    await download_attachment(CDN, path, 5)
            self.assertEqual(ctx.exception.category, reason)
            self.assertFalse(session.get.call_args.kwargs["allow_redirects"])
            self.assertNotIn("Authorization", session.get.call_args.kwargs["headers"])
            if path.exists():
                self.assertLessEqual(path.stat().st_size, 5)

    async def test_audio_wav_and_bounded_sdk_silk_fallback(self):
        path = self.root / "voice.wav"
        path.write_bytes(previous.sound())
        result = await prepare(self.host, path, "audio", self.settings, self.work, self.progress)
        self.assertEqual((result.data, result.seconds, result.mime), (previous.sound(), 1, "audio/wav"))
        silk = self.root / "voice.silk"
        silk.write_bytes(b"\x02#!SILK_V3" + b"\x03\x00abc\xff\xff")
        check_silk_packets(silk, 1)

        async def sdk_decode(source, destination):
            # The decoder must receive the complete original via the private copy.
            self.assertEqual(source.parent, self.work)
            self.assertNotEqual(source, silk)
            self.assertEqual(source.read_bytes(), silk.read_bytes())
            destination.write_bytes(previous.sound())

        self.host.decode_silk = AsyncMock(side_effect=sdk_decode)
        result = await prepare(self.host, silk, "audio", self.settings, self.work, self.progress)
        self.host.decode_silk.assert_awaited_once()
        self.assertEqual(result.data, previous.sound())
        silk.write_bytes(b"#!SILK_V3" + b"\x08\x00x")
        with self.assertRaises(ModelFailure) as ctx:
            check_silk_packets(silk, 1)
        self.assertEqual(ctx.exception.category, "media_conversion_failed")
        silk.write_bytes(b"#!SILK_V3" + (b"\x01\x00x" * 53))
        with self.assertRaises(ModelFailure) as ctx:
            check_silk_packets(silk, 1)
        self.assertEqual(ctx.exception.category, "media_duration_limit")

    async def test_base64_input_is_bounded_and_wav_need_not_use_ffmpeg(self):
        value = "base64://" + base64.b64encode(previous.sound()).decode("ascii")
        with patch("astrbot_plugin_fiyu_core.core.media_input.shutil.which", return_value=None):
            result = await prepare(self.host, value, "audio", self.settings, self.work, self.progress)
        self.assertEqual(result.data, previous.sound())
        self.assertEqual(result.seconds, 1)

    @skipUnless(HAS_FFMPEG, "requires local ffmpeg and ffprobe")
    async def test_non_wav_audio_is_actually_converted_to_pcm(self):
        wav = self.root / "fixture.wav"
        wav.write_bytes(previous.sound())
        ogg = self.root / "fixture.ogg"
        subprocess.run(["ffmpeg","-v","error","-y","-i",str(wav),"-c:a","libopus",str(ogg)],
                       check=True, timeout=10, capture_output=True)
        result = await prepare(self.host, ogg, "audio", self.settings, self.work, self.progress)
        self.assertEqual(result.mime, "audio/wav")
        self.assertTrue(result.compressed)
        measured = await inspect_media(result.path, "audio")
        self.assertEqual((measured.sample_rate, measured.channels), (16000, 1))
        self.assertAlmostEqual(measured.seconds, 1, delta=0.35)

    @skipUnless(HAS_FFMPEG, "requires local ffmpeg to create fixture")
    async def test_missing_ffprobe_has_specific_diagnostic(self):
        path = self.root / "movie.mp4"
        make_video(path)
        with patch("astrbot_plugin_fiyu_core.core.media_input.shutil.which", return_value=None):
            with self.assertRaises(ModelFailure) as ctx:
                await prepare(self.host, path, "video", self.settings, self.work, self.progress)
        self.assertEqual(ctx.exception.category, "media_converter_missing")


class NativeProtocolTests(IsolatedAsyncioTestCase):
    async def test_cosyvoice_http_protocol_and_signed_result_without_credentials(self):
        api = DashScopeMedia(ORIGIN, "fixture-key")
        session = FakeSession(FakeResponse([previous.sound()]))
        api.session = lambda: session
        link = "http://dashscope-result-bj.oss-cn-beijing.aliyuncs.com/a.wav?sig=fixture%2F"
        api.json_request = AsyncMock(return_value={"output": {
            "finish_reason": "stop", "audio": {"url": link, "data": ""},
        }, "usage": {"characters": 8}})
        result = await api.synthesize("cosyvoice-v3.5-flash", VOICE, "测试文本")
        self.assertEqual(result, MeteredResult((previous.sound(), "audio/wav"), 8))
        self.assertEqual(api.json_request.await_args.args[1:], ("POST", SPEECH))
        body = api.json_request.await_args.kwargs["body"]
        self.assertEqual(body["input"], {"text": "测试文本", "voice": VOICE, "format": "wav", "sample_rate": 24000})
        self.assertEqual(str(session.get.call_args.args[0]), link.replace("http://", "https://"))
        self.assertEqual(session.get.call_args.kwargs, {"allow_redirects": False})

    async def test_invalid_tts_result_is_uncertain_and_never_resubmitted(self):
        api = DashScopeMedia(ORIGIN, "fixture-key")
        session = FakeSession(FakeResponse([b"not audio"]))
        api.session = lambda: session
        api.json_request = AsyncMock(return_value={"output": {"finish_reason": "stop", "audio": {
            "url": "https://untrusted.invalid/result.wav",
        }}})
        with self.assertRaises(ModelFailure) as ctx:
            await api.synthesize("cosyvoice-v3.5-flash", VOICE, "测试")
        self.assertEqual(ctx.exception.category, "media_result_unknown")
        api.json_request.assert_awaited_once()
        session.get.assert_not_called()

    async def test_omni_video_url_and_encoded_cap(self):
        frames = [
            b'data: {"choices":[{"delta":{"content":"fixture"}}]}\n',
            b'data: {"choices":[],"usage":{"total_tokens":12}}\n',
            b"data: [DONE]\n",
        ]
        session = FakeSession(FakeResponse(frames))
        api = DashScopeMedia(ORIGIN, "fixture-key")
        api.session = lambda: session
        result = await api.understand("qwen3.8-omni-flash", b"", "video/mp4", "概述", 100, url=CDN)
        self.assertEqual(result, MeteredResult("fixture", 12))
        media = session.post.call_args.kwargs["json"]["messages"][0]["content"][0]
        self.assertEqual(media["video_url"]["url"], CDN)
        for data, url in [(b"", "https://invalid.test/movie.mp4"), (b"x", CDN),
                          (b"x" * (INLINE_BYTES + 1), None)]:
            with self.assertRaises(ModelFailure):
                await api.understand("qwen3.8-omni-flash", data, "video/mp4", "概述", 100, url=url)
        session.post.assert_called_once()


class EngineMediaTests(IsolatedAsyncioTestCase):
    asyncSetUp = previous.MediaTests.asyncSetUp
    save = previous.MediaTests.save
    deliver = previous.MediaTests.deliver

    def private(self):
        self.cfg["access"].update(private_enabled=True, private_users=["alice", "bob"])
        self.cfg["media"]["stt"]["allow_private"] = True
        self.cfg["memory"]["capture_private"] = False
        self.save()

    def voice(self, id, *, private=False, directed=False, uid="alice", location=None, persona="fish"):
        msg = event(id, "", uid=uid, location=location or (uid if private else "g1"),
            direct=directed, kind="private" if private else "group", persona=persona)
        msg.info.update(media=[("audio", str(self.path))], media_components=["At", "Plain", "Record"])
        return msg

    async def test_private_voice_transcribed_before_chat_then_explicit_cache_reuse(self):
        self.private()

        def reply(prompt, _system, kwargs):
            self.host.transcribe.assert_awaited_once()
            data = json.loads(prompt)
            self.assertIn("合成语音测试", data["target_text"])
            self.assertIn("语音转写", data["target_text"])
            self.assertEqual(data["media_input_status"][0]["status"], "已转写")
            self.assertFalse(any(t["name"] == "transcribe_audio" for t in kwargs["tools"]))
            return "听到了呀"

        self.host.responses.append(reply)
        await self.deliver(self.voice("private-audio", private=True))
        await self.deliver(event("explicit", "转文字", location="alice", kind="private"))
        self.host.transcribe.assert_awaited_once_with("native-stt", str(self.path))
        self.assertEqual(self.host.sent[-1][1], "语音转写：合成语音测试")
        scope = metadata("alice", "private")["scope"]
        row = next(r for r in self.engine.store.context(scope, 10) if r["ext_id"] == "private-audio")
        self.assertEqual(row["text"].count("合成语音测试"), 1)
        self.assertEqual(row["memory_done"], 1)
        self.assertEqual(sum(r["used"] for r in await self.engine.media.overview()), 1)
        logs = list(self.engine.log.recent)
        self.assertTrue(any(r["code"] == "input_received" and r["audio_count"] == 1 for r in logs))
        self.assertTrue(any(r["code"] == "input_cache_hit" for r in logs))
        self.assertNotIn("合成语音测试", json.dumps(logs, ensure_ascii=False))

    async def test_unselected_group_speech_does_not_spend(self):
        await self.deliver(self.voice("ordinary"))
        self.host.transcribe.assert_not_awaited()
        self.omni.assert_not_awaited()
        self.assertEqual(self.host.calls, [])
        self.assertEqual(await self.engine.media.overview(), [])

    async def test_selected_group_speech_decision_first_then_voice_then_reply(self):
        self.cfg["decision"].update(ordinary_check_probability=1.0, dynamic_enabled=False)
        self.save()

        def decide(prompt, _system, _kwargs):
            self.host.transcribe.assert_not_awaited()
            data = json.loads(prompt)
            return json.dumps({"reply": True, "confidence": 1, "target": data["new_ids"][-1], "reason": "fixture"})

        def reply(prompt, _system, _kwargs):
            self.host.transcribe.assert_awaited_once()
            self.assertIn("合成语音测试", json.loads(prompt)["target_text"])
            return "我听见啦"

        self.host.responses.extend([decide, reply])
        await self.deliver(self.voice("selected"))
        self.host.transcribe.assert_awaited_once()
        self.omni.assert_not_awaited()
        self.assertEqual(self.host.sent[-1][1], "我听见啦")

    async def test_auto_off_explicit_stt_still_works_and_no_cross_user_cache(self):
        self.private()
        self.cfg["media"]["stt"]["auto_transcribe"] = False
        self.save()
        self.host.responses.append("要我转写的话跟我说一声")
        await self.deliver(self.voice("audio", private=True))
        self.host.transcribe.assert_not_awaited()
        await self.deliver(event("other", "转文字", uid="bob", location="bob", kind="private"))
        self.host.transcribe.assert_not_awaited()
        await self.deliver(event("mine", "转文字", location="alice", kind="private"))
        self.host.transcribe.assert_awaited_once()
        await self.deliver(event("other-persona", "转文字", location="alice", kind="private", persona="other"))
        self.host.transcribe.assert_awaited_once()

    async def test_transcript_obeys_user_rule_and_is_not_sent_to_chat(self):
        self.private()
        meta = metadata("alice", "private")
        add_message(self.engine.store, meta, "alice", "initial fixture", "fixture")
        self.engine.store.edit_person(meta["scope"], "alice", {
            "deny_keywords": ["restricted fixture"], "deny_reply": "这个不聊啦",
        })
        self.host.transcribe.return_value = "restricted fixture"
        await self.deliver(self.voice("denied-audio", private=True))
        self.assertEqual(self.host.sent[-1][1], "这个不聊啦")
        self.assertEqual(self.host.calls, [])
        row = next(r for r in self.engine.store.context(meta["scope"], 10) if r["ext_id"] == "denied-audio")
        self.assertEqual(row["text"], "[受限请求]")
        self.assertEqual((row["memory_done"], row["style_done"]), (1, 1))

    async def test_stt_failure_never_automatically_falls_back_to_omni(self):
        self.private()
        self.cfg["media"]["omni"]["allow_private"] = True
        self.save()
        self.host.transcribe.side_effect = ModelFailure("credential_invalid")
        self.host.responses.append("语音识别的配置好像有点问题")
        await self.deliver(self.voice("failed", private=True))
        self.host.transcribe.assert_awaited_once()
        self.omni.assert_not_awaited()
        self.assertIn("配置", self.host.sent[-1][1])

    async def test_revoke_while_preparing_prevents_paid_call(self):
        self.private()
        entered, release = asyncio.Event(), asyncio.Event()

        async def locate(_component):
            entered.set()
            await release.wait()
            return str(self.path)

        self.host.media_file = locate
        await self.engine.on_event(self.voice("revoke", private=True))
        await asyncio.wait_for(entered.wait(), 3)
        self.cfg["media"]["stt"]["enabled"] = False
        self.save()
        release.set()
        await asyncio.wait_for(next(iter(self.engine.states.values())).worker, 4)
        self.host.transcribe.assert_not_awaited()
        self.omni.assert_not_awaited()
        self.assertEqual(await self.engine.media.overview(), [])

    async def test_native_and_host_tts_switch_preserves_both_and_never_retries(self):
        native = AsyncMock(return_value=MeteredResult((previous.sound(), "audio/wav"), 5))
        self.engine.conversation_media.api = lambda kind, provider, meta: (
            provider, SimpleNamespace(synthesize=native))
        self.host.media_provider_catalog = lambda: [{"id":"Qwen/chat", "model":"qwen-flash", "origin":ORIGIN}]
        self.host.media_provider_key = lambda _: "fixture-key"
        self.cfg["media"]["tts"].update(backend="native", native_voice=VOICE, native_provider="Qwen/chat",
            daily_units=200, scope_daily_units=200)
        self.save()
        self.host.responses.append("测试语音")
        await self.deliver(event("native-tts", "用语音回复：你好"))
        native.assert_awaited_once_with("cosyvoice-v3.5-flash", VOICE, "测试语音", stream=True)
        self.host.synthesize.assert_not_awaited()
        self.assertEqual(self.host.attachments[0][:2], ("audio", previous.sound()))
        native.side_effect = ModelFailure("timeout")
        self.host.responses.append("不重复合成")
        await self.deliver(event("native-tts-failed", "用语音回复：再说一次"))
        self.assertEqual(native.await_count, 2)
        self.host.synthesize.assert_not_awaited()
        self.assertEqual(self.host.sent[-1][1], "不重复合成")
        self.cfg["media"]["tts"]["backend"] = "astrbot"
        self.save()
        self.host.responses.append("宿主语音")
        await self.deliver(event("host-tts", "用语音回复：测试宿主"))
        self.host.synthesize.assert_awaited_once_with("native-tts", "宿主语音")
        self.assertEqual(native.await_count, 2)
        self.assertEqual(self.engine.config.snapshot()["media"]["tts"]["native_voice"], VOICE)
        self.assertEqual(len(self.host.attachments), 2)
        self.assertEqual({r["backend"] for r in self.engine.log.recent
            if r["code"] == "provider_call" and r["task"] == "tts"}, {"native", "astrbot"})

    async def test_switch_does_not_reset_shared_daily_media_quota(self):
        meta = metadata()
        self.cfg["media"]["tts"].update(daily_units=6, scope_daily_units=6)
        self.save()
        operation = AsyncMock(return_value=MeteredResult("fixture", 5))
        await self.engine.media.run("tts", meta, 5, operation)
        self.cfg["media"]["tts"].update(backend="native", native_voice=VOICE, native_provider="Qwen/chat")
        self.save()
        with self.assertRaises(BudgetExceeded):
            await self.engine.media.run("tts", meta, 2, operation)
        operation.assert_awaited_once()

    async def test_concurrent_caption_requests_share_paid_result(self):
        await self.deliver(self.voice("cached-but-unselected"))
        state = self.engine.states[metadata()["scope"]]
        item = state.media[-1]
        entered, release = asyncio.Event(), asyncio.Event()

        async def recognize(*args):
            entered.set()
            await release.wait()
            return "同一条录音"

        self.host.transcribe.side_effect = recognize
        conversation = self.engine.conversation_media
        async def caption():
            return await conversation.caption("stt", metadata(), None, item, "", asyncio.Event())
        first = asyncio.create_task(caption())
        await asyncio.wait_for(entered.wait(), 2)
        second = asyncio.create_task(caption())
        release.set()
        self.assertEqual(await asyncio.wait_for(asyncio.gather(first, second), 3), ["同一条录音"]*2)
        self.host.transcribe.assert_awaited_once()
        self.assertFalse(conversation._caption_locks)

    async def test_cancel_during_attachment_download_cleans_temp_and_does_not_spend(self):
        await self.deliver(self.voice("cached"))
        state = self.engine.states[metadata()["scope"]]
        item = state.media[-1]
        self.host.media_sources = lambda _: (VOICE_CDN,)
        started, interrupt = asyncio.Event(), asyncio.Event()
        paths = []

        async def download(_url, output, _cap):
            paths.append(output)
            output.write_bytes(b"partial fixture")
            started.set()
            await asyncio.Future()

        with patch("astrbot_plugin_fiyu_core.core.media_input.download_attachment", side_effect=download):
            work = asyncio.create_task(self.engine.conversation_media.caption(
                "stt", metadata(), None, item, "", interrupt))
            await asyncio.wait_for(started.wait(), 3)
            interrupt.set()
            self.assertIsNone(await asyncio.wait_for(work, 3))
        self.assertTrue(paths)
        self.assertFalse(paths[0].parent.exists())
        self.host.transcribe.assert_not_awaited()
        self.assertEqual(await self.engine.media.overview(), [])

    async def test_native_stt_uses_selected_backend_not_host_alias(self):
        self.private()
        self.cfg["media"]["stt"].update(backend="native", native_provider="Qwen/" + ASR)
        self.save()
        native = AsyncMock(return_value=MeteredResult("原生转写", 1))
        self.engine.conversation_media.api = lambda kind, provider, meta: (
            ASR, SimpleNamespace(transcribe=native))
        self.host.responses.append("好呀")
        await self.deliver(self.voice("native-stt", private=True))
        native.assert_awaited_once_with(ASR, previous.sound(), "audio/wav", 1)
        self.host.transcribe.assert_not_awaited()

    @skipUnless(HAS_FFMPEG, "requires local ffmpeg and ffprobe")
    async def test_video_understanding_job_does_not_block_a_new_chat_turn(self):
        self.private()
        self.cfg["media"]["omni"].update(allow_private=True)
        self.save()
        movie = Path(self.tmp.name) / "movie.mp4"
        make_video(movie, mb=10)
        entered, release = asyncio.Event(), asyncio.Event()

        async def understand(*args, **kwargs):
            self.assertLessEqual(len(args[1]), INLINE_BYTES)
            entered.set()
            await release.wait()
            return MeteredResult("看见实际合成画面了", 12)

        self.omni.side_effect = understand
        msg = event("video", "", location="alice", kind="private")
        msg.info.update(media=[("video", str(movie))], media_components=["At", "Video"])
        await self.engine.on_event(msg)
        await asyncio.wait_for(entered.wait(), 6)
        try:
            self.host.responses.extend(["聊天没有被堵住", "哇这个视频真有意思"])
            await self.engine.on_event(event("check", "在嘛", location="alice", kind="private"))
            state = self.engine.states[metadata("alice", "private")["scope"]]
            await asyncio.wait_for(state.worker, 3)
            self.assertEqual(self.host.sent[-1][1], "聊天没有被堵住")
        finally:
            release.set()
        jobs = [j.task for j in self.engine.media_jobs.active.values()]
        await asyncio.wait_for(asyncio.gather(*jobs), 4)
        self.assertEqual(self.host.sent[-1][1], "哇这个视频真有意思")
        self.host.transcribe.assert_not_awaited()
