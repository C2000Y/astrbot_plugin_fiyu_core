"""v0.3.8 regression tests, no paid APIs or live adapters."""
from __future__ import annotations
import asyncio
import hashlib
import json
import struct
import zlib
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, Mock, patch

from astrbot_plugin_fiyu_core.core.config import defaults, validate
from astrbot_plugin_fiyu_core.core.dota_public import PublicSamples, PUBLIC_MATCHES
from astrbot_plugin_fiyu_core.core.dota_matches import normalize_match
from astrbot_plugin_fiyu_core.core.opendota_quota import OpenDotaQuota, QuotaExceeded
from astrbot_plugin_fiyu_core.core.presets import PresetStore
from astrbot_plugin_fiyu_core.core.session_config import effective_config
from astrbot_plugin_fiyu_core.core.stickers import StickerLibrary, extract_choice, score_response
from astrbot_plugin_fiyu_core.core.usage_view import today_models, today_media
from astrbot_plugin_fiyu_core.core.util import now, day_key, atomic_json
from astrbot_plugin_fiyu_core.core.vision import RecentImage
from astrbot_plugin_fiyu_core.core.engine import SessionState
import test_core as fixtures
from test_core import metadata, event, add_message


def png(color):
    def chunk(name,data):
        body=name+data
        return struct.pack(">I",len(data))+body+struct.pack(">I",zlib.crc32(body)&0xffffffff)
    return b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",struct.pack(">IIBBBBB",1,1,8,2,0,0,0))+chunk(
        b"IDAT",zlib.compress(bytes([0,*color])))+chunk(b"IEND",b"")


def rating(score=80,suitable=True):
    return dict(score=score,suitable=suitable,label="笑哭",tags=["笑","哈哈","接梗"],reason="合适的聊天反应")


def sticker_config():
    c=defaults()
    c["access"].update(mode="active",allowed_groups=["g1","g2"])
    c["stickers"].update(allowed_groups=["g1","g2"],send_groups=["g1","g2"],collect_enabled=True,send_enabled=True)
    return c


class StickerLibraryTests(TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.lib=StickerLibrary(self.root)
        self.c=sticker_config();self.c["stickers"]["max_count"]=2
        self.meta=metadata()
        self.images=[png((i,20,30)) for i in range(1,8)]

    def add(self,i,score=80,**kwargs):
        return self.lib.admit(self.meta,self.images[i],rating(score),self.c,**kwargs)

    def test_threshold_strict_replacement_lock_and_restart(self):
        self.assertEqual(self.add(0,60)["state"],"rejected")
        first=self.add(1,80)["id"];second=self.add(2,90)["id"]
        self.assertEqual(self.add(1,100)["state"],"duplicate")
        self.assertEqual(self.add(3,80)["state"],"capacity")
        self.lib.change(first,"lock")
        self.assertEqual(self.add(4,85)["state"],"capacity")
        newer=self.add(5,95)
        self.assertEqual(newer["state"],"replaced")
        self.assertIsNone(self.lib.get(second))
        restarted=StickerLibrary(self.root)
        self.assertTrue(restarted.get(first)["locked"])
        self.assertEqual(restarted.status(self.c)["count"],2)
        self.assertEqual(len(list(restarted.directory.glob("*.png"))),2)
        self.assertTrue(restarted.preview(newer["id"]).startswith("data:image/png"))

    def test_scope_dedup_delete_block_and_capacity_shrink(self):
        a=self.add(1)["id"]
        b=self.lib.admit(metadata("g2"),self.images[1],rating(90),self.c)["id"]
        self.assertEqual(self.lib.status(self.c)["bytes"],len(self.images[1]))
        self.lib.change(a,"delete",blocked=True)
        self.assertIsNotNone(self.lib.get(b))
        self.assertEqual(self.lib.evaluation(self.meta["scope"],hashlib.sha256(self.images[1]).hexdigest()),"blocked")
        self.assertEqual(self.add(1,99)["state"],"blocked")
        self.lib.change(b,"lock")
        c=self.lib.admit(self.meta,self.images[2],rating(90),self.c)["id"]
        self.lib.change(c,"lock")
        self.c["stickers"]["max_count"]=1;self.lib.cleanup(self.c)
        self.assertTrue(self.lib.status(self.c)["over_cap"])
        self.assertEqual(self.lib.status(self.c)["count"],2)

    def test_write_failure_keeps_previous_collection(self):
        a=self.add(0,80)["id"];b=self.add(1,81)["id"]
        with patch("astrbot_plugin_fiyu_core.core.stickers.os.replace",side_effect=OSError):
            with self.assertRaises(OSError):self.add(2,99)
        self.assertIsNotNone(self.lib.get(a));self.assertIsNotNone(self.lib.get(b))
        self.assertEqual(self.lib.status(self.c)["count"],2)

    def test_persistent_send_guards_and_revocation(self):
        a=self.add(0,90)["id"]
        self.assertIsNone(self.lib.reserve_send(metadata("g2"),self.c,a,True))
        sid,_,_=self.lib.reserve_send(self.meta,self.c,a,True)
        self.lib.finish_send(sid,"submitted")
        restarted=StickerLibrary(self.root)
        self.assertIsNone(restarted.reserve_send(self.meta,self.c,a,True))
        self.assertIsNotNone(restarted.reserve_send(self.meta,self.c,a,False))
        again=StickerLibrary(self.root)
        self.assertEqual(again.history()[0]["state"],"unknown")
        self.c["stickers"]["allowed_groups"]=[]
        self.assertIsNone(again.reserve_send(self.meta,self.c,a,False))

    def test_model_marker_is_suffix_and_offered_only(self):
        a=self.add(0)["id"];marker="[[FIYU_STICKER:"+a+"]]"
        self.assertEqual(extract_choice("哈哈\n"+marker,[a]),("哈哈",a))
        self.assertEqual(extract_choice("哈哈\n"+marker,[]),("哈哈",None))
        self.assertEqual(extract_choice(marker,[a]),("",None))
        self.assertEqual(extract_choice(marker+"哈哈",[a]),("哈哈",None))
        self.assertEqual(extract_choice("哈哈"+marker+marker,[a]),("哈哈",None))
        with self.assertRaises(ValueError):score_response('{"score":99}')


class Engine038Tests(IsolatedAsyncioTestCase):
    asyncSetUp=fixtures.EngineTests.asyncSetUp
    asyncTearDown=fixtures.EngineTests.asyncTearDown
    update=fixtures.EngineTests.update
    idle=fixtures.EngineTests.idle

    async def test_attention_cooldown_skips_sampling_but_direct_works(self):
        self.host.responses.append("你好")
        await self.engine.on_event(event("1","肥鱼你好",direct=True));await self.idle()
        m=metadata();state=self.engine.states[m["scope"]]
        state.attention_until=now()-5
        before=len(self.host.calls)
        await self.engine.on_event(event("2","今晚来打几把",uid="bob"));await self.idle()
        self.assertEqual(len(self.host.calls),before)
        self.assertTrue(any(r["text"]=="今晚来打几把" for r in self.engine.store.context(m["scope"],50)))
        self.assertGreater(self.engine._attention_cooldown(state,self.engine.config.snapshot()),0)
        self.assertEqual(self.engine._attention_cooldown(SessionState(),self.engine.config.snapshot()),0)
        self.host.responses.append("好呀")
        await self.engine.on_event(event("3","肥鱼你好",direct=True));await self.idle()
        self.assertEqual(len(self.host.calls),before+1)
        self.assertGreater(state.attention_until,now())
        state.attention_until=now()-21
        self.host.responses.append('{"reply":false,"confidence":0.95}')
        await self.engine.on_event(event("4","我又来了",uid="bob"));await self.idle()
        self.assertEqual(len(self.host.calls),before+2)
        cfg=self.engine.config.snapshot();cfg["decision"]["attention_cooldown_seconds"]=0
        state.attention_until=now()-1
        self.assertEqual(self.engine._attention_cooldown(state,cfg),0)

    async def test_sticker_collection_dedup_budget_archive_independent(self):
        self.update("stickers",collect_enabled=True,allowed_groups=["g1"],daily_evaluations=1)
        self.update("models",vision_provider="vision")
        m=metadata();row=add_message(self.engine.store,m,"alice","哈哈","p")
        path=Path(self.tmp.name)/"staged.png";path.write_bytes(png((5,6,7)))
        pic=RecentImage(row["seq"],"alice",row["ts"],str(path),"alice")
        self.host.image_file=AsyncMock(return_value=str(path))
        await self.engine.history.capture_image(self.host,m["scope"],pic,self.engine.config.snapshot())
        path.unlink()
        self.host.responses.append(json.dumps(dict(rating(90),purpose="reaction",
            dimensions={"reaction":28,"reuse":28,"humor":18,"clarity":8,"preference":8},
            scenarios=["朋友说了个笑话后用笑哭的反应回复"])))
        await self.engine.stickers.collect_one(m,pic,{"system":"喜欢可爱"})
        await self.engine.stickers.collect_one(m,pic,{"system":"喜欢可爱"})
        self.assertEqual(len(self.host.calls),1)
        self.assertEqual(self.engine.store.usage_today(day_key())["modules"]["sticker_collect"],1)
        lib=self.engine.stickers.library
        item=lib.page(self.engine.config.snapshot())["items"][0]
        small=self.engine.config.snapshot();small["persona"]["history_cache_mb"]=0
        self.engine.history.cleanup(small)
        self.assertTrue(lib.blob(item).is_file())
        p=Path(self.tmp.name)/"new.png";p.write_bytes(png((9,6,7)))
        self.host.image_file=AsyncMock(return_value=str(p))
        new=RecentImage(row["seq"]+1,"alice",now(),str(p),"alice")
        from astrbot_plugin_fiyu_core.core.telemetry import BudgetExceeded
        with self.assertRaises(BudgetExceeded):
            await self.engine.stickers.collect_one(m,new,{"system":"喜欢可爱"})
        self.assertEqual(len(self.host.calls),1)

    async def test_sticker_attached_only_after_normal_reply_and_never_for_technical(self):
        cfg=self.engine.config.snapshot()
        cfg["stickers"].update(allowed_groups=["g1"],send_groups=["g1"],send_enabled=True)
        self.engine.config.save(cfg,self.engine.config.revision())
        m=metadata()
        ident=self.engine.stickers.library.admit(m,png((10,20,30)),rating(),cfg)["id"]
        self.host.media_supported=lambda *_:True
        self.host.send_media=AsyncMock(return_value=True)
        def response(prompt,system,kwargs):
            payload=json.loads(prompt)
            self.assertEqual(payload["sticker_candidates"][0]["id"],ident)
            return "哈哈，这也太搞笑了\n[[FIYU_STICKER:"+ident+"]]"
        self.host.responses.append(response)
        await self.engine.on_event(event("s1","肥鱼哈哈笑死了",direct=True));await self.idle()
        self.assertEqual(self.host.send_media.await_count,1)
        self.assertNotIn("FIYU_STICKER",self.host.sent[0][1])
        def tech(prompt,system,kwargs):
            self.assertNotIn("sticker_candidates",json.loads(prompt))
            return "先检查代码"
        self.host.responses.append(tech)
        await self.engine.on_event(event("s2","肥鱼这个代码报错怎么配置",direct=True));await self.idle()
        self.assertEqual(self.host.send_media.await_count,1)

    async def test_explicit_sticker_request_does_not_offer_paid_generation(self):
        self.host.media_supported=lambda *_:True
        self.engine.media_actions.ready=lambda *_:True
        cfg=self.engine.config.snapshot()
        cfg["stickers"].update(allowed_groups=["g1"],send_groups=["g1"],send_enabled=False)
        self.engine.config.save(cfg,self.engine.config.revision())
        def response(prompt,system,kwargs):
            data=json.loads(prompt)
            self.assertIn("sticker_notice",data)
            names={x["name"] for x in kwargs.get("tools",[]) or []}
            self.assertFalse(names&{"plan_media","generate_image","edit_image"})
            return "暂时没有合适的表情包。"
        self.host.responses.append(response)
        await self.engine.on_event(event("sticker-ask","肥鱼，来个表情包",direct=True));await self.idle()
        self.assertEqual(self.host.sent[-1][1],"暂时没有合适的表情包。")


class PublicRankedTests(IsolatedAsyncioTestCase):
    def make(self,mid,*,mode=22,lobby=7,parsed=True,age=6000):
        return {"match_id":mid,"start_time":int(now())-age,"radiant_win":True,"patch":61,
                "avg_rank_tier":75,"game_mode":mode,"lobby_type":lobby,"duration":1800,
                "players":[{"hero_id":i+1,"player_slot":i if i<5 else i+123,
                    "lane_role":2 if parsed else None,"purchase_log":[{"time":10,"key":"blink"}] if parsed else None} for i in range(10)]}

    async def test_filter_retry_restarts_and_real_request_budget(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp);cfg=defaults()["dota"];cfg["sample_hourly_matches"]=2
            turbo=self.make(10,mode=23,lobby=0);ranked=self.make(20,parsed=False);recent=self.make(30,age=1850)
            listing=[{k:v for k,v in row.items() if k!="players"} for row in (turbo,ranked,recent)]
            quota=OpenDotaQuota(root);requests=[]
            async def fetch(url,c):
                quota.reserve(c,url);requests.append(url)
                if url.startswith(PUBLIC_MATCHES):return listing
                mid=int(url.rsplit("/",1)[1])
                return self.make(mid,parsed=(requests.count(url)>1))
            sampling=PublicSamples(root,fetch,Mock())
            first=await sampling.collect(cfg)
            self.assertEqual(first["last_requests"],2)
            self.assertEqual(first["mode_excluded_count"],1)
            self.assertEqual(first["count"],1)
            self.assertEqual(first["parsed_lane_matches"],0)
            self.assertFalse(any(x.endswith("/10") for x in requests))
            second=PublicSamples(root,fetch,Mock())
            self.assertEqual((await second.collect(cfg))["state"],"本小时已采样")
            second.data["checked_at"]=now()-3601
            for c in second.data["candidates"].values():c["next_at"]=now()-1
            # Simulated next hour also expires the persistent quota reservations.
            import sqlite3
            from contextlib import closing
            with closing(sqlite3.connect(quota.path)) as db, db:
                db.execute("UPDATE requests SET ts=ts-3601")
            result=await second.collect(cfg)
            self.assertEqual(result["valid_count"],1)
            self.assertEqual(result["parsed_lane_matches"],1)
            self.assertEqual(result["last_requests"],3)
            self.assertEqual(len({m["match_id"] for m in second.data["matches"]}),2)

    async def test_old_unknown_mode_revalidated_and_turbo_excluded(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp);cfg=defaults()["dota"]
            old=normalize_match(self.make(11),11)
            for key in ("game_mode","lobby_type"):old.pop(key)
            atomic_json(root/"public-samples.json",{"matches":[old],"attempted":[11],"checked_at":0})
            async def fetch(url,c):
                return [] if url.startswith(PUBLIC_MATCHES) else self.make(11,mode=23,lobby=0)
            sampling=PublicSamples(root,fetch,Mock())
            self.assertEqual(sampling.status(cfg)["count"],0)
            result=await sampling.collect(cfg)
            self.assertEqual(result["count"],0)
            self.assertEqual(result["excluded_count"],1)
            self.assertEqual(len(sampling.data["matches"]),1)

    async def test_quota_pause_does_not_consume_attempt_then_expiry_is_bounded(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp);cfg=defaults()["dota"];cfg["sample_max_attempts"]=1
            detail=self.make(22,parsed=False);paused=True
            async def fetch(url,c):
                if url.startswith(PUBLIC_MATCHES):
                    return [{k:v for k,v in detail.items() if k!="players"}]
                if paused:raise QuotaExceeded("local quota",now()+60)
                return detail
            s=PublicSamples(root,fetch,Mock())
            await s.collect(cfg)
            self.assertEqual(s.data["candidates"]["22"]["attempts"],0)
            s.data["checked_at"]=now()-3601;s.data["candidates"]["22"]["next_at"]=now()-1
            paused=False
            await s.collect(cfg)
            self.assertEqual(s.data["candidates"]["22"]["state"],"expired")
            s.data["checked_at"]=now()-3601;s.data["candidates"]["22"]["next_at"]=now()-1
            await s.collect(cfg)
            self.assertEqual(s.data["candidates"]["22"]["attempts"],1)


class PresetAndUsageTests(TestCase):
    def test_preset_persistence_scope_filter_copy_and_revision(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp);p=PresetStore(root);c=defaults();scope=metadata()["scope"]
            c["access"]["allowed_groups"]=["secret-group"]
            c["decision"]["ordinary_check_probability"]=.12
            c["sessions"]["overrides"][scope]={"decision":{"ordinary_check_probability":.77}}
            first=p.action(dict(action="save",revision=p.revision(),name="周末",draft=c,modules=["decision","models"],scope=""))
            item=first["items"][0]
            self.assertNotIn("access",item["values"])
            self.assertEqual(item["values"]["decision"]["ordinary_check_probability"],.12)
            second=p.action(dict(action="save",revision=p.revision(),name="测试群",draft=c,modules=["decision","reply"],scope=scope))
            self.assertEqual(second["items"][1]["values"]["decision"]["ordinary_check_probability"],.77)
            restarted=PresetStore(root)
            self.assertEqual(len(restarted.info()["items"]),2)
            self.assertEqual(restarted.revision(),p.revision())
            with self.assertRaises(ValueError):p.action(dict(action="delete",id=item["id"],revision="old"))
            p.action(dict(action="copy",id="quiet",name="安静副本",revision=p.revision()))
            p.action(dict(action="rename",id=item["id"],name="周六",revision=p.revision()))
            p.action(dict(action="delete",id=item["id"],revision=p.revision()))
            self.assertEqual(c["decision"]["ordinary_check_probability"],.12)

    def test_today_rows_keep_old_provider_and_zero_for_new(self):
        cfg=defaults();cfg["access"]["mode"]="active";cfg["models"]["chat_provider"]="new"
        raw=[dict(day=day_key(),module="reply",provider="old",calls=1,failures=0,input_other=10,input_cached=20,output=5,estimated=0)]
        rows=today_models(cfg,raw,day_key())
        self.assertEqual(sum(x["input_other"]+x["input_cached"]+x["output"] for x in rows),35)
        self.assertTrue(any(r["module"]=="reply" and r["provider"]=="new" and r["calls"]==0 for r in rows))
        self.assertTrue(any(r["module"]=="vision" and r["route_state"]=="未配置" for r in rows))
        self.assertTrue(any(r["provider"]=="old" and "曾用" in r["route_state"] for r in rows))
        self.assertFalse(today_media(cfg,[],day_key()))
