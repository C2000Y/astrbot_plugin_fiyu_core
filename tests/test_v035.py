"""Offline v0.3.5 release gates: actual chat sequences, accounting and isolation."""
import asyncio
import base64
import hashlib
import io
import json
import logging
import struct
import wave
import zipfile
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, Mock, patch

from astrbot_plugin_fiyu_core.core import dependencies
from astrbot_plugin_fiyu_core.core.config import ConfigError, ConfigStore, defaults, validate
from astrbot_plugin_fiyu_core.core.dashscope_media import DashScopeMedia, complete_stream_wav
from astrbot_plugin_fiyu_core.core.identity import global_id
from astrbot_plugin_fiyu_core.core.interaction import safe_ack
from astrbot_plugin_fiyu_core.core.media import MeteredResult, note_billed_units
from astrbot_plugin_fiyu_core.core.media_actions import media_intent
from astrbot_plugin_fiyu_core.core.media_policy import speech_characters
from astrbot_plugin_fiyu_core.core.memory import normalize_styles, normalize_proposals
from astrbot_plugin_fiyu_core.core.store import Store
from astrbot_plugin_fiyu_core.core.telemetry import BudgetExceeded, DailyLog, ModelFailure, ModelGateway
from astrbot_plugin_fiyu_core.core.util import day_key, now, scope_key
from astrbot_plugin_fiyu_core.core.vision import parse_captions
from test_core import FakeHost, add_message, event, metadata, proposal, tool_response
import test_v030_media as fixtures
from test_v031 import MODEL, ORIGIN, PROVIDER
from test_v034_media import FakeResponse, FakeSession, VOICE


def private_meta(uid="alice", platform="qq_official", instance="qq-test", persona="fish"):
    return {**metadata(uid,"private",persona,uid),"platform":platform,"platform_id":instance,
            "scope":scope_key(instance,"private",uid,persona,platform),
            "umo":f"{instance}:FriendMessage:{uid}"}


def ingest(store, meta, name, text, ext):
    return store.ingest(meta,{"uid":meta["uid"],"name":name,"text":text,"ext_id":ext,"ts":now()})


def remember(store,row,key,text,kind="core"):
    return store.manual_memory({
        "scope":row["scope"],"subject":row["ref"],"kind":kind,"topic_key":key,"title":text,
        "full_text":text,"gist":text,"trace":text,"importance":90,"confidence":1,
        "source_ids":[row["seq"]],"evidence":[{"n":row["seq"],"speaker":row["ref"],"text":row["text"]}],
    })


class CapabilityConversationTests(IsolatedAsyncioTestCase):
    asyncSetUp=fixtures.MediaTests.asyncSetUp
    save=fixtures.MediaTests.save
    deliver=fixtures.MediaTests.deliver

    def configure(self,private=False):
        self.host.media_provider_catalog=lambda:[{"id":PROVIDER,"model":MODEL,"origin":ORIGIN}]
        self.host.media_provider_key=lambda _:"fixture-key"
        self.cfg["media"]["image"].update(provider=PROVIDER,daily_units=10,scope_daily_units=10)
        if private:
            self.cfg["access"].update(private_enabled=True,private_users=["alice"])
            self.cfg["media"]["image"]["allow_private"]=True
        self.save()
        self.png=Path(self.tmp.name)/"reference.png"
        self.png.write_bytes(fixtures.PNG)

    def pictured(self,ext,*,private=False,uid="alice",path=None):
        msg=event(ext,"[图片×1]",uid=uid,location=uid if private else "g1",kind="private" if private else "group")
        msg.info.update(images=[str(path or self.png)],original="")
        return msg

    async def test_two_step_private_reference_from_user_screenshots(self):
        self.configure(private=True)
        self.cfg["models"]["vision_provider"]="vision"
        self.save()
        def wait_reply(prompt,_system,kwargs):
            self.assertIn("plan_media",{s["name"] for s in kwargs["tools"]})
            self.assertNotIn("generate_image",{s["name"] for s in kwargs["tools"]})
            self.assertEqual(json.loads(prompt)["pending_media_task"]["waiting_for"],"reference")
            return "行，等你的图。"
        self.host.responses.extend([wait_reply,wait_reply])
        await self.deliver(event("will-send","我一会发个参考图，你帮我画个画",location="alice",kind="private"))
        details="我一会发完这个图之后，你作参考画一张这个角色穿着水手服在咖啡厅喝咖啡的图，动漫风格。等我发参考图哦"
        await self.deliver(event("style",details,location="alice",kind="private"))
        self.draw.assert_not_awaited()
        self.assertEqual(await self.engine.media.overview(),[])
        def recover(prompt,_system,kwargs):
            self.assertTrue(kwargs.get("force_tool"))
            self.assertEqual({s["name"] for s in kwargs["tools"]},{"edit_image"})
            request=json.loads(prompt)
            self.assertIn("水手服",request["pending_media_task"]["request"])
            self.assertEqual(request["image_descriptions"],[])
            return tool_response("ref",("edit_image",{"prompt":"保留角色外貌，水手服，咖啡厅喝咖啡，动漫风格"}))
        self.host.responses.extend(["我没有出图工具。",recover])
        await self.deliver(self.pictured("later-file",private=True))
        self.draw.assert_awaited_once()
        self.assertEqual(self.draw.await_args.args[-1],[(fixtures.PNG,"image/png")])
        self.assertEqual(len(self.host.attachments),1)
        self.assertFalse(any(c["provider"]=="vision" for c in self.host.calls))
        self.assertNotIn("我没有出图工具。",[value for _,value in self.host.sent])
        self.assertEqual([r["code"] for r in self.engine.log.recent].count("media_tool_retry"),1)

    async def test_merged_reference_and_instruction_need_no_second_request(self):
        self.configure(private=True)
        self.cfg["decision"].update(merge_wait_seconds=0.15, merge_max_wait_seconds=0.35)
        self.save()
        self.host.responses.append(tool_response("ref",("edit_image",{"prompt":"保留人物，画在海边"})))
        await self.deliver(
            event("a","一会发参考图，请画一张海边的图",location="alice",kind="private"),
            self.pictured("b",private=True))
        self.draw.assert_awaited_once()
        self.assertEqual(self.draw.await_args.args[-1],[(fixtures.PNG,"image/png")])

    async def test_attachment_arriving_during_semantic_planning_is_bound(self):
        self.configure()
        entered=asyncio.Event()
        release=asyncio.Event()
        actual=self.host.generate
        async def delayed(*args,**kwargs):
            entered.set()
            await release.wait()
            return await actual(*args,**kwargs)
        self.host.generate=delayed
        text="稍后给你素材，替我变成海边插画"
        self.assertFalse(media_intent(event("probe",text).info,self.cfg).kind)
        self.host.responses.append(tool_response("pending",("plan_media",{
            "operation":"edit_image","request_quote":text,"content":"保留原人物，海边插画","wait_for":"reference"})))
        await self.engine.on_event(event("request",text,direct=True))
        await asyncio.wait_for(entered.wait(),3)
        await self.engine.on_event(self.pictured("racing-picture"))
        release.set()
        await self.deliver()
        self.draw.assert_awaited_once()
        self.assertEqual(self.draw.await_args.args[-1],[(fixtures.PNG,"image/png")])
        self.assertTrue(any(r["code"]=="attachment_matched" for r in self.engine.log.recent))

    async def test_explicit_wait_ignores_other_users_and_resumes_own_input(self):
        self.configure()
        self.host.responses.append("把原图发来吧。")
        await self.deliver(event("wait","改图：保留角色，换成咖啡厅",direct=True))
        await self.deliver(self.pictured("bob",uid="bob"))
        self.draw.assert_not_awaited()
        await self.deliver(self.pictured("alice"))
        self.draw.assert_awaited_once()
        self.assertEqual(self.draw.await_args.args[1],"保留角色，换成咖啡厅")
        self.assertEqual(self.draw.await_args.args[-1],[(fixtures.PNG,"image/png")])

    async def test_future_attachment_excludes_old_picture_even_if_planner_requests_execution(self):
        self.configure()
        await self.deliver(self.pictured("old"))
        text="肥鱼一会发参考图，你帮我画一张海边插画"
        self.host.responses.extend([
            tool_response("pending",("plan_media",{"operation":"edit_image","request_quote":"一会发参考图",
                "content":"保留图中角色，海边插画","wait_for":"none"})),
            "好，等新图。"])
        await self.deliver(event("future",text,direct=True))
        self.draw.assert_not_awaited()
        new=Path(self.tmp.name)/"new.png"
        new_bytes=fixtures.PNG+b"new-fixture"
        new.write_bytes(new_bytes)
        await self.deliver(self.pictured("new",path=new))
        self.draw.assert_awaited_once()
        self.assertEqual(self.draw.await_args.args[-1],[(new_bytes,"image/png")])

    async def test_reference_selection_prefers_latest_attachment_set(self):
        self.configure()
        await self.deliver(self.pictured("old"))
        other=Path(self.tmp.name)/"latest.png"
        other.write_bytes(fixtures.PNG+b"latest")
        await self.deliver(self.pictured("new",path=other))
        await self.deliver(event("edit","改图：换一个背景",direct=True))
        self.draw.assert_awaited_once()
        self.assertEqual(self.draw.await_args.args[-1],[(other.read_bytes(),"image/png")])

    async def test_waiting_cancellation_and_policy_revocation_never_spend(self):
        self.configure()
        self.host.responses.append("等图哦")
        await self.deliver(event("wait","改图：换背景",direct=True))
        await self.deliver(event("cancel","取消画图",direct=True))
        await self.deliver(self.pictured("after-cancel"))
        self.draw.assert_not_awaited()
        # A new waiting request must not bind the old image.
        self.host.responses.append("等你发新图")
        await self.deliver(event("wait2","肥鱼一会发参考图，画一张风景",direct=True))
        self.cfg["media"]["image"]["enabled"]=False
        self.save()
        self.host.responses.append("这会儿没开画图。")
        await self.deliver(self.pictured("after-revoke"))
        self.draw.assert_not_awaited()
        self.assertEqual(await self.engine.media.overview(),[])

    async def test_semantic_planner_available_without_keyword_and_grounded(self):
        self.configure()
        text="给我一幅夏日海岸的插画"
        self.assertFalse(media_intent(event("probe",text).info,self.cfg).kind)
        def choose(prompt,_system,kwargs):
            self.assertIn("已授权",json.loads(prompt)["capabilities"]["绘图与编辑"])
            self.assertIn("plan_media",{s["name"] for s in kwargs["tools"]})
            return tool_response("plan",("plan_media",{"operation":"generate_image","request_quote":text,
                "content":"夏日海岸，蓝色海水和彩色遮阳伞","wait_for":"none"}))
        self.host.responses.append(choose)
        await self.deliver(event("natural",text,direct=True))
        self.draw.assert_awaited_once()
        self.host.responses.extend([
            tool_response("wrong",("plan_media",{"operation":"generate_image","request_quote":"其他人让你画图",
                "content":"不应生成","wait_for":"none"})),
            "好，继续聊天。"])
        await self.deliver(event("unrelated","今天还不错",direct=True))
        self.draw.assert_awaited_once()

    async def test_clear_natural_draw_recovers_once_but_discussion_does_not_generate(self):
        self.configure()
        self.assertTrue(media_intent(event("request","帮我画一只鲸鱼").info,self.cfg).confirmed)
        self.assertFalse(media_intent(event("discussion","我最近在学画画").info,self.cfg).confirmed)
        self.host.responses.append("画画很有意思")
        await self.deliver(event("topic","我最近在学画画",direct=True))
        self.draw.assert_not_awaited()
        def recovery(prompt,system,kwargs):
            self.assertTrue(kwargs.get("force_tool"))
            return tool_response("draw",("generate_image",{"prompt":"一只蓝色鲸鱼"}))
        self.host.responses.extend(["我没有画图工具。",recovery])
        await self.deliver(event("clear","帮我画一只鲸鱼",direct=True))
        self.draw.assert_awaited_once()
        self.assertEqual(len([r for r in self.engine.log.recent if r["code"]=="media_tool_retry"]),1)

    async def test_expired_reference_does_not_execute(self):
        self.configure()
        await self.deliver(self.pictured("photo"))
        for state in self.engine.states.values():
            for pic in state.images:
                pic.timestamp=now()-self.cfg["media"]["reference_seconds"]-1
        self.host.responses.append("原图过期了，再发下吧")
        await self.deliver(event("edit","改图：换背景",direct=True))
        self.draw.assert_not_awaited()

    async def test_expired_waiting_task_does_not_resume(self):
        self.configure()
        self.host.responses.append("等图")
        await self.deliver(event("wait","改图：换背景",direct=True))
        state=next(iter(self.engine.states.values()))
        state.media_clarifications["alice"]=replace(state.media_clarifications["alice"],expires=now()-1)
        await self.deliver(self.pictured("after-expiry"))
        self.draw.assert_not_awaited()

    async def test_ordinary_continuation_does_not_grant_new_paid_media(self):
        self.configure()
        self.host.responses.append("早呀")
        await self.deliver(event("direct","肥鱼早呀",direct=True))
        def ordinary(prompt,_system,kwargs):
            self.assertNotIn("plan_media",{s["name"] for s in kwargs["tools"]})
            self.assertNotIn("generate_image",{s["name"] for s in kwargs["tools"]})
            return "听起来不错"
        self.host.responses.append(ordinary)
        await self.deliver(event("ordinary","我朋友会画画"))
        self.draw.assert_not_awaited()

    async def test_wechat_bound_account_gets_same_persona_identity_not_raw_qq_chat(self):
        self.configure(private=True)
        self.cfg["access"]["allowed_platforms"].append("weixin_oc")
        self.cfg["access"]["private_users"].append("wx-user")
        self.cfg["media"]["tts"]["allow_private"]=True
        self.host.media_supported=lambda evt,kind:kind=="image" or evt.info["platform"]!="weixin_oc" and kind=="audio"
        self.save()
        self.host.responses.append("认识你啦")
        await self.deliver(event("qq","QQ原始测试消息",location="alice",kind="private"))
        store=self.engine.store
        qq=private_meta()
        qrow=next(r for r in store.context(qq["scope"],10) if r["ext_id"]=="qq")
        remember(store,qrow,"sport","喜欢游泳")
        def wx_event(ext,text):
            msg=event(ext,text,uid="wx-user",location="wx-user",kind="private")
            msg.info.update(private_meta("wx-user","weixin_oc","wechat-test"))
            return msg
        self.host.responses.append("微信你好")
        await self.deliver(wx_event("wx","我是新来的"))
        qid=global_id("qq_official","qq-test","alice")
        wid=global_id("weixin_oc","wechat-test","wx-user")
        store.link_identity(wid,qid,share_private=True,display_name="蓝鲸")
        def familiar(prompt,_system,kwargs):
            data=json.loads(prompt)
            self.assertEqual(data["participants"][0]["name"],"蓝鲸")
            self.assertEqual(data["bound_personal_facts"][0]["gist"],"喜欢游泳")
            self.assertNotIn("QQ原始测试消息",prompt)
            self.assertIn("平台不支持",data["capabilities"]["语音合成"])
            return "蓝鲸，原来是你呀"
        self.host.responses.append(familiar)
        await self.deliver(wx_event("wx2","还认识我吗"))
        self.assertEqual(self.host.sent[-1][1],"蓝鲸，原来是你呀")

    async def test_transcription_can_wait_for_future_real_audio(self):
        self.configure()
        self.host.responses.append("发段语音吧")
        await self.deliver(event("stt","转文字",direct=True))
        self.host.transcribe.assert_not_awaited()
        audio=event("later","[语音]")
        audio.info.update(media=[("audio",str(self.path))],original="")
        await self.deliver(audio)
        self.host.transcribe.assert_awaited_once()
        self.assertIn("合成语音测试",self.host.sent[-1][1])

    async def test_open_private_text_only_and_rate_limit(self):
        self.configure()
        self.cfg["access"].update(private_enabled=True,private_open=True,private_requests_per_minute=1)
        self.cfg["models"]["vision_provider"]="vision"
        self.cfg["media"]["image"]["allow_private"]=True
        self.save()
        def plain(prompt,_system,kwargs):
            data=json.loads(prompt)
            self.assertEqual(kwargs["tools"],[])
            self.assertEqual(data["related_memories"],"")
            self.assertEqual(data["image_descriptions"],[])
            self.assertEqual(data["capabilities"]["绘图与编辑"],"当前会话未授权")
            return "你好"
        self.host.responses.append(plain)
        e=self.pictured("guest",private=True,uid="guest")
        e.info.update(original="你好",text="你好 [图片×1]")
        await self.deliver(e)
        await self.deliver(event("rate","再聊",uid="guest",location="guest",kind="private"))
        self.assertEqual(len(self.host.calls),1)
        self.assertEqual(len(self.host.sent),1)
        self.assertTrue(any(r["code"]=="private_rate_limit" for r in self.engine.log.recent))
        _,used=self.engine.store.private_usage_today(day_key(),global_id("qq_official","qq-test","guest"))
        self.assertEqual(used,140)

    async def test_paid_receipt_retained_even_if_result_fetch_fails(self):
        self.configure()
        settings=self.cfg["media"]["tts"]
        settings.update(backend="native",native_provider=PROVIDER,native_model="cosyvoice-v3.5-flash",
            native_voice=VOICE,daily_units=200,scope_daily_units=200)
        self.save()
        meta=metadata()
        add_message(self.engine.store,meta,"alice","读一些文字","tts-fixture")
        api=DashScopeMedia(ORIGIN,"fixture-key")
        api.json_request=AsyncMock(return_value={"output":{"finish_reason":"stop","audio":{
            "url":"https://untrusted.invalid/audio.wav"}},"usage":{"characters":65}})
        api.session=lambda:FakeSession(FakeResponse([]))
        with self.assertRaises(ModelFailure):
            await self.engine.media.run("tts",meta,35,lambda _:api.synthesize(settings["native_model"],VOICE,"测试"))
        row=next(r for r in await self.engine.media.overview() if r["kind"]=="tts")
        self.assertEqual((row["used"],row["unknown"],row["estimated_units"]),(65,1,0))
        async def partial(_):
            note_billed_units(10,final=False)
            raise asyncio.TimeoutError
        with self.assertRaises(ModelFailure):
            await self.engine.media.run("tts",meta,35,partial)
        row=next(r for r in await self.engine.media.overview() if r["kind"]=="tts")
        self.assertEqual((row["used"],row["estimated_units"]),(100,35))


class StructuredInputTests(TestCase):
    def test_captions_accept_common_shapes_without_guessing_multi_image_mapping(self):
        for text in ('["一条蓝色鲸鱼"]','{"captions":["一条蓝色鲸鱼"]}',
                     '{"descriptions":[{"description":"一条蓝色鲸鱼"}]}','```json\n["一条蓝色鲸鱼"]\n```',
                     '"一条蓝色鲸鱼"',"一条蓝色鲸鱼"):
            self.assertEqual(parse_captions(text,1)[0],["一条蓝色鲸鱼"])
        for text,count in [("一条鲸鱼",2),('{"error":"unavailable"}',1),('["one","two"]',1),("[",1)]:
            with self.assertRaises(ModelFailure):
                parse_captions(text,count)
        self.assertEqual(parse_captions("抱歉，我无法读取图片",1)[0],[""])
        self.assertEqual(parse_captions('{"captions":["无法获取图片"]}',1)[0],[""])

    def test_legacy_timeouts_inherit_but_new_fields_are_independent(self):
        cfg=validate({"models":{"timeout_seconds":120,"style_timeout_seconds":90}})
        self.assertEqual(cfg["models"]["timeout_seconds"],120)
        self.assertEqual(cfg["models"]["style_timeout_seconds"],90)
        for task in ("memory","vision","ocr","embedding"):
            self.assertEqual(cfg["models"][task+"_timeout_seconds"],120)
        self.assertEqual(speech_characters("中文，abc🙂"),9)
        self.assertTrue(cfg["media"]["tts"]["native_stream"])
        self.assertFalse(cfg["access"]["private_open"])
        self.assertEqual(safe_ack("好，发图吧"),"")
        self.assertEqual(safe_ack("好，我来画这只鲸鱼"),"好，我来画这只鲸鱼")


class StreamingTests(IsolatedAsyncioTestCase):
    @staticmethod
    def large_wav():
        buffer=io.BytesIO()
        with wave.open(buffer,"wb") as out:
            out.setparams((1,2,24000,0,"NONE","not compressed"))
            out.writeframes(b"\0"*(8*24000*2))
        return buffer.getvalue()

    async def test_large_fragmented_sse_wav_data_is_assembled_from_one_post(self):
        raw=self.large_wav()
        streaming=bytearray(raw)
        struct.pack_into("<I",streaming,4,0xffffffff)
        struct.pack_into("<I",streaming,40,0xffffffff)
        events=[{"output":{"type":"sentence-synthesis","audio":{"data":base64.b64encode(streaming[:210000]).decode()}}},
                {"output":{"type":"sentence-synthesis","audio":{"data":base64.b64encode(streaming[210000:]).decode()}}},
                {"output":{"finish_reason":"stop","audio":{"url":"http://dashscope-result-bj.oss-cn-beijing.aliyuncs.com/unused.wav"}},
                 "usage":{"characters":65}}]
        wire=b"".join(b"data: "+json.dumps(e).encode()+b"\r\n\r\n" for e in events)
        response=FakeResponse([wire[n:n+7001] for n in range(0,len(wire),7001)])
        response.headers={"Content-Type":"text/event-stream"}
        session=FakeSession(response)
        api=DashScopeMedia(ORIGIN,"fixture-key")
        api.session=lambda:session
        result=await api.synthesize("cosyvoice-v3.5-flash",VOICE,"测试文本",stream=True)
        self.assertEqual(result,MeteredResult((raw,"audio/wav"),65))
        session.post.assert_called_once()
        session.get.assert_not_called()
        self.assertEqual(session.post.call_args.kwargs["headers"]["X-DashScope-SSE"],"enable")
        with self.assertRaises(ValueError):
            complete_stream_wav(raw[:-100])

    async def test_invalid_stream_uses_same_signed_result_without_second_synthesis(self):
        events=[{"output":{"type":"sentence-synthesis","audio":{"data":"bm90IHdhdg=="}}},
                {"output":{"finish_reason":"stop","audio":{"url":"http://dashscope-result-bj.oss-cn-beijing.aliyuncs.com/a.wav?sig=a%2Fb%2B"}},
                 "usage":{"characters":8}}]
        response=FakeResponse([b"".join(b"data: "+json.dumps(v).encode()+b"\n\n" for v in events)])
        response.headers={"Content-Type":"text/event-stream"}
        session=FakeSession(response)
        session.get=Mock(return_value=FakeResponse([fixtures.sound()]))
        api=DashScopeMedia(ORIGIN,"fixture-key")
        api.session=lambda:session
        result=await api.synthesize("cosyvoice-v3.5-flash",VOICE,"测试文本",stream=True)
        self.assertEqual(result,MeteredResult((fixtures.sound(),"audio/wav"),8))
        session.post.assert_called_once()
        session.get.assert_called_once()
        self.assertEqual(str(session.get.call_args.args[0]),
            "https://dashscope-result-bj.oss-cn-beijing.aliyuncs.com/a.wav?sig=a%2Fb%2B")
        self.assertEqual(session.get.call_args.kwargs,{"allow_redirects":False})


class IdentityAndLearningTests(TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.store=Store(self.root/"fiyu.sqlite3")
        self.qq=private_meta()
        self.wx=private_meta("wx-user","weixin_oc","wechat-test")
        self.qrow=ingest(self.store,self.qq,"alice","我喜欢游泳","qq-chat")
        self.wrow=ingest(self.store,self.wx,"wx-user","微信测试","wx-chat")
        self.qid=global_id("qq_official","qq-test","alice")
        self.wid=global_id("weixin_oc","wechat-test","wx-user")

    def test_name_fallback_is_admin_only_and_nicknames_retained(self):
        group=metadata()
        row=ingest(self.store,group,"蓝鲸","在群里说话","group-message")
        mid=remember(self.store,self.qrow,"sport","喜欢游泳")
        directory=self.store.selection_directory()
        qq=next(u for u in directory["users"] if u["id"]=="alice")
        self.assertEqual(qq["name"],"蓝鲸")
        self.assertIn("蓝鲸",qq["nicknames"])
        self.assertEqual(self.store.list_memories(q=self.qid)[0]["subject_name"],"蓝鲸")
        self.assertEqual(self.store.person(self.qq["scope"],"alice")["name"],self.qrow["ref"])
        self.assertNotEqual(row["ref"],self.qrow["ref"])

    def test_cross_platform_link_private_fact_permission_and_unlink(self):
        group=metadata()
        grow=ingest(self.store,group,"蓝鲸","群专属事实","group")
        qmid=remember(self.store,self.qrow,"sport","喜欢游泳")
        remember(self.store,grow,"group_fact","群内专属事实")
        other=private_meta(persona="another")
        orow=ingest(self.store,other,"蓝鲸","另一人格事实","other")
        remember(self.store,orow,"other_fact","另一人格事实")
        cfg=defaults()["access"]
        users=["alice","wx-user"]
        platforms=["qq_official","weixin_oc"]
        before=self.store.identity_revisions([self.qid,self.wid])
        self.store.link_identity(self.wid,self.qid,share_private=True,revisions=before,display_name="蓝鲸")
        profiles=self.store.list_identities(q=self.qid)
        self.assertEqual(len(profiles),1)
        self.assertEqual(profiles[0]["bound_accounts"][0]["identity_id"],self.wid)
        self.assertEqual(self.store.person(self.wx["scope"],"wx-user")["common_display_name"],"蓝鲸")
        self.assertEqual(self.store.person(self.wx["scope"],"wx-user")["ref"],self.wrow["ref"])
        self.assertEqual([r["id"] for r in self.store.shared_private_memories(
            self.wx["scope"],self.wrow["ref"],(),users,platforms)],[qmid])
        self.assertFalse(self.store.shared_private_memories(self.wx["scope"],self.wrow["ref"],(),["wx-user"],platforms))
        self.assertFalse(self.store.shared_private_memories(group["scope"],grow["ref"],(),users,platforms))
        with self.assertRaises(ValueError):
            self.store.link_identity(self.wid,self.qid,share_only=True,share_private=False,revisions=before)
        src=self.store.profile_sources(self.qid,"fish")
        source=next(s for s in src if s["id"]==qmid)
        self.store.save_identity_profile(self.qid,"fish","喜欢游泳",[{"id":qmid,"revision":source["revision"]}],0)
        self.assertEqual(self.store.profile_for_reply(self.wx["scope"],self.wrow["ref"],(),users,platforms),"喜欢游泳")
        self.assertEqual(self.store.profile_for_reply(group["scope"],grow["ref"],(),users,platforms),"")
        self.assertTrue(self.store.archive_memory(qmid,False))
        self.assertFalse(self.store.profile_for_reply(self.wx["scope"],self.wrow["ref"],(),users,platforms))
        self.assertTrue(self.store.list_identities(q=self.qid)[0]["profiles"][0]["stale"])
        self.assertTrue(self.store.archive_memory(qmid,True))
        self.store.link_identity(self.wid,self.qid,share_only=True,share_private=False)
        self.assertFalse(self.store.profile_for_reply(self.wx["scope"],self.wrow["ref"],(),users,platforms))
        self.store.link_identity(self.wid,self.qid,unlink=True)
        self.assertEqual(self.store.canonical_id(self.wid),self.wid)
        self.assertEqual(len(self.store.list_identities(q=self.wid)),1)
        self.assertEqual(self.store.person(self.wx["scope"],"wx-user")["ref"],self.wrow["ref"])
        self.assertEqual(self.store.list_memories(q=self.qid)[0]["subject_name"],"蓝鲸")
        with self.store.connection() as db:
            self.assertIsNone(db.execute("PRAGMA foreign_key_check").fetchone())

    def test_namespace_and_future_membership_are_stable(self):
        self.assertNotEqual(scope_key("same","private","same-user","fish","weixin_oc"),
                            scope_key("same","private","same-user","fish","qq_official"))
        self.store.link_identity(self.wid,self.qid,display_name="蓝鲸")
        meta=private_meta("wx-user","weixin_oc","wechat-test","new-persona")
        row=ingest(self.store,meta,"","新人格测试","new-wx")
        self.assertEqual(self.store.person(meta["scope"],"wx-user")["identity_id"],self.qid)
        self.assertEqual(self.store.person(meta["scope"],"wx-user")["ref"],row["ref"])

    def test_style_learns_value_and_real_disjoint_evidence_not_common_chatter(self):
        meta=metadata()
        a=add_message(self.store,meta,"alice","这里 fv 指虚空假面","a")
        b=add_message(self.store,meta,"bob","fv 是虚空假面","b")
        c=add_message(self.store,meta,"alice","来啦","c")
        def candidate(pattern,seqs,kind="group_specific",value=.96):
            return {"pattern":pattern,"kind":"slang","meaning":"虚空假面","example":"编造的示例",
                "confidence":.98,"learning_value":value,"evidence_kind":kind,
                "explicit_definition":True,"source_ids":seqs}
        settings=defaults()["learning"]
        extracted=normalize_styles({"styles":[candidate("fv",[a["seq"]]),candidate("来啦",[c["seq"]],"common"),
            candidate("不存在的表达",[a["seq"]]),candidate("fv",[b["seq"]],value=.2)]},[a,b,c],settings)
        self.assertEqual([s["pattern"] for s in extracted],["fv"])
        self.assertEqual(extracted[0]["example"],a["text"])
        ids=[a["seq"],b["seq"],c["seq"]]
        self.store.commit_styles(meta["scope"],extracted,ids,True,min_batches=2)
        self.store.commit_styles(meta["scope"],extracted,[a["seq"],c["seq"]],True,min_batches=2)
        first=self.store.list_styles(meta["scope"])[0]
        self.assertEqual((first["status"],first["verified_batches"]),("pending",1))
        second=normalize_styles({"styles":[candidate("fv",[b["seq"]])]},[b],settings)
        self.store.commit_styles(meta["scope"],second,[b["seq"]],True,min_batches=2)
        record=self.store.list_styles(meta["scope"])[0]
        self.assertEqual((record["status"],record["verified_batches"]),("approved",2))
        self.store.edit_style(record["id"],{"status":"rejected"})
        self.store.commit_styles(meta["scope"],second,[b["seq"]],True,min_batches=2)
        self.assertEqual(self.store.list_styles(meta["scope"])[0]["status"],"rejected")
        operational=proposal(c,meta["scope"],key="bot_test",kind="ordinary")
        operational["record_type"]="operational"
        self.assertEqual(normalize_proposals({"memories":[operational]},meta["scope"],[c],defaults()["memory"])[0],[])


class PrivateBudgetTests(IsolatedAsyncioTestCase):
    async def test_canonical_private_usage_and_per_user_override(self):
        with TemporaryDirectory() as folder:
            root=Path(folder)
            cfg=ConfigStore(root)
            config=cfg.snapshot()
            config["access"].update(private_enabled=True,private_open=True,private_user_daily_tokens=2000,
                                    private_daily_tokens=5000,allowed_platforms=["qq_official","weixin_oc"])
            cfg.save(config,cfg.revision())
            store=Store(root/"fiyu.sqlite3")
            qq=private_meta()
            wx=private_meta("wx-user","weixin_oc","wechat-test")
            ingest(store,qq,"小蓝","测试","qq")
            ingest(store,wx,"","测试","wx")
            qid=global_id("qq_official","qq-test","alice")
            wid=global_id("weixin_oc","wechat-test","wx-user")
            host=FakeHost()
            gateway=ModelGateway(host,store,cfg,DailyLog(root/"logs",cfg,logging.getLogger("private-test")))
            host.responses.extend(["好的","好的"])
            await gateway.generate("reply",qq["umo"],"请求","系统",scope=qq["scope"],output_reserve=100)
            await gateway.generate("memory",wx["umo"],"请求","系统",scope=wx["scope"],output_reserve=100)
            self.assertEqual(store.private_usage_today(day_key(),qid),(280,140))
            store.link_identity(wid,qid)
            self.assertEqual(store.private_usage_today(day_key(),qid),(280,280))
            config=cfg.snapshot()
            config["access"]["private_user_overrides"][qid]=280
            cfg.save(config,cfg.revision())
            with self.assertRaises(BudgetExceeded):
                await gateway.generate("reply",wx["umo"],"请求","系统",scope=wx["scope"],output_reserve=100)
            self.assertEqual(len(host.calls),2)
            self.assertFalse(gateway.reserved_private)
            store.link_identity(wid,qid,unlink=True)
            self.assertEqual(store.private_usage_today(day_key(),qid),(280,140))
            self.assertEqual(store.private_usage_today(day_key(),wid),(280,140))


class DependencyTests(IsolatedAsyncioTestCase):
    async def test_pinned_archive_validation_and_manual_resolution(self):
        with TemporaryDirectory() as folder:
            root=Path(folder)
            cfg=ConfigStore(root)
            log=Mock()
            manager=dependencies.DependencyManager(root,cfg,log)
            bytes_io=io.BytesIO()
            with zipfile.ZipFile(bytes_io,"w") as package:
                for name in dependencies.TOOLS:
                    package.writestr(f"{dependencies.PACKAGE}/bin/{name}.exe",b"MZfixture")
                package.writestr("ignored.txt",b"not installed")
            archive=bytes_io.getvalue()
            response=FakeResponse([archive])
            session=FakeSession(response)
            with patch.object(dependencies.aiohttp,"ClientSession",return_value=session),patch.object(
                    dependencies,"SHA256",hashlib.sha256(archive).hexdigest()):
                await manager.install()
                self.assertEqual(manager.status()["source"],"managed")
                self.assertEqual(manager.state,"ready")
                self.assertTrue(manager.status()["ffprobe"])
                (manager.managed / "ffprobe.exe").write_bytes(b"MZchanged")
                self.assertFalse(manager.status()["ffprobe"])
                self.assertEqual(sorted(p.name for p in manager.managed.iterdir()),
                                 ["ffmpeg.exe","ffprobe.exe","verified.sha256"])
            session.get.assert_called_once_with(dependencies.URL,allow_redirects=False)
            manual=root/"manual"
            manual.mkdir()
            for name in dependencies.TOOLS:
                (manual/(name + (".exe" if dependencies.os.name == "nt" else ""))).write_bytes(b"fixture-not-executed")
            config=cfg.snapshot()
            config["media"]["ffmpeg_directory"]=str(manual)
            cfg.save(config,cfg.revision())
            self.assertEqual(manager.directory(),str(manual))
            pin = hashlib.sha256(b"fixture-not-executed").hexdigest()
            with dependencies.use_converters(manager.directory()), patch.dict(dependencies.os.environ, {
                    "FIYU_FFPROBE_VERSION": "7.1", "FIYU_FFPROBE_SHA256": pin}), patch(
                    "subprocess.run", return_value=Mock(stdout="ffprobe version 7.1")):
                suffix = ".exe" if dependencies.os.name == "nt" else ""
                self.assertEqual(dependencies.tool_path("ffprobe"), str(manual / ("ffprobe" + suffix)))
            self.assertIsNone(dependencies.tool_path("arbitrary"))
            with self.assertRaises(ConfigError):
                validate({"media":{"ffmpeg_directory":"https://untrusted.invalid/"}})

    async def test_wrong_archive_digest_never_installs(self):
        with TemporaryDirectory() as folder:
            root=Path(folder)
            manager=dependencies.DependencyManager(root,ConfigStore(root),Mock())
            session=FakeSession(FakeResponse([b"not pinned"]))
            with patch.object(dependencies.aiohttp,"ClientSession",return_value=session):
                await manager.install()
            self.assertEqual(manager.state,"failed")
            self.assertIn("SHA-256",manager.message)
            self.assertFalse(manager.managed.exists())
