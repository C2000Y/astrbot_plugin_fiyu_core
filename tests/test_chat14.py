"""CHAT-14. Adapter barriers separate billing, confirmation and one history entry."""
import asyncio
from unittest.mock import patch

import test_media_lifecycle as media


class ImageAccountingTests(media.JobFixture):
    async def begin(self, count):
        self.cfg["media"]["image"]["max_units"] = 4
        self.draw.return_value = media.MeteredResult([media.PNG] * count, count)
        self.action.args["count"] = count
        self.session = self.state
        self.count = count
        return await self.schedule()

    async def check_image(self, job, attempted, confirmed, status="cancelled"):
        self.draw.assert_awaited_once()
        self.assertEqual(self.draw.await_args.args[2], self.count)
        self.assertEqual(self.host.send_media.await_count, attempted)
        self.assertFalse(self.host.sent)
        self.assertFalse(self.jobs.active)
        self.assertEqual([(r["job"], r["status"]) for r in self.jobs.recent], [(job.id, status)])
        usage, = await self.meter.overview()
        self.assertEqual((usage["used"], usage["success"], usage["unknown"],
                          usage["pending_units"], usage["pending"]), (self.count, 1, 0, 0, 0))
        with self.engine.store.connection() as db:
            events = dict(db.execute("SELECT kind,sum(n) FROM daily_events GROUP BY kind"))
            history = [r[0] for r in db.execute("SELECT text FROM messages WHERE bot=1")]
        self.assertEqual(events.get("sent_parts", 0), confirmed)
        replies = int(bool(confirmed))
        self.assertEqual(events.get("replied", 0), replies)
        self.assertEqual(history, ["[图片回复]"] * replies)
        self.assertEqual(len(self.session.replies), replies)
        self.assertEqual(bool(self.session.last_reply), bool(confirmed))
        self.assertTrue(job.task.done())

    async def interrupted(self, count, waiting, mode="shutdown"):
        gate = media.Gate()

        async def submit(*args):
            if self.host.send_media.await_count == waiting:
                await gate.pause()
            return True

        self.host.send_media.side_effect = submit
        job = await self.begin(count)
        await gate.reached()
        if mode == "shutdown":
            await asyncio.wait_for(self.engine.stop(), 5)
            self.assertTrue(job.task.cancelled())
        elif mode == "task":
            job.task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await job.task
        else:
            self.assertTrue(self.jobs.cancel(*self.key, "取消画图"))
            gate.release.set()
            await job.task
        await self.check_image(job, waiting, waiting if mode == "user" else waiting - 1)

    async def test_first_pending(self):
        await self.interrupted(1, 1)

    async def test_shutdown_second_pending(self):
        await self.interrupted(2, 2)

    async def test_task_middle_pending(self):
        await self.interrupted(3, 2, "task")

    async def test_shutdown_last_pending(self):
        await self.interrupted(4, 4)

    async def test_user_cancel_inflight_confirmed(self):
        await self.interrupted(4, 2, "user")

    async def test_cancel_during_ledger(self):
        gate = media.Gate()
        original = self.engine.store.call

        async def call(method, *args, **kwargs):
            if method == "event_count" and args[1] == "sent_parts":
                await gate.pause()
            return await original(method, *args, **kwargs)

        self.engine.store.call = call
        job = await self.begin(3)
        await gate.reached()
        job.task.cancel()
        gate.release.set()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(job.task, 5)
        await self.check_image(job, 3, 3)

    async def test_all_confirmed(self):
        job = await self.begin(4)
        await job.task
        await self.check_image(job, 4, 4, "succeeded")

    async def test_unknown_second(self):
        self.host.send_media.side_effect = [True, TimeoutError()]
        job = await self.begin(2)
        await job.task
        await self.check_image(job, 2, 1, "succeeded")

    async def test_before_first_send(self):
        gate = media.Gate()
        deliver = self.engine.conversation_media.deliver

        async def pending(*args, **kwargs):
            await gate.pause()
            return await deliver(*args, **kwargs)

        self.engine.conversation_media.deliver = pending
        job = await self.begin(1)
        await gate.reached()
        await asyncio.wait_for(self.engine.stop(), 5)
        self.assertTrue(job.task.cancelled())
        await self.check_image(job, 0, 0)

    async def test_between_confirmations(self):
        gate = media.Gate()
        authorized = self.meter.authorized

        async def check(*args):
            if self.host.send_media.await_count == 1:
                await gate.pause()
            return await authorized(*args)

        self.meter.authorized = check
        job = await self.begin(3)
        await gate.reached()
        await asyncio.wait_for(self.engine.stop(), 5)
        self.assertTrue(job.task.cancelled())
        await self.check_image(job, 1, 1)

    async def test_repeated_cancel_while_closing_partial(self):
        sending, closing = media.Gate(), media.Gate()
        original = self.engine.store.call

        async def submit(*args):
            if self.host.send_media.await_count == 2:
                await sending.pause()
            return True

        async def call(method, *args, **kwargs):
            if method == "ingest":
                await closing.pause()
            return await original(method, *args, **kwargs)

        self.host.send_media.side_effect = submit
        self.engine.store.call = call
        job = await self.begin(2)
        await sending.reached()
        job.task.cancel()
        await closing.reached()
        job.task.cancel()
        closing.release.set()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(job.task, 5)
        await self.check_image(job, 2, 1)

    async def test_shutdown_after_all_confirmed(self):
        gate = media.Gate()
        original = self.engine.store.call

        async def call(method, *args, **kwargs):
            if method == "event_count" and args[1] == "replied":
                await gate.pause()
            return await original(method, *args, **kwargs)

        self.engine.store.call = call
        job = await self.begin(1)
        await gate.reached()
        stop = asyncio.create_task(self.engine.stop())
        stop.get_loop().call_soon(gate.release.set)
        await asyncio.wait_for(stop, 5)
        self.assertTrue(job.task.cancelled())
        await self.check_image(job, 1, 1)

    async def test_rejected_second(self):
        self.host.send_media.side_effect = [True, False]
        job = await self.begin(2)
        await job.task
        await self.check_image(job, 2, 1, "succeeded")

    async def test_stalled_writer_has_bounded_cleanup(self):
        gate = media.Gate()
        original = self.engine.store.call
        closed = asyncio.Event()

        async def call(method, *args, **kwargs):
            if method == "event_count":
                try:
                    await gate.pause()
                finally:
                    closed.set()
            return await original(method, *args, **kwargs)

        self.engine.store.call = call
        job = await self.begin(1)
        await gate.reached()
        with patch("astrbot_plugin_fiyu_core.core.media_jobs.ACCOUNTING_GRACE_SECONDS", 0):
            await asyncio.wait_for(self.engine.stop(), 5)
        self.assertTrue(closed.is_set())
        self.assertTrue(job.task.cancelled())
        self.draw.assert_awaited_once()
        self.host.send_media.assert_awaited_once()
        self.assertEqual(self.jobs.recent[0]["status"], "cancelled")
        self.assertEqual(sum(c.args[1] == "accounting_timeout"
                             for c in self.engine.log.emit.call_args_list), 1)
        usage, = await self.meter.overview()
        self.assertEqual((usage["used"], usage["success"]), (1, 1))
