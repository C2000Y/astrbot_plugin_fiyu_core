"""VIS-05. Real cache INSERT faults, synthetic images and a metered fake host."""
import asyncio
import json
import unittest
from unittest.mock import AsyncMock

import test_chat09_vision as history
from astrbot_plugin_fiyu_core.core.vision import RecentImage, VisionTurn
from test_core import metadata


class CacheFaultTests(unittest.IsolatedAsyncioTestCase):
    save = history.VisionHistoryTests.save
    send = history.VisionHistoryTests.send
    providers = history.VisionHistoryTests.providers
    failing = history.VisionHistoryTests.failing
    assert_usage = history.VisionHistoryTests.assert_usage
    pictured = staticmethod(history.VisionHistoryTests.pictured)

    async def asyncSetUp(self):
        await history.VisionHistoryTests.asyncSetUp(self)
        self.cfg["reply"].update(image_cache_entries=10, images_per_reply=4)
        self.save()
        for name in "abc":
            (self.engine.root / name).write_bytes(name.encode() * 100)
        self.host.image_file = AsyncMock(side_effect=lambda name: str(self.engine.root / name))

    def cache(self):
        with self.store.connection() as db:
            return sorted(r[0] for r in db.execute("SELECT description FROM image_cache"))

    async def describe(self, names, *, module="vision", eligible=None):
        pics = [RecentImage(i, "alice", 1, name, "current") for i, name in enumerate(names, 1)]
        return await self.engine.vision.describe(
            metadata(), self.cfg, pics, VisionTurn(), eligible or AsyncMock(side_effect=lambda p: p),
            stage="reply", module=module)

    async def fault(self, failed):
        expected = ["描述甲", "描述乙", "描述丙"]
        self.host.responses.append(json.dumps(expected))
        condition = " OR ".join(f"NEW.description='{d}'" for d in failed)
        with self.failing("image_cache", condition):
            result = await self.describe("abc")
        self.assertEqual([r["description"] for r in result], expected)
        self.assertEqual(self.cache(), sorted(set(expected) - set(failed)))
        self.assertEqual(self.providers(), ["vision"])
        self.assert_usage("vision")
        logs = list(self.engine.log.recent)
        warnings = [r for r in logs if r["code"] == "image_cache_write_failed"]
        self.assertEqual([r["exception"] for r in warnings], ["IntegrityError"] * len(failed))
        for value in [*expected, "private-fixture-detail", str(self.engine.root), metadata()["scope"] + ":vision:"]:
            self.assertNotIn(value, json.dumps(logs, ensure_ascii=False))

    async def test_first(self):
        await self.fault(["描述甲"])

    async def test_middle(self):
        await self.fault(["描述乙"])

    async def test_last(self):
        await self.fault(["描述丙"])

    async def test_all(self):
        await self.fault(["描述甲", "描述乙", "描述丙"])

    async def test_dual_fault_main_model(self):
        msg = self.pictured("direct", "看看这两张 [图片×2]", direct=True)
        msg.info["images"] = ["a", "b"]
        self.host.responses.extend(['["描述甲","描述乙"]', "看到了"])
        with self.store.connection() as db:
            db.execute("""CREATE TRIGGER history_fault BEFORE UPDATE ON chat_assets
                          WHEN NEW.observation_type='vision' BEGIN SELECT RAISE(ABORT,'fault'); END""")
        with self.failing("image_cache"):
            await self.send(msg)
        self.assertEqual(self.providers(), ["vision", "chat"])
        data = json.loads(self.host.calls[-1]["prompt"])["image_descriptions"]
        self.assertEqual([r["description"] for r in data], ["描述甲", "描述乙"])
        self.assertEqual(self.host.sent, [(msg, "看到了")])
        self.assertEqual(self.cache(), [])
        self.assertEqual(sum(r["code"] == "asset_caption_failed" for r in self.engine.log.recent), 2)
        self.assert_usage("vision")

    async def test_partial_cache_duplicate_and_ocr_reuse(self):
        self.host.responses.extend(['["旧"]', '["新","末"]'])
        await self.describe("a", module="ocr")
        with self.failing("image_cache", "NEW.description='新'"):
            data = await self.describe("abbc", module="ocr")
        self.assertEqual([r["description"] for r in data], ["旧", "新", "新", "末"])
        self.assertEqual([len(c["images"]) for c in self.host.calls], [1, 2])
        self.assertEqual(self.cache(), sorted(["旧", "末"]))
        self.assertEqual((await self.describe("c", module="ocr"))[0]["description"], "末")
        self.assertEqual(self.providers(), ["ocr", "ocr"])

    async def test_recheck_before_return(self):
        self.host.responses.append('["甲","乙"]')
        checks = iter([True, True, False])
        eligible = AsyncMock(side_effect=lambda pics: pics if next(checks) else pics[1:])
        with self.failing("image_cache"):
            data = await self.describe("ab", eligible=eligible)
        self.assertEqual([r["description"] for r in data], ["乙"])
        self.assert_usage("vision")

    async def test_cancel_propagates(self):
        original = self.store.call

        async def call(method, *args, **kwargs):
            if method == "image_set":
                raise asyncio.CancelledError
            return await original(method, *args, **kwargs)

        self.host.responses.append('["甲","乙"]')
        self.store.call = call
        with self.assertRaises(asyncio.CancelledError):
            await self.describe("ab")
        self.assertEqual(self.cache(), [])
        self.assert_usage("vision")
