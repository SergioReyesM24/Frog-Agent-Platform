import asyncio
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from app.__main__ import main, run_server
from app.integrations.forges.bitbucket.client import BitbucketCredentials
from app.integrations.trackers.jira.client import JiraClient, JiraIssue
from app.integrations.trackers.jira.orchestrator import (
    _ServerCancellation,
    process_ready_issue,
)
from app.integrations.trackers.jira.poller import JiraPoller
from app.integrations.trackers.jira.repository_routing import (
    ConfiguredJiraRepositoryResolver,
)
from app.repositories.catalog import default_python_test_command
from app.repositories.git.workspace import GitWorkspace
from app.run_registry import RunRegistry
from app.runtime.process_runner import ProcessCancelled, ProcessRequest, ProcessRunner
from app.web.composition import create_composed_app as create_app

JIRA = JiraClient("https://jira.invalid", "test-token")


class BootstrapTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.config = Path(directory.name) / "config.json"
        credentials = patch(
            "app.integrations.forges.bitbucket.client.BitbucketCredentials.load",
            return_value=BitbucketCredentials("agent", "token"),
        )
        credentials.start()
        self.addCleanup(credentials.stop)
        self.config.write_text(
            json.dumps(
                {
                    "repositories": {
                        "one": {
                            "url": "https://example.invalid/repo.git",
                            "local_path": str(Path(directory.name) / "repo"),
                            "base_branch": "main",
                        }
                    },
                    "jira_projects": {"ABC": {"repository": "one"}},
                    "bitbucket": {"base_url": "https://bitbucket.invalid"},
                    "workspace_root": str(Path(directory.name) / "workspaces"),
                    "jira": {"jql": "project = ABC", "poll_interval_seconds": 10},
                }
            ),
            encoding="utf-8",
        )

    def test_server_wires_resolver_registry_and_stops_poller(self):
        with (
            patch.dict(
                os.environ, {"JIRA_URL": "https://jira.invalid", "JIRA_TOKEN": "x"}
            ),
            patch("app.__main__.shutil.which", return_value="codex.cmd"),
            patch("app.integrations.trackers.jira.poller.JiraPoller", wraps=JiraPoller) as build_poller,
            patch("uvicorn.run") as serve,
        ):
            run_server(self.config, None)
        app = serve.call_args.args[0]
        process = build_poller.call_args.args[2]
        self.assertEqual(serve.call_args.kwargs["workers"], 1)
        self.assertEqual(serve.call_args.kwargs["host"], "127.0.0.1")

        async def exercise():
            with patch("app.__main__.process_ready_issue") as work:
                await process("ABC-1")
            issue, resolver, tests, label, registry, cancellation = work.call_args.args
            self.assertEqual((issue, tests, label), ("ABC-1", None, "agent-ready"))
            self.assertIsInstance(resolver, ConfiguredJiraRepositoryResolver)
            self.assertIsInstance(registry, RunRegistry)
            self.assertIsInstance(cancellation, _ServerCancellation)
            async with app.router.lifespan_context(app):
                await asyncio.sleep(0)
            self.assertTrue(cancellation._stopped.is_set())

        with patch("app.integrations.trackers.jira.client.JiraClient.ready_issues_async", return_value=[]):
            asyncio.run(exercise())

    def test_server_rejects_missing_jira_or_codex_before_serving(self):
        with (
            patch("uvicorn.run") as serve,
            patch.dict(os.environ, {"JIRA_URL": "", "JIRA_TOKEN": ""}),
            self.assertRaisesRegex(ValueError, "JIRA_URL"),
        ):
            run_server(self.config, None)
        with (
            patch("uvicorn.run") as serve,
            patch.dict(
                os.environ, {"JIRA_URL": "https://jira.invalid", "JIRA_TOKEN": "x"}
            ),
            patch("app.__main__.shutil.which", return_value=None),
            self.assertRaisesRegex(RuntimeError, "Codex CLI"),
        ):
            run_server(self.config, None)
        serve.assert_not_called()

    def test_manual_cli_routes_by_issue_and_keeps_explicit_repository(self):
        for option in ([], ["--repository", "one"]):
            with (
                self.subTest(option=option),
                patch.object(
                    sys, "argv", ["app", "ABC-1", "--config", str(self.config), *option]
                ),
                patch("app.__main__.load_env"),
                patch("app.integrations.trackers.jira.client.JiraClient.from_environment", return_value=JIRA),
                patch("app.__main__.run", return_value=True) as work,
            ):
                self.assertEqual(main(), 0)
                if option:
                    self.assertIsInstance(work.call_args.args[1], GitWorkspace)
                    self.assertEqual(len(work.call_args.args), 3)
                else:
                    self.assertIsInstance(
                        work.call_args.args[1], ConfiguredJiraRepositoryResolver
                    )
                    self.assertEqual(len(work.call_args.args), 2)

        config = json.loads(self.config.read_text(encoding="utf-8"))
        config["repositories"]["one"]["remote_url"] = config["repositories"]["one"].pop(
            "url"
        )
        config["repositories"]["one"]["test_command"] = [
            default_python_test_command()[0],
            "-c",
            "pass",
        ]
        self.config.write_text(json.dumps(config), encoding="utf-8")
        with (
            patch.object(
                sys,
                "argv",
                ["app", "ABC-1", "--config", str(self.config), "--repository", "one"],
            ),
            patch("app.__main__.load_env"),
            patch("app.integrations.trackers.jira.client.JiraClient.from_environment", return_value=JIRA),
            patch("app.__main__.run", return_value=True) as work,
        ):
            self.assertEqual(main(), 0)
        self.assertEqual(
            work.call_args.args[1].url, config["repositories"]["one"]["remote_url"]
        )
        self.assertEqual(
            work.call_args.args[2],
            [default_python_test_command()[0], "-c", "pass"],
        )

    def test_explicit_repository_without_project_mapping_uses_single_repo(self):
        config = json.loads(self.config.read_text(encoding="utf-8"))
        del config["jira_projects"]
        self.config.write_text(json.dumps(config), encoding="utf-8")
        with (
            patch.object(
                sys,
                "argv",
                ["app", "ABC-1", "--config", str(self.config), "--repository", "one"],
            ),
            patch("app.__main__.load_env"),
            patch("app.integrations.trackers.jira.client.JiraClient.from_environment", return_value=JIRA),
            patch("app.__main__.run", return_value=True) as work,
        ):
            self.assertEqual(main(), 0)
        self.assertIsInstance(work.call_args.args[1], GitWorkspace)

    def test_server_explicit_repository_without_project_mapping_uses_single_repo(self):
        config = json.loads(self.config.read_text(encoding="utf-8"))
        del config["jira_projects"]
        self.config.write_text(json.dumps(config), encoding="utf-8")
        with (
            patch.dict(
                os.environ, {"JIRA_URL": "https://jira.invalid", "JIRA_TOKEN": "x"}
            ),
            patch("app.__main__.shutil.which", return_value="codex.cmd"),
            patch("app.integrations.trackers.jira.poller.JiraPoller", wraps=JiraPoller) as build_poller,
            patch("uvicorn.run"),
        ):
            run_server(self.config, "one")
        process = build_poller.call_args.args[2]

        async def exercise():
            with patch("app.__main__.process_ready_issue") as work:
                await process("ABC-1")
            self.assertIsInstance(work.call_args.args[1], GitWorkspace)
            self.assertIsInstance(work.call_args.args[2], list)

        asyncio.run(exercise())

    def test_present_but_empty_project_mapping_is_not_legacy(self):
        config = json.loads(self.config.read_text(encoding="utf-8"))
        config["jira_projects"] = {}
        self.config.write_text(json.dumps(config), encoding="utf-8")
        with (
            patch.object(sys, "argv", ["app", "ABC-1", "--config", str(self.config)]),
            patch("app.__main__.load_env"),
            patch("app.integrations.trackers.jira.client.JiraClient.from_environment", return_value=JIRA),
            patch("app.__main__.run", return_value=True) as work,
        ):
            self.assertEqual(main(), 0)
        self.assertIsInstance(work.call_args.args[1], ConfiguredJiraRepositoryResolver)
        with self.assertRaisesRegex(ValueError, "No repository configured"):
            ConfiguredJiraRepositoryResolver(config).for_issue("ABC-1")


class ShutdownTest(unittest.IsolatedAsyncioTestCase):
    async def test_lifespan_stops_and_awaits_current_issue(self):
        started = asyncio.Event()
        finished = asyncio.Event()

        async def process(issue):
            started.set()
            await finished.wait()

        async def search():
            return ["ABC-1"]

        poller = JiraPoller(60, search, process, on_stop=finished.set)
        app = create_app(poller, RunRegistry())
        async with app.router.lifespan_context(app):
            await asyncio.wait_for(started.wait(), 2)
            self.assertTrue(poller.running)
        self.assertTrue(finished.is_set())
        self.assertFalse(poller.running)
        self.assertIsNone(poller.current_issue)

    async def test_shutdown_waits_for_active_git_before_finalizing_issue(self):
        started = threading.Event()
        release = threading.Event()
        cancellation = _ServerCancellation()
        workspace_directory = tempfile.TemporaryDirectory()
        self.addCleanup(workspace_directory.cleanup)
        workspace_root = Path(workspace_directory.name)
        git = GitWorkspace(Path.cwd(), "main", workspace_root)

        def prepare(*args, **kwargs):
            started.set()
            release.wait(3)
            return Path.cwd(), "agent/ABC-1"

        registry = RunRegistry()

        async def search_ready_issue():
            return ["ABC-1"]

        async def process(issue):
            await process_ready_issue(
                issue,
                git,
                default_python_test_command(),
                registry=registry,
                cancellation=cancellation,
                jira_client=JIRA,
            )

        poller = JiraPoller(
            60,
            search_ready_issue,
            process,
            on_stop=cancellation.stop,
        )
        with (
            patch.object(GitWorkspace, "prepare", side_effect=prepare),
            patch(
                "app.integrations.trackers.jira.client.JiraClient.change_issue_label_async", return_value=True
            ),
            patch(
                "app.integrations.trackers.jira.client.JiraClient.fetch_issue",
                return_value=JiraIssue("ABC-1", "Title", "Body", "Task", ()),
            ),
            patch("app.integrations.trackers.jira.client.JiraClient.comment_on_issue"),
        ):
            task = asyncio.create_task(poller.run())
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 2))
                poller.stop()
                self.assertFalse(task.done())
            finally:
                release.set()
                await asyncio.wait_for(task, 3)
        self.assertFalse(poller.running)
        self.assertEqual(registry.get("ABC-1", source="jira", connection_id=JIRA.connection_id)["error"], "CANCELLED")

    async def test_shutdown_marks_claimed_issue_failed(self):
        registry = RunRegistry()
        cancellation = _ServerCancellation()
        started = threading.Event()
        labels = []
        workspace_directory = tempfile.TemporaryDirectory()
        self.addCleanup(workspace_directory.cleanup)
        workspace_root = Path(workspace_directory.name)

        def work(*args, **kwargs):
            started.set()
            while not cancellation._stopped.wait(0.01):
                pass
            cancellation.check()

        def label(issue, previous, next_label):
            labels.append((previous, next_label))
            return True

        async def search():
            return ["ABC-1"]

        async def process(issue):
            await process_ready_issue(
                issue,
                GitWorkspace(Path.cwd(), "main", workspace_root),
                [],
                registry=registry,
                cancellation=cancellation,
                jira_client=JIRA,
            )

        with (
            patch(
                "app.integrations.trackers.jira.client.JiraClient.change_issue_label_async", side_effect=label
            ),
            patch(
                "app.integrations.trackers.jira.client.JiraClient.fetch_issue",
                return_value=JiraIssue("ABC-1", "Title", "Body", "Bug", ()),
            ),
            patch("app.integrations.trackers.jira.orchestrator.execute_issue", side_effect=work),
            patch("app.integrations.trackers.jira.client.JiraClient.comment_on_issue") as comment,
        ):
            poller = JiraPoller(
                60,
                search,
                process,
                on_stop=cancellation.stop,
            )
            task = asyncio.create_task(poller.run())
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            poller.stop()
            await asyncio.wait_for(task, 3)
        self.assertEqual(
            labels,
            [("agent-ready", "agent-processing"), ("agent-processing", "agent-failed")],
        )
        self.assertEqual(registry.get("ABC-1", source="jira", connection_id=JIRA.connection_id)["error"], "CANCELLED")
        self.assertIn("CANCELLED", comment.call_args.args[1])

    async def test_server_process_terminates_on_stop(self):
        cancellation = _ServerCancellation()
        launched = asyncio.Event()
        original_launch = asyncio.create_subprocess_exec

        async def launch(*args, **kwargs):
            process = await original_launch(*args, **kwargs)
            launched.set()
            return process

        with patch(
            "app.runtime.process_runner.asyncio.create_subprocess_exec", side_effect=launch
        ):
            task = asyncio.create_task(
                ProcessRunner(cancellation.event).run(
                    ProcessRequest(
                        sys.executable,
                        ["-c", "import time; time.sleep(30)"],
                        Path.cwd(),
                    )
                )
            )
            await asyncio.wait_for(launched.wait(), 2)
            cancellation.stop()
            with self.assertRaises(ProcessCancelled):
                await asyncio.wait_for(task, 5)


if __name__ == "__main__":
    unittest.main()

