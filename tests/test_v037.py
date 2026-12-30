"""v0.3.7 offline behavior, permissions, restart and accounting regressions."""
from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, Mock

from astrbot_plugin_fiyu_core.core.chat_history import ChatHistory
from astrbot_plugin_fiyu_core.core.config import defaults, validate
from astrbot_plugin_fiyu_core.core.cognition import CognitionService, parse_card_response
from astrbot_plugin_fiyu_core.core.dota import AliasIndex
from astrbot_plugin_fiyu_core.core.dota_public import PublicSamples, PUBLIC_MATCHES
from astrbot_plugin_fiyu_core.core.opendota_quota import OpenDotaQuota, QuotaExceeded, request_scope
from astrbot_plugin_fiyu_core.core.store import Store
from astrbot_plugin_fiyu_core.core.util import now
from astrbot_plugin_fiyu_core.core.vision import RecentImage
import test_core as corefixtures
from test_core import add_message, event, metadata
from test_v030_media import PNG
from test_v035 import private_meta, ingest, remember


class AttentionTests(IsolatedAsyncioTestCase):
    asyncSetUp=corefixtures.EngineTests.asyncSetUp
    asyncTearDown=corefixtures.EngineTests.asyncTearDown
    idle=corefixtures.EngineTests.idle
    update=corefixtures.EngineTests.update

    async def test_other_speakers_merge_into_one_judgment_without_polling(self):
        self.update("decision",ordinary_check_probability=0,attention_merge_seconds=.12)
        self.host.responses.append("你好")
        await self.engine.on_event(event("hello","肥鱼你好",direct=True))
        await self.idle()
        expiry=self.engine.states[metadata()["scope"]].attention_until
        def judge(prompt,system,kwargs):
            data=json.loads(prompt)
            self.assertEqual(data["participation"],"whole_group_attention")
            self.assertEqual(len(data["new_ids"]),2)
            self.assertTrue(any(m["text"]=="今晚打几把" for m in data["chat"]))
            return '{"reply":false,"confidence":0.99}'
        self.host.responses.append(judge)
        await self.engine.on_event(event("other1","今晚打几把",uid="bob"))
        await asyncio.sleep(.03)
        await self.engine.on_event(event("other2","我八点来",uid="carol"))
        await self.idle()
        self.assertEqual(len(self.host.calls),2)
        self.assertEqual(len(self.host.sent),1)
        self.assertEqual(self.engine.states[metadata()["scope"]].attention_until,expiry)
        await asyncio.sleep(.15)
        self.assertEqual(len(self.host.calls),2)
        usage=self.engine.store.decision_usage()["attention"]
        self.assertEqual((usage["calls"],usage["input_cached"]),(1,20))
        self.assertEqual(Store(self.engine.store.path).decision_usage(),self.engine.store.decision_usage())

    async def test_passive_reply_never_renews_and_density_still_applies(self):
        self.update("decision",ordinary_check_probability=0,unsolicited_gap_seconds=20)
        self.host.responses.append("你好")
        await self.engine.on_event(event("hello","肥鱼你好",direct=True))
        await self.idle()
        state=self.engine.states[metadata()["scope"]]
        expiry=state.attention_until
        state.last_reply=now()-21
        self.host.responses.extend([
            lambda p,s,k:json.dumps({"reply":True,"confidence":1,"target":json.loads(p)["new_ids"][-1]}),
            "八点可以啊"])
        await self.engine.on_event(event("other","晚上八点玩吗",uid="bob"))
        await self.idle()
        self.assertEqual(len(self.host.sent),2)
        self.assertEqual(state.attention_until,expiry)
        self.assertEqual(len(state.unsolicited),1)
        await self.engine.on_event(event("again","好，那八点开",uid="carol"))
        await self.idle()
        self.assertEqual(len(self.host.sent),2)
        self.assertEqual(self.engine.store.decision_usage()["attention"]["replies"],1)

    async def test_expired_window_returns_to_sampling(self):
        self.update("decision",ordinary_check_probability=0)
        self.host.responses.append("你好")
        await self.engine.on_event(event("hello","肥鱼你好",direct=True))
        await self.idle()
        self.engine.states[metadata()["scope"]].attention_until=now()-1
        await self.engine.on_event(event("later","晚点再来",uid="alice"))
        await self.idle()
        self.assertEqual(len(self.host.calls),1)

    async def test_image_opt_out_preserves_textual_request(self):
        self.update("models",vision_provider="vision")
        def answer(prompt,system,kwargs):
            self.assertEqual(json.loads(prompt)["image_descriptions"],[])
            self.assertNotIn("inspect_image",{s["name"] for s in kwargs.get("tools",[])})
            return "可以先按你喜欢的节奏推荐。"
        self.host.responses.append(answer)
        await self.engine.on_event(event("no-image","肥鱼，图片内容无关，推荐一些中单",direct=True))
        await self.idle()
        self.assertEqual([c["provider"] for c in self.host.calls],["chat"])

    async def test_historical_inspection_after_state_eviction_and_block(self):
        self.update("models",vision_provider="vision")
        meta=metadata()
        row=add_message(self.engine.store,meta,"alice","截图","old",ts=now()-3*3600)
        path=Path(self.tmp.name)/"archive.png"
        path.write_bytes(PNG)
        item=RecentImage(row["seq"],"alice",row["ts"],str(path),"alice")
        async def local_file(component):
            return component if isinstance(component,str) else await component.convert_to_file_path()
        self.host.image_file=local_file
        await self.engine.history.capture_image(self.host,meta["scope"],item,self.engine.config.snapshot())
        path.unlink()
        self.engine.states.clear()
        self.host.responses.append('{"captions":["一张蓝色测试截图"]}')
        result=await self.engine._inspect_images(meta,self.engine.config.snapshot(),[item.asset_id])
        self.assertEqual(result["images"][0]["description"],"一张蓝色测试截图")
        with self.engine.store.connection() as db:
            db.execute("UPDATE people SET blocked=1 WHERE scope=?",(meta["scope"],))
        self.assertEqual((await self.engine._inspect_images(meta,self.engine.config.snapshot(),[item.asset_id]))["images"],[])
        self.assertEqual(len(self.host.calls),1)

    async def test_manual_profile_button_works_when_automatic_disabled(self):
        self.engine.cognition.organize_once=AsyncMock(return_value={"processed":0})
        self.assertFalse(self.engine.config.snapshot()["memory"]["profile_auto_enabled"])
        self.assertTrue(self.engine.start_action("profile_organize"))
        await asyncio.gather(*list(self.engine.tasks))
        self.assertTrue(self.engine.cognition.organize_once.await_args.kwargs["force"])

    async def test_private_memory_continues_while_experimental_learning_paused(self):
        meta=private_meta()
        row=add_message(self.engine.store,meta,"alice","我喜欢蓝鲸","private-fact",name="小蓝")
        self.assertFalse(self.engine.config.snapshot()["habits"]["enabled"])
        self.assertNotIn("pause_experimental_learning",self.engine.config.snapshot()["memory"])
        def extract(prompt,system,kwargs):
            self.assertNotIn("额外输出 habits",system)
            return json.dumps({"memories":[{"subject":row["ref"],"kind":"profile","key":"whale_interest",
                "title":"喜欢蓝鲸","full":"小蓝喜欢蓝鲸","gist":"喜欢蓝鲸","trace":"蓝鲸爱好",
                "confidence":.98,"importance":70,"source_ids":[row["seq"]]}]})
        self.host.responses.append(extract)
        self.assertTrue(await self.engine.memory.learn_once(self.engine.config.snapshot(),scope=meta["scope"],force=True))
        self.assertEqual(len(self.engine.store.list_memories(meta["scope"])),1)


class HistoryTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store=Store(Path(self.tmp.name)/"fiyu.sqlite3")
        self.history=ChatHistory(self.store)
        self.cfg=defaults()
        self.meta=metadata()

    async def test_image_survives_restart_and_remains_scope_bound(self):
        row=add_message(self.store,self.meta,"alice","今天的截图","pic",ts=now()-3*3600)
        path=Path(self.tmp.name)/"input.png"
        path.write_bytes(PNG)
        image=RecentImage(row["seq"],"alice",row["ts"],str(path),"alice")
        host=SimpleNamespace(image_file=AsyncMock(return_value=str(path)))
        await self.history.capture_image(host,self.meta["scope"],image,self.cfg)
        path.unlink()
        restarted=ChatHistory(Store(self.store.path))
        old=restarted.lookup(self.meta["scope"],image.asset_id,self.cfg)
        self.assertEqual(Path(old["file"]).read_bytes(),PNG)
        self.assertIsNone(restarted.lookup(metadata("g2")["scope"],image.asset_id,self.cfg))
        result=restarted.search(self.meta["scope"],self.cfg,query="截图")
        self.assertEqual(result["messages"][0]["assets"][0]["asset_id"],image.asset_id)
        self.assertEqual(host.image_file.await_count,1)

    async def test_dedup_byte_cap_placeholders_and_expiry(self):
        path=Path(self.tmp.name)/"input.png"
        path.write_bytes(PNG)
        host=SimpleNamespace(image_file=AsyncMock(return_value=str(path)))
        ids=[]
        for i in range(2):
            row=add_message(self.store,self.meta,"alice","[图片]",str(i))
            image=RecentImage(row["seq"],"alice",row["ts"],str(path),"alice")
            ids.append(image.asset_id)
            await self.history.capture_image(host,self.meta["scope"],image,self.cfg)
        self.assertEqual(len(list(self.history.directory.iterdir())),1)
        self.assertEqual(self.history.status(self.cfg)["bytes"],len(PNG))
        small={**self.cfg,"persona":{**self.cfg["persona"],"history_cache_mb":0}}
        self.history.cleanup(small)
        self.assertEqual(self.history.lookup(self.meta["scope"],ids[0],self.cfg)["status"],"evicted")
        self.assertEqual(list(self.history.directory.iterdir()),[])
        with self.store.connection() as db:
            db.execute("UPDATE messages SET ts=?",(now()-8*86400,))
        self.assertEqual(self.history.search(self.meta["scope"],self.cfg)["messages"],[])
        self.store.maintenance(self.cfg)
        self.assertIsNone(self.history.lookup(self.meta["scope"],ids[1],self.cfg))

    async def test_private_does_not_leak_and_blocked_sender_is_filtered(self):
        row=add_message(self.store,self.meta,"alice","群聊共享游戏计划","g")
        private=private_meta()
        add_message(self.store,private,"alice","私聊隐私测试","p")
        self.assertEqual(len(self.history.search(self.meta["scope"],self.cfg)["messages"]),1)
        self.assertEqual(self.history.search(self.meta["scope"],self.cfg,query="隐私")["messages"],[])
        with self.store.connection() as db:
            db.execute("UPDATE people SET blocked=1 WHERE scope=?",(self.meta["scope"],))
        self.assertEqual(self.history.search(self.meta["scope"],self.cfg)["messages"],[])

    async def test_pagination_and_message_expansion(self):
        ids=[add_message(self.store,self.meta,"alice",f"讨论 {i}",str(i))["seq"] for i in range(5)]
        one=self.history.search(self.meta["scope"],self.cfg,limit=2)
        two=self.history.search(self.meta["scope"],self.cfg,limit=2,before=one["next_before"])
        self.assertEqual([r["message"] for r in one["messages"]],ids[-2:])
        self.assertEqual([r["message"] for r in two["messages"]],ids[1:3])
        self.assertEqual(self.history.search(self.meta["scope"],self.cfg,message_id=ids[0])["messages"][0]["text"],"讨论 0")

    async def test_schema6_upgrade_has_verified_backup_and_keeps_messages(self):
        add_message(self.store,self.meta,"alice","升级前记录","before")
        with self.store.connection() as db:
            db.execute("DROP TABLE chat_assets")
            db.execute("PRAGMA user_version=6")
        upgraded=Store(self.store.path)
        self.assertEqual(upgraded.context(self.meta["scope"],10)[0]["text"],"升级前记录")
        backup=next(self.store.path.parent.glob("upgrade_backups/*/fiyu-before-v0.3.7.sqlite3"))
        with closing(sqlite3.connect(backup)) as db, db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0],6)
            self.assertEqual(db.execute("PRAGMA quick_check").fetchone()[0],"ok")

    async def test_long_transcript_pages_and_observation_types(self):
        row=add_message(self.store,self.meta,"alice","[语音]","audio")
        item=SimpleNamespace(asset_id=f"aud-{row['seq']}-1",message=row["seq"],sender="alice",timestamp=row["ts"])
        self.history.index(self.meta["scope"],item,"audio")
        original="转写测试文字"*600
        self.history.update(self.meta["scope"],item.asset_id,caption=original,status="understood",observation_type="transcript")
        one=self.history.search(self.meta["scope"],self.cfg,asset_id=item.asset_id)["messages"][0]["assets"][0]
        two=self.history.search(self.meta["scope"],self.cfg,asset_id=item.asset_id,text_offset=one["next_text_offset"])["messages"][0]["assets"][0]
        self.assertEqual(one["observation_type"],"transcript")
        self.assertEqual(one["observation"]+two["observation"],original[:1600])

    async def test_nickname_display_does_not_rewrite_memory_evidence(self):
        row=add_message(self.store,self.meta,"alice","我喜欢蓝鲸","name")
        with self.store.connection() as db:
            db.execute("UPDATE people SET display_name='小蓝' WHERE scope=?",(self.meta["scope"],))
        remember(self.store,row,"whale",row["ref"]+"喜欢蓝鲸")
        entry=self.store.list_memories(self.meta["scope"])[0]
        self.assertIn("小蓝喜欢蓝鲸",entry["display_text"])
        self.assertIn(row["ref"],entry["full_text"])


class QuotaTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.quota=OpenDotaQuota(self.root)
        self.cfg=defaults()["dota"]

    async def test_restart_and_query_budget_count_failures(self):
        self.cfg["api_hour_limit"]=2
        self.quota.reserve(self.cfg,"a")
        OpenDotaQuota(self.root).reserve(self.cfg,"b")
        with self.assertRaises(QuotaExceeded):
            OpenDotaQuota(self.root).reserve(self.cfg,"c")
        self.cfg["api_hour_limit"]=60
        with request_scope(1):
            self.quota.reserve(self.cfg,"d")
            with self.assertRaises(QuotaExceeded):
                self.quota.reserve(self.cfg,"e")

    async def test_429_day_remaining_overrides_short_retry_and_persists(self):
        self.quota.observe(429,{"X-Rate-Limit-Remaining-Day":"0","Retry-After":"1"})
        restarted=OpenDotaQuota(self.root)
        with self.assertRaises(QuotaExceeded) as ctx:
            restarted.reserve(self.cfg,"a")
        self.assertGreater(ctx.exception.retry_at,now()+1)
        self.assertEqual(restarted.status(self.cfg)["windows"]["hour"]["used"],0)

    async def test_coalescing_and_cache_cost_one_request(self):
        request=AsyncMock(side_effect=lambda:asyncio.sleep(.02,result={"x":1}))
        async def network():
            await asyncio.sleep(.02)
            return {"x":1}
        request=AsyncMock(side_effect=network)
        results=await asyncio.gather(*(self.quota.fetch("same",self.cfg,request) for _ in range(5)))
        self.assertEqual(results,[{"x":1}]*5)
        self.assertEqual(request.await_count,1)
        self.assertEqual(await self.quota.fetch("same",self.cfg,request),{"x":1})
        self.assertEqual(self.quota.status(self.cfg)["windows"]["hour"]["used"],1)

    async def test_foreground_capacity_remains_after_background_cap(self):
        with request_scope(50,background=True):
            for i in range(12):
                self.quota.reserve(self.cfg,str(i))
            with self.assertRaises(QuotaExceeded):
                self.quota.reserve(self.cfg,"background")
        with request_scope(5):
            self.quota.reserve(self.cfg,"foreground")
        self.assertEqual(self.quota.status(self.cfg)["windows"]["hour"]["used"],13)


class CognitionAndMemoryTests(IsolatedAsyncioTestCase):
    async def test_stale_card_not_fed_back_and_valid_lineage_retained(self):
        sources=[{"id":2,"revision":1,"uid":"a","title":"新事实","gist":"喜欢蓝鲸","umo":"x","scope":"s"}]
        store=SimpleNamespace(call=AsyncMock(return_value=sources))
        gateway=SimpleNamespace(generate=AsyncMock(return_value=SimpleNamespace(completion_text=json.dumps(
            {"summary":"喜欢蓝鲸","first_impression":"新印象","cited_ids":[2]}))))
        service=CognitionService(store,gateway,None,Mock())
        old={"summary":"已经失效的内容","first_impression":"旧印象","source_ids":[{"id":1,"revision":1}]}
        result=await service.generate_card("g","fish",defaults(),existing=old)
        prompt=json.loads(gateway.generate.await_args.args[2])
        self.assertNotIn("current_card",prompt)
        self.assertEqual(result["first_impression"],"新印象")
        old["source_ids"]=[{"id":1,"revision":1}]
        refs=[{"id":1,"revision":1,"title":"旧依据"},*sources]
        result=parse_card_response('{"summary":"合并后的描述","cited_ids":[2]}',refs,existing=old)
        self.assertEqual({r["id"] for r in result["sources"]},{1,2})

    async def test_1440_supported_without_overwriting_existing_value(self):
        cfg=defaults()
        cfg["memory"]["flush_minutes"]=1440
        self.assertEqual(validate(cfg)["memory"]["flush_minutes"],1440)
        cfg["memory"]["flush_minutes"]=90
        self.assertEqual(validate(cfg)["memory"]["flush_minutes"],90)
        self.assertNotIn("pause_experimental_learning",cfg["memory"])


class PublicSampleTests(IsolatedAsyncioTestCase):
    async def test_sampling_limit_dedup_and_restart(self):
        with TemporaryDirectory() as temporary:
            cfg=defaults()["dota"]
            cfg["sample_hourly_matches"]=2
            listing=[{"match_id":i,"avg_rank_tier":75,"start_time":int(now())-6000,
                      "game_mode":22,"lobby_type":7,"duration":1800} for i in range(100,105)]
            def match(mid):
                return {"match_id":mid,"start_time":int(now())-6000,"radiant_win":True,"patch":60,
                    "game_mode":22,"lobby_type":7,"duration":1800,
                    "players":[{"hero_id":i+1,"player_slot":i if i<5 else i+123,"lane_role":2,
                                "purchase_log":[{"time":1000,"key":"blink"}]} for i in range(10)]}
            async def fetch(url,settings):
                return listing if url.startswith(PUBLIC_MATCHES+"?") else match(int(url.rsplit("/",1)[1]))
            request=AsyncMock(side_effect=fetch)
            samples=PublicSamples(Path(temporary),request,Mock())
            self.assertEqual((await samples.collect(cfg))["added"],2)
            self.assertEqual(request.await_count,3)
            restarted=PublicSamples(Path(temporary),request,Mock())
            self.assertEqual((await restarted.collect(cfg))["state"],"本小时已采样")
            self.assertEqual(request.await_count,3)
            restarted.data["checked_at"]=now()-3601
            self.assertEqual((await restarted.collect(cfg))["added"],2)
            self.assertEqual(len({m["match_id"] for m in restarted.data["matches"]}),4)

    async def test_unknown_patch_and_missing_lane_not_inferred(self):
        with TemporaryDirectory() as temporary:
            samples=PublicSamples(Path(temporary),None,Mock())
            def row(mid,patch,lane):
                return {"match_id":mid,"start_time":now(),"patch_id":patch,"avg_rank_tier":75,
                    "ranked_verified":True,"game_mode":22,"lobby_type":7,
                    "radiant_win":True,"lineup":[{"hero_id":i+1,"side":"radiant" if i<5 else "dire",
                    "lane_role":lane if i==0 else 1,
                    "purchases":[{"item_key":"blink","time_seconds":1000}]} for i in range(10)]}
            samples.data["matches"]=[row(1,60,2),row(2,None,2),row(3,59,2),row(4,60,None)]
            idx=AliasIndex([{"id":1,"name":"npc_dota_hero_antimage","name_loc":"敌法师"}],{})
            result=samples.query(defaults()["dota"],idx,min_games=1)
            self.assertEqual(result["patch_id"],60)
            self.assertEqual(result["rows"][0]["games"],1)
            self.assertEqual(result["missing_lane_players"],1)
            self.assertEqual(result["missing_lane_matches"],1)
            equipment=samples.query(defaults()["dota"],idx,items=True,hero_id=1,min_games=1)
            self.assertEqual(equipment["rows"][0]["games"],2)
            self.assertIn("不是完整出装",equipment["limitations"])
