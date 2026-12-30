"""TOOL-02 -- real plans and discovery, no provider or transport outside fixtures."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from astrbot_plugin_fiyu_core.core.routing import GROUPS, ToolPlan
from astrbot_plugin_fiyu_core.core.web_query import route_sources
from replay_tool_cost import measurements, replay
from test_reply_requests import Engine, FakeHost, LOGGER, fixture


class SelectionTests(IsolatedAsyncioTestCase):
    async def sample(self, case):
        with TemporaryDirectory() as root:
            return await replay(case, Path(root))

    async def test_plain_turns(self):
        for case in ("number", "hello", "group", "named", "follow", "social", "ambiguous"):
            with self.subTest(case=case):
                row = await self.sample(case)
                cost, = measurements(row)
                self.assertEqual(cost["names"], "open_tools")
                self.assertEqual((cost["main"], cost["aux"], cost["mock_http"]), (1, 0, 0))

    async def test_closed_sources_cannot_be_discovered(self):
        for case in ("photo", "detail", "ocr", "compare", "memory", "private", "missing",
                     "offline", "private_query", "disabled"):
            with self.subTest(case=case):
                row = await self.sample(case)
                self.assertFalse(row["http"])
                for req in row["requests"]:
                    self.assertNotEqual(req["provider"], "aux")
                    names = {t["name"] for t in req["tools"]}
                    self.assertFalse(names & (GROUPS["web"] | GROUPS["dota_stats"] | GROUPS["dota_info"]))
                    for spec in req["tools"]:
                        if spec["name"] == "open_tools":
                            groups = spec["parameters"]["properties"]["groups"]["items"]["enum"]
                            self.assertNotIn("web", groups)
                if case in ("memory", "private", "missing"):
                    self.assertEqual(row["executed"], ["recall_memory"])
                if case in ("photo", "detail", "ocr", "compare"):
                    self.assertIn("inspect_image", names)

    async def test_public_and_local_routes(self):
        for case in ("visual_web", "gpu", "video", "url", "reddit", "timeout"):
            with self.subTest(case=case):
                row = await self.sample(case)
                self.assertTrue(row["http"])
                self.assertIn("public_evidence", json.loads(row["requests"][-1]["prompt"]))
        self.assertFalse((await self.sample("local"))["http"])
        self.assertEqual((await self.sample("signal"))["requests"][0]["provider"], "aux")

    async def test_dota_and_elliptical_followups(self):
        for case, name in (("alias", "query_dota_hero"), ("build", "query_dota_item_builds"),
                           ("patch", "query_dota_patch"), ("rank", "rank_hero_stats")):
            with self.subTest(case=case):
                row = await self.sample(case)
                self.assertEqual(row["executed"], [name])
                self.assertFalse(row["http"])
        for case, expected in (("farm", "query_dota_item_builds"), ("versus", "compare_hero_stats"),
                               ("source", "search_web")):
            row = await self.sample(case)
            self.assertIn(expected, {s["name"] for s in row["requests"][-1]["tools"]})

    def test_veto_precedes_signal_and_expansion(self):
        cfg = fixture("group")[0]
        for enabled in (True, False):
            cfg["tools"]["contextual_tools"] = enabled
            for text in ("别上网查资料", "请不要 联 网，查一下刀塔胜率排行", "不要搜索网页",
                         "只用本地资料", "don't browse the internet", "不要联网读 https://example.org/"):
                with self.subTest(text=text, enabled=enabled):
                    specs = [{"name": n} for n in ("search_web", "read_web", "rank_hero_stats",
                                                    "query_dota_patch", "recall_memory")]
                    plan = ToolPlan(specs, cfg, text, text, "question", True, {})
                    route_sources(plan, text, visual=False, shares=[], signal="required", explicit=False)
                    plan.restrict(specs)
                    self.assertEqual(plan.available, {"memory"})


class ExpansionTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.engine = Engine(Path(root.name), FakeHost(), LOGGER)
        self.addAsyncCleanup(self.engine.stop)
        self.cfg, self.meta, *_ = fixture("group")
        self.cfg["tools"].update(contextual_tools=True, web_enabled=True)
        self.cfg["dota"]["enabled"] = True
        self.engine.config.snapshot = lambda: self.cfg
        specs = self.engine.tools.specs(self.meta, self.cfg)
        text = "英雄技能是什么？"
        self.plan = ToolPlan(specs, self.cfg, text, text, "game", True, {})
        self.ready = self.plan.ready()
        self.engine.store.call = AsyncMock(return_value=None)
        self.active = True

    async def expand(self, groups, used=1, rounds=1):
        raw = await self.engine.tools.expand(
            self.plan, self.ready, {"groups": groups}, self.meta, "alice", [],
            is_open=lambda: self.active, used=used, rounds=rounds)
        return json.loads(raw)

    async def test_partial_group_and_stale_repeat(self):
        self.assertNotIn("query_dota_item", {s["name"] for s in self.ready})
        self.assertEqual((await self.expand(["dota_info"]))["expanded"], ["dota_info"])
        self.assertIn("query_dota_item", {s["name"] for s in self.plan.ready()})
        self.assertIn("error", await self.expand(["dota_info"]))
        self.assertIn("error", await self.expand(["web", "web"]))
        self.assertIn("error", await self.expand([{}]))

    async def test_cancel_during_permission_check(self):
        async def cancel(*_):
            self.active = False
        self.engine.store.call.side_effect = cancel
        self.assertIn("error", await self.expand(["web"]))
        self.assertNotIn("web", self.plan.selected)

    async def test_revocation_and_capacity(self):
        self.assertIn("error", await self.expand(["web"], used=4))
        self.assertIn("error", await self.expand(["web"], rounds=3))

        async def revoke(*_):
            self.cfg["tools"]["web_enabled"] = False
        self.engine.store.call.side_effect = revoke
        self.assertIn("error", await self.expand(["web"]))
        self.assertNotIn("web", self.plan.available)
        self.cfg["tools"]["web_enabled"] = True
        self.assertNotIn("web", self.plan.missing())
