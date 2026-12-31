"""Use the real reply loop and audit both query helpers and WebTransport."""
import asyncio
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from astrbot_plugin_fiyu_core.core.routing import GROUPS
from astrbot_plugin_fiyu_core.core.web import WebTurn
from replay_source_limits import MARK, MIXED, OFFLINE, PRIVATE, PUBLIC_CASES, probe
from s2scenarios import PUBLIC, VIDEO
from test_reply_requests import call


class SourceLimits(unittest.IsolatedAsyncioTestCase):
    async def run_case(self, text, **opts):
        with TemporaryDirectory() as temp:
            return await probe(text, Path(temp), **opts)

    def closed(self, row):
        self.assertEqual(row["http"], [])
        self.assertEqual(row["auxiliary"], [])
        self.assertFalse(set(row["executed"]) & GROUPS["web"])
        for req in row["requests"]:
            for tool in req["tools"] or []:
                self.assertNotIn(tool["name"], GROUPS["web"])
                if tool["name"] == "open_tools":
                    groups = tool["parameters"]["properties"]["groups"]["items"]["enum"]
                    self.assertNotIn("web", groups)

    async def test_private_history(self):
        for text in PRIVATE:
            with self.subTest(text=text):
                row = await self.run_case(text)
                self.closed(row)
                self.assertIn("recall_memory", {t["name"] for t in row["requests"][0]["tools"]})

    async def test_veto(self):
        for text in OFFLINE:
            with self.subTest(text=text):
                self.closed(await self.run_case(text, signal="required"))

    async def test_public_objects(self):
        for text in PUBLIC_CASES:
            with self.subTest(text=text):
                row = await self.run_case(text)
                self.assertTrue(row["http"])
                provider, op, value = row["http"][0]
                if VIDEO in text:
                    self.assertEqual(row["http"], [("bilibili", "read", VIDEO)])
                elif PUBLIC in text:
                    self.assertEqual((provider, op, value), ("tinyfish", "read", PUBLIC))
                else:
                    self.assertEqual((provider, op), ("tinyfish", "search"))
                    self.assertTrue(value)
        for text, case in (("之前分享的视频置顶评论呢？", "incomplete"),
                           ("联网查证图中的地标是哪里", "visual_web")):
            row = await self.run_case(text, case=case)
            self.assertTrue(row["http"])
            if case == "incomplete":
                self.assertEqual(row["http"][0][2], VIDEO)
        row = await self.run_case("我之前分享给你的视频置顶评论是什么？", case="incomplete")
        self.assertTrue(row["http"])
        # A pinned comment uses the configured deep route, not video metadata.
        self.assertEqual(row["http"][0], ("firecrawl", "read", VIDEO))
        self.assertTrue(all(op == "read" and url == VIDEO for _, op, url in row["http"]))
        row = await self.run_case("查一下最新的 Dota 版本公告")
        self.assertIn("query_dota_patch", {t["name"] for t in row["requests"][0]["tools"]})

    async def test_mixed(self):
        for i, text in enumerate(MIXED):
            with self.subTest(text=text):
                row = await self.run_case(text, signal="required", script=force_web)
                self.assertFalse(row["auxiliary"])
                self.assertNotIn(MARK, str(row["http"]))
                if i == 0:
                    self.closed(row)
                elif i == 1:
                    self.assertEqual(row["http"], [("tinyfish", "search", "显卡新闻")])
                else:
                    self.assertTrue(row["http"])
                    for provider, op, value in row["http"]:
                        self.assertIn(provider, ("tinyfish", "firecrawl"))
                        self.assertEqual((op, value), ("read", PUBLIC))

    async def test_forged_calls_and_expansion(self):
        for enabled in (False, True):
            for text in (PRIVATE[0], OFFLINE[1], "别在网上查，查一下刀塔胜率排行前5"):
                with self.subTest(enabled=enabled, text=text):
                    row = await self.run_case(text, contextual=enabled, signal="required", script=force_web)
                    self.closed(row)
                    self.assertNotIn("rank_hero_stats", row["executed"])
                    self.assertEqual(row["expansions"], 0)

    async def test_no_result_private_and_group(self):
        for case in ("missing", "private"):
            row = await self.run_case(PRIVATE[1], case=case)
            self.closed(row)
            self.assertEqual(row["executed"], ["recall_memory"])
            self.assertTrue(row["answer"])

    async def test_read_memory_then_reopen(self):
        def script(step, req):
            if step == 1:
                return call("recall_memory", "query", MARK, step)
            return force_web(step - 1, req)

        row = await self.run_case("你好", contextual=False, script=script)
        self.assertEqual(row["executed"], ["recall_memory"])
        self.assertFalse(row["http"])

    async def test_public_after_private_history(self):
        def configure(engine, cfg, state, batch):
            batch[-2].row.update(text="我们之前讨论的" + MARK, uid="bob", ref="bob")

        row = await self.run_case(PUBLIC_CASES[0], configure=configure,
                                  script=lambda n, _: call("search_web", "query", MARK, n) if n == 1 else None)
        self.assertEqual(row["http"], [("tinyfish", "search", "最近显卡新闻")])
        self.assertNotIn(MARK, str(row["auxiliary"]))

    async def test_disabled_calls_and_replan(self):
        def empty(engine, cfg, state, batch):
            cfg["reply"]["max_tool_calls"] = 0

        self.closed(await self.run_case(OFFLINE[1], configure=empty, signal="required"))
        for prior in (PRIVATE[0], OFFLINE[0]):
            def supplement(engine, cfg, state, batch):
                batch[-2].row["text"] = prior
                batch[-1].replan_depth = 1
                batch[-1].info["_web_turn"] = WebTurn(attempts=1)

            self.closed(await self.run_case(PUBLIC_CASES[0], configure=supplement, script=force_web))

    async def test_cached_local_page_only(self):
        row = await self.run_case("只使用本地缓存，刚才视频简介中的作者网址是什么？", case="cached")
        self.closed(row)
        self.assertEqual(row["hits"], 1)
        self.assertIn("public_evidence", json.loads(row["requests"][0]["prompt"]))
        self.closed(await self.run_case("仅用本地缓存，刚才视频的置顶评论呢？", case="incomplete"))

    async def test_live_revocation(self):
        def before(engine, cfg, state, batch):
            original = engine.store.call

            async def read(name, *args):
                if name == "person":
                    cfg["tools"]["web_enabled"] = False
                return await original(name, *args)

            engine.store.call = read

        def after(engine, cfg, state, batch):
            transport = engine.web.transport
            request = transport.request

            async def revoke(*args, **kwargs):
                value = await request(*args, **kwargs)
                cfg["tools"]["web_enabled"] = False
                return value

            transport.request = revoke

        self.closed(await self.run_case(PUBLIC_CASES[0], configure=before))
        row = await self.run_case(PUBLIC_CASES[0], configure=after, script=force_web)
        self.assertEqual(row["http"], [("tinyfish", "search", "最近显卡新闻")])
        self.assertFalse(row["auxiliary"])
        self.assertNotIn("public_evidence", json.loads(row["requests"][0]["prompt"]))

    async def test_turn_scope_and_replan(self):
        shared = WebTurn(attempts=1)

        def same_turn(engine, cfg, state, batch):
            batch[-1].replan_depth = 1
            batch[-1].info["_web_turn"] = shared

        self.closed(await self.run_case(OFFLINE[0], configure=same_turn))
        self.closed(await self.run_case(PUBLIC_CASES[0], configure=same_turn, signal="required"))
        row = await self.run_case(PUBLIC_CASES[-1])
        self.assertEqual(len(row["http"]), 1)

        def another_speaker(engine, cfg, state, batch):
            batch[0].row.update(text=OFFLINE[0], uid="bob", ref="bob")
            batch[0].replan_depth = 1
            batch[0].info["_web_turn"] = shared

        row = await self.run_case(PUBLIC_CASES[0], configure=another_speaker)
        self.assertEqual(row["http"], [("tinyfish", "search", "最近显卡新闻")])

    async def test_dynamic_web_and_failed_fallback(self):
        def expand(step, req):
            if step == 1:
                return call("open_tools", "groups", ["web"], step)
            if step == 2:
                return call("search_web", "query", "公开展会新闻", step)

        row = await self.run_case("请进一步介绍一下好吗", script=expand)
        self.assertEqual(row["http"], [("tinyfish", "search", "公开展会新闻")])
        self.assertEqual(row["expansions"], 1)
        row = await self.run_case(MIXED[1], case="timeout", script=force_web)
        self.assertGreater(len(row["http"]), 1)
        self.assertFalse(row["auxiliary"])
        for provider, operation, value in row["http"]:
            self.assertIn(provider, ("tinyfish", "firecrawl"))
            self.assertEqual((operation, value), ("search", "显卡新闻"))
        self.closed(await self.run_case(OFFLINE[0], case="timeout", script=force_web))

    async def test_cancel_after_expand(self):
        def setup(engine, cfg, state, batch):
            original = engine.tools.expand

            async def cancel(*args, **kwargs):
                result = await original(*args, **kwargs)
                state.turn.event.set()
                await asyncio.sleep(0)
                return result

            engine.tools.expand = cancel

        row = await self.run_case("好呀", configure=setup, script=force_web)
        self.assertEqual(row["expansions"], 1)
        self.assertFalse(row["http"])
        self.assertEqual(len(row["requests"]), 1)


def force_web(step, req):
    if step == 1:
        return call("open_tools", "groups", ["web"], step)
    if step == 2:
        return call("search_web", "query", MARK, step)
    if step == 3:
        return call("read_web", "url", PUBLIC, step)


if __name__ == "__main__":
    unittest.main()
