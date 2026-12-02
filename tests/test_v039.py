"""v0.3.9 offline regressions. No real provider or public API requests."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, Mock, patch

from astrbot_plugin_fiyu_core.core.avatars import verified_avatar
from astrbot_plugin_fiyu_core.core.billing import (
    BillingError, PublicResolver, parse_amount, resolve_endpoint, request_balance, validate_account,
)
from astrbot_plugin_fiyu_core.core.clock import Clock, clock_scope, parse_offset, app_timezone
from astrbot_plugin_fiyu_core.core.config import ConfigStore, ConfigError, defaults, validate, read_config_json
from astrbot_plugin_fiyu_core.core.dota import AliasIndex
from astrbot_plugin_fiyu_core.core.dota_matches import (
    API, ITEMS, PATCHES, TEAMS, PRO_MATCH, PHASES, DotaMatches,
)
from astrbot_plugin_fiyu_core.core.dota_public import PublicSamples
from astrbot_plugin_fiyu_core.core.engine import Engine
from astrbot_plugin_fiyu_core.core.routing import interests, dota_lookup_intent
from astrbot_plugin_fiyu_core.core.telemetry import BalanceCheckError
from astrbot_plugin_fiyu_core.core.util import atomic_json, day_key, now, split_reply
from test_core import FakeHost, LOGGER, add_message, metadata


def utc(year, month, day, hour=0):
    return datetime(year,month,day,hour,tzinfo=timezone.utc).timestamp()


def account(ident="alpha", **kwargs):
    return validate_account(dict(id=ident,name=ident,enabled=True,provider="fixture",
        endpoint="/api/balance",value_path="data.total",subtract_path="data.used",unit="USD",**kwargs))


class ConfigClockTests(TestCase):
    def test_legacy_flags_and_balance_migrate_without_reset(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            raw=defaults()
            raw.pop("billing")
            raw["memory"]["pause_experimental_learning"]=True
            raw["learning"]["enabled"]=True
            raw["habits"]["enabled"]=False
            raw["research"]["enabled"]=False
            raw["budget"].update(balance_enabled=True,balance_provider="deepseek",
                balance_threshold=7.5,balance_interval_minutes=45,balance_target_umo="bot:GroupMessage:g")
            raw["logs"].pop("timezone_offset")
            atomic_json(root/"config.json",raw)
            prior=(root/"config.json").read_bytes()
            store=ConfigStore(root)
            cfg=store.snapshot()
            self.assertFalse(store.error)
            self.assertNotIn("pause_experimental_learning",cfg["memory"])
            self.assertTrue(cfg["learning"]["enabled"])
            self.assertFalse(cfg["habits"]["enabled"])
            self.assertFalse(cfg["research"]["enabled"])
            self.assertEqual(cfg["logs"]["timezone_offset"],"GMT+08:00")
            self.assertEqual((root/"config.json").read_bytes(),prior)
            a=cfg["billing"]["accounts"][0]
            self.assertEqual((a["id"],a["threshold"],a["interval_minutes"],a["target_umo"]),
                ("legacy-deepseek",7.5,45,"bot:GroupMessage:g"))
            self.assertFalse(cfg["budget"]["balance_enabled"])
            store.save(cfg,store.revision())
            self.assertEqual(len(ConfigStore(root).snapshot()["billing"]["accounts"]),1)
            cfg["billing"]["accounts"]=[]
            store.save(cfg,store.revision())
            self.assertEqual(ConfigStore(root).snapshot()["billing"]["accounts"],[])

    def test_legacy_paused_features_do_not_restart_implicitly(self):
        raw=defaults()
        raw["memory"]["pause_experimental_learning"]=True
        raw["learning"]["enabled"]=True
        raw["habits"]["enabled"]=True
        raw["research"]["enabled"]=True
        migrated=validate(raw)
        self.assertTrue(migrated["learning"]["enabled"])
        self.assertFalse(migrated["habits"]["enabled"])
        self.assertFalse(migrated["research"]["enabled"])
        migrated["habits"]["enabled"]=True
        self.assertTrue(validate(migrated)["habits"]["enabled"])

    def test_offset_validation_and_preferences(self):
        for value,expected in (("+8",480),("0",0),("-5",-300),("GMT+05:30",330),
                               ("+14:00",840),("-12:00",-720)):
            self.assertEqual(parse_offset(value),expected)
        for v in ("","x","8","0:30","+08:60","-12:01","+14:01","GMT","++5",None,8):
            with self.subTest(v=v),self.assertRaises(ValueError):
                parse_offset(v)
        with TemporaryDirectory() as tmp:
            root=Path(tmp);c=ConfigStore(root);revision=c.revision()
            c.set_ui_preference("config_view","flow")
            c.set_ui_preference("users_view","cards")
            self.assertEqual(revision,c.revision())
            self.assertEqual(ConfigStore(root).ui_preferences(),{"config_view":"flow","users_view":"cards"})
            with self.assertRaises(ConfigError):c.set_ui_preference("config_view","json")
            cfg=c.snapshot();cfg["access"]["allowed_platforms"]=["aiocqhttp","weixin_oc"]
            self.assertEqual(validate(cfg)["access"]["allowed_platforms"],["aiocqhttp","weixin_oc"])
            cfg["access"]["allowed_platforms"].append("unverified")
            with self.assertRaises(ConfigError):validate(cfg)
            cfg=defaults()
            cfg["budget"]["module_call_limits"]["decision"]=1.2
            with self.assertRaises(ConfigError):validate(cfg)
            cfg=defaults()
            cfg["logs"]["timezone_offset"]="+15"
            with self.assertRaises(ConfigError):validate(cfg)

    def test_backward_day_change_survives_restart_without_new_allowance(self):
        with TemporaryDirectory() as tmp:
            p=Path(tmp)/"clock.json"
            clock=Clock(p)
            at=utc(2026,1,1,10)
            clock.set_target(-720,at)
            switch=clock.status(at)["switch_at"]
            self.assertEqual(switch,utc(2026,1,2,12))
            self.assertEqual(clock.day(utc(2026,1,1,17)),"2026-01-01")
            self.assertEqual(clock.day(switch-1),"2026-01-01")
            self.assertEqual(clock.day(switch),"2026-01-02")
            restarted=Clock(p)
            self.assertEqual(restarted.day(switch-1),"2026-01-01")
            self.assertEqual(restarted.day(switch+1),"2026-01-02")
            self.assertEqual(restarted.offset(switch),-720)
            # A second instance keeps the old clock; the context is not global.
            with clock_scope(restarted):
                self.assertEqual(day_key(switch-1),"2026-01-01")
                self.assertEqual(app_timezone(switch).utcoffset(None).total_seconds(),-43200)
                with clock_scope(Clock(Path(tmp)/"other.json")):
                    self.assertEqual(day_key(switch-1),"2026-01-02")
                self.assertEqual(day_key(switch-1),"2026-01-01")
            restarted.set_target(840,switch+2)
            cutover=restarted.status(switch+2)["switch_at"]
            self.assertEqual(restarted.day(cutover-1),"2026-01-02")
            self.assertGreater(restarted.day(cutover),"2026-01-02")

    def test_duplicate_config_json_rejected(self):
        with TemporaryDirectory() as tmp:
            p=Path(tmp)/"config.json"
            p.write_text('{"access":{"mode":"off","mode":"active"}}',encoding="utf-8")
            with self.assertRaises(ConfigError):read_config_json(p)
            c=ConfigStore(Path(tmp))
            self.assertTrue(c.error)
            self.assertEqual(c.snapshot()["access"]["mode"],"off")


class BillingTests(IsolatedAsyncioTestCase):
    def test_mapping_units_and_credentials(self):
        a=account()
        self.assertEqual(parse_amount({"data":{"total":"20","used":4.5}},a),{"amount":15.5,"currency":"USD"})
        for data in ({"data":{"total":"NaN","used":0}},{"data":{"total":True,"used":0}},
                     {"data":{"used":1}}):
            with self.assertRaises(BalanceCheckError):parse_amount(data,a)
        self.assertEqual(resolve_endpoint(a,"https://api.example.com/v1"),"https://api.example.com/api/balance")
        for url in ("http://api.example.com","https://127.0.0.1","https://[::1]","https://api.example.com/x?key=secret",
                    "//api.example.com","https://name:password@api.example.com"):
            with self.assertRaises(BillingError):validate_account({**a,"endpoint":url})
        with self.assertRaises(BillingError):
            resolve_endpoint(validate_account({**a,"endpoint":"https://other.example.com/api/balance"}),"https://api.example.com/v1")
        with self.assertRaises(BillingError):validate_account({**a,"value_path":"data[*].total"})
        with self.assertRaises(BillingError):validate_account({**a,"auth":"read_only_env","secret_ref":"PATH"})

    async def test_bounded_read_request_and_failure(self):
        a=account()
        class Content:
            def __init__(self,payload):self.payload=payload
            async def iter_chunked(self,n):
                yield self.payload
        class Response:
            status=200
            content=Content(b'{"data":{"total":12,"used":2}}')
            async def __aenter__(self):return self
            async def __aexit__(self,*args):pass
        response=Response()
        client=Mock()
        client.get.return_value=response
        session=AsyncMock()
        session.__aenter__.return_value=client
        resolver=Mock(close=AsyncMock())
        with patch("astrbot_plugin_fiyu_core.core.billing.PublicResolver",return_value=resolver), \
             patch("astrbot_plugin_fiyu_core.core.billing.aiohttp.TCPConnector"), \
             patch("astrbot_plugin_fiyu_core.core.billing.aiohttp.ClientSession",return_value=session):
            result=await request_balance(a,"https://api.example.com/v1","synthetic-read-token")
            self.assertEqual(result["amount"],10)
            self.assertFalse(client.get.call_args.kwargs["allow_redirects"])
            self.assertEqual(client.get.call_args.args[0],"https://api.example.com/api/balance")
            response.content=Content(b"x"*(128*1024+1))
            with self.assertRaisesRegex(BillingError,"大小限制"):
                await request_balance(a,"https://api.example.com","synthetic-read-token")
        resolver=PublicResolver()
        try:
            resolver.inner.resolve=AsyncMock(return_value=[{"host":"127.0.0.1"}])
            with self.assertRaises(BillingError):await resolver.resolve("api.example.com",443)
        finally:
            await resolver.close()


class Engine039Tests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.host=FakeHost()
        self.engine=Engine(Path(self.tmp.name),self.host,LOGGER)
        cfg=self.engine.config.snapshot()
        cfg["access"].update(mode="active",allowed_groups=["g1"])
        cfg["dota"]["enabled"]=False
        self.engine.config.save(cfg,self.engine.config.revision())
        self.engine.running=True

    async def asyncTearDown(self):
        await self.engine.stop()

    async def test_balance_isolated_accounts_failure_retains_last_success(self):
        cfg=self.engine.config.snapshot()
        cfg["billing"]["accounts"]=[account("one"),account("two")]
        self.engine.config.save(cfg,self.engine.config.revision())
        self.host.balance_account=AsyncMock(side_effect=[{"amount":12.27,"currency":"USD"},
            {"amount":2.0,"currency":"USD"}])
        await self.engine.check_balance()
        self.assertEqual(self.host.balance_account.await_count,2)
        self.assertEqual(len(self.host.calls),0)
        self.host.balance_account.side_effect=[BillingError("测试查询失败"),{"amount":3,"currency":"USD"}]
        result=await self.engine.check_balance()
        self.assertEqual(result["state"],"部分查询失败")
        rows=self.engine.billing_rows(self.engine.config.snapshot())
        self.assertEqual((rows[0]["amount"],rows[0]["state"]),(12.27,"余额查询失败"))
        self.assertEqual((rows[1]["amount"],rows[1]["state"]),(3,"余额低"))
        saved=self.engine.store.get_kv("billing_status_v1")
        self.assertIn("last_success",saved["one"])
        self.assertNotIn("synthetic-read-token",repr(saved))

    async def test_action_real_id_lifecycle(self):
        gate=asyncio.Event()
        async def maintain():
            await gate.wait()
            return {"changed":1}
        self.engine.maintain=maintain
        self.assertTrue(self.engine.start_action("maintenance"))
        ident=self.engine.actions["maintenance"]["id"]
        self.assertEqual(self.engine.actions["maintenance"]["state"],"running")
        self.assertFalse(self.engine.start_action("maintenance"))
        gate.set()
        await asyncio.gather(*list(self.engine.tasks))
        self.assertEqual(self.engine.action_history[ident][1]["state"],"done")
        self.assertTrue(self.engine.start_action("maintenance"))
        self.assertNotEqual(self.engine.actions["maintenance"]["id"],ident)
        self.assertEqual(self.engine.action_history[ident][1]["result"],{"changed":1})
        second=self.engine.actions["maintenance"]["id"]
        t=next(iter(self.engine.tasks));t.cancel()
        await asyncio.gather(t,return_exceptions=True)
        self.assertEqual(self.engine.action_history[second][1]["state"],"cancelled")

    async def test_archive_counts_and_independent_learning(self):
        meta=metadata()
        a=add_message(self.engine.store,meta,"alice","示例对话","new")
        add_message(self.engine.store,meta,"alice","已提取","old",memory_done=True,style_done=True)
        add_message(self.engine.store,meta,"BOT","回复","bot",bot=True,memory_done=True,style_done=True)
        cfg=self.engine.config.snapshot()
        overview=self.engine.history.status(cfg)
        self.assertEqual(overview["records"][0]["records"],3)
        self.assertEqual(overview["memory_pending"][0]["pending"],1)
        queue=await self.engine.memory.queue_status(cfg,{})
        self.assertEqual({r["module"] for r in queue},{"memory","style"})
        self.host.responses.append(json.dumps({"styles":[]}))
        self.assertTrue(await self.engine.memory.learn_once(cfg,force=True,module="style"))
        self.assertEqual(self.engine.store.totals()["pending_style"],0)
        self.assertEqual(self.engine.store.totals()["pending_memory"],1)
        self.assertFalse(cfg["habits"]["enabled"])
        self.assertFalse(cfg["research"]["enabled"])
        self.assertGreater(self.engine.store.get_kv("learning_last:style:"+meta["scope"],0),0)
        self.assertIsNotNone(a)

    async def test_avatar_only_when_provided_by_adapter(self):
        meta=metadata()
        url="https://q.qlogo.cn/g?b=qq&nk=123&s=100"
        add_message(self.engine.store,meta,"alice","hi","avatar",avatar_url=url)
        add_message(self.engine.store,meta,"bob","hi","none")
        rows=self.engine.store.list_identities()
        self.assertEqual(next(r for r in rows if r["uid"]=="alice")["avatar_url"],url)
        self.assertEqual(next(r for r in rows if r["uid"]=="bob")["avatar_url"],"")
        self.assertFalse(verified_avatar("qq_official","https://unknown.example.com/avatar"))


class Dota039Tests(IsolatedAsyncioTestCase):
    async def test_item_phases_filter_and_counts_not_percent(self):
        with TemporaryDirectory() as tmp:
            now_s=int(now())
            data={
                ITEMS:{
                    "boots":{"id":29,"dname":"Boots","cost":500,"qual":"component"},
                    "blink":{"id":1,"dname":"Blink","cost":2250,"qual":"component"},
                    "ultimate_orb":{"id":2,"dname":"Orb","cost":2800,"qual":"component"},
                    "manta":{"id":3,"dname":"Manta","cost":4600,"components":["yasha","ultimate_orb"]},
                    "tango":{"id":4,"dname":"Tango","qual":"consumable","cost":90},
                },
                API+"heroes/1/itemPopularity":{
                    PHASES["start"][0]:{"4":200},PHASES["early"][0]:{"29":150},
                    PHASES["mid"][0]:{"2":400,"1":207,"3":130},PHASES["late"][0]:{"2":120,"3":50}
                },
            }
            fetch=AsyncMock(side_effect=lambda url,cfg:data[url])
            matches=DotaMatches(Path(tmp),fetch,Mock())
            hero={"id":1,"name":"敌法师"}
            result=await matches.item_builds({},hero)
            self.assertEqual(list(result["phases"]),["early","mid","late"])
            self.assertEqual([(r["item_id"],r["purchases"]) for r in result["rows"] if r["phase"]=="mid"],[(1,207),(3,130)])
            self.assertIsNone(result["sample_matches"])
            self.assertNotIn("purchase_rate_pct",repr(result))
            self.assertEqual(fetch.await_count,2)
            raw=await matches.item_builds({},hero,phase="mid",raw=True)
            self.assertEqual(raw["rows"][0]["item_id"],2)
            start=await matches.item_builds({},hero,phase="start")
            self.assertEqual(start["rows"][0]["item_id"],4)
            self.assertEqual(fetch.await_count,2)
            reopened=DotaMatches(Path(tmp),fetch,Mock())
            await reopened.item_builds({},hero)
            self.assertEqual(fetch.await_count,3)

    async def test_local_stage_unique_players(self):
        with TemporaryDirectory() as tmp:
            sample=PublicSamples(Path(tmp),None,Mock())
            def match(mid,items,won):
                return dict(match_id=mid,start_time=now()-3000,patch_id=61,avg_rank_tier=75,
                    ranked_verified=True,game_mode=22,lobby_type=7,radiant_win=won,
                    lineup=[dict(hero_id=i+1,side="radiant" if i<5 else "dire",lane_role=2,
                        purchases=items if i==0 else [{"item_key":"boots","time_seconds":40}]) for i in range(10)])
            sample.data["matches"]=[match(1,[{"item_key":"blink","time_seconds":1000},
                {"item_key":"blink","time_seconds":1100},{"item_key":"manta","time_seconds":1600}],True),
                match(2,[{"item_key":"ultimate_orb","time_seconds":1000}],False)]
            index=AliasIndex([{"id":1,"name":"npc_dota_hero_antimage","name_loc":"敌法师"}],{})
            result=sample.query(defaults()["dota"],index,hero_id=1,items=True,phase="all",min_games=1)
            self.assertEqual(result["eligible_players"],2)
            self.assertEqual([(r["item_key"],r["games"],r["purchase_rate_pct"]) for r in result["rows"]],
                [("blink",1,50.0),("manta",1,50.0)])

    async def test_team_lookup_names_and_incomplete_bp(self):
        with TemporaryDirectory() as tmp:
            now_s=int(now())-400
            row={"match_id":999,"start_time":now_s,"radiant":False,"radiant_win":False,
                "leagueid":1,"league_name":"Test League","opposing_team_name":"Opponent","opposing_team_id":22}
            detail={"match_id":999,"start_time":now_s,"radiant_win":False,"leagueid":1,
                "league":{"name":"Test League","tier":"professional"},"patch":61,
                "radiant_team":{},"dire_team":{},"players":[{"slot":0,"player_slot":0,"hero_id":131},
                    {"player_slot":128,"hero_id":137}],
                "picks_bans":[{"hero_id":131,"order":0,"team":0,"is_pick":False}]}
            data={TEAMS:[{"team_id":11,"name":"Team Spirit","tag":"Spirit"}],TEAMS+"/11/matches":[row],
                PRO_MATCH+"999":detail,PATCHES:[{"id":61,"name":"7.42"}]}
            fetch=AsyncMock(side_effect=lambda url,cfg:data[url])
            m=DotaMatches(Path(tmp),fetch,Mock())
            result=await m.pro({},team="Spirit",days=30,include_draft=True,limit=1)
            self.assertEqual(result["team_record"]["wins"],1)
            r=result["rows"][0]
            self.assertEqual((r["radiant_team"],r["dire_team"]),("Opponent","Team Spirit"))
            self.assertEqual([x["name"] for x in r["lineup"]],["百戏大王","原始野兽"])
            self.assertIsNone(r["draft_complete"])
            self.assertEqual(r["draft_bans_known"],{"radiant":1})
            self.assertEqual(fetch.await_count,4)

    def test_natural_dota_route_and_heading_not_orphaned(self):
        alias={"heroes":{"antimage":["敌法师"]}}
        query="敌法师最常购买哪些装备？"
        wanted,_,_=interests(query,query,"game",True,alias)
        self.assertIn("dota_stats",wanted)
        self.assertTrue(dota_lookup_intent(query,query,alias))
        self.assertFalse(dota_lookup_intent("敌法师出装建议","敌法师出装建议",alias))
        text="前期（0-10分钟）\n- 动力鞋\n- 魔棒\n\n中期\n- 狂战斧\n- 分身斧\n\n后期\n- 蝴蝶\n- 撒旦"
        self.assertEqual(split_reply(text,300,5),[text])
        parts=split_reply(text,22,3)
        self.assertEqual(len(parts),3)
        self.assertTrue(all(not p.endswith(("前期（0-10分钟）","中期","后期")) for p in parts))
