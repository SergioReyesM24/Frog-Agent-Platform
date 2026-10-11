"""Opt-in smoke test against a local Linux Docker daemon.

Run with FROG_DOCKER_TESTS=1. It builds and removes only its own temporary image.
"""

import os
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from app.repositories.runtime import create_repository_runtime
from app.runtime.environment import repository_command_environment
from app.runtime.process_runner import ProcessRequest, ProcessRunner


class RecordingDockerRunner(ProcessRunner):
    def __init__(self):
        super().__init__()
        self.requests = []

    async def run(self, request):
        self.requests.append(request)
        return await super().run(request)


@unittest.skipUnless(os.environ.get("FROG_DOCKER_TESTS") == "1", "opt-in Docker smoke test")
class DockerRuntimeSmokeTest(unittest.IsolatedAsyncioTestCase):
    async def test_installs_dependencies_and_runs_red_green_with_external_reports(self):
        environment = repository_command_environment()
        runner = RecordingDockerRunner()
        with tempfile.TemporaryDirectory(prefix="frog docker smoke ") as directory:
            root = Path(directory)
            workspace = root / "work tree"
            workspace.mkdir()
            report = root / "reports"
            (workspace / "Dockerfile").write_text(
                "FROM python:3.12-slim\n"
                "WORKDIR /workspace\n"
                "RUN python -m venv .venv && .venv/bin/pip install --no-cache-dir pytest\n",
                encoding="utf-8",
            )
            test = workspace / "test_example.py"
            red_source = "def test_example():\n    assert False\n"
            test.write_text(red_source, encoding="utf-8")
            command = ["/workspace/.venv/bin/python", "-m", "pytest"]
            runtime = create_repository_runtime(
                {"repository_runtime": {
                    "mode": "docker",
                    "test_command": command,
                    "dependency_directories": [".venv"],
                    "writable_directories": [".pytest_cache"],
                }},
                "smoke", workspace, runner, environment,
            )
            try:
                prepared = await runtime.prepare(
                    workspace, timeout_seconds=300, cancel_event=None
                )
                self.assertEqual(prepared.exit_code, 0, prepared.stderr)
                test_command = [*command, "--junitxml", str(report / "results.xml")]
                red = await runtime.run_tests(
                    workspace, test_command, timeout_seconds=60,
                    cancel_event=None, report_directory=report,
                )
                self.assertEqual(red.exit_code, 1, red.stderr)
                self.assertEqual(len(ET.parse(report / "results.xml").findall(".//failure")), 1)
                self.assertEqual(test.read_text(encoding="utf-8"), red_source)
                test.write_text("def test_example():\n    assert True\n", encoding="utf-8")
                green = await runtime.run_tests(
                    workspace, test_command, timeout_seconds=60,
                    cancel_event=None, report_directory=report,
                )
                self.assertEqual(green.exit_code, 0, green.stderr)
                self.assertEqual(len(ET.parse(report / "results.xml").findall(".//failure")), 0)
                self.assertTrue(ET.parse(report / "results.xml").findall(".//testcase"))
                for request in runner.requests:
                    if request.args[0] != "run":
                        continue
                    name = request.args[request.args.index("--name") + 1]
                    remaining = await ProcessRunner().run(ProcessRequest(
                        "docker", ["ps", "-a", "--filter", f"name={name}", "--format", "{{.ID}}"],
                        cwd=root, timeout_seconds=15, env=environment,
                    ))
                    self.assertEqual(remaining.exit_code, 0, remaining.stderr)
                    self.assertEqual(remaining.stdout.strip(), "")
            finally:
                for request in runner.requests:
                    if request.args[0] == "build":
                        image = request.args[request.args.index("--tag") + 1]
                        await ProcessRunner().run(ProcessRequest(
                            "docker", ["image", "rm", image], cwd=root,
                            timeout_seconds=30, env=environment,
                        ))
