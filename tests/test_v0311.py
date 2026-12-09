"""Offline WEB-01/02, STICKER-03, STYLE-02 gates. All replies are synthetic."""
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase

from astrbot_plugin_fiyu_core.core.config import ConfigError,ConfigStore,defaults,validate
from astrbot_plugin_fiyu_core.core.memory import normalize_styles,style_pattern_match
from astrbot_plugin_fiyu_core.core.stickers import StickerLibrary,score_response
from astrbot_plugin_fiyu_core.core.util import dump,now
from astrbot_plugin_fiyu_core.core.web import PublicResolver,WebFailure,WebLedger,actual_balance,custom_balance,fingerprint,provider_request
from astrbot_plugin_fiyu_core.core.web_config import ROUTES,limits_for
from astrbot_plugin_fiyu_core.core.web_content import (
    card_links,fit_web_payload,kind_for,links_from_text,normalize_read,normalize_search,public_url)
import test_core as fixtures
from test_core import event,metadata,tool_response
from test_v038 import png,sticker_config

VIDEO="https://www.bilibili.com/video/BV1AbCdEfGhJ/"
OPUS="https://www.bilibili.com/opus/1234567890123456789"
REDDIT="https://www.reddit.com/r/demo/comments/a123/topic/"
PUBLIC="https://example.com/articles/patch"
BODY_IMG="https://i0.hdslb.com/bfs/new_dyn/abcdefghijklmnop.jpg"
COVER="https://i0.hdslb.com/bfs/archive/abcdefghijklmnop.jpg"


def search_result(url=PUBLIC):
    return {"results":[{"url":url,"title":"Synthetic patch notes","snippet":"Public fixture statistics and context"}]}


def video_result():
    return {"code":0,"data":{"bvid":VIDEO.split("/")[-2],"title":"公开测试视频",
        "owner":{"name":"作者甲"},"pubdate":1796000000,"desc":"这是原创公开简介。",
        "duration":120,"pic":COVER,"stat":{"view":100,"like":8,"reply":4},"subtitle":{"list":[]}}}


def opus_result(text=None):
    text=text or "\n".join([
        "![]("+BODY_IMG+")","画了一张测试图","![](https://i0.hdslb.com/bfs/face/avatar.jpg)",
        "作者甲","2026年12月04日 17:37","[数字卡片](https://www.bilibili.com/h5/mall/card)",
        "评论 2","赞与转发","[![](https://i1.hdslb.com/bfs/face/other.jpg)](https://space.bilibili.com/123)",
        "这个画面很棒","![](https://i0.hdslb.com/bfs/new_dyn/commentabcdefgh.jpg)",
        "登录后查看 2 条评论","![](https://i0.hdslb.com/bfs/static/other.png)"])
    return {"success":True,"data":{"markdown":text,"metadata":{"title":"作者甲的动态 - 哔哩哔哩",
        "sourceURL":OPUS,"url":OPUS,"statusCode":200,"creditsUsed":1}}}


def model_style(pattern,meaning,ids,**extra):
    return {"kind":"slang","pattern":pattern,"meaning":meaning,
        "example":"模型可能虚构的例句","confidence":.98,"learning_value":.95,
        "evidence_kind":"group_specific","explicit_definition":False,"source_ids":ids,**extra}


def row(seq,text,ref="U1",bot=False):
    return {"seq":seq,"text":text,"ref":ref,"bot":bot}


class ConfigAndParsingTests(TestCase):
    def test_nested_config_migration_and_routes(self):
        old=defaults();del old["web"]
        c=validate(old)
        self.assertEqual(c["web"]["routes"],ROUTES)
        c["web"]["routes"]["search"]=["exa","tinyfish","baidu"]
        c["web"]["routes"]["read"]=[]
        self.assertEqual(validate(c)["web"]["routes"]["search"],["exa","tinyfish","baidu"])
        c["web"]["routes"]["read"]=["baidu"]
        with self.assertRaises(ConfigError):validate(c)
        c=defaults();c["web"]["providers"]["exa"]["api_key"]="not-allowed"
        with self.assertRaises(ConfigError):validate(c)
        c=defaults();c["web"]["providers"]["exa"]["quota_mode"]="manual"
        with self.assertRaises(ConfigError):validate(c)

    def test_public_url_canonicalize_and_reject_credentials(self):
        self.assertEqual(public_url(VIDEO.replace("/video/","/zh-Hans/video/")+"?spm_id_from=abc"),VIDEO)
        self.assertEqual(public_url(VIDEO.split("/")[-2]),VIDEO)
        self.assertEqual(public_url("https://t.bilibili.com/1234567890123456789"),OPUS)
        self.assertEqual(public_url("https://www.bilibili.com/read/cv12345"),"https://www.bilibili.com/read/cv12345")
        self.assertEqual(kind_for("https://b23.tv/abc123"),"bili_short")
        for url in ("http://127.0.0.1/test","http://[::1]/","http://service.internal/test",
                    "https://alice:pw@example.com/a","https://example.com:8080/a",
                    "https://example.com/x?access_token=hidden","https://api.bilibili.com/sensitive/path",
                    "file:///tmp/example","https://example.com/a%0aheader","https://example.com/login"):
            self.assertEqual(public_url(url),"",url)
        self.assertEqual(links_from_text("看看 "+VIDEO+"?utm_source=test"),[VIDEO])
        self.assertEqual(links_from_text(VIDEO+"?token=private"),[])

    def test_card_only_known_fields(self):
        share=type("Share",(),{})();share.url=VIDEO+"?share_source=copy"
        self.assertEqual(card_links(share),[VIDEO])
        card=type("Json",(),{})()
        card.data=json.dumps({"meta":{"news":{"jumpUrl":OPUS},"unrelated":{"url":PUBLIC}}})
        self.assertEqual(card_links(card),[OPUS])

    def test_provider_contracts(self):
        method,url,headers,params,body=provider_request("tinyfish","search","patch","dummy",5)
        self.assertEqual((method,url,params),("GET","https://api.search.tinyfish.ai",{"query":"patch"}))
        self.assertEqual(provider_request("firecrawl","read",VIDEO,"dummy")[4],
                         {"url":VIDEO.replace("/video/","/zh-Hans/video/"),"formats":["markdown"],"onlyMainContent":True,"maxAge":0})
        self.assertEqual(provider_request("baidu","search","patch","dummy")[4]["resource_type_filter"],[{"type":"web","top_k":6}])
        self.assertEqual(provider_request("exa","read",PUBLIC,"dummy")[4],{"urls":[PUBLIC],"text":True})
        self.assertEqual(provider_request("tavily","quota","","dummy")[1],"https://api.tavily.com/usage")
        with self.assertRaises(WebFailure):provider_request("baidu","read",PUBLIC,"dummy")
        with self.assertRaises(WebFailure):provider_request("tinyfish","read","http://127.0.0.1/","dummy")

    def test_five_search_adapters_and_dedupe(self):
        base={"url":PUBLIC,"title":"测试","snippet":"有效的公开摘要"}
        tiny={"results":[base,{**base,"url":PUBLIC+"?utm_source=copy"}]}
        tavily={"results":[{**base,"content":"有效内容"}]}
        exa={"results":[{"url":PUBLIC,"title":"测试","highlights":["高亮内容"]}]}
        fire={"success":True,"data":{"web":[{**base,"description":"描述"}]}}
        baidu={"references":[base]}
        for name,payload in (("tinyfish",tiny),("tavily",tavily),("exa",exa),("firecrawl",fire),("baidu",baidu)):
            result=normalize_search(name,payload,6)
            self.assertEqual(len(result),1,name)
            self.assertEqual(result[0]["url"],PUBLIC)
            self.assertEqual(normalize_search(name,payload,6,reddit=True),[])

    def test_native_video_no_fake_playback_or_comments(self):
        page=normalize_read("bilibili",video_result(),VIDEO,6500,10)
        self.assertEqual(page["statistics"]["view"],100)
        self.assertEqual(page["duration_seconds"],120)
        self.assertEqual(page["images"][0]["role"],"cover")
        self.assertFalse(page["media_seen"])
        self.assertEqual(page["comments"],[])
        self.assertFalse(normalize_read("bilibili",{"code":-352},VIDEO,6500,10))

    def test_firecrawl_video_description_comments(self):
        md="\n".join(["# 测试视频","切换语言登录","推荐其他视频","稍后再看","真实视频简介。",
            "[标签](https://search.bilibili.com/all?from_source=video_tag)",
            "[![](https://i0.hdslb.com/bfs/face/123.jpg)](https://space.bilibili.com/123)",
            "_置顶_","作者提供了具体攻略。","![](https://i0.hdslb.com/bfs/face/456.jpg)",
            "评论者指出另一个方案。","登录后查看 10 条评论","推荐不相关视频"])
        p={"success":True,"data":{"markdown":md,"metadata":{"title":"测试视频","author":"作者",
            "sourceURL":VIDEO,"url":VIDEO.replace("/video/","/zh-Hans/video/"),"statusCode":200}}}
        page=normalize_read("firecrawl",p,VIDEO,6500,10)
        self.assertEqual(page["body"],"真实视频简介。")
        self.assertEqual(page["pinned_comment"],"作者提供了具体攻略。")
        self.assertEqual(page["comments"][0]["text"],"评论者指出另一个方案。")
        self.assertNotIn("推荐不相关视频",dump(page))
        p["data"]["metadata"]["url"]=VIDEO.replace("/video/","/en/video/")
        self.assertEqual(normalize_read("firecrawl",p,VIDEO,6500,10),{})

    def test_opus_excludes_nonbody_images(self):
        page=normalize_read("firecrawl",opus_result(),OPUS,6500,10)
        self.assertEqual(page["body"],"画了一张测试图")
        self.assertEqual(page["author"],"作者甲")
        self.assertEqual([i["url"] for i in page["images"]],[BODY_IMG])
        self.assertEqual(page["comments"][0]["text"],"这个画面很棒")
        self.assertNotIn("commentabcdefgh",dump(page))

    def test_reddit_ads_and_temporary_parameters(self):
        md="\n".join(["r/demo","2d ago","u/poster","# 主题","Discussion","真实正文。","Advertiser","•","Ad",
            "宣传广告文案","Learn More","advertiser.example.com","# Comments Section","alice","2d ago",
            "这是评论","Some Brand","•","Ad","另外的广告","Sign Up","brand.example.com","bob","1d ago","第二条意见"])
        d={"results":[{"url":REDDIT,"final_url":REDDIT+"?token=upstream-temporary","title":"主题","text":md}]}
        page=normalize_read("tinyfish",d,REDDIT,6500,10)
        self.assertEqual(page["url"],REDDIT)
        self.assertEqual(len(page["comments"]),2)
        self.assertNotIn("广告",dump(page))
        self.assertNotIn("upstream-temporary",dump(page))
        self.assertFalse(page["comments_complete"])

    def test_fit_result_preserves_source(self):
        d={"status":"ok","results":[{"url":PUBLIC,"title":"测试","snippet":"资料"*3000}]}
        fitted=fit_web_payload(d,500)
        self.assertLessEqual(len(dump(fitted)),500)
        self.assertEqual(fitted["results"][0]["url"],PUBLIC)
        self.assertTrue(fitted["truncated"])


class LedgerTests(TestCase):
    def test_manual_counts_persist_and_unsent_reservation_is_released(self):
        with TemporaryDirectory() as folder:
            root=Path(folder)
            p=defaults()["web"]["providers"]["exa"]
            p.update(quota_mode="manual",manual_total=30,manual_remaining=12)
            ledger=WebLedger(root)
            ident,reason=ledger.reserve("exa","account",p,"search",60)
            self.assertEqual(reason,"")
            ledger.finish(ident,"success",800)
            ledger=WebLedger(root)
            status=ledger.status("exa","account",p,"search",60)
            self.assertEqual((status["connection"],status["quota"]["remaining"]),("connected",11))
            ident,_=ledger.reserve("exa","account",p,"read",60)
            ledger.cancel_reservation(ident)
            self.assertEqual(ledger.status("exa","account",p,"search",60)["quota"]["remaining"],11)

    def test_provider_local_save_and_custom_quota_validation(self):
        with TemporaryDirectory() as folder:
            store=ConfigStore(Path(folder))
            before=store.snapshot()
            revision=store.revision()
            data={"quota_mode":"auto","quota_url":"https://api.exa.ai/usage",
                  "quota_total_path":"data.total","quota_used_path":"data.used","search_type":"lite"}
            result=store.save_web_provider("exa",data,revision)
            self.assertEqual(custom_balance(result["provider"],{"data":{"total":100,"used":3}})["remaining"],97)
            self.assertEqual(provider_request("exa","search:lite","patch","dummy")[4]["type"],"lite")
            self.assertEqual(store.snapshot()["web"]["providers"]["tinyfish"],before["web"]["providers"]["tinyfish"])
            self.assertEqual(store.snapshot()["web"]["routes"],before["web"]["routes"])
            with self.assertRaises(ConfigError):
                store.save_web_provider("exa",{"quota_url":"https://api.exa.ai.evil.example/usage"},result["revision"])
            with self.assertRaises(ConfigError):
                store.save_web_provider("tinyfish",{"enabled":False},revision)

    def test_tinyfish_separate_free_limits_restart(self):
        with TemporaryDirectory() as path:
            root=Path(path);p=defaults()["web"]["providers"]["tinyfish"]
            p.update(minute_limit=1,minimum_remaining_percent=0)
            ledger=WebLedger(root);fp=fingerprint("tinyfish","dummy")
            i,_=ledger.reserve("tinyfish",fp,p,"search",60)
            self.assertIsNotNone(i);ledger.finish(i,"success",10)
            ledger=WebLedger(root)
            self.assertEqual(ledger.reserve("tinyfish",fp,p,"search",60)[1],"local_limit")
            self.assertIsNotNone(ledger.reserve("tinyfish",fp,p,"read",60)[0])
            p["read_minute_limit"]=1000
            self.assertEqual(limits_for("tinyfish",p,"read")[0],150)

    def test_manual_threshold_unknown_cooldown(self):
        with TemporaryDirectory() as path:
            ledger=WebLedger(Path(path));p=defaults()["web"]["providers"]["exa"];fp=fingerprint("exa","key")
            self.assertIsNone(ledger.status("exa",fp,p,"search",60)["quota"]["remaining_percent"])
            p.update(quota_mode="percent",manual_percent=3,minimum_remaining_percent=5)
            self.assertEqual(ledger.reserve("exa",fp,p,"search",60)[1],"quota_threshold")
            p["manual_percent"]=70
            i,_=ledger.reserve("exa",fp,p,"search",60)
            ledger.finish(i,"rate_limited",50,cooldown=60)
            self.assertEqual(ledger.reserve("exa",fp,p,"read",60)[1],"cooldown")

    def test_credit_snapshot_cost_and_failure_retention(self):
        with TemporaryDirectory() as path:
            ledger=WebLedger(Path(path));p=defaults()["web"]["providers"]["firecrawl"];fp=fingerprint("firecrawl","key")
            snap=actual_balance("firecrawl",{"success":True,"data":{"remainingCredits":120,"planCredits":100}})
            ledger.balance_update("firecrawl",fp,snap,"ok",now()-1)
            i,_=ledger.reserve("firecrawl",fp,p,"search",60);ledger.finish(i,"success",50,30,"credits")
            ledger.balance_update("firecrawl",fp,None,"timeout",now())
            q=ledger.status("firecrawl",fp,p,"read",60)["quota"]
            self.assertEqual((q["remaining"],q["estimated_remaining"],q["remaining_percent"]),(120,90,90))
            self.assertTrue(q["stale"])

    def test_tavily_multiple_constraints(self):
        snap=actual_balance("tavily",{"key":{"usage":0,"limit":5},"account":{"plan_limit":1000,"plan_usage":990}})
        with TemporaryDirectory() as path:
            ledger=WebLedger(Path(path));p=defaults()["web"]["providers"]["tavily"];fp=fingerprint("tavily","key")
            ledger.balance_update("tavily",fp,snap,"ok",now())
            self.assertEqual(ledger.status("tavily",fp,p,"search",60)["quota"]["remaining_percent"],1)
            self.assertEqual(ledger.reserve("tavily",fp,p,"read",60)[1],"quota_threshold")


class LearningTests(TestCase):
    def test_rpg_fake_explicit_rejected(self):
        rows=[row(1,"rpg更新了真的假的")]
        c=model_style("rpg","本群专属游戏模式",[1],explicit_definition=True)
        self.assertEqual(normalize_styles({"styles":[c]},rows),[])

    def test_actual_definition_not_enriched_with_guesses(self):
        rows=[row(1,"这里 fw 指斧王，不是在骂人")]
        c=model_style("fw","斧王，常在深夜三人开黑时使用",[1],explicit_definition=True)
        result=normalize_styles({"styles":[c]},rows)
        self.assertEqual(result[0]["meaning"],"斧王")
        self.assertEqual(result[0]["example"],rows[0]["text"])
        self.assertTrue(result[0]["explicit_definition"])
        self.assertEqual(normalize_styles({"styles":[c]},[row(1,"这里 fw 指斧王吗？")]),[])

    def test_independent_clues_and_no_fabrication(self):
        rows=[row(1,"fw这个斧王跳吼很帅","U1"),row(2,"下把fw先出跳刀吼住敌方","U2")]
        c=model_style("fw","斧王的本群语境简称",[1,2],meaning_core="斧王",
            why_learn="通常网络中可能被理解为辱骂，这里实际代指英雄",
            clues=[{"source_id":1,"quote":"斧王跳吼很帅"},{"source_id":2,"quote":"先出跳刀吼住敌方"}])
        self.assertEqual(len(normalize_styles({"styles":[c]},rows)),1)
        c["clues"][1]["quote"]="虚构的上下文"
        self.assertEqual(normalize_styles({"styles":[c]},rows),[])
        rows=[row(1,"fw 更新了1次"),row(2,"fw 更新了2次","U2")]
        c["clues"]=[{"source_id":1,"quote":rows[0]["text"]},{"source_id":2,"quote":rows[1]["text"]}]
        self.assertEqual(normalize_styles({"styles":[c]},rows),[])
        self.assertFalse(style_pattern_match("fw","framework"))
        self.assertTrue(style_pattern_match("fw","fw的大招"))

    def test_common_public_alias_not_group_knowledge(self):
        c=model_style("紫猫","虚无之灵",[1],explicit_definition=True)
        self.assertEqual(normalize_styles({"styles":[c]},[row(1,"紫猫指虚无之灵")]),[])
        self.assertEqual(normalize_styles({"styles":[c]},[row(1,"我们群里紫猫指虚无之灵")]),[])

    def test_true_local_redefinition_of_common_term_is_learnable(self):
        c=model_style("rpg","每周五的内部比赛",[1],meaning_core="每周五的内部比赛",
            why_learn="通常是游戏类型，这里作为本群活动名，外部定义不能解释该指代")
        self.assertEqual(len(normalize_styles({"styles":[c]},[row(1,"我们群把每周五的内部比赛叫rpg")])),1)

    def test_old_evidence_not_used_for_v2_auto_approval(self):
        from astrbot_plugin_fiyu_core.core.store import Store
        with TemporaryDirectory() as path:
            store=Store(Path(path)/"fiyu.sqlite3");m=metadata()
            a=fixtures.add_message(store,m,"alice","原版 fw 是斧王","old-style")
            b=fixtures.add_message(store,m,"bob","这里 fw 指斧王","new-style")
            c=fixtures.add_message(store,m,"alice","fw 就是斧王","new-style-two")
            old=model_style("fw","斧王",[a["seq"]])
            store.commit_styles(m["scope"],[old],[a["seq"]],True,min_batches=2)
            for r,expected in ((b,"pending"),(c,"approved")):
                new=normalize_styles({"styles":[model_style("fw","斧王",[r["seq"]])]},[r])
                store.commit_styles(m["scope"],new,[r["seq"]],True,min_batches=2)
                v=store.list_styles(m["scope"])[0]
                self.assertEqual(v["status"],expected)
            self.assertEqual(v["verified_v2_batches"],2)

    def test_sticker_gate_and_dimensions(self):
        dimensions={"reaction":27,"reuse":26,"humor":16,"clarity":8,"preference":8}
        v={"suitable":True,"purpose":"reaction","dimensions":dimensions,"score":99,
            "label":"捡漏","tags":["捡漏"],"reason":"可复用的捡到物品反应",
            "scenarios":["群友意外拿到掉落装备时表达捡漏"]}
        result=score_response(json.dumps(v))
        self.assertEqual(result["score"],85)
        self.assertTrue(result["suitable"])
        v["purpose"]="ordinary"
        ordinary=score_response(json.dumps(v))
        self.assertEqual(ordinary["score"],40)
        self.assertFalse(ordinary["suitable"])
        v["purpose"]="reaction";v["scenarios"]=["适合在游戏话题中接梗"]
        self.assertFalse(score_response(json.dumps(v))["suitable"])
        v["dimensions"]["reuse"]=31
        with self.assertRaises(ValueError):score_response(json.dumps(v))

    def test_sticker_regrade_keeps_locked_asset(self):
        with TemporaryDirectory() as path:
            lib=StickerLibrary(Path(path));cfg=sticker_config();meta=metadata()
            old={"label":"旧收藏","score":80,"suitable":True,"tags":["梗"],"reason":"旧评分","version":"1"}
            ident=lib.admit(meta,png((5,6,7)),old,cfg)["id"]
            lib.change(ident,"lock")
            result=score_response(json.dumps({"suitable":False,"purpose":"ordinary",
                "dimensions":{"reaction":0,"reuse":5,"humor":0,"clarity":10,"preference":5},
                "label":"宣传图","reason":"普通宣传","tags":["图片"],"scenarios":[]}))
            lib.change(ident,"score",score=result)
            reopened=StickerLibrary(Path(path));item=reopened.get(ident)
            self.assertTrue(item["locked"])
            self.assertTrue(reopened.blob(item).is_file())
            self.assertFalse(item["suitable"])
            self.assertEqual(item["rating"]["dimensions"]["reaction"],0)


class FixtureTransport:
    def __init__(self):
        self.responses={}
        self.calls=[]
    async def request(self,provider,operation,value,key,timeout,limit=6):
        self.calls.append((provider,operation,value))
        data=self.responses.get((provider,operation),[])
        if not data:
            raise WebFailure("connection")
        answer=data.pop(0)
        if isinstance(answer,Exception):
            raise answer
        return await answer() if callable(answer) else answer


class WebRoutingTests(IsolatedAsyncioTestCase):
    asyncSetUp=fixtures.EngineTests.asyncSetUp
    asyncTearDown=fixtures.EngineTests.asyncTearDown
    update=fixtures.EngineTests.update
    idle=fixtures.EngineTests.idle

    def prepare(self,*providers):
        service=self.engine.web;transport=FixtureTransport()
        service.transport=transport
        for provider in providers:
            service.credentials.set(provider,"fixture-key-"+provider)
        return service,transport

    async def test_fallback_ack_once_then_scope_cache(self):
        service,t=self.prepare("tinyfish","tavily","exa")
        t.responses[("tinyfish","search")]=[{"results":[]}]
        t.responses[("tavily","search")]=[search_result()]
        acks=[]
        async def ack():acks.append(len(t.calls))
        m=metadata();m["_web_before_request"]=ack
        cfg=self.engine.config.snapshot()
        result=await service.search(m,cfg,None,"公开补丁")
        self.assertEqual(result["provider"],"tavily")
        self.assertEqual([(p,o) for p,o,_ in t.calls],[("tinyfish","search"),("tavily","search")])
        self.assertEqual(acks,[0])
        states=service.status(cfg)["providers"]
        self.assertEqual(states[0]["last_request"]["status"],"empty")
        self.assertEqual(states[1]["last_request"]["status"],"success")
        fresh=metadata();fresh["_web_before_request"]=ack
        self.assertTrue((await service.search(fresh,cfg,None,"公开补丁"))["cache_hit"])
        self.assertEqual(acks,[0])

    async def test_skip_low_quota_and_order(self):
        service,t=self.prepare("tinyfish","exa","tavily")
        cfg=self.engine.config.snapshot();cfg["web"]["routes"]["search"]=["exa","tinyfish","tavily"]
        cfg["web"]["providers"]["exa"].update(quota_mode="percent",manual_percent=1)
        self.engine.config.save(cfg,self.engine.config.revision())
        t.responses[("tinyfish","search")]=[search_result()]
        result=await service.search(metadata(),cfg,None,"patch")
        self.assertEqual(result["attempts"][0],{"provider":"exa","status":"quota_threshold"})
        self.assertEqual([p for p,_,_ in t.calls],["tinyfish"])

    async def test_no_key_no_ack_no_legacy_when_disabled(self):
        service,t=self.prepare()
        self.update("web",legacy_native=False)
        m=metadata();acks=[]
        async def ack():acks.append(1)
        m["_web_before_request"]=ack
        self.assertIn("error",await service.search(m,self.engine.config.snapshot(),None,"patch"))
        self.assertFalse(t.calls or acks)

    async def test_attempt_limit_and_failure_duplicate_same_turn(self):
        service,t=self.prepare("tinyfish","tavily")
        self.update("web",max_attempts=1)
        t.responses[("tinyfish","search")]=[WebFailure("rate_limited")]
        m=metadata();cfg=self.engine.config.snapshot()
        self.assertIn("error",await service.search(m,cfg,None,"patch"))
        self.assertEqual(len(t.calls),1)
        await service.search(m,cfg,None,"patch")
        self.assertEqual(len(t.calls),1)

    async def test_native_credentials_not_exposed_and_local_override(self):
        service,t=self.prepare("tavily")
        self.host.web_credentials=lambda umo:{"tavily":["fixture-host-key"]}
        cfg=self.engine.config.snapshot()
        self.assertEqual(service.credentials.all(cfg["web"],metadata()["umo"])["tavily"][1],"astrbot")
        status=service.status(cfg)
        self.assertNotIn("fixture-host-key",dump(status))
        self.assertNotIn("fixture-key-tavily",dump(status))
        cfg["web"]["providers"]["tavily"]["credential_source"]="local"
        self.assertEqual(service.credentials.all(cfg["web"])["tavily"][1],"local")
        service.credentials.set("tavily","")
        self.assertEqual(service.credentials.all(cfg["web"])["tavily"][1],"missing")

    async def test_read_requires_link_and_bili_short_cache(self):
        service,t=self.prepare("firecrawl")
        cfg=self.engine.config.snapshot();m=metadata()
        self.assertIn("error",await service.read(m,cfg,VIDEO))
        self.assertFalse(t.calls)
        short="https://b23.tv/AbCd123";m["shared_links"]=[short]
        t.responses[("bilibili","redirect")]=[{"url":VIDEO}]
        t.responses[("bilibili","read")]=[video_result()]
        result=await service.read(m,cfg,short)
        self.assertEqual(result["page"]["title"],"公开测试视频")
        self.assertEqual([o for _,o,_ in t.calls],["redirect","read"])
        new=metadata();new["shared_links"]=[short]
        self.assertTrue((await service.read(new,cfg,short))["cache_hit"])
        self.assertEqual(len(t.calls),2)

    async def test_origin_denial_stops_route(self):
        service,t=self.prepare("tinyfish","firecrawl")
        t.responses[("bilibili","read")]=[{"code":-352}]
        m=metadata();m["shared_links"]=[VIDEO]
        result=await service.read(m,self.engine.config.snapshot(),VIDEO)
        self.assertIn("error",result)
        self.assertEqual(result["attempts"],[{"provider":"bilibili","status":"origin_restricted"}])
        self.assertEqual(len(t.calls),1)

    async def test_partial_when_images_missing_not_complete(self):
        service,t=self.prepare("firecrawl","tinyfish")
        t.responses[("firecrawl","read")]=[opus_result("只是文字说明\n评论 0")]
        t.responses[("tinyfish","read")]=[{"results":[{"url":OPUS,"title":"动态","text":"我发了公开文字说明。"}]}]
        m=metadata();m["shared_links"]=[OPUS]
        result=await service.read(m,self.engine.config.snapshot(),OPUS,"images")
        self.assertEqual(result["status"],"partial")
        self.assertIn("body_images",result["missing_fields"])
        self.assertIn("body_images_not_retrieved",result["unavailable_or_unverified"])

    async def test_reddit_filters_search_then_read(self):
        service,t=self.prepare("tinyfish","tavily")
        t.responses[("tinyfish","search")]=[search_result(PUBLIC)]
        t.responses[("tavily","search")]=[search_result(REDDIT)]
        m=metadata();cfg=self.engine.config.snapshot()
        result=await service.search(m,cfg,None,"Dota reddit",site="reddit")
        self.assertEqual(result["results"][0]["url"],REDDIT)
        t.responses[("tinyfish","read")]=[{"results":[{"url":REDDIT,"title":"主题",
            "text":"r/demo\nu/example\n# 主题\n实际正文\n# Comments Section\nalice\n1d ago\n真正的评论"}]}]
        page=await service.read(m,cfg,REDDIT,"comments")
        self.assertEqual(page["status"],"ok")
        self.assertEqual(len(page["page"]["comments"]),1)

    async def test_interrupted_inflight_no_further_requests(self):
        service,t=self.prepare("tinyfish","exa")
        started=asyncio.Event();stop=asyncio.Event();cancelled=asyncio.Event()
        async def wait():
            started.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()
        t.responses[("tinyfish","search")]=[wait]
        m=metadata();m["_web_stop_event"]=stop;m["_web_live"]=lambda:not stop.is_set()
        task=asyncio.create_task(service.search(m,self.engine.config.snapshot(),None,"patch"))
        await asyncio.wait_for(started.wait(),2)
        stop.set()
        self.assertIn("error",await asyncio.wait_for(task,2))
        self.assertEqual(len(t.calls),1)
        self.assertTrue(cancelled.is_set())

    async def test_body_image_optional_real_bytes_cache(self):
        service,t=self.prepare("firecrawl")
        self.update("web",bili_images_enabled=True)
        self.update("models",vision_provider="vision")
        self.update("reply",image_enabled=True)
        cfg=self.engine.config.snapshot()
        t.responses[("firecrawl","read")]=[opus_result()]
        t.responses[("bilibili","image")]=[png((5,6,7))]
        m=metadata();m["shared_links"]=[OPUS]
        result=await service.read(m,cfg,OPUS,"images")
        ident=result["page"]["images"][0]["id"]
        self.host.responses.append('{"captions":["一张纯色测试图"]}')
        observations=await service.inspect_images(m,cfg,[ident])
        self.assertEqual(observations["observations"][0]["description"],"一张纯色测试图")
        self.assertEqual(len(self.host.calls),1)
        self.assertTrue((await service.inspect_images(m,cfg,[ident]))["observations"][0]["cached"])
        self.assertEqual(len(t.calls),2)
        self.assertIn("error",await service.inspect_images(m,cfg,["webimg-0000000000000000"]))

    async def test_engine_share_prefetch_single_model_and_no_fast_ack(self):
        service,t=self.prepare()
        t.responses[("bilibili","read")]=[video_result()]
        bv=VIDEO.split("/")[-2]
        self.host.responses.append("这是测试视频的简介。")
        await self.engine.on_event(event("web-video","肥鱼帮我看看 "+bv,direct=True))
        await self.idle()
        self.assertEqual(len(self.host.calls),1)
        self.assertIn("公开测试视频",self.host.calls[0]["prompt"])
        self.assertEqual([text for _,text in self.host.sent],["这是测试视频的简介。"])
        self.assertEqual(len(t.calls),1)

    async def test_engine_cached_search_has_no_ack(self):
        service,t=self.prepare("tinyfish")
        t.responses[("tinyfish","search")]=[search_result()]
        query="公开补丁资料"
        await service.search(metadata(),self.engine.config.snapshot(),None,query)
        self.host.responses.extend([tool_response("cached",("search_web",{"query":query})), "找到资料了。"])
        await self.engine.on_event(event("web-cached","肥鱼帮我查资料",direct=True))
        await self.idle()
        self.assertEqual([text for _,text in self.host.sent],["找到资料了。"])
        self.assertEqual(len(t.calls),1)

    async def test_reddit_comments_prefetch_reserves_read_and_reuses_coverage(self):
        service,t=self.prepare("tinyfish","tavily")
        self.update("web",max_attempts=2)
        md="r/demo\n2d ago\nu/poster\n# 版本讨论\nDiscussion\n实际帖子正文。\n# Comments Section\nalice\n2d ago\n真实测试评论。"
        t.responses[("tinyfish","search")]=[search_result(REDDIT)]
        t.responses[("tinyfish","read")]=[{"results":[{"url":REDDIT,"title":"版本讨论","text":md}]}]
        self.host.responses.append("大家的评价不一样。")
        await self.engine.on_event(event("web-reddit","肥鱼帮我查 Reddit 上 Dota 7.42a 的评论",direct=True))
        await self.idle()
        self.assertEqual([op for _,op,_ in t.calls],["search","read"])
        self.assertEqual(len(self.host.calls),1)
        self.assertIn("真实测试评论",self.host.calls[0]["prompt"])
        m=metadata()
        m["shared_links"]=[REDDIT]
        result=await service.read(m,self.engine.config.snapshot(),REDDIT,"body")
        self.assertTrue(result["cache_hit"])
        self.assertEqual(len(t.calls),2)

    async def test_query_helper_configured_and_ordinary_chat_skips_it(self):
        service,t=self.prepare("tinyfish")
        self.update("models",web_query_provider="fixture-planner")
        payload=search_result()
        payload["results"][0]["snippet"]="A public reference with enough relevant context to answer the fixture question."
        t.responses[("tinyfish","search")]=[payload]
        self.host.responses.extend(['{"needed":true,"keywords":"公开故事资料"}',"找到了公开资料。","哈哈，好。"])
        await self.engine.on_event(event("web-plan","肥鱼帮我查资料",direct=True))
        await self.idle()
        await self.engine.on_event(event("web-casual","肥鱼，吃了没？",direct=True))
        await self.idle()
        self.assertEqual(len(self.host.calls),3)
        self.assertEqual(len(t.calls),1)
        self.assertIn("公开故事资料",t.calls[0][2])
        self.assertIn("是否需要公开资料",self.host.calls[0]["system"])
        self.assertNotIn("public_evidence",self.host.calls[2]["prompt"])

    async def test_supplement_replan_shares_single_ack_and_request_budget(self):
        service,t=self.prepare("tinyfish")
        self.update("web",ack_seconds=0,ack_texts=["我查一下"])
        started=asyncio.Event()
        async def slow():
            started.set()
            await asyncio.Future()
        t.responses[("tinyfish","search")]=[slow,search_result()]
        self.host.responses.extend([tool_response("first",("search_web",{"query":"公开旧补丁"})),
            tool_response("second",("search_web",{"query":"公开新补丁"})), "这次是新补丁。"])
        await self.engine.on_event(event("web-replan-a","肥鱼帮我查旧补丁",direct=True))
        await asyncio.wait_for(started.wait(),2)
        for _ in range(50):
            if self.host.sent:
                break
            await asyncio.sleep(.01)
        self.assertEqual([text for _,text in self.host.sent],["我查一下"])
        await self.engine.on_event(event("web-replan-b","等等，我说的是新补丁",direct=True))
        await self.idle()
        self.assertEqual(len(t.calls),2)
        self.assertEqual([text for _,text in self.host.sent],["我查一下","这次是新补丁。"])

    async def test_direct_resolver_rejects_private_dns_answers(self):
        from unittest.mock import AsyncMock
        resolver=PublicResolver()
        original=resolver.inner
        try:
            resolver.inner=AsyncMock()
            resolver.inner.resolve.return_value=[{"host":"127.0.0.1"}]
            with self.assertRaises(OSError):
                await resolver.resolve("public-looking.example.com")
            resolver.inner.resolve.return_value=[{"host":"8.8.8.8"}]
            self.assertEqual((await resolver.resolve("public-looking.example.com"))[0]["host"],"8.8.8.8")
        finally:
            await original.close()
