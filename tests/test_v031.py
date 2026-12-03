"""Offline release regressions: provider reuse, task lifecycle, queries and upgrade."""
import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, Mock, patch

from astrbot_plugin_fiyu_core.core.config import ConfigError, defaults, validate
from astrbot_plugin_fiyu_core.core.dashscope_media import DashScopeMedia, payload_failure
from astrbot_plugin_fiyu_core.core.dota import fit_stats_payload
from astrbot_plugin_fiyu_core.core.dota_details import fit_knowledge_payload
from astrbot_plugin_fiyu_core.core.media import MeteredResult
from astrbot_plugin_fiyu_core.core.media_actions import media_intent
from astrbot_plugin_fiyu_core.core.media_credentials import MediaCredentials
from astrbot_plugin_fiyu_core.core.media_policy import native_origin, media_fields
from astrbot_plugin_fiyu_core.core.routing import interests, ToolPlan
from astrbot_plugin_fiyu_core.core.store import Store
from astrbot_plugin_fiyu_core.core.telemetry import ModelFailure
from astrbot_plugin_fiyu_core.core.util import atomic_json, dump, contains_dsml
from test_core import event, metadata, add_message, public_fixture, weekly_fixture, tool_response, RAW_DSML
import test_core as previous_core
import test_v030_media as previous_media


ORIGIN = "https://maas.qianwenaiapi.com"
MODEL = "wan2.7-image"
PROVIDER = "Qwen/" + MODEL


class NativeProviderTests(TestCase):
    def setUp(self):
        self.cfg = defaults()
        self.items = [{"id": PROVIDER, "model": MODEL, "origin": ORIGIN}]
        self.host = SimpleNamespace(media_provider_catalog=lambda: self.items,
                                    media_provider_key=Mock(return_value="fixture-key-not-a-real-secret"))
        self.credentials = MediaCredentials(self.host, SimpleNamespace(snapshot=lambda: self.cfg))

    def test_new_platform_and_strict_origin(self):
        self.assertEqual(native_origin(ORIGIN + "/compatible-mode/v1/"), ORIGIN)
        self.assertEqual(native_origin("https://dashscope.aliyuncs.com/api/v1"), "https://dashscope.aliyuncs.com")
        for bad in ("http://maas.qianwenaiapi.com", ORIGIN+".invalid/v1", ORIGIN+"/arbitrary",
                    ORIGIN+"/compatible-mode/v1?other=1", "https://user@maas.qianwenaiapi.com", ORIGIN+":444"):
            self.assertIsNone(native_origin(bad))

    def test_provider_key_is_reused_without_copying_into_config(self):
        self.cfg["media"]["image"].update(enabled=True, provider=PROVIDER)
        with patch.dict(os.environ, {}, clear=True):
            bound = self.credentials.resolve("image", PROVIDER)
            legacy = self.credentials.resolve("image", MODEL)
        self.assertEqual(bound, legacy)
        self.assertEqual((bound.provider, bound.model, bound.origin, bound.source), (PROVIDER, MODEL, ORIGIN, "astrbot"))
        self.host.media_provider_key.assert_called_with(PROVIDER)
        self.assertNotIn(bound.api_key, repr(bound))
        state = self.credentials.describe("image", self.cfg)
        self.assertEqual(state["status"], "ready")
        self.assertNotIn(bound.api_key, dump(state))
        self.assertNotIn(bound.api_key, dump(self.cfg))

    def test_ambiguous_and_environment_fallback_are_separate(self):
        self.items.append({"id":"Other/" + MODEL,"model":MODEL,"origin":ORIGIN})
        with self.assertRaises(ModelFailure) as caught:
            self.credentials.resolve("image", MODEL)
        self.assertEqual(caught.exception.category, "provider_ambiguous")
        self.host.media_provider_key.assert_not_called()
        self.cfg["media"]["credential_provider"] = PROVIDER
        self.assertEqual(self.credentials.resolve("image", MODEL).provider, PROVIDER)
        self.cfg["media"]["credential_provider"] = ""
        self.items.clear()
        self.cfg["media"]["api_origin"] = ORIGIN
        with patch.dict(os.environ, {"FIYU_DASHSCOPE_API_KEY":"fixture-environment-key"}, clear=True):
            self.assertEqual(self.credentials.resolve("image", MODEL).source, "environment")
        with patch.dict(os.environ, {}, clear=True), self.assertRaises(ModelFailure) as caught:
            self.credentials.resolve("image", MODEL)
        self.assertEqual(caught.exception.category, "credential_missing")

    def test_unapproved_origin_does_not_read_or_forward_key(self):
        self.items[0]["origin"] = "https://not-an-official-host.invalid"
        with patch.dict(os.environ, {"FIYU_DASHSCOPE_API_KEY":"fixture-env"}, clear=True):
            for value in (PROVIDER, MODEL):
                with self.assertRaises(ModelFailure) as caught:
                    self.credentials.resolve("image", value)
                self.assertEqual(caught.exception.category, "provider_endpoint_invalid")
        self.host.media_provider_key.assert_not_called()
        self.items[0]["origin"] = ORIGIN
        self.host.media_provider_key.return_value = ""
        with self.assertRaises(ModelFailure) as caught:
            self.credentials.resolve("image", PROVIDER)
        self.assertEqual(caught.exception.category, "credential_missing")

    def test_config_metadata_accepts_300_seconds_and_reports_bounds(self):
        self.cfg["media"]["image"].update(timeout_seconds=300, provider=PROVIDER)
        self.assertEqual(validate(self.cfg)["media"]["image"]["timeout_seconds"], 300)
        field = next(f for f in media_fields("image") if f["key"] == "timeout_seconds")
        self.assertEqual((field["min"], field["max"]), (5, 300))
        self.cfg["media"]["image"]["timeout_seconds"] = 301
        with self.assertRaises(ConfigError):
            validate(self.cfg)
        self.cfg["media"]["image"]["timeout_seconds"] = 300
        self.cfg["reply"]["failure_replies"] = [RAW_DSML[:80]]
        with self.assertRaises(ConfigError):
            validate(self.cfg)

    def test_nonmedia_requests_and_bare_requests(self):
        for value in ("把这张图识别成文字", "把截图转文字", "今天的天气怎么样？"):
            self.assertFalse(media_intent(event("m", value).info, self.cfg).kind, value)
        self.assertTrue(media_intent(event("m", "肥鱼帮我画张图").info, self.cfg).needs_details)
        self.assertTrue(media_intent(event("m", "肥鱼你能画图吗").info, self.cfg).inquiry)
        self.assertTrue(media_intent(event("m", "肥鱼画个图，画你想画的").info, self.cfg).creative)
        self.assertEqual(media_intent(event("m", "把这张图片背景换成蓝色").info, self.cfg).operation, "edit")


class AsyncImageProviderTests(IsolatedAsyncioTestCase):
    async def test_five_minute_polling_beyond_old_sixty_attempt_limit(self):
        progress = Mock()
        api = DashScopeMedia(ORIGIN, "fixture", timeout_seconds=300, progress=progress)
        running = {"output":{"task_status":"RUNNING"}}
        finished = {"output":{"task_status":"SUCCEEDED", "results":[{"url":"https://fixture.invalid/result.png"}]}}
        api.json_request = AsyncMock(side_effect=[{"output":{"task_id":"fixture-job"}}] + [running] * 70 + [finished])
        api.download_image = AsyncMock(return_value=previous_media.PNG)
        with patch("astrbot_plugin_fiyu_core.core.dashscope_media.asyncio.sleep", new=AsyncMock()):
            result = await api.draw(MODEL, "蓝色几何鲸鱼", 1, "1024*1024", [])
        self.assertEqual(result, MeteredResult([previous_media.PNG], 1))
        calls = api.json_request.await_args_list
        self.assertEqual(sum(1 for c in calls if c.args[1] == "POST"), 1)
        self.assertEqual(len(calls), 72)
        self.assertIn("/api/v1/services/aigc/image-generation/generation", calls[0].args[2])
        self.assertIn("provider_accepted", [c.args[0] for c in progress.call_args_list])
        self.assertIn("result_ready", [c.args[0] for c in progress.call_args_list])

    async def test_provider_accepted_but_poll_failed_is_not_resubmitted(self):
        api = DashScopeMedia(ORIGIN, "fixture")
        api.json_request = AsyncMock(side_effect=[{"output":{"task_id":"fixture"}}, TimeoutError()])
        with patch("astrbot_plugin_fiyu_core.core.dashscope_media.asyncio.sleep", new=AsyncMock()):
            with self.assertRaises(ModelFailure) as caught:
                await api.draw(MODEL, "测试图", 1, "1024*1024", [])
        self.assertEqual(caught.exception.category,"media_result_unknown")
        self.assertEqual(api.json_request.await_count,2)
        self.assertEqual(payload_failure({},401).category,"credential_invalid")
        self.assertEqual(payload_failure({},400).category,"provider_request_invalid")
        # No unapproved or credential-bearing result URL ever reaches get().
        session=Mock()
        for url in ("http://not-official.invalid/image", "https://not-official.invalid/image", "https://u@dashscope.aliyuncs.com/image"):
            with self.assertRaises(ModelFailure):
                await api.download_image(session,url)
        session.get.assert_not_called()

    async def test_official_choice_response_and_signed_result_download(self):
        api=DashScopeMedia(ORIGIN,"fixture")
        url="https://dashscope-result.oss-cn-shanghai.aliyuncs.com/fixture.png?Expires=example"

        class Content:
            async def iter_chunked(self, size):
                yield previous_media.PNG

        class Response:
            status=200
            content=Content()
            async def __aenter__(self): return self
            async def __aexit__(self,*args): return False

        class Session:
            get=Mock(return_value=Response())
            async def __aenter__(self): return self
            async def __aexit__(self,*args): return False

        session=Session()
        api.session=lambda: session
        api.json_request=AsyncMock(side_effect=[{"output":{"task_id":"fixture"}},
            {"output":{"task_status":"SUCCEEDED","choices":[{"message":{"content":[{"type":"image","image":url}]}}]},
             "usage":{"image_count":1}}])
        with patch("astrbot_plugin_fiyu_core.core.dashscope_media.asyncio.sleep",new=AsyncMock()):
            result=await api.draw(MODEL,"合成鲸鱼",1,"1024*1024",[])
        self.assertEqual(result,MeteredResult([previous_media.PNG],1))
        session.get.assert_called_once()
        self.assertEqual(str(session.get.call_args.args[0]),url)
        self.assertEqual(session.get.call_args.kwargs,{"allow_redirects":False})


class MediaConversationTests(IsolatedAsyncioTestCase):
    asyncSetUp = previous_media.MediaTests.asyncSetUp
    save = previous_media.MediaTests.save
    deliver = previous_media.MediaTests.deliver

    def configure(self):
        self.cfg["models"]["max_parallel_requests"] = 1
        self.cfg["media"]["acknowledge_long_tasks"] = True
        self.cfg["media"]["image"]["provider"] = PROVIDER
        self.host.media_provider_catalog = lambda: [{"id":PROVIDER,"model":MODEL,"origin":ORIGIN}]
        self.host.media_provider_key = lambda _: "fixture-key"
        self.save()

    async def test_natural_free_drawing_acknowledges_before_provider_without_blocking_chat(self):
        self.configure()
        entered, finish = asyncio.Event(), asyncio.Event()

        async def drawing(*args):
            self.assertEqual(self.host.sent[-1][1], "好，我想画个蓝色海湾。")
            entered.set()
            await finish.wait()
            return MeteredResult([previous_media.PNG],1)

        self.draw.side_effect = drawing
        def action(prompt, system, kw):
            self.assertIn("generate_image",{t["name"] for t in kw["tools"]})
            self.assertIn("已授权", dump(json.loads(prompt)["media_capabilities"]))
            return tool_response("draw",("generate_image",{"prompt":"蓝色海湾的小鲸鱼","ack":"好，我想画个蓝色海湾。"}))
        self.host.responses.append(action)
        await self.engine.on_event(event("creative","肥鱼画个图，画你想画的"))
        try:
            await asyncio.wait_for(entered.wait(),3)
            self.assertEqual(len(self.host.calls),1)  # long-task ack came from tool args
            self.host.responses.append("早安呀")
            await self.engine.on_event(event("chat","肥鱼早安",uid="bob",direct=True))
            for state in self.engine.states.values():
                if state.worker:
                    await asyncio.wait_for(state.worker,3)
            self.assertIn("早安呀",[t for _,t in self.host.sent])
            self.assertTrue(self.engine.media_jobs.active)
            self.assertEqual(self.host.attachments,[])
        finally:
            finish.set()
        await self.deliver()
        self.draw.assert_awaited_once()
        self.assertEqual(len(self.host.attachments),1)
        self.assertEqual(self.engine.media_jobs.overview()[0]["status"],"succeeded")
        stages={r["code"] for r in self.engine.log.recent}
        self.assertTrue({"job_queued","operation_started","acknowledging","provider_call","operation_finished","job_finished"}<=stages)
        self.assertNotIn("fixture-key",dump(list(self.engine.log.recent)))

    async def test_clarification_then_same_user_followup_without_at(self):
        self.configure()
        def clarify(prompt, system, kw):
            self.assertNotIn("generate_image",{t["name"] for t in kw["tools"]})
            return "你想画什么呀？"
        self.host.responses.append(clarify)
        await self.deliver(event("ask","肥鱼帮我画张图"))
        self.draw.assert_not_called()
        self.assertEqual(await self.engine.media.overview(),[])
        await self.deliver(event("other-user","一只蓝色鲸鱼",uid="bob"))
        self.draw.assert_not_called()
        self.host.responses.append(tool_response("followup",("generate_image",{"prompt":"一只蓝色鲸鱼","ack":"好呀"})))
        await self.deliver(event("details","一只蓝色鲸鱼"))
        self.draw.assert_awaited_once()
        self.assertEqual(self.draw.await_args.args[1],"一只蓝色鲸鱼")

    async def test_inquiry_never_grants_paid_action_and_error_is_natural(self):
        self.configure()
        def inquire(prompt, system, kw):
            self.assertNotIn("generate_image",{t["name"] for t in kw["tools"]})
            return "会呀，你想画什么？"
        self.host.responses.append(inquire)
        await self.deliver(event("inquiry","肥鱼你会画图吗"))
        self.draw.assert_not_called()
        self.assertEqual(await self.engine.media.overview(),[])
        self.draw.side_effect = ModelFailure("credential_invalid")
        self.host.responses.extend([
            tool_response("draw",("generate_image",{"prompt":"蓝色鲸鱼","ack":"我来试试"})),
            "诶，密钥好像没配好，这次画不了",
        ])
        await self.deliver(event("failure","肥鱼帮我画一只鲸鱼",direct=True))
        self.assertEqual(self.host.sent[-1][1],"诶，密钥好像没配好，这次画不了")
        self.assertFalse(self.host.calls[-1]["tools"])
        self.assertEqual(self.engine.media_jobs.overview()[0]["reason"],"credential_invalid")
        self.assertEqual((await self.engine.media.overview())[0]["used"],0)

    async def test_cancel_scoped_to_requester_and_no_duplicate_paid_call(self):
        self.configure()
        self.cfg["media"]["acknowledge_long_tasks"] = False
        self.save()
        entered=asyncio.Event()
        async def drawing(*args):
            entered.set()
            await asyncio.Future()
        self.draw.side_effect=drawing
        request=event("cancel-task","画图：风景")
        await self.engine.on_event(request)
        await asyncio.wait_for(entered.wait(),3)
        self.assertFalse(self.engine.media_jobs.cancel(metadata()["scope"],"bob","取消画图"))
        await self.engine.on_event(request)
        await self.deliver(event("cancel","取消画图",direct=True))
        self.draw.assert_awaited_once()
        self.assertEqual(self.host.attachments,[])
        self.assertEqual(self.engine.media_jobs.overview()[0]["status"],"cancelled")
        self.assertEqual((await self.engine.media.overview())[0]["unknown"],1)


class AnalyticsTests(IsolatedAsyncioTestCase):
    asyncSetUp = previous_core.DotaTests.asyncSetUp
    asyncTearDown = previous_core.DotaTests.asyncTearDown

    def snapshots(self):
        atomic_json(self.svc.source_dirs["public"] / "20261125.json", public_fixture("2026-11-25", shift=20))
        atomic_json(self.svc.source_dirs["public"] / "20261124.json", public_fixture("2026-11-24"))
        atomic_json(self.svc.source_dirs["weekly"] / "20261125.json", weekly_fixture("2026-11-25"))

    async def test_ranking_and_bidirectional_trend_with_filters(self):
        self.snapshots()
        result=await self.svc.stats(self.cfg,"trends",days=1,order="both",limit=3)
        self.assertEqual(result["previous_date"],"2026-11-24")
        self.assertEqual((result["rising"][0]["id"],result["rising"][0]["delta_percentage_points"]),(2,2.0))
        self.assertEqual((result["falling"][0]["id"],result["falling"][0]["delta_percentage_points"]),(1,-.67))
        exact=await self.svc.stats(self.cfg,"trends",previous_date="2026-11-24",sort_by="abs_win_rate_change",limit=1)
        self.assertEqual(exact["rows"][0]["id"],2)
        picks=await self.svc.stats(self.cfg,"ranking",sort_by="picks",min_picks=2000)
        self.assertEqual(picks["ranking"][0]["id"],1)
        self.assertEqual(picks["matched_heroes"],1)
        filtered=await self.svc.stats(self.cfg,"trends",days=1,order="both",min_abs_change=1,min_picks=1000,heroes=["敌法","斧王"])
        self.assertEqual(len(filtered["rising"]),1)
        self.assertEqual(filtered["falling"],[])
        compact=fit_stats_payload(result,4200)
        self.assertTrue(compact["rising"] and compact["falling"])

    async def test_no_cross_source_substitution_or_fake_missing_sample(self):
        self.snapshots()
        no_history=await self.svc.stats(self.cfg,"trends",days=2)
        self.assertIn("error",no_history)
        self.assertIn("error",await self.svc.stats(self.cfg,"ranking",sort_by="ban_rate"))
        self.assertIn("error",await self.svc.stats(self.cfg,"ranking",rank_chunk=0,min_picks=1000))
        self.assertIn("error",await self.svc.stats(self.cfg,"trends",rank_chunk=0,days=1))
        result=await self.svc.stats(self.cfg,"ranking",rank_chunk=0,sort_by="ban_rate",limit=2)
        self.assertEqual(result["sort_by"],"ban_rate")
        self.assertNotIn("picks",result["ranking"][0])

    async def test_broad_patch_question_selects_both_tools_and_lists_real_changes(self):
        self.snapshots()
        question="肥鱼7.42a改动有何影响"
        groups,_,_ = interests(question,question,"question",True,{})
        self.assertTrue({"dota_info","dota_stats"}<=groups)
        specs=[{"name":"query_dota_patch"},{"name":"get_dota_trends"},{"name":"search_web"}]
        plan=ToolPlan(specs,defaults(),question,question,"question",True,{})
        self.assertTrue({"query_dota_patch","get_dota_trends"}<={t["name"] for t in plan.visible()})
        notes={"source":"fixture announcement","published_date":"2026-11-25","general":[],
               "hero_notes":{"1":[{"text":"测试调整甲"}]*4,"2":[{"text":"测试调整乙"}]},
               "item_notes":{"blink":[{"text":"测试装备调整"}]},
               "sections":{"general":False,"heroes":True,"items":True}}
        self.svc.knowledge.notes=AsyncMock(return_value=notes)
        self.svc.knowledge.get=AsyncMock(return_value=None)
        result=await self.svc.patch_changes(self.cfg,patch="7.42a",limit=2)
        self.assertEqual((result["total"],result["next_offset"]),(3,2))
        self.assertEqual(result["changes"][0]["entity"]["id"],1)
        self.assertEqual((result["changes"][0]["change_count"],result["changes"][0]["more_notes"]),(4,1))
        self.assertEqual(result["general"],[])
        self.assertNotIn("error",result)
        self.assertIn("不代表强度",result["note"])

    def test_compact_patch_overview_retains_general_and_entity_when_possible(self):
        data={"patch":"7.42a","view":"overview","general_total":20,
              "general":[{"text":"测试通用改动"*35} for _ in range(10)],"total":5,"offset":0,
              "changes":[{"kind":"hero","entity":{"id":i},"notes":[{"text":"测试英雄改动"*30}]} for i in range(5)]}
        result=fit_knowledge_payload(data,1000)
        self.assertTrue(result["general"] and result["changes"])
        self.assertTrue(result["truncated"])
        self.assertLessEqual(len(dump(result)),1000)


class PatchConversationTests(IsolatedAsyncioTestCase):
    asyncSetUp=previous_core.EngineTests.asyncSetUp
    asyncTearDown=previous_core.EngineTests.asyncTearDown
    update=previous_core.EngineTests.update
    idle=previous_core.EngineTests.idle

    async def test_actual_broad_question_uses_announcement_and_trends_then_clean_summary(self):
        self.update("reply",max_tool_rounds=1,max_tool_calls=2)
        service=self.engine.dota
        atomic_json(service.source_dirs["public"] / "20261125.json",public_fixture("2026-11-25",shift=20))
        atomic_json(service.source_dirs["public"] / "20261124.json",public_fixture("2026-11-24"))
        service._request=AsyncMock(side_effect=TimeoutError()) # deterministic online failure -> same historic comparison
        service.knowledge.notes=AsyncMock(return_value={"source":"fixture","published_date":"2026-11-25",
            "general":[],"hero_notes":{"1":[{"text":"测试技能调整"}]},"item_notes":{},
            "sections":{"general":False,"heroes":True,"items":False}})
        service.knowledge.get=AsyncMock(return_value=None)
        def first(prompt,system,kw):
            self.assertTrue({"query_dota_patch","get_dota_trends"}<={t["name"] for t in kw["tools"]})
            return tool_response("patch",("query_dota_patch",{"patch":"7.42a","limit":3}),
                ("get_dota_trends",{"days":1,"order":"both","limit":3}))
        def summary(prompt,system,kw):
            self.assertEqual(kw["tools"],[])
            self.assertEqual(kw["tool_results"],[])
            self.assertFalse(contains_dsml(prompt))
            evidence={r["tool"]:r["result"] for r in json.loads(prompt)["tool_evidence"]}
            self.assertEqual(evidence["query_dota_patch"]["patch"],"7.42a")
            self.assertEqual(evidence["get_dota_trends"]["rising"][0]["id"],2)
            self.assertEqual(evidence["get_dota_trends"]["falling"][0]["id"],1)
            return "这次公告调整了技能。公开样本里斧王涨2个百分点，但还不能确定是改动造成的。"
        self.host.responses.extend([first,RAW_DSML,summary])
        await self.engine.on_event(event("broad-patch","肥鱼7.42a改动有何影响",direct=True))
        await self.idle()
        self.assertEqual(len(self.host.calls),3)
        self.assertIn("斧王涨2个百分点", "".join(t for _,t in self.host.sent))
        self.assertFalse(any(contains_dsml(t) for _,t in self.host.sent))
        service.knowledge.notes.assert_awaited_once()
        self.assertEqual(self.host.web_calls,[])


class DirectoryUpgradeTests(TestCase):
    def test_existing_schema4_without_directory_table_is_preserved(self):
        with TemporaryDirectory() as folder:
            root=Path(folder)
            path=root/"fiyu.sqlite3"
            store=Store(path)
            first=metadata("g1",uid="alice")
            original=add_message(store,first,"alice","生日是7月22日","original")
            second=metadata("g2",uid="alice")
            add_message(store,second,"alice","另一群","second")
            with store.connection() as db:
                old=tuple(db.execute("SELECT * FROM messages ORDER BY seq").fetchall())
                db.execute("DROP TABLE observed_group_names")  # only this test fixture, simulate 0.3.0
                db.execute("PRAGMA user_version=4")
            upgraded=Store(path)
            with upgraded.connection() as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 7)
                self.assertEqual(tuple(db.execute("SELECT * FROM messages ORDER BY seq").fetchall()),old)
            upgraded.session({**first,"group_name":"测试一群"})
            upgraded.session({**second,"group_name":"测试二群"})
            directory=upgraded.selection_directory()
            self.assertEqual(len(directory["users"]),1)
            self.assertEqual(set(directory["users"][0]["sessions"]),{first["umo"],second["umo"]})
            self.assertEqual({s["group_name"] for s in directory["sessions"]},{"测试一群","测试二群"})
            self.assertEqual(upgraded.person(first["scope"],"alice")["ref"], original["ref"])
