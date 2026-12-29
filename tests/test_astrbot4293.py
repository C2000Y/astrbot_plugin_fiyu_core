"""Offline host integration smoke tests for the real AstrBot 4.29.x SDK."""

import asyncio
import json
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

try:
    from astrbot.api.message_components import At, AtAll, File, Image, Plain, Poke, Record, Reply, Video
    from astrbot.api.star import StarTools
    from astrbot.api.web import PluginRequest, bind_request_context
    from astrbot.core.platform.astr_message_event import AstrMessageEvent
    from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
    from astrbot.core.platform.message_type import MessageType
    from astrbot.core.platform.platform_metadata import PlatformMetadata
    from astrbot.core.provider.entities import LLMResponse, TokenUsage
    from astrbot.core.star.star import StarMetadata
    from astrbot.core.star.star_handler import EventType, star_handlers_registry
    from starlette.requests import Request
    from astrbot_plugin_fiyu_core.host import AstrHost
    from astrbot_plugin_fiyu_core.main import FiyuCore

    HAS_ASTRBOT = True
except ImportError:
    HAS_ASTRBOT = False


@unittest.skipUnless(HAS_ASTRBOT, "requires real AstrBot SDK 4.29.x")
class NativeTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def event(components, platform="qq_official", typ=None, raw=None):
        m = AstrBotMessage()
        m.type = typ or MessageType.GROUP_MESSAGE
        m.self_id = "bot-test"
        m.session_id = "alice" if m.type == MessageType.FRIEND_MESSAGE else "group-test"
        m.group_id = "" if m.type == MessageType.FRIEND_MESSAGE else "group-test"
        m.message_id = "msg-test"
        m.sender = MessageMember("alice", "Alice")
        m.message = components
        m.message_str = "".join(x.text for x in components if isinstance(x, Plain))
        m.raw_message = raw or {}
        return AstrMessageEvent(
            m.message_str,
            m,
            PlatformMetadata(name=platform, description="test", id="adapter-test"),
            m.session_id,
        )

    async def test_real_event_components_and_handlers(self):
        host = AstrHost(None)
        ordinary = self.event([Plain("你好")])
        self.assertFalse(host.info(ordinary)["directed"])
        at = self.event([At(qq="bot-test"), Plain("你好")])
        self.assertTrue(host.info(at)["directed"])
        atall = self.event([AtAll(), Plain("群友们")])
        atall.is_at_or_wake_command = True
        self.assertFalse(host.info(atall)["directed"])
        third=self.event([Plain("肥鱼说的对吗")],raw={"mentions":[{"id":"another-user","is_you":False}]})
        other=host.info(third)
        self.assertTrue(other["at_others"])
        self.assertEqual(other["mention_target"],"other")
        self.assertFalse(other["directed"])
        quote = self.event(
            [
                Reply(id="123", sender_id="bot-test", message_str="来自肥鱼的消息"),
                Plain("真的吗"),
            ]
        )
        self.assertEqual(host.info(quote)["direct_reason"], "quote")
        unverified = self.event(
            [Reply(id="123", message_str="来自肥鱼的消息"), Plain("真的吗")]
        )
        self.assertEqual(host.info(unverified)["unverified_quotes"], ["来自肥鱼的消息"])
        links = self.event([At(qq="other-user"), At(qq="bot-test"), AtAll(), Reply(id="9", sender_id="other-user", message_str="旧消息"), Plain("看看")])
        self.assertEqual(host.info(links)["mentioned_uids"], ["other-user"])
        self.assertEqual(host.info(links)["quoted_uids"], ["other-user"])
        poke = self.event(
            [Poke(id="bot-test")],
            platform="aiocqhttp",
            typ=MessageType.OTHER_MESSAGE,
            raw={
                "post_type": "notice",
                "notice_type": "notify",
                "sub_type": "poke",
                "user_id": "alice",
                "target_id": "bot-test",
                "self_id": "bot-test",
                "group_id": "group-test",
            },
        )
        self.assertTrue(host.info(poke)["poke"])
        host.consume(at)
        self.assertTrue(at.is_stopped())
        self.assertTrue(at.call_llm)
        handlers = [
            h
            for h in star_handlers_registry.get_handlers_by_event_type(
                EventType.AdapterMessageEvent
            )
            if h.handler_module_path == FiyuCore.__module__
        ]
        self.assertTrue(
            any(
                h.handler_name == "receive" and h.extras_configs.get("priority") == 90
                for h in handlers
            )
        )

    async def test_official_c2c_virtual_mention_and_audio_mime_attachment(self):
        host = AstrHost(None)
        url = "https://multimedia.nt.qq.com.cn/fixture.wav?temporary=fixture"
        for platform in ("qq_official", "qq_official_webhook"):
            private = self.event([At(qq="qq_official"), Plain(""), File(name="attachment", file=url, url=url)],
                platform=platform, typ=MessageType.FRIEND_MESSAGE,
                raw={"attachments":[{"content_type":"audio/wav", "filename":"attachment", "url":url}]})
            private.message_obj.self_id = "unknown_selfid"
            info = host.info(private)
            self.assertTrue(info["directed"])
            self.assertEqual(info["kind"], "private")
            self.assertFalse(info["at_others"])
            self.assertEqual(info["mentioned_uids"], [])
            self.assertEqual([kind for kind, _ in info["media"]], ["audio"])
            self.assertEqual(host.media_sources(info["media"][0][1]), (url,))
        addressed = self.event([At(qq="bot-test"), At(qq="another-user"), Plain("你好")])
        self.assertTrue(host.info(addressed)["at_others"])

    async def test_actual_function_call_message_objects(self):
        calls = []

        class C:
            async def llm_generate(self, **kwargs):
                calls.append(kwargs)
                return LLMResponse(
                    role="tool",
                    tools_call_name=["query"],
                    tools_call_args=[{"hero": "紫猫"}],
                    tools_call_ids=["abc"],
                    reasoning_content="native reasoning",
                    usage=TokenUsage(12, 3, 5),
                )

        host = AstrHost(C())
        spec = {
            "name": "query",
            "description": "test",
            "parameters": {
                "type": "object",
                "properties": {"hero": {"type": "string"}},
                "required": ["hero"],
            },
        }
        res = await host.generate("provider", "question", "system", tools=[spec])
        self.assertEqual(res.usage.total, 20)
        actual = calls[0]["tools"].get_func_desc_openai_style()
        self.assertEqual(actual[0]["function"]["name"], "query")
        tcr = host.tool_result(res, [("abc", '{"answer":"test"}')])
        messages = tcr.to_openai_messages()
        self.assertEqual(messages[0]["role"], "assistant")
        self.assertEqual(messages[0]["tool_calls"][0]["id"], "abc")
        self.assertIn("native reasoning", str(messages[0]))
        self.assertEqual(messages[1]["tool_call_id"], "abc")
        await host.generate("provider", "question", "system", tool_results=[tcr])
        self.assertIs(calls[1]["tool_calls_result"][0], tcr)

    async def test_native_media_components_and_outgoing_chain(self):
        from PIL import Image as PillowImage

        host = AstrHost(None)
        with TemporaryDirectory() as path:
            audio = Path(path) / "audio.wav"
            with wave.open(str(audio), "wb") as stream:
                stream.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                stream.writeframes(b"\0\0" * 160)
            video = Path(path) / "video.mp4"
            video.write_bytes(b"\x00\x00\x00\x18ftypmp42\0\0\0\0mp42isom")
            host.media_roots = lambda component: (Path(path),)
            image = Path(path) / "image.png"
            PillowImage.new("RGB", (1, 1)).save(image)
            record, movie = Record.fromFileSystem(audio), Video.fromFileSystem(video)
            event = self.event([record, movie], platform="aiocqhttp")
            self.assertEqual(host.info(event)["media"], [("audio", record), ("video", movie)])
            self.assertTrue(Path(await host.media_file(record)).is_file())
            self.assertEqual(Path(await host.media_file(movie)), video)
            event.send = AsyncMock()
            self.assertTrue(await host.send_media(event, "audio", audio))
            self.assertIsInstance(event.send.await_args.args[0].chain[0], Record)
            self.assertTrue(await host.send_media(event, "image", image))
            self.assertIsInstance(event.send.await_args.args[0].chain[0], Image)

    async def test_start_dashboard_routes_and_terminate(self):
        class C:
            def __init__(self):
                self.routes = {}

            def get_config(self):
                return {"dashboard": {"username": "fixture-owner"}}

            def register_web_api(self, path, fn, methods, description):
                self.routes[path] = (fn, methods)

            def get_all_providers(self):
                return []

            def get_all_embedding_providers(self):
                return []

        c = C()
        plugin = FiyuCore(c)

        async def get(route, query=b""):
            path = f"/astrbot_plugin_fiyu_core/{route}"
            handler, _ = c.routes[path]
            req = Request({"type": "http", "method": "GET", "scheme": "http", "path": path,
                           "headers": [], "query_string": query})
            with bind_request_context(PluginRequest(req, plugin_name="astrbot_plugin_fiyu_core", username="fixture-owner")):
                return json.loads((await handler()).body)

        with TemporaryDirectory() as d:
            with patch.object(StarTools, "get_data_dir", return_value=Path(d)) as data_dir:
                await asyncio.gather(plugin.initialize(), plugin.initialize())
                data_dir.assert_called_once_with("astrbot_plugin_fiyu_core")
                tasks = set(plugin.engine.tasks)
                try:
                    self.assertTrue(plugin.engine.running)
                    self.assertEqual(len(tasks), 4)
                    await plugin.initialize()
                    self.assertEqual(plugin.engine.tasks, tasks)
                    req = Request({"type": "http", "method": "POST", "path": "/billing/test",
                                   "headers": [], "query_string": b""})
                    with bind_request_context(PluginRequest(
                            req, plugin_name="astrbot_plugin_fiyu_core", username="fixture-owner")):
                        await self._check_billing_route(plugin, c.routes)
                    for route, method in (
                        ("overview", "GET"), ("config", "GET"), ("config/save", "POST"),
                        ("usage", "GET"), ("logs", "GET"), ("action", "POST"), ("personas/merge_options", "GET"),
                        ("personas/merge_preview", "POST"), ("personas/merge_apply", "POST"),
                        ("users/identity/link", "POST"), ("users/identity/profile", "POST"),
                        ("users/identity/private_limit", "POST"), ("media/dependencies/install", "POST"),
                    ):
                        handler, methods = c.routes[f"/astrbot_plugin_fiyu_core/{route}"]
                        self.assertTrue(callable(handler))
                        self.assertEqual(methods, [method])
                    overview = await get("overview", b"external=0")
                    self.assertEqual(overview["mode"], "off")
                    self.assertEqual(overview["embedding"]["state"], "disabled")
                    value = await get("config")
                    self.assertTrue(value["schema"])
                    self.assertEqual(value["config"]["logs"]["retention_days"], 15)
                    self.assertFalse(value["config"]["logs"]["public_web_details"])
                    plugin.engine.log.emit("CHAT", "native_log_test", turn_id=123)
                    plugin.engine.log.emit("CHAT", "native_log_test", turn_id=124)
                    logs = await get("logs", b"turn_id=123")
                    self.assertEqual([item["turn_id"] for item in logs["items"]], [123])
                finally:
                    await plugin.terminate()
                self.assertFalse(plugin.engine.running)
                self.assertFalse(plugin.engine.tasks)
                self.assertTrue(all(task.cancelled() for task in tasks))

    async def _check_billing_route(self, plugin, routes):
        handler, methods = routes["/astrbot_plugin_fiyu_core/billing/test"]
        self.assertEqual(methods, ["POST"])
        engine = plugin.engine
        account = dict(id="test", name="fixture", provider="mock", enabled=True,
                       endpoint="/balance", value_path="amount")
        cfg = engine.config.snapshot()
        cfg["billing"]["accounts"] = [account]
        engine.config.save(cfg, engine.config.revision())
        entered, release = asyncio.Event(), asyncio.Event()

        async def query(_):
            entered.set()
            await release.wait()
            return {"amount": 1, "currency": "CNY"}

        with patch.object(plugin, "body", return_value={"account": account}), \
                patch.object(engine.host, "balance_account", side_effect=query) as provider:
            task = asyncio.create_task(handler())
            try:
                await asyncio.wait_for(entered.wait(), 3)
                self.assertEqual(await engine.check_balance(), {"state": "检查中"})
                busy = await handler()
                self.assertEqual(busy.status_code, 400)
                self.assertEqual(json.loads(busy.body), {"ok": False, "error": "已有余额查询任务，请稍后"})
                provider.assert_awaited_once()
            finally:
                release.set()
                response = await task
        self.assertEqual(json.loads(response.body), {"ok": True, "amount": 1, "currency": "CNY"})
        self.assertIsNone(engine.store.get_kv("billing_status_v1"))
        self.assertTrue(engine.balance_due(engine.config.snapshot()))

    async def test_native_views_discovery(self):
        from astrbot.dashboard.services.plugin_page_service import PluginPageService

        plugin_root = Path(__file__).resolve().parents[1]
        manager = SimpleNamespace(plugin_store_path=str(plugin_root.parent))
        service = PluginPageService(manager)
        metadata = StarMetadata(name=plugin_root.name, root_dir_name=plugin_root.name)
        pages = await service.discover_plugin_pages(metadata)
        self.assertEqual([p.name for p in pages], ["dashboard"])


if __name__ == "__main__":
    unittest.main()
