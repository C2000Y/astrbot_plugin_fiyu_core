"""CHAT-10: hold committed messages before the event loop can admit them."""
import asyncio
import json
import sqlite3
from contextlib import contextmanager
from unittest.mock import AsyncMock

from test_core import event, metadata, tool_response
from test_turn_control import Gate, TurnFixture
from test_v0314_decisions import judgment


class LateSupplementFixture(TurnFixture):
    def setUp(self):
        super().setUp()
        self.model = Gate()
        self.gates = {}
        self.seqs = {}
        self.cfg["models"]["decision_provider"] = "judge"
        store = self.engine.store.call
        generate = self.host.generate
        self.engine.tools.execute = AsyncMock(return_value="工具结果")

        async def committed(name, *args, **kwargs):
            row = await store(name, *args, **kwargs)
            if name == "ingest" and kwargs.get("count_received") and row:
                key = row["ext_id"]
                self.seqs[key] = row["seq"]
                if key in self.gates:
                    await self.gates[key].pause()
            return row

        async def answer(provider, prompt, *args, **kwargs):
            if not self.host.responses:
                if provider == "judge":
                    target = json.loads(prompt)["new_ids"][-1]
                    self.host.responses.append(judgment(target).completion_text)
                else:
                    self.host.responses.append("新回复")
            return await generate(provider, prompt, *args, **kwargs)

        self.engine.store.call = committed
        self.host.generate = answer

    async def start(self, *more):
        self.host.responses.append("原稿")
        self.hold(self.host, "generate", self.model, *more)
        await self.post()
        await self.model.reached()

    async def delay(self, key="b", text="补充一下，是新版", *, direct=True, **kwargs):
        gate = self.gates[key] = Gate()
        task = asyncio.create_task(self.engine.on_event(event(key, text, direct=direct, **kwargs)))
        self.addAsyncCleanup(self.cancel_if_pending, task)
        await gate.reached()
        return task

    @staticmethod
    async def cancel_if_pending(task):
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def resume(self, task, key="b"):
        self.gates[key].release.set()
        await asyncio.wait_for(task, 5)

    async def stop_turn(self):
        await self.post("stop", "停")
        self.assertEqual(self.state.turn.action, "stop")

    async def check(self, sent=(), calls=1, *, failed=0):
        self.model.release.set()
        await self.finish([text for _, text in sent], calls, failed=failed)
        self.assertEqual(self.snapshot["sent"], list(sent))
        self.engine.tools.execute.assert_not_awaited()
        received = sum(n for _, kind, n in self.snapshot["counts"] if kind == "received")
        self.assertEqual(received, len(self.seqs))
        for state in self.engine.states.values():
            self.assertFalse(getattr(state, "inflight", ()))


class LateSupplementTests(LateSupplementFixture):
    async def test_normal_order(self):
        await self.start()
        await self.engine.on_event(event("b", "补充一下，是新版", direct=True))
        self.assertEqual(self.state.pending[0].replan_parent, 1)
        await self.stop_turn()
        await self.check()

    async def test_direct_after_commit_before_admission(self):
        await self.start()
        task = await self.delay()
        await self.stop_turn()
        arrival = self.state.last_arrival
        await self.resume(task)
        await self.engine.on_event(event("b", "补充一下，是新版", direct=True))
        self.assertEqual(self.seqs, {"a": 1, "b": 2, "stop": 3})
        await self.check()
        self.assertEqual(self.state.last_arrival, arrival)
        self.assertEqual(self.batches, [[("a", 0, 0)]])

    async def test_ordinary_with_sampling(self):
        self.cfg["decision"].update(enabled=True, dynamic_enabled=False, ordinary_check_probability=1)
        await self.start()
        task = await self.delay(direct=False)
        await self.stop_turn()
        await self.resume(task)
        await self.check()
        self.assertEqual(self.batches, [[("a", 0, 0)]])

    async def test_multiple_out_of_order_and_repeated_stop(self):
        await self.start()
        first = await self.delay()
        last = await self.delay("c", "肥鱼，刚才说错了")
        await self.post("d", "我说的是另一个")
        await self.stop_turn()
        await self.post("repeat", "先别发！")
        await self.resume(last, "c")
        await self.resume(first)
        await self.check()
        self.assertEqual(self.batches, [[("a", 0, 0)]])

    async def test_after_worker_exit(self):
        await self.start()
        task = await self.delay()
        await self.stop_turn()
        self.model.release.set()
        await asyncio.wait_for(self.state.worker, 5)
        self.assertIsNone(self.state.turn)
        await self.resume(task)
        await self.check()
        self.assertEqual(len(self.workers), 1)

    async def test_during_successor(self):
        successor = Gate()
        await self.start(successor)
        task = await self.delay()
        await self.stop_turn()
        await self.engine.on_event(event("new", "另一个独立问题", direct=True))
        self.model.release.set()
        await successor.reached()
        turn = self.state.turn
        await self.resume(task)
        self.assertIs(self.state.turn, turn)
        self.assertFalse(turn.event.is_set())
        successor.release.set()
        await self.check([("new", "新回复")], 2)
        self.assertEqual([row[0] for row in self.targets], ["a", "new"])

    async def test_new_supplement_shaped_request_after_stop(self):
        await self.start()
        await self.stop_turn()
        await self.engine.on_event(event("new", "补充一下，是新版", direct=True))
        await self.check([("new", "新回复")], 2)

    async def test_earlier_independent_request_is_preserved(self):
        await self.start()
        independent = await self.delay("x", "解释一下另一件事")
        old = await self.delay()
        await self.stop_turn()
        await self.resume(old)
        await self.resume(independent, "x")
        await self.check([("x", "新回复")], 2)
        self.assertEqual(self.batches[1], [("x", 0, 0)])

    async def test_other_sender(self):
        await self.start()
        task = await self.delay(uid="bob")
        await self.stop_turn()
        await self.resume(task)
        await self.check([("b", "新回复")], 2)
        self.assertEqual(self.targets[-1][1], "bob")

    async def test_other_session(self):
        await self.start()
        task = await self.delay(location="g2")
        await self.stop_turn()
        await self.resume(task)
        await asyncio.wait_for(self.engine.states[metadata("g2")["scope"]].worker, 5)
        await self.check([("b", "新回复")], 2)

    async def test_after_first_part(self):
        part = Gate()
        store = self.engine.store.call

        async def submitted(name, *args, **kwargs):
            result = await store(name, *args, **kwargs)
            if kwargs.get("count_submission"):
                await part.pause()
            return result

        self.engine.store.call = submitted
        self.host.responses.append("第一段。\n第二段。")
        await self.post()
        await part.reached()
        task = await self.delay()
        await self.stop_turn()
        await self.resume(task)
        part.release.set()
        await self.check([("a", "第一段。")])

    async def test_cancel_delayed_ingress(self):
        await self.start()
        task = await self.delay()
        await self.stop_turn()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        await self.engine.on_event(event("new", "新的请求", direct=True))
        await self.check([("new", "新回复")], 2)

    async def test_stop_plugin_then_release_ingress(self):
        await self.start()
        task = await self.delay()
        await self.stop_turn()
        state = self.state
        await self.engine.stop()
        await self.resume(task)
        await self.check(failed=1)
        self.assertFalse(self.engine.states)
        self.assertFalse(state.pending)
        self.assertFalse(getattr(state, "inflight", ()))

    async def test_disabled_supplements_are_independent(self):
        self.cfg["interrupt"]["supplement_enabled"] = False
        await self.start()
        task = await self.delay()
        await self.stop_turn()
        await self.resume(task)
        await self.check([("b", "新回复")], 2)

    async def test_stop_queued_before_turn_starts(self):
        decision = Gate()
        self.hold(self.engine, "_decide", decision)
        await self.post()
        await decision.reached()
        task = await self.delay()
        await self.post("stop", "停")
        self.assertIsNone(self.state.turn)
        await self.resume(task)
        decision.release.set()
        await self.check(calls=0)
        self.assertEqual(self.batches, [[("a", 0, 0)]])

    async def test_later_request_admitted_before_delayed_stop(self):
        await self.start()
        stop = await self.delay("stop", "停", direct=False)
        await self.engine.on_event(event("new", "补充一下，是新版", direct=True))
        await self.resume(stop, "stop")
        await self.check([("new", "新回复")], 2)
        self.assertEqual(self.batches[1], [("new", 0, 0)])

    async def test_registered_before_stop_but_inserted_afterwards(self):
        await self.start()
        writing = Gate()
        store = self.engine.store.call

        async def delayed(name, *args, **kwargs):
            if name == "ingest" and args[1]["ext_id"] == "new":
                await writing.pause()
            return await store(name, *args, **kwargs)

        self.engine.store.call = delayed
        task = asyncio.create_task(self.engine.on_event(event("new", "补充一下，是新版", direct=True)))
        self.addAsyncCleanup(self.cancel_if_pending, task)
        await writing.reached()
        await self.stop_turn()
        writing.release.set()
        await asyncio.wait_for(task, 5)
        self.assertGreater(self.seqs["new"], self.seqs["stop"])
        await self.check([("new", "新回复")], 2)

    async def test_before_batch_tail_is_preserved(self):
        task = await self.delay()
        await self.start()
        await self.stop_turn()
        await self.resume(task)
        await self.check([("b", "新回复")], 2)

    async def test_stopped_during_decision_before_ingress_resumes(self):
        decision = Gate()
        self.hold(self.engine, "_decide", decision)
        await self.post()
        await decision.reached()
        task = await self.delay()
        await self.post("stop", "停")
        decision.release.set()
        await asyncio.wait_for(self.state.worker, 5)
        await self.resume(task)
        await self.check(calls=0)

    async def test_repeat_does_not_move_the_first_stop(self):
        await self.start()
        await self.stop_turn()
        task = await self.delay()
        await self.post("repeat", "先别说")
        await self.resume(task)
        await self.check([("b", "新回复")], 2)

    async def test_replan_depth_limit_is_preserved(self):
        second = Gate()
        await self.start(second)
        await self.post("correction", "我说的是去年")
        self.model.release.set()
        await second.reached()
        self.assertEqual(self.state.turn.replan_depth, 1)
        task = await self.delay()
        await self.stop_turn()
        await self.resume(task)
        second.release.set()
        await self.check([("b", "新回复")], 3)

    async def test_delayed_tool_request_cannot_execute(self):
        await self.start()
        task = await self.delay()
        await self.stop_turn()
        generate = self.host.generate

        async def lookup(*args, **kwargs):
            if len(self.host.calls) == 1:
                self.host.responses.append(tool_response(
                    "late", ("search_knowledge", {"source": "sap", "query": "A"})))
            return await generate(*args, **kwargs)

        self.host.generate = lookup
        await self.resume(task)
        await self.check()

    async def test_new_turn_stops_before_old_receipt_returns(self):
        successor = Gate()
        await self.start(successor)
        old = await self.delay()
        await self.stop_turn()
        await self.engine.on_event(event("new", "新的问题", direct=True))
        self.model.release.set()
        await successor.reached()
        newer = await self.delay("other", "我补充一点")
        await self.post("again", "停")
        successor.release.set()
        await asyncio.wait_for(self.state.worker, 5)
        await self.resume(newer, "other")
        await self.resume(old)
        await self.check(calls=2)
        causes = [(seq, parent) for code, seq, parent, _ in self.snapshot["trace"]
                  if code == "late_supplement_stopped"]
        self.assertEqual(causes, [(5, 4), (2, 1)])

    async def test_rollback_after_sequence_assignment_releases_receipt(self):
        store = self.engine.store
        connection = store.connection

        @contextmanager
        def fail_commit():
            with connection() as db:
                yield db
                if db.total_changes:
                    raise sqlite3.IntegrityError("synthetic rollback before commit")

        store.connection = fail_commit
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                await self.post(text="补充一下，是新版")
        finally:
            store.connection = connection
        self.assertFalse(self.state.pending)
        self.assertFalse(getattr(self.state, "inflight", ()))
        self.assertFalse(self.host.calls)
        await self.post(text="补充一下，是新版")
        await self.check([("a", "新回复")])
