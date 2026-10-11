import asyncio
import unittest

from app.runtime.async_bridge import run_coroutine_sync


class AsyncRuntimeTest(unittest.IsolatedAsyncioTestCase):
    async def test_nested_loop_runs_in_an_independent_loop(self):
        caller_loop = asyncio.get_running_loop()

        async def operation():
            self.assertIsNot(asyncio.get_running_loop(), caller_loop)
            await asyncio.sleep(0)
            return 42

        self.assertEqual(run_coroutine_sync(operation()), 42)

    async def test_nested_loop_propagates_error_and_cancellation(self):
        for error in (ValueError("failure"), asyncio.CancelledError("cancelled")):

            async def operation(failure=error):
                raise failure

            with (
                self.subTest(error=type(error)),
                self.assertRaises(type(error)) as raised,
            ):
                run_coroutine_sync(operation())
            self.assertIs(raised.exception, error)
