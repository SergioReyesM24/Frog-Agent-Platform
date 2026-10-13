import threading
import unittest
from pathlib import Path

from app.runtime.execution import (
    ExecutionResult,
    ExecutionSpec,
    LocalExecutionBackend,
)
from app.runtime.process_runner import ProcessRequest, ProcessResult


class _RecordingProcessRunner:
    def __init__(self):
        self.request = None

    async def run(self, request):
        self.request = request
        return ProcessResult(0, "out", "err", 0.25)


class LocalExecutionBackendTest(unittest.IsolatedAsyncioTestCase):
    async def test_adapts_execution_spec_to_existing_process_runner(self):
        output = lambda _stream, _text: None
        cancellation = threading.Event()
        args = ["--json"]
        environment = {"TOKEN": "secret"}
        spec = ExecutionSpec(
            executable="agent",
            args=args,
            cwd=Path("workspace"),
            timeout_seconds=30,
            env=environment,
            stdin="prompt",
            on_output=output,
            cancel_event=cancellation,
        )
        args.append("mutated")
        environment["TOKEN"] = "changed"
        runner = _RecordingProcessRunner()

        result = await LocalExecutionBackend(runner).run(spec)

        self.assertEqual(
            runner.request,
            ProcessRequest(
                executable="agent",
                args=["--json"],
                cwd=Path("workspace"),
                timeout_seconds=30,
                env={"TOKEN": "secret"},
                stdin="prompt",
                on_output=output,
                cancel_event=cancellation,
            ),
        )
        self.assertEqual(
            result,
            ExecutionResult(0, "out", "err", 0.25),
        )
        with self.assertRaises(TypeError):
            spec.env["TOKEN"] = "changed"


if __name__ == "__main__":
    unittest.main()
