"""Offline v0.3.6 release gates: VIS-01, TOOL-01, MED-01/02, AV-01, TTS-01, CHAT-01, LOG-01, PERSON-01, STYLE-01."""
from __future__ import annotations

import asyncio
import io
import json
import shutil
import sqlite3
import struct
import subprocess
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase, skipUnless
from unittest.mock import AsyncMock, Mock

from astrbot_plugin_fiyu_core.core import dependencies
from astrbot_plugin_fiyu_core.core.cognition import count_delta, is_due
from astrbot_plugin_fiyu_core.core.config import defaults, validate
from astrbot_plugin_fiyu_core.core.dashscope_media import (
    DashScopeMedia,
    complete_stream_wav,
    diagnose_audio,
    normalize_tts_audio,
)
from astrbot_plugin_fiyu_core.core.identity import global_id
from astrbot_plugin_fiyu_core.core.interaction import safe_ack, safe_status
from astrbot_plugin_fiyu_core.core.media import MeteredResult
from astrbot_plugin_fiyu_core.core.memory import normalize_styles
from astrbot_plugin_fiyu_core.core.store import SCHEMA_VERSION, Store
from astrbot_plugin_fiyu_core.core.telemetry import ModelFailure
from astrbot_plugin_fiyu_core.core.util import now
from test_core import add_message, event, metadata, tool_response
import test_v030_media as fixtures
from test_v031 import MODEL, ORIGIN, PROVIDER
from test_v034_media import FakeResponse, FakeSession, HAS_FFMPEG, VOICE, make_video
from test_v035 import ingest, private_meta, remember


class VisionAndToolTests(IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.MediaTests.asyncSetUp
    save = fixtures.MediaTests.save
    deliver = fixtures.MediaTests.deliver

    def configure(self, private=False):
        self.host.media_provider_catalog = lambda: [{"id": PROVIDER, "model": MODEL, "origin": ORIGIN}]
        self.host.media_provider_key = lambda _: "fixture-key"
        self.cfg["media"]["image"].update(provider=PROVIDER, daily_units=10, scope_daily_units=10)
        self.cfg["models"]["vision_provider"] = "vision"
        if private:
            self.cfg["access"].update(private_enabled=True, private_users=["alice"])
            self.cfg["media"]["image"]["allow_private"] = True
        self.save()
        self.png1 = Path(self.tmp.name) / "ref1.png"
        self.png2 = Path(self.tmp.name) / "ref2.png"
        self.png1.write_bytes(fixtures.PNG)
        self.png2.write_bytes(fixtures.PNG + b"second-image")

    def pictured(self, ext, *, private=False, uid="alice", path=None, text="[图片×1]", direct=False):
        msg = event(ext, text, uid=uid, location=uid if private else "g1",
                    kind="private" if private else "group", direct=direct)
        msg.info.update(images=[str(path or self.png1)], original="" if text == "[图片×1]" else text)
        return msg

    async def test_vis01_cross_message_reuses_cached_caption_without_keywords(self):
        """VIS-01: Send GPT screenshot (silent observe), then comment without '图' keyword -> reuses cached caption."""
        self.configure()
        self.cfg["reply"]["vision_strategy"] = "full"
        self.cfg["reply"]["vision_observe_daily_calls"] = 5
        self.cfg["decision"]["ordinary_check_probability"] = 0.0
        self.save()
        self.host.responses.append('{"captions":["一张GPT讲冷笑话的对话截图"]}')
        await self.deliver(self.pictured("shot-518"))
        vision_calls_after_first = sum(1 for c in self.host.calls if c["provider"] == "vision")
        self.assertEqual(vision_calls_after_first, 1)

        def reply_without_keyword(prompt, _system, _kwargs):
            data = json.loads(prompt)
            self.assertTrue(any("GPT讲冷笑话" in d["description"] for d in data["image_descriptions"]))
            self.assertTrue(any(d.get("reused") for d in data["image_descriptions"]))
            return "哈哈GPT这个冷笑话确实有点东西"

        self.host.responses.append(reply_without_keyword)
        await self.deliver(event("comment-519", "你看 GPT 都比你有幽默感", direct=True))
        self.assertEqual(self.host.sent[-1][1], "哈哈GPT这个冷笑话确实有点东西")
        # Zero extra vision calls were made on turn 2!
        self.assertEqual(sum(1 for c in self.host.calls if c["provider"] == "vision"), 1)

    async def test_tool01_semantic_inspect_image_fetches_unseen_asset_and_caches(self):
        """TOOL-01: Economy mode leaves screenshot unanalyzed; model calls inspect_image by asset_id."""
        self.configure()
        self.cfg["reply"]["vision_strategy"] = "economy"
        self.cfg["decision"]["ordinary_check_probability"] = 0.0
        self.save()
        await self.deliver(self.pictured("shot-unseen"))
        self.assertEqual(sum(1 for c in self.host.calls if c["provider"] == "vision"), 0)

        captured_asset = []

        def first_round(prompt, _system, kwargs):
            data = json.loads(prompt)
            self.assertEqual(data["image_descriptions"], [])
            assets = [a for a in data["recent_assets"] if a["type"] == "image"]
            self.assertEqual(len(assets), 1)
            aid = assets[0]["asset_id"]
            captured_asset.append(aid)
            self.assertIn("inspect_image", {t["name"] for t in kwargs["tools"]})
            return tool_response("call-img", ("inspect_image", {"asset_ids": [aid], "mode": "normal"}))

        self.host.responses.extend([
            first_round,
            '{"captions":["截图里GPT写了一段搞笑打油诗"]}',
            "哈哈它这段打油诗还挺顺口",
        ])
        await self.deliver(event("ask-519", "你看 GPT 都比你有幽默感", direct=True))
        self.assertEqual(self.host.sent[-1][1], "哈哈它这段打油诗还挺顺口")
        self.assertEqual(sum(1 for c in self.host.calls if c["provider"] == "vision"), 1)
        self.assertTrue(any(
            r["code"] == "image_inspected" and captured_asset[0] in (r.get("asset_ids") or [])
            for r in self.engine.log.recent
        ))

    async def test_med01_mobile_sequential_two_images_preserve_order_and_user_isolation(self):
        """MED-01: Request 2 reference images, receive 1st (action), ignore bob's image, receive 2nd (char) -> ordered Wan call."""
        self.configure()
        self.host.responses.extend([
            tool_response("plan-2", ("plan_media", {
                "operation": "edit_image",
                "request_quote": "我一会发两张参考图，第一张动作参考，第二张角色参考，画海边插画",
                "content": "按图1动作画图2角色在海边",
                "wait_for": "reference",
                "expected_count": 2,
            })),
            "好呀，你按顺序发两张参考图过来吧",
        ])
        await self.deliver(event(
            "req", "我一会发两张参考图，第一张动作参考，第二张角色参考，画海边插画", direct=True
        ))
        self.draw.assert_not_awaited()
        # 1st image from alice (action reference) -> collected, still waiting for 2nd
        await self.deliver(self.pictured("img1", path=self.png1))
        self.draw.assert_not_awaited()
        self.assertIn("第 1 张", self.host.sent[-1][1])
        # Unrelated image from bob -> must be isolated and never mixed in
        await self.deliver(self.pictured("bob-img", uid="bob", path=self.png2))
        self.draw.assert_not_awaited()
        # 2nd image from alice (character reference) -> now both arrive in exact order [png1, png2]
        await self.deliver(self.pictured("img2", path=self.png2))
        self.draw.assert_awaited_once()
        refs = self.draw.await_args.args[-1]
        self.assertEqual(refs, [(self.png1.read_bytes(), "image/png"), (self.png2.read_bytes(), "image/png")])
        bound_logs = [r for r in self.engine.log.recent if r["code"] == "reference_bound"]
        self.assertTrue(bound_logs and bound_logs[-1]["input_count"] == 2 and len(bound_logs[-1]["asset_ids"]) == 2)

    async def test_med01_images_first_then_numbered_multi_reference_edit(self):
        """MED-01: Send img1 then img2, then say '改图：按图1动作画图2角色' -> both passed in order."""
        self.configure()
        await self.deliver(self.pictured("a1", path=self.png1))
        await self.deliver(self.pictured("a2", path=self.png2))
        await self.deliver(event("edit-multi", "改图：按图1动作画图2角色在森林里", direct=True))
        self.draw.assert_awaited_once()
        self.assertEqual(
            self.draw.await_args.args[-1],
            [(self.png1.read_bytes(), "image/png"), (self.png2.read_bytes(), "image/png")],
        )

    @skipUnless(HAS_FFMPEG, "requires local ffmpeg and ffprobe")
    async def test_av01_ordinary_video_share_routes_through_chat_model_without_task_ack(self):
        """AV-01 + CHAT-01: Sharing a fireworks video gets natural persona reply, not dry report or task ack."""
        self.configure(private=True)
        self.cfg["media"]["omni"].update(allow_private=True, auto_understand=True)
        self.save()
        movie = Path(self.tmp.name) / "fireworks.mp4"
        make_video(movie, duration=1)
        self.omni.return_value = MeteredResult("夜空中有金色烟花绽放，背景有人欢呼", 20)

        def natural_chat(prompt, system, _kwargs):
            data = json.loads(prompt)
            self.assertIn("media_observations", data)
            self.assertIn("金色烟花", data["media_observations"][0]["observation"])
            self.assertIn("私聊", system)
            return "哇这烟花也太好看了吧！"

        self.host.responses.append(natural_chat)
        msg = event("fw", "", location="alice", kind="private")
        msg.info.update(media=[("video", str(movie))], media_components=["Video"])
        await self.deliver(msg)
        self.assertEqual(self.omni.await_args.kwargs.get("mode"), "observe")
        # Only the natural chat reply was sent — no mechanical "好呀，我试试看" task ack!
        self.assertEqual([text for _, text in self.host.sent], ["哇这烟花也太好看了吧！"])

    async def test_chat01_private_status_blocks_group_leak(self):
        """CHAT-01: Private chat status guard rejects '发群里' phrasing."""
        self.assertEqual(safe_status("我马上发群里给你看", session_type="private"), "")
        self.assertEqual(safe_ack("等我画完发群里", session_type="private"), "")
        self.assertEqual(safe_status("我马上发给你看", session_type="private"), "我马上发给你看")
        self.assertEqual(safe_status("我马上发群里给你看", session_type="group"), "我马上发群里给你看")


class TtsNormalizationTests(IsolatedAsyncioTestCase):
    @staticmethod
    def make_wav(seconds=1, rate=24000):
        buf = io.BytesIO()
        with wave.open(buf, "wb") as out:
            out.setparams((1, 2, rate, 0, "NONE", "not compressed"))
            out.writeframes(b"\x01\x02" * (seconds * rate))
        return buf.getvalue()

    def test_tts01_repairs_streaming_header_and_trailing_list_chunk(self):
        raw = self.make_wav(1)
        # Case 1: streaming 0xffffffff sizes in downloaded file
        streamed = bytearray(raw)
        struct.pack_into("<I", streamed, 4, 0xffffffff)
        struct.pack_into("<I", streamed, 40, 0xffffffff)
        repaired = normalize_tts_audio(bytes(streamed))
        self.assertEqual(repaired, raw)
        # Case 2: valid WAV with extra LIST/INFO metadata chunk + streaming RIFF length
        pcm_data = raw[44:]
        info_chunk = b"LIST" + struct.pack("<I", 4) + b"INFO"
        with_list = (
            b"RIFF" + struct.pack("<I", 36 + len(info_chunk) + len(pcm_data)) + b"WAVE"
            + raw[12:36] + info_chunk + b"data" + struct.pack("<I", len(pcm_data)) + pcm_data
        )
        cleaned = normalize_tts_audio(with_list)
        self.assertEqual(cleaned[:4], b"RIFF")
        self.assertEqual(diagnose_audio(cleaned)["container"], "wav")
        streamed_list = (
            b"RIFF" + struct.pack("<I", 0xffffffff) + b"WAVE"
            + raw[12:36] + info_chunk + b"data" + struct.pack("<I", len(pcm_data)) + pcm_data
        )
        self.assertEqual(normalize_tts_audio(streamed_list), raw)
        # Truncated WAV is still rejected by complete_stream_wav
        with self.assertRaises(ValueError):
            complete_stream_wav(raw[:-100])

    @skipUnless(HAS_FFMPEG, "requires local ffmpeg and ffprobe")
    async def test_tts01_normalizes_mp3_response_via_ffmpeg_without_second_synthesis(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            wav_path = root / "in.wav"
            mp3_path = root / "cosy.mp3"
            wav_path.write_bytes(self.make_wav(1))
            subprocess.run(
                ["ffmpeg", "-v", "error", "-y", "-i", str(wav_path), "-c:a", "libmp3lame", str(mp3_path)],
                check=True, timeout=15, capture_output=True,
            )
            mp3_bytes = mp3_path.read_bytes()
            self.assertEqual(diagnose_audio(mp3_bytes)["container"], "mp3")

            events = []
            api = DashScopeMedia(ORIGIN, "fixture-key", progress=lambda code, **kw: events.append((code, kw)))
            link = "http://dashscope-result-bj.oss-cn-beijing.aliyuncs.com/out.mp3?sig=ok"
            api.json_request = AsyncMock(return_value={
                "output": {"finish_reason": "stop", "audio": {"url": link}},
                "usage": {"characters": 12},
            })
            session = FakeSession(FakeResponse([mp3_bytes]))
            api.session = lambda: session
            result = await api.synthesize("cosyvoice-v3.5-flash", VOICE, "你好呀", stream=False)
            self.assertEqual(result.units, 12)
            audio_data, mime = result.value
            self.assertEqual(mime, "audio/wav")
            self.assertTrue(audio_data.startswith(b"RIFF"))
            api.json_request.assert_awaited_once()
            self.assertTrue(any(code == "tts_audio_diagnosed" and kw.get("container") == "mp3" for code, kw in events))
            self.assertTrue(any(code == "tts_audio_normalized" and kw.get("normalized") is True for code, kw in events))


class PersonCognitionAndStyleTests(IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.MediaTests.asyncSetUp
    save = fixtures.MediaTests.save

    async def test_person01_incremental_thresholds_interval_review_auto_and_invalidation(self):
        self.cfg["access"].update(private_enabled=True, private_users=["alice"])
        self.cfg["memory"].update(
            profile_auto_enabled=True,
            profile_initial_threshold=5,
            profile_delta_threshold=3,
            profile_min_interval_hours=24,
            profile_apply_mode="review",
        )
        self.save()
        store = self.engine.store
        meta = private_meta()
        qid = global_id("qq_official", "qq-test", "alice")
        mids = []
        for idx in range(4):
            row = ingest(store, meta, "小蓝", f"个人事实 {idx}", f"m-{idx}")
            mids.append(remember(store, row, f"fact_{idx}", f"喜欢事物 {idx}", kind="profile"))
        # 4 < initial threshold (5): must NOT trigger
        res = await self.engine.cognition.organize_once(self.cfg)
        self.assertEqual(res["processed"], 0)

        # 5th distinct valid memory -> triggers once and saves pending review draft
        row5 = ingest(store, meta, "小蓝", "喜欢蓝鲸", "m-4")
        mids.append(remember(store, row5, "fact_4", "喜欢蓝鲸", kind="core"))
        self.host.responses.append(json.dumps({
            "summary": "小蓝喜欢蓝鲸和探索各种新鲜事物。",
            "first_impression": "挺随和的新朋友，对蓝鲸有好感。",
            "facts": ["喜欢蓝鲸"],
            "interests": ["蓝鲸"],
            "interaction_style": "",
            "impression": "聊天很舒服",
            "change_note": "",
            "cited_ids": [mids[0], mids[4]],
        }))
        res = await self.engine.cognition.organize_once(self.cfg)
        self.assertEqual(res, {"processed": 1, "mode": "review", "identity_id": qid, "persona": "fish"})
        # Duplicate evidence run does NOT re-trigger
        res_dup = await self.engine.cognition.organize_once(self.cfg)
        self.assertEqual(res_dup["processed"], 0)
        self.assertEqual(len(self.host.calls), 1)

        # Pending review is NOT injected until approved
        self.assertEqual(store.profile_for_reply(meta["scope"], row5["ref"], (), ["alice"], ["qq_official"]), "")
        prof = store.get_identity_profile(qid, "fish")
        self.assertIsNotNone(prof["pending"])
        store.approve_pending_profile(qid, "fish", prof["revision"])
        injected = store.profile_for_reply(meta["scope"], row5["ref"], (), ["alice"], ["qq_official"])
        self.assertIn("喜欢蓝鲸", injected)
        self.assertIn("聊天很舒服", injected)

        # Add 3 new distinct valid memories -> blocked by 24h min interval
        for idx in range(5, 8):
            r = ingest(store, meta, "小蓝", f"新事实 {idx}", f"m-{idx}")
            mids.append(remember(store, r, f"fact_{idx}", f"新增爱好 {idx}", kind="profile"))
        self.assertEqual((await self.engine.cognition.organize_once(self.cfg))["processed"], 0)

        # Advance past 24h -> triggers incremental update in auto mode, keeps first_impression & appends history
        with store.connection() as db:
            db.execute("UPDATE identity_profiles SET last_auto_at=? WHERE identity_id=? AND persona=?",
                       (now() - 25 * 3600, qid, "fish"))
        self.cfg["memory"]["profile_apply_mode"] = "auto"
        self.save()
        self.host.responses.append(json.dumps({
            "summary": "小蓝不仅喜欢蓝鲸，还经常研究技术项目。",
            "first_impression": "不应覆盖的初印象",
            "facts": ["喜欢蓝鲸", "新增爱好 7"],
            "interests": ["蓝鲸", "技术"],
            "interaction_style": "直爽幽默",
            "impression": "很有趣的熟人",
            "change_note": "发现对方对技术项目也很投入",
            "cited_ids": [mids[4], mids[7]],
        }))
        res2 = await self.engine.cognition.organize_once(self.cfg)
        self.assertEqual(res2["processed"], 1)
        updated = store.get_identity_profile(qid, "fish")
        self.assertEqual(updated["first_impression"], "挺随和的新朋友，对蓝鲸有好感。")
        self.assertEqual(len(updated["history"]), 1)
        self.assertIn("技术项目", updated["history"][0]["change"])
        self.assertEqual(len(updated["versions"]), 1)

        # Archiving cited memory IMMEDIATELY stops injection
        self.assertTrue(store.archive_memory(mids[7], False))
        self.assertEqual(store.profile_for_reply(meta["scope"], row5["ref"], (), ["alice"], ["qq_official"]), "")

        # Rollback restores previous version
        store.rollback_identity_profile(qid, "fish", updated["revision"])
        rolled = store.get_identity_profile(qid, "fish")
        self.assertIn("探索各种新鲜事物", rolled["summary"])

    def test_schema_5_to_6_upgrade_backup_and_preservation(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            db_path = root / "fiyu.sqlite3"
            # Build a minimal schema v5 database with an existing identity_profiles row
            s = Store(db_path)
            meta = private_meta()
            row = ingest(s, meta, "小蓝", "老事实", "old-1")
            mid = remember(s, row, "k1", "老事实")
            qid = global_id("qq_official", "qq-test", "alice")
            s.save_identity_profile(qid, "fish", "旧概述", [{"id": mid, "revision": 1}], 0)
            # Downgrade table shape & user_version to 5 to test real migration
            raw = sqlite3.connect(db_path)
            try:
                raw.execute("DROP TABLE identity_profiles")
                raw.execute("""CREATE TABLE identity_profiles (
                    identity_id TEXT NOT NULL, persona TEXT NOT NULL, summary TEXT NOT NULL,
                    source_ids TEXT NOT NULL DEFAULT '[]', updated REAL NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY(identity_id,persona))""")
                raw.execute("INSERT INTO identity_profiles VALUES(?,?,?,?,?,1)",
                            (qid, "fish", "旧概述", json.dumps([{"id": mid, "revision": 1}]), now()))
                raw.execute("PRAGMA user_version=5")
                raw.commit()
            finally:
                raw.close()
            upgraded = Store(db_path)
            raw2 = sqlite3.connect(db_path)
            try:
                self.assertEqual(raw2.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            finally:
                raw2.close()
            backups = list((root / "upgrade_backups").glob("v0.3.5-*/fiyu-before-v0.3.6.sqlite3"))
            self.assertEqual(len(backups), 1)
            prof = upgraded.get_identity_profile(qid, "fish")
            self.assertEqual(prof["summary"], "旧概述")

    def test_style01_rejects_common_fillers_and_duplicate_text_evidence(self):
        store = self.engine.store
        meta = metadata()
        a = add_message(store, meta, "alice", "确实啊老哥", "s1")
        b = add_message(store, meta, "bob", "确实啊老哥", "s2")
        c = add_message(store, meta, "alice", "这波开雾去偷肉山叫偷鸡", "s3")
        d = add_message(store, meta, "bob", "这波开雾去偷肉山叫偷鸡", "s4")
        settings = defaults()["learning"]
        extracted = normalize_styles({"styles": [
            {"pattern": "确实", "kind": "expression", "meaning": "表示同意", "example": "确实",
             "confidence": 0.96, "learning_value": 0.9, "evidence_kind": "recurring_meme",
             "explicit_definition": False, "source_ids": [a["seq"], b["seq"]]},
            {"pattern": "偷鸡", "kind": "slang", "meaning": "开雾偷打肉山", "example": "偷鸡",
             "confidence": 0.96, "learning_value": 0.95, "evidence_kind": "group_specific",
             "explicit_definition": True, "source_ids": [c["seq"]]},
        ]}, [a, b, c, d], settings)
        self.assertEqual([x["pattern"] for x in extracted], ["偷鸡"])
        store.commit_styles(meta["scope"], extracted, [c["seq"]], True, min_batches=2)
        # Identical message text in a second message must NOT accumulate a 2nd independent batch
        dup = normalize_styles({"styles": [
            {"pattern": "偷鸡", "kind": "slang", "meaning": "开雾偷打肉山", "example": "偷鸡",
             "confidence": 0.96, "learning_value": 0.95, "evidence_kind": "group_specific",
             "explicit_definition": True, "source_ids": [d["seq"]]},
        ]}, [d], settings)
        store.commit_styles(meta["scope"], dup, [d["seq"]], True, min_batches=2)
        item = store.list_styles(meta["scope"])[0]
        self.assertEqual((item["status"], item["verified_batches"]), ("pending", 1))

    def test_ui01_dependency_clears_stale_error_when_tools_available(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            cfg = self.engine.config
            manager = dependencies.DependencyManager(root, cfg, Mock())
            manager.state, manager.message = "failed", "旧安装超时错误"
            manual = root / "bin"
            manual.mkdir()
            suffix = ".exe" if dependencies.os.name == "nt" else ""
            (manual / ("ffmpeg" + suffix)).write_bytes(b"MZ")
            (manual / ("ffprobe" + suffix)).write_bytes(b"MZ")
            snap = cfg.snapshot()
            snap["media"]["ffmpeg_directory"] = str(manual)
            cfg.save(snap, cfg.revision())
            import hashlib
            from unittest.mock import patch
            pin = hashlib.sha256(b"MZ").hexdigest()
            def version(argv, **kwargs):
                return Mock(stdout=Path(argv[0]).stem + " version 7.1")
            with patch.object(dependencies, "manual_pin", return_value=(pin, "7.1")), patch(
                    "subprocess.run", side_effect=version):
                status = manager.status()
            self.assertEqual(status["ffmpeg_status"], "available")
            self.assertEqual(status["ffprobe_status"], "available")
            self.assertEqual(status["status"], "ready")
            self.assertEqual(status["message"], "")
