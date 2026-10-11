import asyncio
import os
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.repositories.runtime import create_repository_runtime
from app.runtime.process_runner import ProcessRequest, ProcessResult, RunCancelled


class RecordingRunner:
    def __init__(self, *results):
        self.results = iter(results)
        self.requests: list[ProcessRequest] = []
        self.build_context: dict[str, bytes] | None = None

    async def run(self, request: ProcessRequest) -> ProcessResult:
        self.requests.append(request)
        if "build" in request.args:
            context = Path(request.args[-1])
            self.build_context = {
                str(path.relative_to(context)).replace("\\", "/"): path.read_bytes()
                for path in context.rglob("*")
                if path.is_file() and not path.is_symlink()
            }
        result = next(self.results)
        if isinstance(result, BaseException):
            raise result
        return result


class MountpointRecordingRunner(RecordingRunner):
    def __init__(self, expected_mountpoints, *results):
        super().__init__(*results)
        self.expected_mountpoints = tuple(expected_mountpoints)
        self.mountpoints_during_run = None

    async def run(self, request: ProcessRequest) -> ProcessResult:
        if request.args and request.args[0] == "run":
            self.mountpoints_during_run = {
                relative: {
                    "is_dir": (request.cwd / relative).is_dir(),
                    "files": sorted(
                        path.relative_to(request.cwd / relative).as_posix()
                        for path in (request.cwd / relative).rglob("*")
                        if path.is_file()
                    ),
                }
                for relative in self.expected_mountpoints
            }
        return await super().run(request)


def docker_runtime(**overrides):
    settings = {
        "mode": "docker",
        "dockerfile": "Dockerfile",
        "container_workspace": "/workspace",
        "test_command": ["python", "-m", "pytest"],
        **overrides,
    }
    if settings.get("image") is not None and "dockerfile" not in overrides:
        settings.pop("dockerfile")
    return settings


def link_external_directory(workspace: Path, target: Path) -> Path:
    link = workspace / "external"
    if os.name == "nt":
        command = f'mklink /J "{link}" "{target}"'
        result = subprocess.run(
            command,
            shell=True,
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            raise unittest.SkipTest(f"Could not create a Windows junction: {result.stderr}")
    else:
        link.symlink_to(target, target_is_directory=True)
    return link


class RepositoryRuntimeFactoryTest(unittest.TestCase):
    def test_explicit_allowlist_cannot_forward_tracker_credentials(self):
        from app.runtime.redaction import redactions
        redactions.register_authentication_environment({}, names=("CUSTOM_TRACKER_AUTH",), purpose="test adapter")
        with tempfile.TemporaryDirectory() as directory:
            runner = RecordingRunner()
            for name in ("JIRA_TOKEN", "LINEAR_TOKEN", "GIT_PASSWORD", "CUSTOM_TRACKER_AUTH", "OPENAI_API_KEY"):
                with self.subTest(name=name), self.assertRaisesRegex(ValueError, "credentials"):
                    create_repository_runtime(
                        {"repository_runtime": docker_runtime(image="tests:1", environment=[name])},
                        "backend", Path(directory), runner, {name: "private"},
                    )
            self.assertEqual(runner.requests, [])

    def test_absent_or_local_settings_keep_legacy_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            runner = RecordingRunner()

            self.assertIsNone(
                create_repository_runtime({}, "backend", workspace, runner, {})
            )
            self.assertIsNone(
                create_repository_runtime(
                    {"repository_runtime": {"mode": "local"}},
                    "backend",
                    workspace,
                    runner,
                    {},
                )
            )
            self.assertEqual(runner.requests, [])

    def test_repository_override_replaces_global_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "Dockerfile").write_text("FROM python:3.12\n")
            runner = RecordingRunner()

            selected = create_repository_runtime(
                {
                    "repository_runtime": docker_runtime(image="global:latest"),
                    "repositories": {"backend": {"runtime": {"mode": "local"}}},
                },
                "backend",
                workspace,
                runner,
                {},
            )

        self.assertIsNone(selected)

    def test_missing_dockerfile_reports_detected_manifests_without_host_install(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "package.json").write_text('{"scripts":{}}', encoding="utf-8")
            runner = RecordingRunner()

            with self.assertRaisesRegex(ValueError, "Node package.json") as error:
                create_repository_runtime(
                    {"repository_runtime": docker_runtime()},
                    "frontend",
                    workspace,
                    runner,
                    {},
                )

        self.assertIn("no Dockerfile was generated automatically", str(error.exception))
        self.assertIn("prepared image", str(error.exception))
        self.assertEqual(runner.requests, [])

    def test_rejects_ambiguous_runtime_configuration_and_traversal_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "Dockerfile").write_text("FROM python:3.12\n")
            runner = RecordingRunner()
            invalid_settings = [
                docker_runtime(test_command="python -m pytest"),
                docker_runtime(environment=["TOKEN=secret"]),
                docker_runtime(dependency_directories=["../outside"]),
                docker_runtime(test_command=["python\0bad"]),
                docker_runtime(container_workspace="/reports"),
                docker_runtime(container_workspace="/tmp/workspace"),
                docker_runtime(container_workspace="/work\\space"),
                docker_runtime(
                    dependency_directories=["target"], writable_directories=["target"]
                ),
                docker_runtime(dockerfile="../Dockerfile"),
                docker_runtime(image="python:3.12", build_target="tests"),
                docker_runtime(image="python:3.12", dockerfile="Dockerfile"),
                {"mode": "auto", "test_command": ["python", "-m", "pytest"]},
                {"mode": "docker", "unexpected": True},
            ]

            for settings in invalid_settings:
                with self.subTest(settings=settings), self.assertRaises(ValueError):
                    create_repository_runtime(
                        {"repository_runtime": settings},
                        "backend",
                        workspace,
                        runner,
                        {},
                    )

    def test_rejects_dockerfile_and_dependency_paths_through_external_directory_link(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "repo"
            workspace.mkdir()
            external = root / "external-target"
            external.mkdir()
            (external / "Dockerfile").write_text("FROM python:3.12\n")
            (external / "node_modules").mkdir()
            link_external_directory(workspace, external)
            runner = RecordingRunner()

            invalid = (
                docker_runtime(dockerfile="external/Dockerfile"),
                docker_runtime(
                    image="node-tests:1",
                    dependency_directories=["external/node_modules"],
                ),
            )
            for settings in invalid:
                with self.subTest(settings=settings), self.assertRaisesRegex(
                    ValueError, "resolve within the repository workspace"
                ):
                    create_repository_runtime(
                        {"repository_runtime": settings},
                        "repo",
                        workspace,
                        runner,
                        {},
                    )

        self.assertEqual(runner.requests, [])


class DockerRepositoryRuntimeTest(unittest.IsolatedAsyncioTestCase):
    async def test_mountpoints_are_created_for_run_and_only_owned_empty_dirs_removed(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / "workspace"
            workspace.mkdir()
            target = workspace / "target"
            target.mkdir()
            (target / "keep.txt").write_text("existing target", encoding="utf-8")
            existing_dependencies = workspace / "deps" / "node_modules"
            existing_dependencies.mkdir(parents=True)
            (existing_dependencies / "keep.txt").write_text(
                "existing dependency", encoding="utf-8"
            )
            tests = workspace / "tests"
            tests.mkdir()
            test_file = tests / "test_sample.py"
            test_file.write_text("def test_sample(): pass\n", encoding="utf-8")
            mountpoints = ["cache/downloads", "deps/node_modules", "target"]
            runner = MountpointRecordingRunner(
                mountpoints,
                ProcessResult(0, "linux\n", "", 0.01),
                ProcessResult(0, "pulled\n", "", 0.01),
                ProcessResult(0, "tests passed\n", "", 0.01),
            )
            runtime = create_repository_runtime(
                {
                    "repository_runtime": docker_runtime(
                        image="tests:1",
                        dependency_directories=["cache/downloads", "deps/node_modules"],
                        writable_directories=["target"],
                    )
                },
                "repo",
                workspace,
                runner,
                {},
            )
            await runtime.prepare(workspace, timeout_seconds=10, cancel_event=None)

            with patch("app.repositories.runtime.ProcessRunner") as cleanup_runner_type:
                cleanup_runner_type.return_value.run = unittest.mock.AsyncMock(
                    return_value=ProcessResult(0, "", "", 0.01)
                )
                result = await runtime.run_tests(
                    workspace, timeout_seconds=30, cancel_event=None
                )

            self.assertEqual(result.exit_code, 0)
            self.assertEqual(
                runner.mountpoints_during_run,
                {
                    "cache/downloads": {"is_dir": True, "files": []},
                    "deps/node_modules": {"is_dir": True, "files": ["keep.txt"]},
                    "target": {"is_dir": True, "files": ["keep.txt"]},
                },
            )
            self.assertFalse((workspace / "cache").exists())
            self.assertEqual(
                (target / "keep.txt").read_text(encoding="utf-8"), "existing target"
            )
            self.assertEqual(
                (existing_dependencies / "keep.txt").read_text(encoding="utf-8"),
                "existing dependency",
            )
            self.assertEqual(
                test_file.read_text(encoding="utf-8"), "def test_sample(): pass\n"
            )
            self.assertIn(
                "type=bind,source=" + str(workspace) + ",target=/workspace,readonly",
                runner.requests[-1].args,
            )
            self.assertEqual(cleanup_runner_type.return_value.run.await_count, 1)

    async def test_mountpoints_created_for_cancelled_run_are_removed(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / "workspace"
            workspace.mkdir()
            mountpoints = [".venv", "build/obj"]
            runner = MountpointRecordingRunner(
                mountpoints,
                ProcessResult(0, "linux\n", "", 0.01),
                ProcessResult(0, "pulled\n", "", 0.01),
                RunCancelled("cancelled"),
            )
            runtime = create_repository_runtime(
                {
                    "repository_runtime": docker_runtime(
                        image="tests:1",
                        dependency_directories=[".venv"],
                        writable_directories=["build/obj"],
                    )
                },
                "repo",
                workspace,
                runner,
                {},
            )
            await runtime.prepare(workspace, timeout_seconds=10, cancel_event=None)

            with patch("app.repositories.runtime.ProcessRunner") as cleanup_runner_type:
                cleanup_runner_type.return_value.run = unittest.mock.AsyncMock(
                    return_value=ProcessResult(0, "", "", 0.01)
                )
                with self.assertRaises(RunCancelled):
                    await runtime.run_tests(
                        workspace, timeout_seconds=30, cancel_event=threading.Event()
                    )

                self.assertEqual(
                    runner.mountpoints_during_run,
                    {
                        ".venv": {"is_dir": True, "files": []},
                        "build/obj": {"is_dir": True, "files": []},
                    },
                )
                self.assertFalse((workspace / ".venv").exists())
                self.assertFalse((workspace / "build").exists())
                self.assertEqual(cleanup_runner_type.return_value.run.await_count, 1)

    async def test_preparation_shares_one_timeout_budget_across_docker_commands(self):
        clock = {"now": 0.0}

        class TimedRunner(RecordingRunner):
            async def run(self, request):
                result = await super().run(request)
                clock["now"] += 4.0
                return result

        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            runner = TimedRunner(
                ProcessResult(0, "linux\n", "", 4),
                ProcessResult(0, "pulled\n", "", 4),
            )
            runtime = create_repository_runtime(
                {"repository_runtime": docker_runtime(image="pytest-image:1")},
                "backend", workspace, runner, {},
            )
            with patch(
                "app.repositories.runtime.time",
                SimpleNamespace(monotonic=lambda: clock["now"]),
            ):
                result = await runtime.prepare(
                    workspace, timeout_seconds=10, cancel_event=None
                )

        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.duration_seconds, 8)
        self.assertEqual(runner.requests[0].timeout_seconds, 10)
        self.assertEqual(runner.requests[1].timeout_seconds, 6)

    async def test_build_context_excludes_external_directory_symlink_or_junction(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "repo"
            workspace.mkdir()
            (workspace / "Dockerfile").write_text("FROM python:3.12\n")
            external = root / "private-target"
            external.mkdir()
            (external / "credential.txt").write_text("must never enter context", encoding="utf-8")
            link_external_directory(workspace, external)
            runner = RecordingRunner(
                ProcessResult(0, "linux\n", "", 0.01),
                ProcessResult(0, "built\n", "", 0.01),
            )
            runtime = create_repository_runtime(
                {"repository_runtime": docker_runtime()},
                "backend",
                workspace,
                runner,
                {},
            )

            result = await runtime.prepare(
                workspace, timeout_seconds=15, cancel_event=None
            )

        self.assertEqual(result.exit_code, 0)
        self.assertIsNotNone(runner.build_context)
        self.assertNotIn("external/credential.txt", runner.build_context)
        self.assertNotIn("credential.txt", runner.build_context)

    async def test_build_context_excludes_credentials_git_and_installed_dependencies(self):
        with tempfile.TemporaryDirectory(prefix="repository with spaces ") as directory:
            workspace = Path(directory) / "repo"
            workspace.mkdir()
            (workspace / "Dockerfile").write_text("FROM python:3.12\n")
            (workspace / ".dockerignore").write_text("private-data/\n", encoding="utf-8")
            (workspace / "requirements.txt").write_text("pytest\n", encoding="utf-8")
            for relative in (
                ".env", ".env.local", ".git/config", ".venv/pyvenv.cfg",
                "node_modules/package.json", "private-data/keep-out.txt",
            ):
                path = workspace / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("secret or local dependency", encoding="utf-8")
            runner = RecordingRunner(
                ProcessResult(0, "linux\n", "", 0.01),
                ProcessResult(0, "built\n", "", 0.01),
            )

            runtime = create_repository_runtime(
                {"repository_runtime": docker_runtime()},
                "backend",
                workspace,
                runner,
                {},
            )
            result = await runtime.prepare(
                workspace, timeout_seconds=15, cancel_event=None
            )

        self.assertEqual(result.exit_code, 0)
        self.assertEqual(runner.requests[0].args, ["info", "--format", "{{.OSType}}"])
        self.assertIsNotNone(runner.build_context)
        self.assertIn(".dockerignore", runner.build_context)
        self.assertIn("requirements.txt", runner.build_context)
        for excluded in (".env", ".env.local", ".git/config", ".venv/pyvenv.cfg", "node_modules/package.json"):
            self.assertNotIn(excluded, runner.build_context)
        self.assertEqual(
            runner.build_context[".dockerignore"].decode("utf-8").splitlines(),
            ["private-data/"],
        )
        self.assertTrue(any("build" in request.args for request in runner.requests))
        build_request = next(request for request in runner.requests if "build" in request.args)
        self.assertFalse(Path(build_request.args[-1]).exists())

    async def test_unavailable_daemon_fails_without_host_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "Dockerfile").write_text("FROM python:3.12\n")
            runner = RecordingRunner(ProcessResult(1, "", "daemon unavailable", 0.01))
            runtime = create_repository_runtime(
                {"repository_runtime": docker_runtime()},
                "backend",
                workspace,
                runner,
                {},
            )

            result = await runtime.prepare(
                workspace, timeout_seconds=1, cancel_event=None
            )

        self.assertEqual(result.exit_code, 1)
        self.assertIn("daemon unavailable", result.stderr)
        self.assertEqual(len(runner.requests), 1)
        self.assertEqual(runner.requests[0].executable, "docker")

    async def test_failed_reprepare_invalidates_previous_image(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            runner = RecordingRunner(
                ProcessResult(0, "linux\n", "", 0.01),
                ProcessResult(0, "pulled\n", "", 0.01),
                ProcessResult(1, "", "daemon disappeared", 0.01),
            )
            runtime = create_repository_runtime(
                {"repository_runtime": docker_runtime(image="pytest-image:1")},
                "backend",
                workspace,
                runner,
                {},
            )

            self.assertEqual(
                (await runtime.prepare(workspace, timeout_seconds=10, cancel_event=None)).exit_code,
                0,
            )
            failed = await runtime.prepare(
                workspace, timeout_seconds=10, cancel_event=None
            )
            not_prepared = await runtime.run_tests(
                workspace, timeout_seconds=10, cancel_event=None
            )

        self.assertNotEqual(failed.exit_code, 0)
        self.assertIn("daemon is unavailable", failed.stderr)
        self.assertIn("not prepared", not_prepared.stderr)
        self.assertEqual(len(runner.requests), 3)

    async def test_uses_read_only_workspace_mount_explicit_environment_and_report_mount(self):
        with tempfile.TemporaryDirectory(prefix="repo with spaces ") as directory:
            workspace = Path(directory) / "work tree"
            workspace.mkdir()
            report_root = Path(directory) / "host reports"
            settings = docker_runtime(
                image="pytest-image:1",
                environment=["PACKAGE_INDEX_TOKEN", "CI"],
                dependency_directories=["node_modules", ".venv"],
                writable_directories=["target", "build"],
            )
            runner = RecordingRunner(
                ProcessResult(0, "linux\n", "", 0.01),
                ProcessResult(0, "pulled\n", "", 0.01),
                ProcessResult(0, "2 passed\n", "", 0.01),
            )
            runtime = create_repository_runtime(
                {"repository_runtime": settings},
                "frontend",
                workspace,
                runner,
                {"PACKAGE_INDEX_TOKEN": "secret", "CI": "true", "JIRA_TOKEN": "hidden"},
            )
            await runtime.prepare(workspace, timeout_seconds=15, cancel_event=None)
            with patch("app.repositories.runtime.ProcessRunner") as cleanup_runner_type:
                cleanup_runner_type.return_value.run = unittest.mock.AsyncMock(
                    return_value=ProcessResult(0, "", "", 0.01)
                )
                result = await runtime.run_tests(
                    workspace,
                    [
                        "pytest",
                        "--junitxml",
                        str(report_root / "results.xml"),
                        "--junitxml=" + str(report_root / "results.xml"),
                    ],
                    timeout_seconds=45,
                    cancel_event=None,
                    report_directory=report_root,
                )

        self.assertEqual(result.exit_code, 0)
        request = runner.requests[-1]
        args = request.args
        self.assertEqual(request.executable, "docker")
        self.assertEqual(request.cwd, workspace)
        self.assertEqual(request.env, {"PACKAGE_INDEX_TOKEN": "secret", "CI": "true"})
        self.assertIn("type=bind,source=" + str(workspace) + ",target=/workspace,readonly", args)
        self.assertIn("type=bind,source=" + str(report_root) + ",target=/reports", args)
        self.assertIn("/reports/results.xml", args)
        self.assertIn("--junitxml=/reports/results.xml", args)
        self.assertIn("node_modules", " ".join(args))
        self.assertIn(".venv", " ".join(args))
        self.assertIn("target", " ".join(args))
        self.assertIn("build", " ".join(args))
        self.assertIn("--init", args)
        self.assertIn("PACKAGE_INDEX_TOKEN", args)
        self.assertIn("CI", args)
        self.assertNotIn("JIRA_TOKEN", args)
        self.assertNotIn("PACKAGE_INDEX_TOKEN=secret", args)
        self.assertNotIn("JIRA_TOKEN", " ".join(args))
        self.assertEqual(
            cleanup_runner_type.return_value.run.await_args.args[0].args,
            ["rm", "--force", "--volumes", args[args.index("--name") + 1]],
        )

    async def test_cleans_up_named_container_after_timeout_and_cancellation(self):
        outcomes = (
            ProcessResult(None, "", "timed out", 0.1, True),
            RunCancelled("cancelled"),
            asyncio.CancelledError(),
        )
        for outcome in outcomes:
            with self.subTest(outcome=type(outcome).__name__), tempfile.TemporaryDirectory() as directory:
                workspace = Path(directory)
                runner = RecordingRunner(
                    ProcessResult(0, "linux\n", "", 0.01),
                    ProcessResult(0, "pulled\n", "", 0.01),
                    outcome,
                )
                runtime = create_repository_runtime(
                    {"repository_runtime": docker_runtime(image="pytest-image:1")},
                    "backend",
                    workspace,
                    runner,
                    {},
                )
                await runtime.prepare(workspace, timeout_seconds=15, cancel_event=None)

                with patch("app.repositories.runtime.ProcessRunner") as cleanup_runner_type:
                    cleanup_runner_type.return_value.run = unittest.mock.AsyncMock(
                        return_value=ProcessResult(0, "", "", 0.01)
                    )
                    if isinstance(outcome, ProcessResult):
                        result = await runtime.run_tests(
                            workspace, timeout_seconds=0.1, cancel_event=threading.Event()
                        )
                        self.assertTrue(result.timed_out)
                    else:
                        with self.assertRaises(type(outcome)):
                            await runtime.run_tests(
                                workspace, timeout_seconds=1, cancel_event=threading.Event()
                            )

                run_request = runner.requests[-1]
                container_name = run_request.args[run_request.args.index("--name") + 1]
                cleanup_request = cleanup_runner_type.return_value.run.await_args.args[0]
                self.assertEqual(
                    cleanup_request.args,
                    ["rm", "--force", "--volumes", container_name],
                )
                self.assertEqual(cleanup_request.cancel_event, None)

    async def test_report_mount_cannot_overlap_workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace"
            workspace.mkdir()
            runner = RecordingRunner(
                ProcessResult(0, "linux\n", "", 0.01),
                ProcessResult(0, "pulled\n", "", 0.01),
            )
            runtime = create_repository_runtime(
                {"repository_runtime": docker_runtime(image="pytest-image:1")},
                "backend",
                workspace,
                runner,
                {},
            )
            await runtime.prepare(workspace, timeout_seconds=10, cancel_event=None)

            for report in (workspace, workspace / "reports", root):
                with self.subTest(report=report):
                    result = await runtime.run_tests(
                        workspace,
                        timeout_seconds=10,
                        cancel_event=None,
                        report_directory=report,
                    )
                    self.assertNotEqual(result.exit_code, 0)
                    self.assertIn("must not overlap", result.stderr)

        self.assertEqual(len(runner.requests), 2)


if __name__ == "__main__":
    unittest.main()
