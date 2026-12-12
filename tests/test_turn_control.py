"""R4-B phase barriers against the real queue, reply service, gateway and SQLite."""
from __future__ import annotations

import asyncio
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from astrbot_plugin_fiyu_core.core.conversation_media import interruptible
from astrbot_plugin_fiyu_core.core.engine import Engine
from astrbot_plugin_fiyu_core.core.web import WebFailure, WebService
from test_core import FakeHost, LOGGER, event, metadata, tool_response


class Gate:
    def __init__(self):
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def pause(self):
        self.started.set()
        await self.release.wait()

    async def reached(self):
        await asyncio.wait_for(self.started.wait(), 5)


class TurnFixture(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.host = FakeHost()
        engine = self.engine = Engine(Path(tmp.name), self.host, LOGGER)
        self.addAsyncCleanup(engine.stop)
        cfg = self.cfg = engine.config.snapshot()
        cfg["access"].update(mode="active", allowed_groups=["g1", "g2"])
        cfg["decision"].update(merge_wait_seconds=0, attention_merge_seconds=0,
                               continuation_seconds=0, enabled=False)
        cfg["reply"].update(gap_min=0, gap_max=0, split_on_newline=True)
        cfg["models"].update(chat_provider="chat", max_parallel_requests=3)
        cfg["tools"]["kb_bindings"] = [dict(
            alias="sap", name="SAP Documents", description="SAP 文档",
            allowed_groups=["g1"], allow_private=False,
        )]
        engine.config.snapshot = lambda: cfg
        engine.log.emit = Mock()
        engine.running = True
        self.batches = []
        self.targets = []
        self.effects = []
        self.workers = []
        run, respond = engine._run_batch, engine._respond

        async def capture(meta, state, batch, cfg):
            self.batches.append([(p.row["ext_id"], p.replan_depth, p.replan_parent) for p in batch])
            self.workers.append(asyncio.current_task())
            await run(meta, state, batch, cfg)

        async def target(meta, state, batch, item, *args):
            self.targets.append((item.row["ext_id"], state.turn.uid, state.turn.seq, item.replan_depth))
            return await respond(meta, state, batch, item, *args)

        engine._run_batch, engine._respond = capture, target

    @property
    def state(self):
        return self.engine.states[metadata()["scope"]]

    def hold(self, owner, attr, *gates):
        original = getattr(owner, attr)
        barriers = iter(gates)

        async def gated(*args, **kwargs):
            value = await original(*args, **kwargs)
            gate = next(barriers, None)
            if gate:
                await gate.pause()
            return value

        setattr(owner, attr, gated)

    async def post(self, key="a", text="这个情况怎么看", **kwargs):
        await self.engine.on_event(event(key, text, direct=key == "a", **kwargs))

    async def finish(self, expected, calls, *, failed=0, errors=0):
        engine = self.engine
        await asyncio.wait_for(asyncio.gather(*list(engine.tasks)), 5)
        self.assertFalse(engine.tasks)
        self.assertEqual([t for t in asyncio.all_tasks() if t is not asyncio.current_task()], [])
        self.assertEqual([c["provider"] for c in self.host.calls], ["chat"] * calls)
        self.assertEqual([text for _, text in self.host.sent], expected)
        self.assertFalse(self.host.responses)
        self.assertEqual(engine.gateway.running, 0)
        for reservations in (engine.gateway.reserved_pools, engine.gateway.reserved_calls,
                             engine.gateway.reserved_module_tokens):
            self.assertFalse(any(reservations.values()))
        with engine.store.connection() as db:
            usage = [tuple(r) for r in db.execute(
                "SELECT module,provider,calls,failures,input_other,input_cached,output,estimated "
                "FROM usage ORDER BY module,provider")]
            counts = [tuple(r) for r in db.execute(
                "SELECT scope,kind,SUM(n) FROM daily_events GROUP BY scope,kind ORDER BY scope,kind")]
            self.assertEqual([r[0] for r in db.execute(
                "SELECT text FROM messages WHERE bot=1 ORDER BY seq")], expected)
        self.assertEqual(sum(n for _, kind, n in counts if kind == "sent_parts"), len(expected))
        self.assertEqual(sum(row[2] for row in usage), calls)
        self.assertEqual(sum(row[3] for row in usage), failed)
        if calls and not failed:
            self.assertEqual(usage[0][4:7], (100 * calls, 20 * calls, 20 * calls))
        states = {}
        for scope, state in engine.states.items():
            self.assertIsNone(state.turn)
            self.assertFalse(state.pending)
            self.assertIsNone(state.worker)
            states[scope] = [state.last_target, state.last_text, len(state.replies),
                             len(state.unsolicited), bool(state.last_reply)]
        trace = [(c.args[1], c.kwargs.get("turn_id"), c.kwargs.get("related_turn_id"),
                  c.kwargs.get("status")) for c in engine.log.emit.call_args_list
                 if c.args[0] == "INTERRUPT" or c.args[1] in (
                     "turn_finished", "batch_exception", "submitted_to_adapter")]
        self.assertEqual(sum(code == "batch_exception" for code, *_ in trace), errors)
        self.snapshot = dict(batches=self.batches, targets=self.targets, trace=trace,
                             providers=[c["provider"] for c in self.host.calls], tools=self.effects,
                             sent=[(e.info["ext_id"], t) for e, t in self.host.sent],
                             counts=counts, usage=usage, states=states, remaining=len(engine.tasks))


class TurnTests(TurnFixture):
    async def test_stop_queued_during_decision(self):
        gate = Gate()
        self.hold(self.engine, "_decide", gate)
        await self.post()
        await gate.reached()
        self.assertIsNone(self.state.turn)
        await self.post("b", "我补充一点")
        await self.post("c", "肥鱼，先别发！")
        gate.release.set()
        await self.finish([], 0)
        self.assertEqual(self.batches, [[("a", 0, 0)]])
        self.assertFalse(self.targets)
        self.assertEqual([row[0] for row in self.snapshot["trace"][:2]], ["supplement", "explicit_stop"])

    async def test_generation_corrections_once_and_duplicate_delivery(self):
        first, second = Gate(), Gate()
        self.hold(self.host, "generate", first, second)
        self.host.responses.extend(["旧稿", "最新回答"])
        await self.post()
        await first.reached()
        old = self.state.turn
        await self.post("b", "等等，我说的是旧版")
        await self.post("c", "不对，是第二版")
        await self.post("c", "不对，是第二版")
        await self.post("d", "还有一个普通问题", uid="bob")
        self.assertEqual(old.action, "supplement")
        self.assertTrue(old.event.is_set())
        self.assertIsNotNone(old.web_turn)
        self.assertIs(self.state.pending[0].info["_web_turn"], old.web_turn)
        first.release.set()
        await second.reached()
        new = self.state.turn
        self.assertIsNot(old.event, new.event)
        self.assertEqual((new.uid, new.seq, new.replan_depth), ("alice", 4, 1))
        await self.post("e", "我补充第三次")
        self.assertFalse(new.event.is_set())
        second.release.set()
        await self.finish(["最新回答"], 2)
        self.assertEqual(self.batches, [[("a", 0, 0)], [("b", 1, 1), ("c", 1, 1),
                                                       ("d", 0, 0)], [("e", 0, 0)]])
        self.assertEqual(self.targets[-1], ("c", "alice", 4, 1))

    async def test_repeated_stop_removes_only_children(self):
        gate = Gate()
        self.hold(self.host, "generate", gate)
        self.host.responses.append("旧稿")
        await self.post()
        await gate.reached()
        await self.post("b", "别说了", uid="bob")
        await self.post("c", "等等看")
        self.assertFalse(self.state.turn.event.is_set())
        await self.post("d", "补充一下")
        await self.post("e", "停")
        await self.post("f", "停！")
        await self.post("g", "我补充")
        self.assertEqual(self.state.turn.action, "stop")
        gate.release.set()
        await self.finish([], 1)
        self.assertEqual(self.batches[1], [(k, 0, 0) for k in "bcg"])
        self.assertEqual(sum(r[0] == "explicit_stop" for r in self.snapshot["trace"]), 2)

    def plan_tools(self):
        self.host.responses.append(tool_response(
            "lookup", *(("search_knowledge", {"source": "sap", "query": q}) for q in "AB")))

    async def test_interrupted_before_first_tool(self):
        gate = Gate()
        self.plan_tools()
        self.hold(self.host, "generate", gate)
        self.engine.tools.execute = Mock(side_effect=AssertionError)
        await self.post()
        await gate.reached()
        await self.post("b", "不用查了")
        gate.release.set()
        await self.finish([], 1)
        self.engine.tools.execute.assert_not_called()

    async def test_correction_after_tool_effect_before_next_tool(self):
        gate = Gate()
        self.plan_tools()
        self.host.responses.append("补充后的回复")

        async def execute(ready, name, arg, *args):
            self.effects.append((name, arg["query"]))
            await gate.pause()
            return "查询结果"

        self.engine.tools.execute = execute
        await self.post()
        await gate.reached()
        await self.post("b", "我说的是另一件事")
        gate.release.set()
        await self.finish(["补充后的回复"], 2)
        self.assertEqual(self.effects, [("search_knowledge", "A")])

    async def test_committed_memory_survives_replan_once(self):
        gate = Gate()
        self.cfg["memory"].update(enabled=True, explicit_immediate=True)
        fact = dict(key="birthday", kind="core", title="生日", full="Alice 生日7月22日",
                    gist="Alice 生日7月", trace="Alice的生日")
        self.host.responses.extend([tool_response("save", ("remember_memory", fact)), "已经记下"])
        store = self.engine.store.call

        async def committed(name, *args, **kwargs):
            result = await store(name, *args, **kwargs)
            if name == "remember_explicit":
                self.effects.append((name, result["saved"]))
                await gate.pause()
            return result

        self.engine.store.call = committed
        await self.post(text="请记住我的生日是7月22日")
        await gate.reached()
        await self.post("b", "补充一下，今年不庆祝")
        gate.release.set()
        await self.finish(["已经记下"], 2)
        self.assertEqual(self.effects, [("remember_explicit", True)])
        with self.engine.store.connection() as db:
            self.assertEqual([r[0] for r in db.execute("SELECT full_text FROM memories")], [fact["full"]])

    async def test_simultaneous_speakers_with_delayed_delivery(self):
        model, committed = Gate(), Gate()
        self.hold(self.host, "generate", model)
        self.host.responses.append("原回答")
        await self.post()
        await model.reached()
        store = self.engine.store.call

        async def delay_other(name, *args, **kwargs):
            result = await store(name, *args, **kwargs)
            if name == "ingest" and result and result["uid"] == "bob":
                await committed.pause()
            return result

        self.engine.store.call = delay_other
        other = asyncio.create_task(self.post("b", "别说了", uid="bob"))
        await committed.reached()
        await self.post("c", "随便聊聊")
        committed.release.set()
        await other
        self.assertFalse(self.state.turn.event.is_set())
        self.assertEqual([p.row["ext_id"] for p in self.state.pending], ["c", "b"])
        model.release.set()
        await self.finish(["原回答"], 1)
        self.assertEqual(self.batches[-1], [("b", 0, 0), ("c", 0, 0)])

    async def test_stop_after_draft(self):
        gate = Gate()
        self.hold(self.engine, "_model_reply", gate)
        self.host.responses.append("生成完成")
        await self.post()
        await gate.reached()
        await self.post("b", "等我说完")
        gate.release.set()
        await self.finish([], 1)
        self.assertIn("discarded_draft", [r[0] for r in self.snapshot["trace"]])

    async def test_stop_after_first_commit(self):
        gate = Gate()
        self.host.responses.append("第一段。\n第二段。")
        store = self.engine.store.call

        async def committed(name, *args, **kwargs):
            result = await store(name, *args, **kwargs)
            if kwargs.get("count_submission"):
                await gate.pause()
            return result

        self.engine.store.call = committed
        await self.post()
        await gate.reached()
        await self.post("b", "停一下")
        gate.release.set()
        await self.finish(["第一段。"], 1)
        self.assertIn("unsent_cancelled", [r[0] for r in self.snapshot["trace"]])

    async def test_two_live_sessions_stop_only_one(self):
        first, second = Gate(), Gate()
        self.hold(self.host, "generate", first, second)
        self.host.responses.extend(["甲群", "乙群"])
        await self.post()
        await first.reached()
        await self.post(location="g2")
        await second.reached()
        other = self.engine.states[metadata("g2")["scope"]]
        await self.post("b", "先别说")
        self.assertTrue(self.state.turn.event.is_set())
        self.assertFalse(other.turn.event.is_set())
        second.release.set()
        await asyncio.wait_for(other.worker, 5)
        first.release.set()
        await self.finish(["乙群"], 2)

    async def test_worker_exit_and_exception_cleanup(self):
        gate = Gate()
        respond = self.engine._respond

        async def raise_once(*args):
            self.engine._respond = respond
            await gate.pause()
            raise ValueError("synthetic")

        self.engine._respond = raise_once
        self.host.responses.extend(["下一条", "新任务"])
        await self.post()
        await gate.reached()
        await self.engine.on_event(event("b", "第二问", direct=True))
        gate.release.set()
        await asyncio.wait_for(self.state.worker, 5)
        self.assertIsNone(self.state.worker)
        await self.engine.on_event(event("c", "第三问", direct=True))
        await self.finish(["下一条", "新任务"], 2, errors=1)
        self.assertIs(self.workers[0], self.workers[1])
        self.assertIsNot(self.workers[1], self.workers[2])

    async def test_shutdown_during_generation(self):
        gate = Gate()
        self.hold(self.host, "generate", gate)
        self.host.responses.append("不可发送")
        await self.post()
        await gate.reached()
        state = self.state
        worker = state.worker
        await self.engine.stop()
        self.assertTrue(worker.cancelled())
        self.assertIsNone(state.turn)
        self.assertFalse(self.engine.states)
        await self.finish([], 1, failed=1)

    async def test_cancel_tool_then_replace_worker(self):
        gate = Gate()
        self.plan_tools()
        self.host.responses.append("新请求")

        async def execute(*args):
            self.effects.append("started")
            try:
                await gate.pause()
            finally:
                self.effects.append("released")

        self.engine.tools.execute = execute
        await self.post()
        await gate.reached()
        worker = self.state.worker
        worker.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await worker
        self.assertIsNone(self.state.turn)
        self.assertEqual(self.effects, ["started", "released"])
        await self.engine.on_event(event("b", "新的请求", direct=True))
        self.assertIsNot(self.state.worker, worker)
        await self.finish(["新请求"], 2)


class RaceTests(unittest.IsolatedAsyncioTestCase):
    async def test_web_and_media_cancel_and_join_children(self):
        self.snapshot = []
        for web in (False, True):
            for external in (False, True):
                gate, stop = Gate(), asyncio.Event()
                operation = WebService._wait_request(gate.pause(), 30, stop) if web else (
                    interruptible(gate.pause(), stop))
                task = asyncio.create_task(operation)
                await gate.reached()
                if external:
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                else:
                    stop.set()
                    if web:
                        with self.assertRaises(WebFailure):
                            await task
                    else:
                        self.assertIsNone(await task)
                self.assertEqual([t for t in asyncio.all_tasks() if t is not asyncio.current_task()], [])
                self.snapshot.append((web, external, task.cancelled()))


class OwnershipTests(unittest.TestCase):
    def test_stale_exit_does_not_clear_successor(self):
        from astrbot_plugin_fiyu_core.core.session_state import Pending, SessionState, TurnControl
        from astrbot_plugin_fiyu_core.core.turn_control import active_turn

        state = SessionState()
        target = Pending(None, dict(uid="alice", seq=1), {}, {})
        successor = TurnControl("bob", 2)
        with active_turn(state, [target], target, {}, Mock()) as old:
            self.assertIs(state.turn, old)
            state.turn = successor
        self.assertIs(state.turn, successor)
        self.assertFalse(successor.event.is_set())

    def test_flags_sender_and_batch_tail_guard(self):
        from astrbot_plugin_fiyu_core.core.session_state import Pending, SessionState, TurnControl
        from astrbot_plugin_fiyu_core.core.turn_control import interrupt

        cfg = dict(interrupt=dict(enabled=True, supplement_enabled=True), persona=dict(names=["鱼", "鱼儿"]))
        for seq, uid, denied, text, disabled in (
            (2, "alice", "", "停", None),
            (3, "bob", "", "停", None),
            (3, "alice", "blocked", "停", None),
            (3, "alice", "", "停", "enabled"),
            (3, "alice", "", "鱼儿，补充一下", "supplement_enabled"),
        ):
            state = SessionState(turn=TurnControl("alice", 2))
            pending = Pending(None, dict(uid=uid, seq=seq, text=text, scope="test"), {}, {}, denied)
            flags = {**cfg["interrupt"], **({disabled: False} if disabled else {})}
            self.assertEqual(interrupt(state, pending, {**cfg, "interrupt": flags}, Mock()), "")
            self.assertFalse(state.turn.event.is_set())
            self.assertEqual(pending.replan_depth, 0)
        self.assertEqual(interrupt(state, pending, cfg, Mock()), "supplement")
