"""Regression fixtures for independent budgets, group directory and job feedback."""
from __future__ import annotations

import asyncio
import copy
import json
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock

from astrbot_plugin_fiyu_core.core.budget import budget_pool, legacy_split, pool_used
from astrbot_plugin_fiyu_core.core.config import ConfigError, ConfigStore, defaults, validate
from astrbot_plugin_fiyu_core.core.groups import GroupDirectory, group_names, named_directory, session_names
from astrbot_plugin_fiyu_core.core.media import MeteredResult
from astrbot_plugin_fiyu_core.core.persona_merge import PersonaMerge
from astrbot_plugin_fiyu_core.core.store import Store
from astrbot_plugin_fiyu_core.core.telemetry import BudgetExceeded, DailyLog, ModelGateway
from astrbot_plugin_fiyu_core.core.util import day_key, scope_key
from test_core import FakeHost, add_message, event, metadata, tool_response
import test_v030_media as previous_media


class BudgetMigrationTests(TestCase):
    def test_old_config_migrates_without_mutating_source_or_expanding_limit(self):
        old = {"models":{"chat_provider":"main", "casual_provider":"retired-a",
                         "deep_provider":"retired-b", "casual_context_chars":6000,"deep_daily_calls":5},
               "budget":{"daily_tokens":2_000_000,"soft_ratio":.8}}
        before = copy.deepcopy(old)
        result = validate(old)
        self.assertEqual(old, before)
        self.assertEqual(result["models"]["chat_provider"],"main")
        self.assertFalse({"casual_provider","deep_provider","casual_context_chars","deep_daily_calls"} & result["models"].keys())
        self.assertNotIn("daily_tokens",result["budget"])
        self.assertEqual((result["budget"]["chat_daily_tokens"],result["budget"]["aux_daily_tokens"]),(1_600_000,400_000))
        with TemporaryDirectory() as folder:
            path = Path(folder)/"config.json"
            prior = json.dumps(old,ensure_ascii=False).encode("utf-8")
            path.write_bytes(prior)
            cfg = ConfigStore(Path(folder))
            self.assertFalse(cfg.error)
            self.assertEqual(path.read_bytes(),prior)
            cfg.save(cfg.snapshot(),cfg.revision())
            self.assertEqual((cfg.backup_dir/cfg.backups()[0]).read_bytes(),prior)
            self.assertEqual(cfg.snapshot()["budget"]["aux_daily_tokens"],400000)

    def test_limits_support_independent_unlimited_disabled_and_exact_finite_migration(self):
        self.assertEqual(legacy_split(0),(0,0))
        self.assertEqual(legacy_split(1),(1,-1))
        for total in (2,3,100,10001,100_000_000):
            main, aux = legacy_split(total)
            self.assertGreater(main,0)
            self.assertGreater(aux,0)
            self.assertEqual(main+aux,total)
        self.assertEqual(validate({"budget":{"daily_tokens":100,"chat_daily_tokens":11,"aux_daily_tokens":22}})["budget"]["chat_daily_tokens"],11)
        self.assertEqual(validate({"budget":{"chat_daily_tokens":-1}})["budget"]["chat_daily_tokens"],-1)
        for invalid in (-2,1.5,True):
            with self.assertRaises(ConfigError):
                validate({"budget":{"chat_daily_tokens":invalid}})


class BudgetPoolTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder=TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root=Path(folder.name)
        self.store=Store(root/"db.sqlite3")
        self.config=ConfigStore(root)
        self.host=FakeHost()
        self.log=DailyLog(root/"logs",self.config,logging.getLogger("budget-032"))
        self.gate=ModelGateway(self.host,self.store,self.config,self.log)
        cfg=self.config.snapshot()
        cfg["models"].update(chat_provider="same",memory_provider="same",decision_provider="same",style_provider="same")
        self.config.save(cfg,self.config.revision())

    def limits(self,main,aux):
        cfg=self.config.snapshot()
        cfg["budget"].update(chat_daily_tokens=main,aux_daily_tokens=aux,soft_ratio=.8)
        self.config.save(cfg,self.config.revision())

    async def generate(self,module,**kwargs):
        return await self.gate.generate(module,"fixture","hi","s",output_reserve=10,**kwargs)

    async def seed(self,module,tokens):
        await self.store.call("add_usage",day_key(),module,"same",False,tokens,0,0,False,1)

    async def test_chat_exhaustion_does_not_block_aux_even_with_same_provider(self):
        self.limits(1000,1000)
        await self.seed("reply_casual",450)
        await self.seed("reply_deep",550)
        with self.assertRaises(BudgetExceeded):
            await self.generate("reply")
        self.host.responses.extend(["memory", "decision"])
        await self.generate("memory",background=True)
        await self.generate("decision")
        usage,pools=await self.gate.usage_status()
        self.assertEqual(pools["chat"]["used"],1000)
        self.assertTrue(pools["chat"]["exhausted"])
        self.assertEqual(pools["auxiliary"]["used"],280)
        self.assertEqual(usage["tokens"],1280)
        self.assertEqual([c["provider"] for c in self.host.calls],["same","same"])

    async def test_auxiliary_soft_and_hard_caps_do_not_block_main(self):
        self.limits(1000,1000)
        await self.seed("vision",810)
        with self.assertRaises(BudgetExceeded):
            await self.generate("style",background=True)
        self.host.responses.extend(["reply","foreground"])
        await self.generate("reply")
        await self.generate("decision")
        usage,pools=await self.gate.usage_status()
        self.assertEqual(pool_used(usage,"chat"),140)
        self.assertEqual(pool_used(usage,"auxiliary"),950)
        self.assertTrue(pools["auxiliary"]["background_paused"])
        self.assertFalse(pools["chat"]["background_paused"])
        self.limits(1000,-1)
        with self.assertRaises(BudgetExceeded): await self.generate("decision")
        self.host.responses.append("reply again")
        await self.generate("reply")
        self.assertEqual(len(self.host.calls),3)

    async def test_reservations_isolate_concurrent_usage_and_release_the_correct_pool(self):
        self.limits(100,100)
        day=await self.gate._reserve("reply",80,False,False)
        await self.gate._reserve("embedding",80,True,False)
        with self.assertRaises(BudgetExceeded):
            await self.gate._reserve("reply",30,False,False)
        with self.assertRaises(BudgetExceeded):
            await self.gate._reserve("memory",30,False,False)
        _,pools=await self.gate.usage_status()
        self.assertEqual((pools["chat"]["reserved"],pools["auxiliary"]["reserved"]),(80,80))
        await self.gate._record(day,"reply","same",80,False,(20,5,5,False),.1,"")
        _,pools=await self.gate.usage_status()
        self.assertEqual((pools["chat"]["reserved"],pools["auxiliary"]["reserved"]),(0,80))
        self.assertEqual(pools["chat"]["used"],30)
        await self.gate._record(day,"embedding","same",80,True,(5,0,0,True),.1,"")
        _,pools=await self.gate.usage_status()
        self.assertEqual((pools["chat"]["reserved"],pools["auxiliary"]["reserved"]),(0,0))
        self.assertEqual(budget_pool("reply_deep"),"chat")
        self.assertEqual(budget_pool("research"),"auxiliary")


class GroupDirectoryTests(TestCase):
    def setUp(self):
        folder=TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root=Path(folder.name)
        self.store=Store(root/"db.sqlite3")
        self.config=ConfigStore(root)
        self.a={**metadata("g1",persona="old-fish"),"group_name":"平台群名字"}
        self.b=metadata("g1",persona="new-fish")
        self.other={**metadata("g1",persona="fish"),"platform_id":"second-bot",
                    "umo":"second-bot:GroupMessage:g1","scope":scope_key("second-bot","group","g1","fish")}
        self.cfg=self.config.snapshot()
        self.cfg["access"].update(mode="active",allowed_groups=[self.a["umo"]],group_labels={self.a["umo"]:"自定义主群"})
        self.cfg["relay"]["group_aliases"]={"原转达名":self.a["umo"],"另一群别名":self.other["umo"]}
        self.cfg["media"]["image"].update(enabled=True,allowed_groups=[self.a["umo"]])
        self.cfg["sessions"]["overrides"]={self.b["scope"]:{"decision":{"ordinary_check_probability":.2}}}
        self.cfg["access"]["group_labels"]["future-bot:GroupMessage:future"]="还没收到消息的群"
        self.config.save(self.cfg,self.config.revision())
        self.cfg=self.config.snapshot()
        add_message(self.store,self.a,"alice","older","first")
        add_message(self.store,self.b,"alice","new persona","second")
        add_message(self.store,self.b,"bob","another member","third")
        add_message(self.store,self.other,"alice","second instance","fourth")
        self.store.session({**self.b,"group_name":"g1"})  # missing-name placeholder must not overwrite name
        self.store.manual_memory(dict(scope=self.a["scope"],subject="group",kind="core",topic_key="test",
            title="记忆",full_text="测试群事实",gist="事实",trace="印象",importance=80,confidence=.9,pinned=False))
        self.store.event_count(self.a["scope"],"received",2)
        self.store.event_count(self.b["scope"],"received",3)
        self.store.event_count(self.a["scope"],"replied",1)
        self.store.event_count(self.b["scope"],"replied",2)
        self.groups=GroupDirectory(self.store,self.config)

    def test_one_group_across_personas_but_separate_adapter_ids_and_real_counts(self):
        result=self.groups.list()
        self.assertEqual(result["total"],3)
        by_umo={row["umo"]:row for row in result["items"]}
        group=by_umo[self.a["umo"]]
        self.assertEqual((group["members"],group["messages"],group["active_memories"],group["replies"]),(2,3,1,3))
        self.assertEqual((group["received_today"],group["replied_today"]),(5,3))
        self.assertEqual(group["group_display_name"],"自定义主群")
        self.assertEqual(group["group_name"],"平台群名字")
        self.assertEqual({s["persona"] for s in group["scopes"]},{"old-fish","new-fish"})
        self.assertTrue(next(s for s in group["scopes"] if s["scope"]==self.b["scope"])["overrides"])
        self.assertEqual(group["access_state"],"active")
        self.assertTrue(next(m for m in group["media"] if m["kind"]=="image")["authorized"])
        second=by_umo[self.other["umo"]]
        self.assertEqual(second["group_display_name"],"另一群别名")
        self.assertEqual(second["access_state"],"unauthorized")
        self.assertEqual(second["members"],1)
        self.assertFalse(by_umo["future-bot:GroupMessage:future"]["observed"])
        self.assertEqual(len(self.store.sessions()),3)
        self.assertEqual(self.groups.list("主群")["total"],1)
        self.assertEqual(self.groups.list("原转达名")["total"],1)
        self.assertEqual(len(self.groups.list(limit=1)["items"]),1)

    def test_group_members_deduplicated_and_person_name_never_overwritten(self):
        self.store.edit_person(self.a["scope"],"alice",{"display_name":"个人称呼","blocked":True})
        result=self.groups.members(self.a["umo"])
        self.assertEqual(result["total"],2)
        alice=next(row for row in result["items"] if row["uid"]=="alice")
        self.assertEqual(set(alice["personas"]),{"old-fish","new-fish"})
        self.assertEqual((alice["memberships"],alice["blocked_memberships"]),(2,1))
        self.assertEqual(self.groups.members(self.a["umo"],"个人称呼")["total"],1)
        member=next(m for row in self.store.list_identities(q="alice") for m in row["memberships"] if m["scope"]==self.a["scope"])
        member.update(group_names(member,self.cfg))
        self.assertEqual(member["display_name"],"个人称呼")
        self.assertEqual(member["group_display_name"],"自定义主群")
        with self.assertRaises(ValueError): self.groups.members("bad id")

    def test_label_save_updates_all_views_without_touching_records_or_privileges(self):
        before=self.config.snapshot()
        revision=self.config.revision()
        result=self.groups.save_label(self.a["umo"],"新管理名称",revision)
        after=self.config.snapshot()
        expected=copy.deepcopy(before)
        expected["access"]["group_labels"][self.a["umo"]]="新管理名称"
        self.assertEqual(after,expected)
        self.assertNotEqual(revision,result["revision"])
        with self.assertRaises(ConfigError): self.groups.save_label(self.a["umo"],"过期编辑",revision)
        sessions=[session_names(row,after) for row in self.store.sessions()]
        self.assertEqual({row["group_display_name"] for row in sessions if row["umo"]==self.a["umo"]},{"新管理名称"})
        directory=named_directory(self.store.selection_directory(),after)
        self.assertEqual(next(r for r in directory["sessions"] if r["umo"]==self.a["umo"])["display_name"],"新管理名称")
        merge=PersonaMerge(self.store,self.config).options()
        self.assertEqual({s["display_name"] for p in merge["personas"] for s in p["sessions"]},{"新管理名称"})
        self.groups.save_label(self.a["umo"],"",self.config.revision())
        self.assertEqual(self.groups.list("原转达名")["items"][0]["group_display_name"],"平台群名字")
        self.assertEqual(self.groups.list("另一群别名")["items"][0]["group_display_name"],"另一群别名")
        self.assertEqual(len(self.store.list_memories(self.a["scope"])),1)
        self.assertEqual(len(self.store.sessions()),3)
        cfg=self.config.snapshot()
        self.assertEqual(cfg["relay"],before["relay"])
        self.assertEqual(cfg["access"]["allowed_groups"],before["access"]["allowed_groups"])


class AcknowledgementTests(IsolatedAsyncioTestCase):
    asyncSetUp=previous_media.MediaTests.asyncSetUp
    save=previous_media.MediaTests.save
    deliver=previous_media.MediaTests.deliver

    def enable(self):
        self.cfg["media"]["acknowledge_long_tasks"]=True
        self.save()

    async def test_exact_legacy_drawing_request_reaches_ack_generator(self):
        self.enable()
        def ack(prompt,system,kwargs):
            payload=json.loads(prompt)
            self.assertEqual(payload["status"],"started")
            self.assertEqual(payload["task"]["operation"],"draw")
            self.assertEqual(payload["task"]["request"],"画只鲸鱼")
            self.assertTrue(payload["task"]["inputs_ready"])
            self.assertIn("不要再次追问",system)
            self.assertFalse(kwargs["tools"])
            return "行，给你画一个我的同类"
        self.host.responses.append(ack)
        async def draw(*args):
            self.assertEqual(self.host.sent[-1][1],"行，给你画一个我的同类")
            return MeteredResult([previous_media.PNG],1)
        self.draw.side_effect=draw
        await self.deliver(event("whale","画图：画只鲸鱼",direct=True))
        self.draw.assert_awaited_once()
        self.assertEqual(len(self.host.attachments),1)
        self.assertEqual(len(self.host.calls),1)
        _,pools=await self.engine.gateway.usage_status()
        self.assertGreater(pools["chat"]["used"],0)
        self.assertEqual(pools["auxiliary"]["used"],0)

    async def test_inappropriate_question_is_not_forwarded_or_retried(self):
        self.enable()
        self.host.responses.append("好，发图吧，想让我画啥？")
        await self.deliver(event("question-ack","画图：画只鲸鱼",direct=True))
        self.draw.assert_awaited_once()
        self.assertEqual(len(self.host.calls),1)
        self.assertTrue(self.host.sent)
        self.assertFalse(any("想让我画啥" in text for _,text in self.host.sent))
        self.assertEqual(len(self.host.attachments),1)

    async def test_missing_edit_input_does_not_claim_a_started_task(self):
        self.enable()
        def failure(prompt,system,kwargs):
            payload=json.loads(prompt)
            self.assertEqual(payload["status"],"image_input_missing")
            self.assertFalse(payload["task"]["inputs_ready"])
            self.assertEqual(payload["task"]["operation"],"edit")
            return "你先发一下要改的那张图吧"
        self.host.responses.append(failure)
        await self.deliver(event("missing","改图：背景变绿色",direct=True))
        self.draw.assert_not_called()
        self.assertEqual(await self.engine.media.overview(),[])
        self.assertIn("先发一下",self.host.sent[-1][1])
