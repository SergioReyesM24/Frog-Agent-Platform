import asyncio
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from app.runtime.process_runner import (
    ProcessCancelled,
    ProcessRequest,
    ProcessRunner,
    RunCancelled,
)


class ProcessRunnerTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.cwd = Path(directory.name)

    def request(self, code, *args, **options):
        return ProcessRequest(sys.executable, ["-c", code, *args], self.cwd, **options)

    async def test_success_and_captured_output(self):
        result = await ProcessRunner().run(
            self.request(
                "import sys; print('hello'); print('warning', file=sys.stderr)"
            )
        )
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.stdout.strip(), "hello")
        self.assertEqual(result.stderr.strip(), "warning")
        self.assertFalse(result.timed_out)
        self.assertGreaterEqual(result.duration_seconds, 0)

    async def test_nonzero_exit_is_result(self):
        result = await ProcessRunner().run(self.request("import sys; sys.exit(7)"))
        self.assertEqual(result.exit_code, 7)
        self.assertFalse(result.timed_out)

    async def test_separate_arguments_with_spaces(self):
        result = await ProcessRunner().run(
            self.request("import sys; print(repr(sys.argv[1:]))", "two words", "a&b")
        )
        self.assertEqual(result.stdout.strip(), "['two words', 'a&b']")

    async def test_cwd_environment_and_stdin(self):
        request = self.request(
            "import os, sys; print(os.getcwd()); print(os.environ['RUNNER_TEST']); "
            "print(sys.stdin.read())",
            env={**os.environ, "RUNNER_TEST": "passed"},
            stdin="input text",
        )
        result = await ProcessRunner().run(request)
        lines = result.stdout.splitlines()
        self.assertEqual(Path(lines[0]).resolve(), self.cwd.resolve())
        self.assertEqual(lines[1:], ["passed", "input text"])

    async def test_utf8_and_invalid_bytes_are_replaced(self):
        result = await ProcessRunner().run(
            self.request(
                "import sys; sys.stdout.buffer.write(b'caf\\xc3\\xa9\\xff'); "
                "sys.stderr.buffer.write(b'\\xfe')"
            )
        )
        self.assertEqual(result.stdout, "caf\u00e9\ufffd")
        self.assertEqual(result.stderr, "\ufffd")

    async def test_timeout_kills_process_and_returns_partial_output(self):
        result = await asyncio.wait_for(
            ProcessRunner().run(
                self.request(
                    "import sys, time; print('before', flush=True); "
                    "print('error', file=sys.stderr, flush=True); time.sleep(30)",
                    timeout_seconds=0.15,
                )
            ),
            5,
        )
        self.assertTrue(result.timed_out)
        self.assertIsNone(result.exit_code)
        self.assertEqual(result.stdout.strip(), "before")
        self.assertEqual(result.stderr.strip(), "error")
        self.assertLess(result.duration_seconds, 5)

    async def test_nonexistent_executable_has_context(self):
        request = ProcessRequest("missing-process-runner-executable-9876", [], self.cwd)
        with self.assertRaisesRegex(OSError, "missing-process-runner-executable-9876"):
            await ProcessRunner().run(request)

    async def test_task_cancellation_reaps_process(self):
        started = asyncio.Event()
        spawned = []
        launch = asyncio.create_subprocess_exec

        async def capture(*args, **options):
            process = await launch(*args, **options)
            spawned.append(process)
            started.set()
            return process

        with patch(
            "app.runtime.process_runner.asyncio.create_subprocess_exec", side_effect=capture
        ):
            task = asyncio.create_task(
                ProcessRunner().run(self.request("import time; time.sleep(30)"))
            )
            await asyncio.wait_for(started.wait(), 3)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(task, 5)
        self.assertIsNotNone(spawned[0].returncode)

    async def test_external_event_reaps_process(self):
        stop = threading.Event()
        started = asyncio.Event()
        spawned = []
        launch = asyncio.create_subprocess_exec

        async def capture(*args, **options):
            process = await launch(*args, **options)
            spawned.append(process)
            started.set()
            return process

        with patch(
            "app.runtime.process_runner.asyncio.create_subprocess_exec", side_effect=capture
        ):
            task = asyncio.create_task(
                ProcessRunner(stop).run(self.request("import time; time.sleep(30)"))
            )
            await asyncio.wait_for(started.wait(), 3)
            stop.set()
            with self.assertRaises(ProcessCancelled):
                await asyncio.wait_for(task, 5)
        self.assertIsNotNone(spawned[0].returncode)

    async def test_run_cancel_event_reaps_only_the_work_item_process(self):
        cancel = threading.Event()
        started = asyncio.Event()
        spawned = []
        launch = asyncio.create_subprocess_exec

        async def capture(*args, **options):
            process = await launch(*args, **options)
            spawned.append(process)
            started.set()
            return process

        with patch(
            "app.runtime.process_runner.asyncio.create_subprocess_exec", side_effect=capture
        ):
            task = asyncio.create_task(
                ProcessRunner().run(
                    self.request("import time; time.sleep(30)", cancel_event=cancel)
                )
            )
            await asyncio.wait_for(started.wait(), 3)
            cancel.set()
            with self.assertRaises(RunCancelled):
                await asyncio.wait_for(task, 5)
        self.assertIsNotNone(spawned[0].returncode)

    async def test_preexisting_stop_does_not_launch(self):
        stop = threading.Event()
        stop.set()
        with (
            patch("app.runtime.process_runner.asyncio.create_subprocess_exec") as launch,
            self.assertRaises(ProcessCancelled),
        ):
            await ProcessRunner(stop).run(self.request("pass"))
        launch.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows tree termination")
    async def test_windows_starts_group_and_uses_taskkill_on_timeout(self):
        launch = asyncio.create_subprocess_exec
        commands = []

        async def capture(*args, **options):
            commands.append((args, options))
            return await launch(*args, **options)

        with patch(
            "app.runtime.process_runner.asyncio.create_subprocess_exec", side_effect=capture
        ):
            result = await ProcessRunner().run(
                self.request("import time; time.sleep(30)", timeout_seconds=0.15)
            )
        self.assertTrue(result.timed_out)
        self.assertEqual(
            commands[0][1]["creationflags"], subprocess.CREATE_NEW_PROCESS_GROUP
        )
        self.assertEqual(commands[1][0][:2], ("taskkill", "/PID"))
        self.assertEqual(commands[1][0][-2:], ("/T", "/F"))


if __name__ == "__main__":
    unittest.main()
