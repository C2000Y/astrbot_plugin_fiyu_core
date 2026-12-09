"""Offline correlation, privacy and picture diagnostics from the normal chat entry point."""

import asyncio
import json
from unittest import IsolatedAsyncioTestCase

from astrbot_plugin_fiyu_core.core.chat_history import LocalImage
from astrbot_plugin_fiyu_core.core.diagnostics import TurnTrace, trace_turn, traced_call
from test_core import event, metadata, tool_response
import test_v0311 as web_fixtures
from test_v038 import png


class DiagnosticTests(IsolatedAsyncioTestCase):
    asyncSetUp = web_fixtures.WebRoutingTests.asyncSetUp
    asyncTearDown = web_fixtures.WebRoutingTests.asyncTearDown
    update = web_fixtures.WebRoutingTests.update
    idle = web_fixtures.WebRoutingTests.idle
    prepare = web_fixtures.WebRoutingTests.prepare

    def logs(self, **filters):
        return self.engine.log.list(**filters)["items"]

    async def test_merged_turn_and_model_selected_message(self):
        self.update("decision", ordinary_check_probability=1, merge_wait_seconds=.12)

        def judge(prompt, _system, _kwargs):
            messages = json.loads(prompt)["new_ids"]
            self.assertEqual(len(messages), 2)
            return json.dumps({"reply": True, "confidence": .99, "target": messages[0], "intent": "joining"})

        self.host.responses.extend([judge, "这局打得不错。"])
        await self.engine.on_event(event("first", "这局最后一波很精彩"))
        await self.engine.on_event(event("second", "差一点就翻盘了", uid="bob"))
        await self.idle()
        start = next(row for row in self.logs() if row["code"] == "turn_started")
        older, latest = start["message_seqs"]
        rows = self.logs(turn_id=latest)
        self.assertEqual({row["turn_id"] for row in rows if row["code"] == "message_received"}, {older, latest})
        models = [row for row in rows if row["code"] == "model_call"]
        self.assertEqual({row["task"] for row in models}, {"decision", "reply"})
        self.assertEqual(len({row["call_id"] for row in models}), 2)
        sent = next(row for row in rows if row["code"] == "submitted_to_adapter")
        self.assertEqual((sent["turn_id"], sent["message_seq"]), (latest, older))

    async def test_public_query_fallback_cache_and_actual_evidence(self):
        self.update("logs", public_web_details=True)
        _, transport = self.prepare("tinyfish", "tavily")
        public = "https://www.reddit.com/r/demo/comments/patch123/blackwater/"
        payload = web_fixtures.search_result(public)
        payload["results"][0]["content"] = payload["results"][0].pop("snippet") + (
            " blackwater fixture-key-tavily Authorization: Bearer exampleBearer123"
            " https://user:demoPass432@example.com/notes?signature=doNotLog987"
            " 这是用来确认主模型收到真实公开摘要的测试内容。")
        transport.responses[("tinyfish", "search")] = [{"results": []}]
        transport.responses[("tavily", "search")] = [payload]
        self.host.responses.extend(["找到一个来源。", "沿用查询资料。"])
        for i in range(2):
            await self.engine.on_event(event(f"query-{i}", "肥鱼帮我查 Reddit 黑水基地地图", direct=True))
            await self.idle()
        rows = self.logs(module="WEB")
        outbound = sorted((row for row in rows if row["code"] == "outbound_search"),
                          key=lambda row: row["request_no"])
        self.assertEqual([row["query"] for row in outbound], [value for _, _, value in transport.calls])
        self.assertTrue(all(row["query"].startswith("site:reddit.com ") for row in outbound))
        self.assertEqual(len({row["call_id"] for row in outbound}), 2)
        ranked = next(row for row in rows if row["code"] == "ranked_results")
        self.assertEqual((ranked["request_no"], ranked["results"][0]["rank"]), (2, 1))
        model_evidence = [row for row in rows if row["code"] == "model_evidence"]
        self.assertEqual(len(model_evidence), 2)
        self.assertTrue(all(row["evidence"]["results"][0]["url"] == public for row in model_evidence))
        self.assertTrue(any(row.get("source") == "session" and row["code"] == "cache_hit" for row in rows))
        for secret in ("fixture-key-tavily", "exampleBearer123", "demoPass432", "doNotLog987"):
            self.assertFalse(self.logs(q=secret), secret)

    async def test_public_details_disabled_and_private_turns_never_record_content(self):
        web, transport = self.prepare("tinyfish")
        marker = "不应该出现在独立日志里的会话文字"
        cases = (("group", False), ("private", True))
        for number, (kind, enabled) in enumerate(cases, start=1):
            self.update("logs", public_web_details=enabled)
            cfg = self.engine.config.snapshot()
            meta = metadata("alice" if kind == "private" else "g1", kind)
            transport.responses[("tinyfish", "search")] = [web_fixtures.search_result()]
            with trace_turn(TurnTrace(number, kind == "group")):
                await web.search(meta, cfg, None, f"{marker}{number}")
                self.engine.log.public_web("model_evidence", scope=meta["scope"],
                                           evidence={"page": {"body": marker, "url": web_fixtures.REDDIT}})
        self.assertEqual(len(transport.calls), 2)
        self.assertFalse(self.logs(q=marker))
        self.assertFalse(self.logs(q="outbound_search"))
        self.assertFalse(self.logs(q="model_evidence"))

    async def test_main_model_lookup_is_labeled_and_logged_when_resubmitted(self):
        self.update("logs", public_web_details=True)
        _, transport = self.prepare("tinyfish")
        transport.responses[("tinyfish", "search")] = [web_fixtures.search_result()]
        self.host.responses.extend([tool_response("expand", ("open_tools", {"groups": ["web"]})),
                                    tool_response("manual", ("search_web", {"query": "黑水基地地图资料"})),
                                    "找到了这篇资料。"])
        await self.engine.on_event(event("main-tool", "肥鱼帮我查资料", direct=True))
        await self.idle()
        rows = self.logs()
        lookup = next(row for row in rows if row["code"] == "model_lookup")
        evidence = next(row for row in rows if row["code"] == "model_evidence")
        self.assertEqual((lookup["source"], lookup["reason"], evidence["source"]),
                         ("main_model", "no_prefetch", "search_web"))
        self.assertTrue(any(row["code"] == "model_call" and row.get("call_id") == evidence["call_id"] for row in rows))

    async def test_parallel_call_ids_and_context_restore(self):
        @traced_call
        async def child():
            await asyncio.sleep(0)
            self.engine.log.emit("TOOL", "child")

        @traced_call
        async def parent():
            await asyncio.gather(child(), child())
            self.engine.log.emit("TOOL", "parent")

        with trace_turn(TurnTrace(101, True)):
            await parent()
        self.engine.log.emit("TOOL", "unrelated")
        rows = self.logs(turn_id=101)
        self.assertEqual({r["call_id"] for r in rows}, {1, 2, 3})
        self.assertEqual({r["parent_call_id"] for r in rows if r["code"] == "child"}, {1})
        self.assertNotIn("turn_id", self.logs(q="unrelated")[0])

    async def test_image_ingress_archive_and_caption_status(self):
        self.update("models", vision_provider="vision")
        self.update("persona", history_enabled=True)
        path = self.engine.root / "sample.png"
        path.write_bytes(png((8, 16, 32)))

        async def image_file(component):
            return await component.convert_to_file_path()

        self.host.image_file = image_file
        self.host.responses.extend(['{"captions":[""]}', "暂时看不清。"])
        incoming = event("picture", "帮我分析下图片", direct=True)
        incoming.info["images"] = [LocalImage(str(path))]
        await self.engine.on_event(incoming)
        await self.wait_for_archive()
        await self.idle()
        started = next(row for row in self.logs() if row["code"] == "turn_started")
        rows = self.logs(turn_id=started["turn_id"])
        states = {row["code"]: row for row in rows}
        self.assertEqual(states["response_shape"]["status"], "empty")
        self.assertEqual(states["image_archive"]["status"], "available")
        self.assertEqual(states["image_archive"]["asset_ids"], states["analysis_requested"]["asset_ids"])
        self.assertEqual({row["source"] for row in rows if row["code"] == "image_download"},
                         {"archive", "foreground"})
        self.assertFalse(self.logs(q=str(path)))

        async def unavailable(_component):
            raise FileNotFoundError(str(path))

        self.host.image_file = unavailable
        self.host.responses.append("图片暂时无法读取。")
        broken = event("broken-picture", "帮我分析下图片", direct=True)
        broken.info["images"] = [LocalImage(str(path))]
        await self.engine.on_event(broken)
        await self.wait_for_archive()
        await self.idle()
        turn = next(row for row in self.logs() if row["code"] == "turn_started")["turn_id"]
        rows = self.logs(turn_id=turn)
        self.assertTrue(any(row["code"] == "image_download" and row["status"] == "failed" for row in rows))
        self.assertTrue(any(row["code"] == "image_archive" and row["status"] == "failed" for row in rows))
        self.assertFalse(any(row["code"] == "analysis_requested" for row in rows))
        self.assertFalse(self.logs(q=str(path)))

    async def wait_for_archive(self):
        await asyncio.gather(*(task for task in self.engine.tasks if task.get_name() == "fiyu:archive_image"))
