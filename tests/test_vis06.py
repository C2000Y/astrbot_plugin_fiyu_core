"""VIS-06: one uploaded image, multiple details in the requested captions object."""
import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

import test_chat09_vision as history
import test_v0311 as web
import test_vis05 as cache
from astrbot_plugin_fiyu_core.core.telemetry import BudgetExceeded, ModelFailure
from astrbot_plugin_fiyu_core.core.vision import parse_captions
from test_core import metadata


def response(*parts):
    return json.dumps({"captions": parts}, ensure_ascii=False)


class CaptionTests(unittest.TestCase):
    def test_rc1_detail_counts(self):
        for turn, size in ((1435, 8), (1438, 6)):
            with self.subTest(turn=turn):
                details = [f"细节{i}" for i in range(size)]
                self.assertEqual(parse_captions(response(*details), 1),
                                 (["\n".join(details)], "single_merged"))

    def test_only_explicit_nonempty_text_fragments(self):
        for raw in (
            "", '{"captions":["甲","乙"]', '["甲","乙"]', '{"descriptions":["甲","乙"]}',
            response(), response("甲", 3), response(None, "乙"), response("甲", True),
            response("甲", ["乙"]), response({"description": "甲"}, {"description": "乙"}),
            response("甲", " "), response("", ""), response("无法读取图片", "乙"),
            response("甲", "[图片]"), response("甲", "乙" * 32000),
        ):
            with self.subTest(raw=raw[:40]), self.assertRaises(ModelFailure) as error:
                parse_captions(raw, 1)
            self.assertEqual(error.exception.category, "invalid_response")

    def test_existing_single_forms_and_empty_placeholder(self):
        self.assertEqual(parse_captions(response(" 甲 "), 1), (["甲"], "object"))
        self.assertEqual(parse_captions(response(""), 1), ([""], "object"))
        self.assertEqual(parse_captions("甲", 1), (["甲"], "single_text"))
        block = '```json\n' + response(" 甲 ", "乙\n丙") + '\n```'
        self.assertEqual(parse_captions(block, 1)[0], ["甲\n乙\n丙"])

    def test_batch_requires_exact_positional_mapping(self):
        for raw in (response("甲"), response("甲", "乙", "丙"), response("甲", None)):
            with self.assertRaises(ModelFailure):
                parse_captions(raw, 2)
        self.assertEqual(parse_captions(response("乙", "甲"), 2), (["乙", "甲"], "object"))
        self.assertEqual(parse_captions(response("", "乙"), 2)[0], ["", "乙"])


class InspectionTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = history.VisionHistoryTests.asyncSetUp
    save = history.VisionHistoryTests.save
    send = history.VisionHistoryTests.send
    providers = history.VisionHistoryTests.providers
    pictured = staticmethod(history.VisionHistoryTests.pictured)
    seed_tool = history.VisionHistoryTests.seed_tool
    rows = history.VisionHistoryTests.rows
    assert_usage = history.VisionHistoryTests.assert_usage
    cache = cache.CacheFaultTests.cache

    async def inspect(self, meta):
        tools = self.engine.tools
        args = {"asset_ids": ["img-1-1"], "mode": "detail", "focus": "看清标牌"}
        raw = await tools.execute(tools.specs(meta, self.cfg), "inspect_image",
                                  args, meta, self.cfg, None, "", [])
        return json.loads(raw)

    async def test_detail_updates_history_without_overwriting_normal_cache(self):
        self.cfg["reply"]["image_cache_entries"] = 10
        meta = await self.seed_tool()
        self.host.responses.extend([response("概览"), response(*"一二三四五六七八")])
        normal = await self.engine._inspect_images(meta, self.cfg, ["img-1-1"])
        self.assertEqual(normal["images"][0]["description"], "概览")
        result = await self.inspect(meta)
        expected = "\n".join("一二三四五六七八")
        self.assertEqual(result["missing"], [])
        self.assertEqual(result["images"], [
            {"asset_id": "img-1-1", "message": 1, "description": expected}])
        self.assertEqual(self.rows(), [("img-1-1", expected, "vision", "placeholder")])
        self.assertEqual(self.cache(), ["概览"])
        self.assertEqual(self.providers(), ["vision", "vision"])
        self.assertIn("看清标牌", self.host.calls[-1]["prompt"])
        self.assertEqual([len(call["images"]) for call in self.host.calls], [1, 1])
        shapes = [e for e in self.engine.log.recent if e["code"] == "response_shape"]
        self.assertEqual((shapes[-1]["outcome"], shapes[-1]["count"]), ("single_merged", 1))
        with self.store.connection() as db:
            self.assertEqual(tuple(db.execute(
                "SELECT SUM(calls), SUM(failures) FROM usage WHERE module='vision'"
            ).fetchone()), (2, 0))

    async def test_invalid_detail_is_missing_and_not_retried(self):
        meta = await self.seed_tool()
        self.host.responses.append(response("甲", "无法读取图片"))
        result = await self.inspect(meta)
        self.assertEqual((result["images"], result["missing"]), ([], ["img-1-1"]))
        self.assertEqual(self.rows(), [("img-1-1", "", "", "placeholder")])
        self.assertEqual(self.providers(), ["vision"])
        self.assert_usage("vision")  # Provider returned successfully, parsing failed.
        self.assertTrue(any(e["code"] == "analysis_failed" and e["error_kind"] == "invalid_response"
                            for e in self.engine.log.recent))

    async def test_ordinary_prompt_history_and_cache_reuse(self):
        self.cfg["reply"]["image_cache_entries"] = 10
        self.save()
        self.host.responses.extend([response(*"甲乙丙丁戊己"), "收到"])
        await self.send(self.pictured("direct", "看看这张图 [图片×1]", direct=True))
        expected = "\n".join("甲乙丙丁戊己")
        prompt = json.loads(self.host.calls[-1]["prompt"])
        self.assertEqual(prompt["image_descriptions"][0]["description"], expected)
        self.assertEqual(self.rows(), [("img-1-1", expected, "vision", "placeholder")])
        self.assertEqual(self.cache(), [expected])
        result = await self.engine._inspect_images(metadata(), self.cfg, ["img-1-1"])
        self.assertEqual(result["images"][0]["description"], expected)
        self.assertEqual(self.providers(), ["vision", "chat"])
        self.assert_usage("vision")

    async def test_cancel_merged_history_write(self):
        meta = await self.seed_tool()
        self.host.responses.append(response("甲", "乙"))
        with patch.object(self.engine.history, "update", side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await self.inspect(meta)
        self.assert_usage("vision")

    async def test_budget_denied_without_provider_or_write(self):
        meta = await self.seed_tool()
        with patch.object(self.engine.gateway, "generate", side_effect=BudgetExceeded) as generate:
            result = await self.inspect(meta)
        generate.assert_awaited_once()
        self.assertEqual((result["images"], result["missing"]), ([], ["img-1-1"]))
        self.assertEqual(self.providers(), [])
        self.assertEqual(self.rows(), [("img-1-1", "", "", "placeholder")])
        self.assertTrue(any(e["code"] == "analysis_budget" for e in self.engine.log.recent))


class BatchTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = cache.CacheFaultTests.asyncSetUp
    save = cache.CacheFaultTests.save
    providers = cache.CacheFaultTests.providers
    describe = cache.CacheFaultTests.describe
    assert_usage = cache.CacheFaultTests.assert_usage
    cache = cache.CacheFaultTests.cache

    async def test_partial_cache_only_merge_uploaded_image(self):
        self.host.responses.extend([response("旧"), response("新", "细节")])
        await self.describe("a", module="ocr")
        data = await self.describe("bab", module="ocr")
        self.assertEqual([item["description"] for item in data], ["新\n细节", "旧", "新\n细节"])
        self.assertEqual([len(call["images"]) for call in self.host.calls], [1, 1])
        self.assertEqual(self.providers(), ["ocr", "ocr"])

    async def test_wrong_count_no_partial_cache(self):
        self.host.responses.append(response("甲", "乙", "丙"))
        self.assertEqual(await self.describe("ab"), [])
        self.assertEqual(self.cache(), [])
        self.assertEqual(self.providers(), ["vision"])
        self.assert_usage("vision")

    async def test_revoked_before_write(self):
        self.host.responses.append(response("甲", "乙"))
        allowed = iter((True, False, False))
        eligible = AsyncMock(side_effect=lambda pics: pics if next(allowed) else [])
        self.assertEqual(await self.describe("a", eligible=eligible), [])
        self.assertEqual(self.cache(), [])
        self.assert_usage("vision")


class WebImageTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = web.WebRoutingTests.asyncSetUp
    asyncTearDown = web.WebRoutingTests.asyncTearDown
    prepare = web.WebRoutingTests.prepare
    update = web.WebRoutingTests.update

    async def test_body_images_merge_only_one_and_reuse(self):
        service, transport = self.prepare()
        self.update("web", bili_images_enabled=True, bili_max_images=4)
        self.update("models", vision_provider="vision")
        self.update("reply", image_enabled=True)
        cfg = self.engine.config.snapshot()
        meta = metadata()
        ids = [f"webimg-{i:016x}" for i in range(3)]
        state = service.turn(meta)
        state.images.update({key: web.BODY_IMG.replace("abc", f"img{i}") for i, key in enumerate(ids)})
        transport.responses[("bilibili", "image")] = [web.png((5, 6, i)) for i in range(3)]
        self.host.responses.extend([response("甲", "乙"), response("一", "二", "三")])
        first = await service.inspect_images(meta, cfg, ids[:1])
        self.assertEqual(first["observations"], [{"id": ids[0], "description": "甲\n乙"}])
        second = await service.inspect_images(meta, cfg, ids)
        self.assertEqual(second["observations"], [
            {"id": ids[0], "description": "甲\n乙", "cached": True},
            {"id": ids[1], "error": "vision_unavailable"},
            {"id": ids[2], "error": "vision_unavailable"},
        ])
        self.assertEqual(state.image_observations, {ids[0]: "甲\n乙"})
        self.assertEqual([len(call["images"]) for call in self.host.calls], [1, 2])
