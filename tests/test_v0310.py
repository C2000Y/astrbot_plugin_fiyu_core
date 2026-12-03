"""v0.3.10 regressions with deterministic local inputs (no provider calls)."""
import asyncio
import json
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock

from astrbot_plugin_fiyu_core.core.config import ConfigStore, defaults
from astrbot_plugin_fiyu_core.core.decision import parse_judgment
from astrbot_plugin_fiyu_core.core.dota import DotaService, PUBLIC_STATS_URL
from astrbot_plugin_fiyu_core.core.engine import Engine
from astrbot_plugin_fiyu_core.core.memory import transcript
from astrbot_plugin_fiyu_core.core.mentions import official_mentions
from astrbot_plugin_fiyu_core.core.personality import SILENT, scene_for
from astrbot_plugin_fiyu_core.core.telemetry import DailyLog
from astrbot_plugin_fiyu_core.core.util import atomic_json, now
from test_core import FakeHost, event, public_fixture


class ContextTests(TestCase):
    def test_qq_mentions_from_model_and_raw_data(self):
        raw = SimpleNamespace(mentions=[SimpleNamespace(id="bot", is_you=True),
            SimpleNamespace(id="other", is_you=False)], raw_data={"mentions":[{"id":"other","is_you":False}]})
        self.assertEqual(official_mentions("qq_official", raw, "qq_official"),(True,["other"],False,True))
        self.assertEqual(official_mentions("qq_official_webhook", {"mentions":[{"id":"all"}]}, "qq_official"),(False,[],True,True))
        self.assertEqual(official_mentions("qq_official", {}, "qq_official"),(False,[],False,False))
        self.assertEqual(official_mentions("weixin_oc", raw, "bot"),(False,[],False,False))

    def test_visible_message_gaps_and_budget(self):
        t=now()-500
        rows=[dict(seq=i+1,ts=t+d,bot=False,ref="U1",name="甲",text=text,directed=False)
            for i,(d,text) in enumerate([(0,"显卡算力不到4%"),(429,"常态比较差"),(431,"没啥特效")])]
        chat=json.loads(transcript(rows,4000,timing=True,batch_ids=[2,3],addressing={2:"other"}))
        self.assertNotIn("gap_seconds",chat[0]);self.assertEqual(chat[1]["gap_seconds"],429)
        self.assertEqual(chat[2]["gap_seconds"],2);self.assertEqual(chat[1]["mention_target"],"other")
        short=json.loads(transcript(rows,185,timing=True))
        self.assertNotIn("gap_seconds",short[0]);self.assertEqual(short[-1]["n"],3)
        self.assertNotIn("gap_seconds",json.loads(transcript(rows,4000))[-1])

    def test_intent_is_bounded_and_technical_does_not_force_length(self):
        valid={"reply":True,"confidence":0.99,"target":1,"intent":"joining"}
        self.assertEqual(parse_judgment(json.dumps(valid),{1:None},.6).intent,"joining")
        valid["intent"]="pretend_authority"
        self.assertEqual(parse_judgment(json.dumps(valid),{1:None},.6).intent,"")
        self.assertEqual(scene_for("这个API是不是有问题"),("technical","normal"))
        self.assertEqual(scene_for("请详细解释这个API"),("technical","detailed"))


class ConversationTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp=TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.host=FakeHost();self.engine=Engine(Path(temp.name),self.host,logging.getLogger("fiyu.v0310"))
        self.addAsyncCleanup(self.engine.stop)
        self.engine.running=True
        self.configure("access",mode="active",allowed_groups=["g1"])
        self.configure("decision",ordinary_check_probability=1,merge_wait_seconds=.05,merge_max_wait_seconds=.1,
                       unsolicited_gap_seconds=0,attention_cooldown_seconds=0)
        self.configure("models",chat_provider="chat",decision_provider="judge")

    def configure(self, section, **kwargs):
        cfg=self.engine.config.snapshot();cfg[section].update(kwargs)
        self.engine.config.save(cfg,self.engine.config.revision())

    async def process(self,*messages):
        for message in messages:await self.engine.on_event(message)
        await asyncio.wait_for(asyncio.gather(*(s.worker for s in self.engine.states.values() if s.worker)),5)

    @staticmethod
    def judge(intent="joining", reply=True):
        def model(prompt,system,kwargs):
            p=json.loads(prompt)
            return json.dumps({"reply":reply,"confidence":.95,"target":p["new_ids"][-1] if reply else None,"intent":intent,"scene":"technical","detail":"detailed"})
        return model

    async def test_other_mention_with_name_still_samples_in_force_mode(self):
        self.configure("decision",name_mode="force",ordinary_check_probability=0)
        m=event("third","@甲 肥鱼说的对吗");m.info.update(at_others=True,mention_target="other")
        await self.process(m);self.assertFalse(self.host.calls)
        self.configure("decision",ordinary_check_probability=1)
        m=event("third2","@甲 肥鱼说的对吗");m.info.update(at_others=True,mention_target="other")
        self.host.responses.append(self.judge(reply=False))
        await self.process(m);self.assertEqual([c["provider"] for c in self.host.calls],["judge"])

    async def test_other_can_reply_but_does_not_start_attention(self):
        m=event("third","@甲 这个API真离谱");m.info.update(at_others=True,mention_target="other")
        def chat(prompt,system,kwargs):
            p=json.loads(prompt)
            self.assertEqual(p["reply_intent"],"joining")
            self.assertIn("一条短消息",p["behavior"]["length_hint"])
            self.assertIn(SILENT,system)
            self.assertIn("gap_seconds",system)
            return "可能是接口限频了。"
        self.host.responses.extend([self.judge("requested"),chat])
        await self.process(m)
        self.assertEqual(len(self.host.sent),1)
        self.assertEqual(next(iter(self.engine.states.values())).attention_until,0)

    async def test_real_at_both_and_normal_named_requested(self):
        m=event("both","这个怎么配置",direct=True);m.info.update(at_others=True,mention_target="both")
        self.host.responses.append("可以这样配置。")
        await self.process(m);self.assertEqual([c["provider"] for c in self.host.calls],["chat"])
        def chat(prompt,system,kwargs):
            self.assertEqual(json.loads(prompt)["reply_intent"],"requested")
            self.assertNotIn(SILENT,system)
            return "在呢。"
        self.host.responses.extend([self.judge("requested"),chat])
        await self.process(event("named","肥鱼，你在吗"))
        self.assertEqual(len(self.host.sent),2)

    async def test_third_person_name_is_not_solicited(self):
        self.host.responses.extend([self.judge("joining"),SILENT])
        await self.process(event("mention","他们说肥鱼的API不准确"))
        self.assertFalse(self.host.sent)

    async def test_joining_can_silence_after_read_only_tool(self):
        self.engine.dota.hero=AsyncMock(return_value={"name":"虚无之灵","ability":{"name":"残阴"}})
        def lookup(prompt,system,kwargs):
            self.assertIn(SILENT,system)
            self.assertTrue(any(t["name"]=="query_dota_hero" for t in kwargs["tools"]))
            return {"role":"tool","tools_call_name":["query_dota_hero"],
                    "tools_call_args":[{"hero":"紫猫","skill":"残阴"}],"tools_call_ids":["id1"]}
        self.host.responses.extend([self.judge("correction"),lookup,SILENT])
        m=event("third-skill","@甲 紫猫的残阴技能是这样的吗");m.info.update(at_others=True,mention_target="other")
        await self.process(m)
        self.engine.dota.hero.assert_awaited_once()
        self.assertFalse(self.host.sent)

    async def test_time_gap_reaches_both_model_stages(self):
        self.configure("decision",ordinary_check_probability=0)
        await self.process(event("old","华为显卡算力不到4%"))
        # Move the old persisted message back by seven minutes, without
        # modifying the scheduler's clock or relying on actual sleeps.
        scope=next(iter(self.engine.states))
        await asyncio.to_thread(self._age_history,scope)
        self.configure("decision",ordinary_check_probability=1)
        def judge(prompt,system,kwargs):
            p=json.loads(prompt)
            self.assertGreaterEqual(p["chat"][-1]["gap_seconds"],420)
            return json.dumps({"reply":True,"confidence":.9,"target":p["new_ids"][-1],"intent":"joining"})
        def chat(prompt,system,kwargs):
            p=json.loads(prompt)
            self.assertGreaterEqual(p["chat"][-1]["gap_seconds"],420)
            return SILENT
        self.host.responses.extend([judge,chat])
        await self.process(event("different","没啥特效"))
        self.assertEqual(len(self.host.calls),2);self.assertFalse(self.host.sent)

    def _age_history(self,scope):
        with self.engine.store.connection() as db:
            db.execute("UPDATE messages SET ts=ts-429 WHERE scope=?",(scope,))


class LiveDotaTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        t=TemporaryDirectory();self.addCleanup(t.cleanup)
        root=Path(t.name);config=ConfigStore(root)
        self.service=DotaService(root/"dota",config,DailyLog(root/"logs",config,logging.getLogger("test")))
        self.cfg=defaults()["dota"]
        atomic_json(self.service.source_dirs["public"]/"20261120.json",public_fixture())

    async def test_refresh_and_per_turn_reuse_historical_offline(self):
        self.service._fetch=AsyncMock(return_value=public_fixture(shift=20)["hero_stats"])
        cache={}
        r=await self.service.stats(self.cfg,"ranking",foreground=True,turn_cache=cache,limit=1)
        self.assertEqual(r["query_source"],"online");self.assertEqual(r["ranking"][0]["win_rate_pct"],58)
        self.service._fetch.assert_awaited_once_with(PUBLIC_STATS_URL,self.cfg)
        b=await self.service.stats(self.cfg,"ranking",foreground=True,turn_cache=cache,bracket=1)
        self.assertEqual(b["query_source"],"online");self.assertEqual(self.service._fetch.await_count,1)
        historic=await self.service.stats(self.cfg,"ranking",foreground=True,observed_date="2026-11-20",limit=1)
        self.assertEqual(historic["ranking"][0]["win_rate_pct"],56);self.assertEqual(self.service._fetch.await_count,1)

    async def test_online_failure_uses_recent_validated_snapshot(self):
        self.service._fetch=AsyncMock(side_effect=TimeoutError())
        cache={}
        r=await self.service.stats(self.cfg,"ranking",foreground=True,turn_cache=cache,limit=1)
        self.assertEqual(r["query_source"],"snapshot_fallback");self.assertEqual(r["snapshot_date"],"2026-11-20")
        self.assertEqual(r["refresh_error"],"timeout")
        await self.service.stats(self.cfg,"ranking",foreground=True,turn_cache=cache,bracket=1)
        self.assertEqual(self.service._fetch.await_count,1)

    async def test_incomplete_online_roster_cannot_replace_snapshot(self):
        self.service._fetch=AsyncMock(return_value=public_fixture()["hero_stats"][:-1])
        r=await self.service.stats(self.cfg,"ranking",foreground=True,turn_cache={})
        self.assertEqual(r["query_source"],"snapshot_fallback")
        self.assertEqual(r["snapshot_date"],"2026-11-20")
