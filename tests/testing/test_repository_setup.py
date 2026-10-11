import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.runtime.process_runner import ProcessResult
from app.testing.python_setup import prepare_python_workspace


class RecordingRunner:
    def __init__(self, *results):
        self.results = iter(results)
        self.requests = []

    async def run(self, request):
        self.requests.append(request)
        return next(self.results)


class DelayedRunner(RecordingRunner):
    async def run(self, request):
        self.requests.append(request)
        await asyncio.sleep(0.03)
        return ProcessResult(0, "", "", 0.03)


class PythonWorkspaceSetupTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        patcher = patch(
            "app.testing.python_setup._uv_executable", return_value="uv"
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_creates_worktree_venv_and_installs_requirements(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "requirements.txt").write_text("pytest\n", encoding="utf-8")
            runner = RecordingRunner(
                ProcessResult(0, "venv created\n", "", 0.1),
                ProcessResult(0, "dependencies installed\n", "", 0.2),
            )
            streamed = []

            result = await prepare_python_workspace(
                workspace,
                runner,
                {
                    "JIRA_TOKEN": "jira-secret",
                    "PIP_INDEX_URL": "https://index.invalid/simple",
                },
                lambda stream, value: streamed.append((stream, value)),
                30,
                None,
            )

        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.stdout, "venv created\ndependencies installed\n")
        self.assertEqual(len(runner.requests), 2)
        self.assertEqual(runner.requests[0].executable, sys.executable)
        self.assertNotIn("PIP_INDEX_URL", runner.requests[0].env)
        self.assertNotIn("JIRA_TOKEN", runner.requests[0].env)
        self.assertEqual(runner.requests[0].args[:2], ["-m", "venv"])
        self.assertEqual(runner.requests[0].args[2], str(workspace / ".venv"))
        expected_python = (
            workspace
            / ".venv"
            / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        )
        self.assertEqual(runner.requests[1].executable, "uv")
        self.assertEqual(
            runner.requests[1].args,
            [
                "--system-certs",
                "pip",
                "install",
                "--python",
                str(expected_python),
                "-r",
                "requirements.txt",
            ],
        )
        self.assertEqual(
            runner.requests[1].env,
            {
                "UV_DEFAULT_INDEX": "https://index.invalid/simple",
            },
        )

    async def test_timeout_is_shared_by_venv_creation_and_package_install(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "requirements.txt").write_text("pytest\n", encoding="utf-8")
            runner = DelayedRunner()

            result = await prepare_python_workspace(
                workspace, runner, {}, lambda *_: None, 0.2, None
            )

        self.assertEqual(result.exit_code, 0)
        self.assertEqual(len(runner.requests), 2)
        self.assertLess(runner.requests[1].timeout_seconds, 0.18)

    async def test_does_not_install_after_venv_creation_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "requirements.txt").write_text("pytest\n", encoding="utf-8")
            runner = RecordingRunner(ProcessResult(2, "", "venv failed", 0.1))

            result = await prepare_python_workspace(
                workspace, runner, {}, lambda *_: None, None, None
            )

        self.assertEqual(result.exit_code, 2)
        self.assertEqual(result.stderr, "venv failed")
        self.assertEqual(len(runner.requests), 1)

    async def test_rebuilds_existing_venv_when_python_version_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "requirements.txt").write_text("pytest\n", encoding="utf-8")
            virtual_environment = workspace / ".venv"
            interpreter = virtual_environment / (
                "Scripts/python.exe" if os.name == "nt" else "bin/python"
            )
            interpreter.parent.mkdir(parents=True)
            interpreter.touch()
            (virtual_environment / "pyvenv.cfg").write_text(
                "version = 3.14.2\n", encoding="utf-8"
            )
            runner = RecordingRunner(
                ProcessResult(0, "venv rebuilt\n", "", 0.1),
                ProcessResult(0, "dependencies installed\n", "", 0.2),
            )

            result = await prepare_python_workspace(
                workspace, runner, {}, lambda *_: None, None, None, "3.12"
            )

        self.assertEqual(result.exit_code, 0)
        self.assertEqual(
            runner.requests[0].executable,
            "py" if os.name == "nt" else "python3.12",
        )
        self.assertEqual(
            runner.requests[0].args,
            (["-3.12"] if os.name == "nt" else [])
            + ["-m", "venv", "--clear", str(virtual_environment)],
        )
        self.assertEqual(runner.requests[1].executable, "uv")

    async def test_reuses_existing_venv_with_matching_python_version(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "requirements.txt").write_text("pytest\n", encoding="utf-8")
            virtual_environment = workspace / ".venv"
            interpreter = virtual_environment / (
                "Scripts/python.exe" if os.name == "nt" else "bin/python"
            )
            interpreter.parent.mkdir(parents=True)
            interpreter.touch()
            (virtual_environment / "pyvenv.cfg").write_text(
                "version = 3.12.7\n", encoding="utf-8"
            )
            runner = RecordingRunner(ProcessResult(0, "installed\n", "", 0.1))

            result = await prepare_python_workspace(
                workspace, runner, {}, lambda *_: None, None, None, "3.12"
            )

        self.assertEqual(result.exit_code, 0)
        self.assertEqual(len(runner.requests), 1)
        self.assertEqual(runner.requests[0].executable, "uv")

    async def test_fails_clearly_when_uv_is_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "requirements.txt").write_text("pytest\n", encoding="utf-8")
            virtual_environment = workspace / ".venv"
            interpreter = virtual_environment / (
                "Scripts/python.exe" if os.name == "nt" else "bin/python"
            )
            interpreter.parent.mkdir(parents=True)
            interpreter.touch()
            runner = RecordingRunner()

            with patch(
                "app.testing.python_setup._uv_executable", return_value=None
            ):
                result = await prepare_python_workspace(
                    workspace, runner, {}, lambda *_: None, None, None
                )

        self.assertEqual(result.exit_code, 1)
        self.assertIn("uv is not installed", result.stderr)
        self.assertEqual(runner.requests, [])

    async def test_requires_a_python_dependency_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            venv_python = (
                workspace
                / ".venv"
                / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            )
            venv_python.parent.mkdir(parents=True)
            venv_python.touch()
            runner = RecordingRunner()

            result = await prepare_python_workspace(
                workspace, runner, {}, lambda *_: None, None, None
            )

        self.assertEqual(result.exit_code, 1)
        self.assertIn("requirements.txt", result.stderr)
        self.assertEqual(runner.requests, [])

    async def test_prefers_requirements_lock_over_unlocked_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "requirements.txt").write_text("pytest\n", encoding="utf-8")
            (workspace / "requirements.lock").write_text("pytest==8.4.2\n", encoding="utf-8")
            runner = RecordingRunner(
                ProcessResult(0, "venv created\n", "", 0.1),
                ProcessResult(0, "locked dependencies installed\n", "", 0.2),
            )

            result = await prepare_python_workspace(
                workspace, runner, {}, lambda *_: None, 30, None
            )

        self.assertEqual(result.exit_code, 0)
        self.assertEqual(runner.requests[1].args[-1], "requirements.lock")

    async def test_uv_project_uses_locked_sync(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "pyproject.toml").write_text("[project]\nname='repo'\n", encoding="utf-8")
            (workspace / "uv.lock").write_text("version = 1\n", encoding="utf-8")
            runner = RecordingRunner(
                ProcessResult(0, "venv created\n", "", 0.1),
                ProcessResult(0, "locked project installed\n", "", 0.2),
            )

            result = await prepare_python_workspace(
                workspace, runner, {}, lambda *_: None, 30, None
            )

        self.assertEqual(result.exit_code, 0)
        self.assertEqual(
            runner.requests[1].args,
            [
                "sync",
                "--locked",
                "--python",
                str(workspace / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")),
            ],
        )
