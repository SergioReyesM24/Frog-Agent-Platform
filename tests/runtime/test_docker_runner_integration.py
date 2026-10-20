"""Opt-in end-to-end test for the real Linux runner image and Docker daemon.

Set FROG_AGENT_RUNNER_IMAGE to a locally built image to run this test. It uses
a temporary bare Git remote, a fake Linear endpoint, and a fake CLI backend;
no third-party credentials or services are contacted.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar
from uuid import uuid4

from app.domain import RunIdentity, WorkItem, WorkKind
from app.repositories.git.workspace import GitWorkspace
from app.run_registry import RunRegistry
from app.runtime.agent_runner import (
    AgentExecutionSpec,
    LocalRunnerContext,
    run_persisted_execution,
)
from app.runtime.docker_runner import DockerAgentRunner, DockerRunnerSettings
from app.runtime.process_runner import ProcessRunner
from app.storage.persistence import RunStore
from app.workflows.models import AgentStep, Workflow
from app.workflows.tasks import TaskExecutionPlan

from .github_publication_server import GitHubHandler


class _LinearHandler(BaseHTTPRequestHandler):
    comments: ClassVar[list[dict]] = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length))
        if "FrogReportComments" in payload.get("query", ""):
            response = {"data": {"issue": {"comments": {"nodes": [
                {"id": str(index), "body": row["body"]} for index, row in enumerate(self.comments)
            ], "pageInfo": {"hasNextPage": False, "endCursor": None}}}}}
        elif "AgentIssueLabels" in payload.get("query", ""):
            response = {"data": {"issue": {"labels": {"nodes": [{"id": "processing", "name": "agent-processing"}]}}}}
        elif "AgentFindLabel" in payload.get("query", ""):
            response = {"data": {"issueLabels": {"nodes": [{"id": "done", "name": payload["variables"]["name"], "team": {"id": "team"}}]}}}
        elif "AgentUpdateIssueLabels" in payload.get("query", ""):
            response = {"data": {"issueUpdate": {"success": True}}}
        else:
            comment = payload["variables"]["input"]
            self.comments.append(comment)
            response = {
            "data": {
                "commentCreate": {
                    "success": True,
                    "comment": {"id": "integration-comment", "body": comment["body"]},
                }
            }
        }
        body = json.dumps(response).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        return


@unittest.skipUnless(
    os.environ.get("FROG_AGENT_RUNNER_IMAGE"),
    "set FROG_AGENT_RUNNER_IMAGE to run the real Docker integration test",
)
class DockerRunnerIntegrationTest(unittest.TestCase):
    def test_full_workflow_runs_from_remote_sha_and_reports_to_control_plane_state(self):
        self._exercise_workflow("success")

    def test_killed_container_keeps_received_history_and_reports_failure(self):
        self._exercise_workflow("killed")

    def test_server_restart_reattaches_live_container_without_duplicate_effects(self):
        self._exercise_workflow("server-restart")

    def test_server_recovers_container_that_finished_while_offline(self):
        self._exercise_workflow("finished-offline")

    def test_server_adopts_pr_created_before_database_confirmation(self):
        self._exercise_workflow("pr-confirmation-lost")

    def test_server_adopts_comment_published_before_database_confirmation(self):
        self._exercise_workflow("report-confirmation-lost")

    def test_server_recovers_created_container_before_first_spec_download(self):
        self._exercise_workflow("bootstrap-restart")

    def _exercise_workflow(self, outcome):
        temporary = tempfile.TemporaryDirectory(prefix="frog-docker-e2e-")
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        data = root / "state"
        data.mkdir()
        host_workspace = root / "host-workspaces"
        host_workspace.mkdir()
        bare_root = root / "git"
        bare_root.mkdir()
        remote = bare_root / "repo.git"
        working = root / "seed"
        working.mkdir()

        _git(["init", "--bare", "--initial-branch=main", str(remote)])
        _git(["init", "--initial-branch=main"], cwd=working)
        _git(["config", "user.name", "Docker integration"], cwd=working)
        _git(["config", "user.email", "docker@example.invalid"], cwd=working)
        (working / "README.md").write_text("base\n", encoding="utf-8")
        _git(["add", "README.md"], cwd=working)
        _git(["commit", "-m", "base"], cwd=working)
        _git(["remote", "add", "origin", str(remote)], cwd=working)
        _git(["push", "origin", "main"], cwd=working)
        base_sha = _git(["rev-parse", "HEAD"], cwd=working)

        git_port = _free_port()
        daemon = subprocess.Popen(
            [
                "git",
                "daemon",
                "--reuseaddr",
                "--export-all",
                "--enable=receive-pack",
                f"--base-path={bare_root}",
                "--listen=0.0.0.0",
                f"--port={git_port}",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(_stop_process, daemon)
        _wait_for_port(git_port, daemon)
        host_name = "host.docker.internal"
        clone_url = f"git://{host_name}:{git_port}/repo.git"

        _LinearHandler.comments = []
        linear_server = ThreadingHTTPServer(("0.0.0.0", 0), _LinearHandler)
        linear_thread = threading.Thread(target=linear_server.serve_forever, daemon=True)
        linear_thread.start()
        self.addCleanup(_stop_http_server, linear_server, linear_thread)
        linear_port = linear_server.server_address[1]

        database = data / "orchestrator.db"
        store = RunStore(database)
        self.addCleanup(store.close)
        environment = dict(os.environ)
        environment["LINEAR_DOCKER_TEST_TOKEN"] = "fake-linear-token"
        environment["GITHUB_TOKEN"] = "fake-github-token"
        GitHubHandler.remote = remote
        GitHubHandler.pulls = []
        GitHubHandler.comments = []
        github_server = ThreadingHTTPServer(("127.0.0.1", 0), GitHubHandler)
        github_thread = threading.Thread(target=github_server.serve_forever, daemon=True)
        github_thread.start()
        self.addCleanup(_stop_http_server, github_server, github_thread)
        github_settings = {"provider": "github", "owner": "owner", "repository": "repo",
                           "api_url": f"http://127.0.0.1:{github_server.server_port}",
                           "connection_id": "github-integration"}
        agent_program = (
            "from pathlib import Path; "
            "Path('container-only.txt').write_text('created in Linux container'); "
            "print('Commit summary: Docker integration')"
        )
        if outcome == "killed":
            agent_program = "import time; time.sleep(120); " + agent_program
        elif outcome in {"server-restart", "finished-offline"}:
            agent_program = "import time; time.sleep(7); " + agent_program
        workflow = Workflow(
            name="docker-portability",
            steps=[AgentStep(id="implement", type="agent", agent="implementer")],
        )
        configuration = {
            "database_path": str(database),
            "workspace_root": str(host_workspace),
            "agents": {"implementer": {"backend": "synthetic"}},
            "cli_backends": {
                "synthetic": {
                    "argv": [
                        "python",
                        "-c",
                        agent_program,
                    ],
                    "credential_environment": [],
                }
            },
            "linear": {
                "connection_id": "docker-integration",
                "token_env": "LINEAR_DOCKER_TEST_TOKEN",
                "endpoint": f"http://{host_name}:{linear_port}/graphql",
                "auth_scheme": "bearer",
                "team_id": "team",
            },
        }
        configuration["repositories"] = {"backend": {"pull_request": github_settings}}
        configuration["agents"]["reviewer"] = {"backend": "synthetic_review"}
        review_workflow = Path(__file__).resolve().parents[2] / "workflows/pr-review.yaml"
        (root / "pr-review.yaml").write_text(review_workflow.read_text(encoding="utf-8"), encoding="utf-8")
        configuration["routing"] = {"default": "pr-review.yaml"}
        item = WorkItem(
            source="linear",
            connection_id="docker-integration",
            external_id="TASK-1",
            type="Task",
            state="started",
            title="Prove runner portability",
            description="Make a file and publish it from the worker container." + ("large bootstrap input " * 20000 if outcome == "success" else ""),
            repository="backend",
            base_branch="main",
            branch="agent/TASK-1",
            workspace=host_workspace / "TASK-1",
            kind=WorkKind.CHANGE,
            source_metadata={"linear": {"issue_id": "linear-issue-uuid"}},
        )
        git = GitWorkspace(
            root / "host-repository-never-mounted",
            "main",
            host_workspace,
            clone_url,
            default_branch_prefix="agent",
        )
        plan = TaskExecutionPlan(
            workflow_route=None,
            workflow=workflow,
            test_command=("python", "-c", "assert True"),
            branch_name="agent/TASK-1",
        )
        execution = AgentExecutionSpec.from_task(
            item,
            plan,
            git,
            configuration,
            base_commit_sha=base_sha,
            start_commit_sha=base_sha,
            expected_remote_head_sha=None,
            remote_head_observed=True,
            execution_id=str(uuid4()),
            attempt=store.next_task_execution_attempt(
                RunIdentity(item.source, item.connection_id, item.external_id)
            ),
        )
        self.addCleanup(_cleanup_execution, execution.execution_id)
        local = LocalRunnerContext.from_task(
            git,
            item.repository,
            configuration,
            item.source,
            root / "private-config.json",
            root,
        )
        local.config_path.write_text(json.dumps(configuration), encoding="utf-8")
        control_port = _free_port()
        if outcome in {"server-restart", "finished-offline", "pr-confirmation-lost", "report-confirmation-lost", "bootstrap-restart"}:
            configuration["linear"]["endpoint"] = f"http://127.0.0.1:{linear_port}/graphql"
            configuration["agent_runner"] = {"backend": "docker", "image": os.environ["FROG_AGENT_RUNNER_IMAGE"]}
            fixture = root / "restart-request.json"
            fixture.write_text(json.dumps({"configuration": configuration,
                                          "execution": execution.model_dump(mode="json"),
                                          "local": local.model_dump(mode="json"), "fault": outcome}), encoding="utf-8")
            server_log = (root / "server.log").open("w", encoding="utf-8")
            self.addCleanup(server_log.close)

            def server(mode):
                process = subprocess.Popen([
                    sys.executable, str(Path(__file__).with_name("docker_restart_server.py")),
                    mode, str(fixture), str(control_port),
                ], env=environment, stdout=server_log, stderr=server_log)
                self.addCleanup(_stop_process, process)
                return process

            first = server("launch")
            deadline = time.monotonic() + 25
            while time.monotonic() < deadline:
                row = store.get_task_execution(execution.execution_id)
                runs = store.list_runs()
                if outcome.endswith("confirmation-lost") and first.poll() in {87, 88}:
                    break
                if outcome == "bootstrap-restart" and first.poll() == 89:
                    break
                if not outcome.endswith("confirmation-lost") and row and row["runtime_id"] and runs and store.get_run(runs[0]["id"])["steps"]:
                    break
                self.assertIsNone(first.poll(), (root / "server.log").read_text(encoding="utf-8"))
                time.sleep(0.1)
            else:
                self.fail("Server did not persist its active runtime: " + (root / "server.log").read_text())
            runtime_id = row["runtime_id"]
            self.assertEqual(row["status"], "RUNNING")
            self.assertNotIn("local_context", row["runtime_metadata"])
            if outcome == "bootstrap-restart":
                self.assertEqual(subprocess.check_output(["docker", "inspect", "-f", "{{.State.Status}}", runtime_id], text=True).strip(), "created")
                self.assertEqual(runs, [])
            elif not outcome.endswith("confirmation-lost"):
                first.kill()
                first.wait(timeout=10)
                self.assertEqual(subprocess.check_output(["docker", "inspect", "-f", "{{.State.Running}}", runtime_id], text=True).strip(), "true")
            if outcome == "finished-offline":
                time.sleep(9)
            second = server("recover")
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                row = store.get_task_execution(execution.execution_id)
                if row["runtime_cleaned_at"] and row["tracker_finalized_at"]:
                    break
                self.assertIsNone(second.poll(), (root / "server.log").read_text(encoding="utf-8"))
                time.sleep(0.1)
            else:
                self.fail("Recovery did not complete: " + (root / "server.log").read_text())
            self.assertEqual(row["runtime_id"], runtime_id)
            self.assertEqual(row["status"], "SUCCESS")
            self.assertEqual(len(store.list_runs()), 1)
            self.assertEqual(store.incomplete_runs(), [])
            self.assertEqual(len(_LinearHandler.comments), 1)
            remaining = subprocess.check_output(["docker", "ps", "-aq", "--filter", f"label=frog-agent.execution={execution.execution_id}"], text=True)
            self.assertEqual(remaining.strip(), "")
            self.assertEqual(len(store.recoverable_task_runtimes()), 0)
            self._assert_automatic_review(store, registry=RunRegistry(), configuration=configuration,
                                          config_path=local.config_path, remote=remote, root=root,
                                          github_settings=github_settings, clone_url=clone_url)
            return
        import uvicorn

        from app.web.server import create_app

        control_server = uvicorn.Server(uvicorn.Config(create_app(store=store), host="0.0.0.0", port=control_port, log_level="warning"))
        control_thread = threading.Thread(target=control_server.run, daemon=True)
        control_thread.start()
        def stop_control_server():
            control_server.should_exit = True
            control_thread.join(timeout=10)
        self.addCleanup(stop_control_server)
        deadline = time.monotonic() + 10
        while not control_server.started and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(control_server.started)
        runner = DockerAgentRunner(
            configuration,
            root,
            settings=DockerRunnerSettings(
                backend="docker",
                image=os.environ["FROG_AGENT_RUNNER_IMAGE"],
                executable="docker",
                timeout_seconds=30,
                control_plane_url=f"http://host.docker.internal:{control_port}",
            ),
            environment=environment,
            input_store=store,
            process_runner=_KillActiveContainer(store) if outcome == "killed" else None,
        )
        registry = RunRegistry()
        identity = RunIdentity(item.source, item.connection_id, item.external_id)
        registry.start(identity)

        from app.integrations.trackers.linear.client import LinearClient
        from app.integrations.trackers.linear.task_reporting import LinearTaskReporter

        with LinearClient(
            "fake-linear-token", connection_id=item.connection_id,
            endpoint=f"http://127.0.0.1:{linear_port}/graphql", auth_scheme="bearer",
        ) as client:
            reporter = LinearTaskReporter(client)

            def execute():
                from unittest.mock import patch

                from app.integrations.forges.publication import (
                    publish_configured_pull_request,
                )

                with patch.dict(os.environ, {"GITHUB_TOKEN": "fake-github-token"}):
                    return run_persisted_execution(
                        runner, execution, local, store, registry=registry, reporter=reporter,
                        pull_request_publisher=lambda execution_id: publish_configured_pull_request(configuration, store, execution_id),
                        failure_reporter=lambda details: reporter.failed(item, "runner", "RUNNER_FAILED", details),
                    )

            if outcome == "killed":
                self.assertFalse(execute())
                snapshot = store.get_run(store.list_runs()[0]["id"])
                self.assertEqual(snapshot["status"], "FAILED")
                self.assertEqual(snapshot["steps"][0]["status"], "FAILED")
                self.assertEqual(snapshot["steps"][0]["step_id"], "implement")
                self.assertEqual(snapshot["execution"]["status"], "FAILED")
                self.assertEqual(registry.get(identity)["status"], "FAILED")
                self.assertEqual(len(_LinearHandler.comments), 1)
                self.assertIn("RUNNER_FAILED", _LinearHandler.comments[0]["body"])
                self.assertEqual(store.incomplete_runs(), [])
                return
            self.assertTrue(execute())

        pushed = _git(
            [
                "--git-dir",
                str(remote),
                "show",
                "refs/heads/agent/TASK-1:container-only.txt",
            ]
        )
        self.assertEqual(pushed, "created in Linux container")
        self.assertEqual(
            _git(
                ["--git-dir", str(remote), "rev-parse", "refs/heads/agent/TASK-1^"]
            ),
            base_sha,
        )
        self.assertEqual(len(_LinearHandler.comments), 1)
        self.assertIn("Execution: SUCCESS", _LinearHandler.comments[0]["body"])
        self.assertEqual(store.get_task_execution(execution.execution_id)["status"], "SUCCESS")
        self.assertNotIn("local_context", store.get_task_execution(execution.execution_id)["runtime_metadata"])
        self.assertEqual(registry.get(identity)["status"], "SUCCESS")
        self.assertEqual(list(host_workspace.iterdir()), [])
        self._assert_automatic_review(store, registry=registry, configuration=configuration,
                                      config_path=local.config_path, remote=remote, root=root,
                                      github_settings=github_settings, clone_url=clone_url,
                                      use_docker=outcome == "success")

    def _assert_automatic_review(self, store, *, registry, configuration, config_path,
                                 remote, root, github_settings, clone_url,
                                 use_docker=False):
        from app.domain import AgentResult
        from app.integrations.forges.github.poller import GitHubPoller
        from app.integrations.forges.github.processor import GitHubReviewProcessor
        from app.integrations.forges.github.review import GitHubReviewProvider
        from app.reviews.docker import DockerReviewRunner, DockerReviewSettings
        from app.reviews.execution import ReviewExecutionService
        from app.web.server import create_app

        class LocalReviewWorkspace:
            def __init__(self):
                self.clone_url = clone_url

            def prepare(self, number, base_sha, head_sha):
                path = root / "review-checkout"
                if not path.exists():
                    _git(["clone", "--no-checkout", str(remote), str(path)])
                _git(["checkout", "--detach", head_sha], cwd=path)
                return path

            def remove(self, number):
                pass  # The enclosing test owns and removes this temporary checkout.

        class Reviewer:
            name = "synthetic_review"
            calls = 0

            async def execute(self, request):
                self.calls += 1
                return AgentResult(True, 0, "Reviewed", "", "Reviewed", parsed_output={
                    "kind": "review", "payload": {"summary": "Change verified", "findings": [], "responses": []},
                })

        self.assertEqual(len(GitHubHandler.pulls), 1)
        reviewer = Reviewer()
        review_execution = None
        server = None
        server_thread = None
        if use_docker:
            configuration["agents"]["reviewer"] = {"backend": "synthetic_review"}
            configuration.setdefault("cli_backends", {})["synthetic_review"] = {
                "argv": ["python", "-c", (
                    "print('{\"kind\":\"review\",\"payload\":{"
                    "\"summary\":\"Docker PR review\",\"findings\":[],\"responses\":[]}}')"
                )],
                "read_only": True,
                "repository_checks": True,
                "json_submissions": ["review"],
                "credential_environment": [],
            }
            config_path.write_text(json.dumps(configuration), encoding="utf-8")
            control_port = _free_port()
            import uvicorn
            app_server = uvicorn.Server(uvicorn.Config(
                create_app(store=store), host="0.0.0.0", port=control_port,
                log_level="warning",
            ))
            server = app_server
            server_thread = threading.Thread(target=app_server.run, daemon=True)
            server_thread.start()
            deadline = time.monotonic() + 10
            while not app_server.started and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(app_server.started)
            docker_runner = DockerReviewRunner(
                configuration,
                root,
                store,
                settings=DockerReviewSettings(
                    image=os.environ["FROG_AGENT_RUNNER_IMAGE"],
                    control_plane_url=f"http://host.docker.internal:{control_port}",
                    timeout_seconds=90,
                ),
            )
            review_execution = ReviewExecutionService(remote_execute=docker_runner.run)
        with GitHubReviewProvider("owner", "repo", "fake-token", base_url=github_settings["api_url"],
                                  connection_id=github_settings["connection_id"]) as provider:
            workspace = LocalReviewWorkspace()
            processor = GitHubReviewProcessor(
                provider, workspace, config_path, store, registry,
                {reviewer.name: reviewer}, review_execution=review_execution,
            )
            poller = GitHubPoller(60, provider, store, processor)
            from unittest.mock import patch
            if use_docker:
                with patch("app.reviews.remote._validate_repository_url"):
                    asyncio.run(poller._poll_once())
                    asyncio.run(poller._poll_once())
            else:
                asyncio.run(poller._poll_once())
                asyncio.run(poller._poll_once())
        if server is not None:
            server.should_exit = True
            server_thread.join(timeout=10)
        self.assertEqual(reviewer.calls, 0 if use_docker else 1)
        self.assertEqual(len(GitHubHandler.comments), 2)
        self.assertEqual(store.incomplete_runs(), [])
        if use_docker:
            review_rows = [
                row for row in store.recoverable_review_runtimes()
                if row["status"] == "SUCCESS"
            ]
            self.assertEqual(review_rows, [])


class _KillActiveContainer(ProcessRunner):
    """Kill only this test's container after the host commits its running step."""

    def __init__(self, store):
        super().__init__()
        self.store = store
        self.killed = False

    async def run(self, request):
        if request.args[0] != "logs":
            if request.args[0] == "create":
                self.container_name = request.args[request.args.index("--name") + 1]
            return await super().run(request)
        original = request.on_output

        def observe(stream, text):
            original(stream, text)
            if self.killed:
                return
            runs = self.store.list_runs()
            snapshot = self.store.get_run(runs[0]["id"]) if runs else None
            if snapshot and any(step["status"] == "RUNNING" for step in snapshot["steps"]):
                self.killed = True
                subprocess.run(["docker", "kill", self.container_name], check=True,
                               capture_output=True, text=True, timeout=10)

        return await super().run(replace(request, on_output=observe))


def _git(arguments: list[str], *, cwd: Path | None = None) -> str:
    result = subprocess.run(
        ["git", *arguments],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return result.stdout.strip()


def _cleanup_execution(execution_id):
    identifiers = subprocess.check_output([
        "docker", "ps", "-aq", "--filter", f"label=frog-agent.execution={execution_id}",
    ], text=True).split()
    for identifier in identifiers:
        subprocess.run(
            ["docker", "rm", "--force", identifier],
            capture_output=True,
            timeout=15,
            check=False,
        )


def _free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("0.0.0.0", 0))
        return int(listener.getsockname()[1])


def _wait_for_port(port: int, process: subprocess.Popen) -> None:
    for _ in range(100):
        if process.poll() is not None:
            raise RuntimeError("Temporary Git daemon exited before becoming ready")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError("Temporary Git daemon did not become ready")


def _stop_process(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)


def _stop_http_server(server: ThreadingHTTPServer, thread: threading.Thread) -> None:
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)

