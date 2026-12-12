"""CHAT-09: a failed history UPDATE must not discard verified image evidence."""
from __future__ import annotations

import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

import test_chat09 as receipts
import test_v027_vision as vision
from batch_sync import enqueue_together
from test_core import metadata


class VisionHistoryTests(unittest.IsolatedAsyncioTestCase):
    save = vision.VisionStrategyTests.save
    send = vision.VisionStrategyTests.send
    providers = vision.VisionStrategyTests.providers
    pictured = staticmethod(vision.VisionStrategyTests.pictured)
    judge = staticmethod(vision.VisionStrategyTests.judge)
    failing = receipts.ReceiptTests.failing

    async def asyncSetUp(self):
        await vision.VisionStrategyTests.asyncSetUp(self)
        self.store = self.engine.store
        self.cfg["persona"]["history_enabled"] = True
        self.cfg["models"]["ocr_provider"] = "ocr"
        self.cfg["reply"]["images_per_reply"] = 2
        self.save()
        # Keep real asset INSERTs, but exclude unrelated background file I/O.
        self.engine._archive_image = AsyncMock()

    def fail_vision(self, condition="1"):
        return self.failing("chat_assets", f"NEW.observation_type='vision' AND {condition}", "UPDATE")

    def rows(self):
        with self.store.connection() as db:
            return [tuple(r) for r in db.execute(
                "SELECT asset_id, caption, observation_type, status FROM chat_assets ORDER BY message"
            )]

    def assert_usage(self, module):
        with self.store.connection() as db:
            usage = db.execute(
                "SELECT module, SUM(calls), SUM(failures) FROM usage "
                "WHERE module IN ('vision','vision_observe','ocr') GROUP BY module"
            ).fetchall()
        self.assertEqual([tuple(r) for r in usage], [(module, 1, 0)])

    def assert_warnings(self, *stages):
        logs = list(self.engine.log.recent)
        warnings = [r for r in logs if r["code"] == "asset_caption_failed"]
        self.assertEqual([r["stage"] for r in warnings], list(stages))
        for row in warnings:
            self.assertEqual((row["media_type"], row["exception"]), ("image", "IntegrityError"))
            self.assertTrue(row["asset_ids"])
        serialized = json.dumps(logs, ensure_ascii=False)
        for secret in ("private-fixture-detail", "合成识别证据", str(self.host.path)):
            self.assertNotIn(secret, serialized)

    async def test_direct_caption_survives_update_and_redelivery(self):
        msg = self.pictured("direct", "看看这张图 [图片×1]", direct=True)
        self.host.responses.extend(['["合成识别证据"]', "收到了"])
        with self.fail_vision():
            await self.send(msg)
        await self.send(msg)
        self.assertEqual(self.providers(), ["vision", "chat"])
        self.assertEqual(json.loads(self.host.calls[-1]["prompt"])["image_descriptions"][0]["description"],
                         "合成识别证据")
        self.assertEqual(self.host.sent, [(msg, "收到了")])
        self.assertEqual(self.rows(), [("img-1-1", "", "", "placeholder")])
        self.assert_usage("vision")
        self.assert_warnings("reply")

    async def group_turn(self, strategy, text, module, stages):
        self.cfg["reply"].update(vision_strategy=strategy, vision_observe_daily_calls=1)
        self.save()
        msg = self.pictured("group", text)
        self.host.responses.extend(['["合成识别证据"]', self.judge, "收到了"])
        with self.fail_vision():
            await self.send(msg)
        self.assertEqual(self.providers(), ["ocr" if module == "ocr" else "vision", "judge", "chat"])
        judge, chat = [json.loads(call["prompt"])["image_descriptions"] for call in self.host.calls[1:]]
        self.assertEqual(judge, chat)
        self.assertEqual(chat[0]["description"], "合成识别证据")
        if module == "ocr":
            self.assertEqual(chat[0]["kind"], "ocr")
        self.assertEqual(self.host.sent, [(msg, "收到了")])
        self.assert_usage(module)
        self.assert_warnings(*stages)

    async def test_balanced_judgment_and_reply(self):
        await self.group_turn("balanced", "[图片×1]", "vision", ["pre-decision", "reply"])

    async def test_full_observation_and_reply(self):
        await self.group_turn("full", "[图片×1]", "vision_observe", ["observe", "pre-decision", "reply"])

    async def test_ocr_judgment_and_reply(self):
        await self.group_turn("balanced", "请提取图里的文字 [图片×1]", "ocr", ["pre-decision", "reply"])

    async def test_cached_caption_still_usable_in_second_turn(self):
        self.cfg["reply"]["image_cache_entries"] = 5
        self.save()
        self.host.responses.extend(['["合成识别证据"]', "第一张", "第二张"])
        await self.send(self.pictured("first", direct=True))
        with self.fail_vision():
            await self.send(self.pictured("second", direct=True))
        self.assertEqual(self.providers(), ["vision", "chat", "chat"])
        self.assertEqual([t for _, t in self.host.sent], ["第一张", "第二张"])
        evidence = json.loads(self.host.calls[-1]["prompt"])["image_descriptions"]
        self.assertEqual(evidence[0]["description"], "合成识别证据")
        self.assertNotEqual(evidence[0]["message"], 1)
        self.assertEqual(self.rows()[0][1:], ("合成识别证据", "vision", "placeholder"))
        self.assertEqual(self.rows()[1][1:], ("", "", "placeholder"))
        self.assert_usage("vision")
        self.assert_warnings("reply")

    async def test_partial_failure_isolated_per_asset_without_reindex(self):
        self.host.responses.extend(['["合成识别证据"]', "收到了"])
        history = self.engine.history
        with patch.object(history, "index", wraps=history.index) as index, \
                self.fail_vision("NEW.asset_id='img-1-1'"):
            await enqueue_together(self.engine, self.pictured("one"), self.pictured("two", direct=True))
        self.assertEqual(index.call_count, 2)
        self.assertEqual(self.providers(), ["vision", "chat"])
        self.assertEqual(self.rows(), [("img-1-1", "", "", "placeholder"),
                                       ("img-2-1", "合成识别证据", "vision", "placeholder")])
        self.assertEqual(len(json.loads(self.host.calls[-1]["prompt"])["image_descriptions"]), 2)
        self.assert_usage("vision")
        self.assert_warnings("reply")

    async def seed_tool(self):
        self.cfg["decision"]["ordinary_check_probability"] = 0
        self.save()
        await self.send(self.pictured("seed"))
        self.assertFalse(self.providers())
        return dict(metadata(), available_image_assets=["img-1-1"])

    async def test_inspect_tool_preserves_result_and_missing_ids(self):
        meta = await self.seed_tool()
        tools = self.engine.tools
        self.host.responses.append('["合成识别证据"]')
        with self.fail_vision(), patch.object(self.engine.history, "index") as index:
            raw = await tools.execute(tools.specs(meta, self.cfg), "inspect_image",
                                      {"asset_ids": ["img-1-1", "img-80-1"]}, meta, self.cfg, None, "", [])
        index.assert_not_called()
        result = json.loads(raw)
        self.assertEqual(result["images"][0]["description"], "合成识别证据")
        self.assertEqual(result["missing"], ["img-80-1"])
        self.assertEqual(self.providers(), ["vision"])
        self.assert_usage("vision")
        self.assert_warnings("tool")

    async def test_history_off_and_blocked_source_do_not_write(self):
        meta = await self.seed_tool()
        self.cfg["persona"]["history_enabled"] = False
        self.save()
        self.host.responses.append('["合成识别证据"]')
        with patch.object(self.engine.history, "update") as update:
            result = await self.engine._inspect_images(meta, self.cfg, ["img-1-1"])
            self.assertEqual(result["images"][0]["description"], "合成识别证据")
            self.cfg["access"]["blocked_users"] = ["alice"]
            self.save()
            blocked = await self.engine._inspect_images(meta, self.cfg, ["img-1-1"])
            self.assertEqual(blocked["images"], [])
            update.assert_not_called()
        self.assertEqual(self.providers(), ["vision"])
        self.assert_warnings()

    async def test_cancelled_history_update_propagates(self):
        meta = await self.seed_tool()
        self.host.responses.append('["合成识别证据"]')
        with patch.object(self.engine.history, "update", side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await self.engine._inspect_images(meta, self.cfg, ["img-1-1"])
        self.assertEqual(self.providers(), ["vision"])
        self.assert_usage("vision")
        self.assert_warnings()
