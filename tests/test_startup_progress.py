"""启动等待保持反馈，失败与取消不留后台操作，也不误报完成。"""
import asyncio
import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from telegg.diagnostics import startup_step, startup_context


class StartupProgressTests(unittest.IsolatedAsyncioTestCase):
    async def test_slow_operation_reports_wait_and_preserves_result(self):
        async def operation():
            await asyncio.sleep(.03)
            return 42
        output = io.StringIO()
        with patch('telegg.diagnostics.detail') as log, redirect_stdout(output):
            self.assertEqual(await startup_step('fixture', operation(), interval=.01), 42)
        self.assertIn('已等待', output.getvalue())
        self.assertTrue(any('STARTUP_READY' in c.args[0] for c in log.call_args_list))

    async def test_failure_is_preserved_and_recorded(self):
        async def operation():
            raise ValueError('synthetic failure')
        with (patch('telegg.diagnostics.detail') as log, redirect_stdout(io.StringIO()),
              self.assertRaisesRegex(ValueError, 'synthetic failure')):
            await startup_step('fixture', operation())
        self.assertTrue(any('STARTUP_FAILED' in c.args[0] for c in log.call_args_list))
        self.assertFalse(any('STARTUP_READY' in c.args[0] for c in log.call_args_list))

    async def test_cancel_stops_child_operation(self):
        entered, stopped = asyncio.Event(), asyncio.Event()
        async def operation():
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()
        with patch('telegg.diagnostics.detail'), redirect_stdout(io.StringIO()):
            task = asyncio.create_task(startup_step('fixture', operation()))
            await entered.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertTrue(stopped.is_set())

    async def test_resource_is_closed_when_body_fails(self):
        from contextlib import asynccontextmanager
        closed = []
        @asynccontextmanager
        async def resource():
            try:
                yield 42
            finally:
                closed.append(True)
        with (patch('telegg.diagnostics.detail'), redirect_stdout(io.StringIO()),
              self.assertRaisesRegex(RuntimeError, 'body failed')):
            async with startup_context('fixture', resource()) as value:
                self.assertEqual(value, 42)
                raise RuntimeError('body failed')
        self.assertEqual(closed, [True])
