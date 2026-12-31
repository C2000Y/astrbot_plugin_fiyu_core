"""Second review. Preserve the first review corpus and cost replay unchanged."""
import secrets
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from astrbot_plugin_fiyu_core.core.web import WebTurn
from astrbot_plugin_fiyu_core.core.web_query import model_query_allowed
from replay_admission import KNOWN, UNSEEN, capture, inspect_row, probe
from test_reply_requests import call


class AdmissionTests(unittest.IsolatedAsyncioTestCase):
    async def run_case(self, text, **options):
        with TemporaryDirectory() as temp:
            return await probe(text, Path(temp), **options)

    async def test_review(self):
        async for row in capture("known", KNOWN):
            with self.subTest(case=row["case"]):
                self.assertTrue(row["ok"], row)

    async def test_unseen(self):
        async for row in capture("unseen", UNSEEN):
            with self.subTest(case=row["case"]):
                self.assertTrue(row["ok"], row)

    async def test_unknown_and_veto_cannot_expand(self):
        def attempt(step, request):
            if step == 1:
                return call("open_tools", "groups", ["web"], step)
            return call("search_web", "query", "公开商品新闻", step)

        marker = secrets.token_hex(8)
        for contextual in (True, False):
            for signal in ("none", "possible", "required"):
                for text in ("帮忙搜一下" + marker, KNOWN[8][0], KNOWN[1][0]):
                    with self.subTest(contextual=contextual, signal=signal, text=text):
                        row = await self.run_case(text, signal=signal, contextual=contextual,
                                                  script=attempt, case="timeout")
                        self.assertTrue(inspect_row(row, "", marker)["ok"])
                        self.assertEqual(row["expansions"], 0)
                        self.assertFalse({"search_web", "read_web"} & set(row["executed"]))
                        if text != KNOWN[8][0]:
                            self.assertIn("recall_memory", {t["name"] for t in row["requests"][0]["tools"]})

    async def test_public_search_cannot_be_extended_from_prompt(self):
        marker = secrets.token_hex(5)
        text = "查一下最近显卡新闻"

        def configure(engine, cfg, state, batch):
            batch[0].row.update(uid="bob", text=marker)

        for extra in (marker[:2], marker[:3] + "." + marker[3:], " ".join(marker), "其他公开新闻"):
            def append(step, request):
                if step == 1:
                    return call("search_web", "query", "显卡新闻" + extra, step)

            row = await self.run_case(text, configure=configure, script=append)
            self.assertEqual(row["http"], [("tinyfish", "search", "最近显卡新闻")])
            self.assertNotIn("search_web", row["executed"])
            self.assertNotIn(marker, str(row["auxiliary"]))

    def test_parameter_provenance(self):
        for field in ("chat", "participants", "related_memories", "bound_personal_facts",
                      "reviewed_speaker_profile", "image_descriptions", "style_examples"):
            marker = secrets.token_hex(5)
            context = {"target_text": f"昨天发你的{marker}，另外查一下上海天气", field: marker}
            for query in (marker, marker[1:3], " ".join(marker), marker + "天气", "北京天气", "上海"):
                self.assertFalse(model_query_allowed(query, context))

    async def test_fallback_isolation(self):
        marker = secrets.token_hex(5)
        for parts in (("查一下显卡新闻", "之前传你的" + marker), ("看看" + marker, "再查一下显卡新闻")):
            row = await self.run_case("，".join(parts), case="timeout", signal="required")
            self.assertGreater(len(row["http"]), 1)
            for provider, op, value in row["http"]:
                self.assertIn(provider, ("tinyfish", "firecrawl"))
                self.assertEqual((op, value), ("search", "显卡新闻"))
            self.assertFalse(row["auxiliary"])

    async def test_replan_and_new_speaker(self):
        turn = WebTurn(attempts=1)

        def inherit(engine, cfg, state, batch):
            batch[-1].replan_depth = 1
            batch[-1].info["_web_turn"] = turn

        await self.run_case(KNOWN[8][0], configure=inherit)
        self.assertTrue(turn.offline)
        row = await self.run_case("查一下最新显卡价格", configure=inherit)
        self.assertFalse(row["http"] or row["auxiliary"])
        self.assertEqual(turn.attempts, 1)

        def other(engine, cfg, state, batch):
            batch[0].row.update(text=KNOWN[8][0], uid="bob")
            batch[0].replan_depth = 1
            batch[0].info["_web_turn"] = turn

        for setup in (other, None):
            row = await self.run_case("查一下最新显卡价格", configure=setup)
            self.assertEqual(row["http"], [("tinyfish", "search", "最新显卡价格")])

    async def test_revocation_and_cancel_at_fallback(self):
        for revoke in ("cancel", "offline", "disabled"):
            def configure(engine, cfg, state, batch):
                request = engine.web.transport.request

                async def interrupt(*args, **kwargs):
                    try:
                        return await request(*args, **kwargs)
                    finally:
                        if revoke == "cancel":
                            state.turn.event.set()
                        elif revoke == "disabled":
                            cfg["tools"]["web_enabled"] = False
                        else:
                            batch[-1].info["_web_turn"].offline = True

                engine.web.transport.request = interrupt

            row = await self.run_case("查一下最新显卡价格", configure=configure, case="timeout")
            self.assertEqual(row["http"], [("tinyfish", "search", "最新显卡价格")])
            self.assertFalse(row["auxiliary"])

    async def test_cache_hit_stale_and_missing(self):
        def expire(engine, cfg, state, batch):
            save = engine.web._save

            def stale(key, cfg, result):
                save(key, cfg, result)
                engine.web.cache[key] = (0, engine.web.cache[key][1])

            engine.web._save = stale

        for setup, field, hits in ((None, "简介", 1), (expire, "简介", 0), (None, "置顶评论", 0)):
            row = await self.run_case("只用本地资料，刚才视频的" + field + "呢？", case="cached", configure=setup)
            self.assertEqual(row["hits"], hits)
            self.assertFalse(row["http"] or row["auxiliary"])

    async def test_no_calls_or_last_call(self):
        for limit in (0, 1):
            def setup(engine, cfg, state, batch):
                cfg["reply"]["max_tool_calls"] = limit

            row = await self.run_case(KNOWN[2][0], configure=setup, signal="required")
            self.assertFalse(row["http"] or row["auxiliary"] or row["expansions"])
            if not limit:
                self.assertFalse(row["requests"][0]["tools"])

    async def test_chat_and_specialist(self):
        row = await self.run_case("你好呀")
        self.assertEqual(len(row["requests"]), 1)
        self.assertFalse(row["http"])
        row = await self.run_case("查一下刀塔胜率排行前5", case="rank")
        self.assertEqual(row["executed"], ["rank_hero_stats"])
        self.assertFalse(row["http"])


if __name__ == "__main__":
    unittest.main()
