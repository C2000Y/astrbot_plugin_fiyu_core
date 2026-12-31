"""Behavior shared by the pre-TOOL-02 and candidate cost captures."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from replay_tool_cost import CASES, VIDEO, measurements, replay


class CostReplayTests(IsolatedAsyncioTestCase):
    async def sample(self, case):
        with TemporaryDirectory() as root:
            return await replay(case, Path(root))

    async def test_accounting_and_conversation(self):
        for case in ("number", "hello", "group", "named", "follow", "ambiguous"):
            with self.subTest(case=case):
                row = await self.sample(case)
                self.assertEqual((row["executed"], row["http"]), ([], []))
                self.assertEqual(len(row["requests"]), 1)
                request = row["requests"][0]
                data = json.loads(request["prompt"])
                self.assertEqual(data["target_text"], CASES[case])
                self.assertEqual(data["related_memories"], "共同经历")
                self.assertEqual(data["style_examples"], "学习表达")
                self.assertEqual(len(data["chat"]), 4)
                cost, = measurements(row)
                self.assertEqual(cost["mounted"], len(request["tools"]))
                self.assertGreater(cost["reserve_attempt"], 0)
                self.assertGreater(cost["input_est"], cost["tools"])
                self.assertEqual(cost["repeat_subset"], 0)

    async def test_cache_and_provenance(self):
        for case in ("cached", "conflict", "incomplete", "pin"):
            with self.subTest(case=case):
                row = await self.sample(case)
                if case in ("cached", "conflict"):
                    self.assertEqual(row["hits"], 1)
                    self.assertFalse(row["http"])
                    page = json.loads(row["requests"][-1]["prompt"])["public_evidence"]["page"]
                    self.assertIn("example.org", str(page))
                    self.assertIn("[链接]", page["body"])
                    self.assertNotIn("https://example.org/", page["body"])
                    if case == "conflict":
                        self.assertIn("example.net", str(page))
                else:
                    self.assertTrue(row["http"])
                    self.assertTrue(all(url == VIDEO for _, _, url in row["http"]))

    async def test_tool_results_and_limits(self):
        for case, expected in (("repeat", ["recall_memory"]), ("budget", []), ("cancel", []),
                               ("invalid", []), ("expand", ["query_dota_hero"]), ("revoked", [])):
            with self.subTest(case=case):
                row = await self.sample(case)
                self.assertEqual(row["executed"], expected)
                self.assertLessEqual(len(row["requests"]), 4)
                if case == "cancel":
                    self.assertFalse(row["answer"])
                if case == "budget":
                    self.assertEqual(row["requests"], [])
                if expected:
                    cost = list(measurements(row))[-1]
                    self.assertGreater(cost["repeat_subset"], 0)
                    self.assertIn("合成证据", str(row["requests"][-1]))
