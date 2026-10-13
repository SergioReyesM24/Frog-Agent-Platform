"""Opt-in end-to-end test for the real Linux runner image and Docker daemon.

Set FROG_AGENT_RUNNER_IMAGE to a locally built image to run this test. It uses
a temporary bare Git remote, a fake Linear endpoint, and a fake CLI backend;
no third-party credentials or services are contacted.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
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
from app.storage.persistence import RunStore
from app.workflows.models import AgentStep, Workflow
from app.workflows.tasks import TaskExecutionPlan


class _LinearHandler(BaseHTTPRequestHandler):
    comments: list[dict] = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length))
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
                        (
                            "from pathlib import Path; "
                            "Path('container-only.txt').write_text("
                            "'created in Linux container'); "
                            "print('Commit summary: Docker integration')"
                        ),
                    ],
                    "credential_environment": [],
                }
            },
            "linear": {
                "connection_id": "docker-integration",
                "token_env": "LINEAR_DOCKER_TEST_TOKEN",
                "endpoint": f"http://{host_name}:{linear_port}/graphql",
                "auth_scheme": "bearer",
            },
        }
        item = WorkItem(
            source="linear",
            connection_id="docker-integration",
            external_id="TASK-1",
            type="Task",
            state="started",
            title="Prove runner portability",
            description="Make a file and publish it from the worker container.",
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
            execution_id=str(uuid4()),
            attempt=store.next_task_execution_attempt(
                RunIdentity(item.source, item.connection_id, item.external_id)
            ),
        )
        local = LocalRunnerContext.from_task(
            git,
            item.repository,
            configuration,
            item.source,
            root / "private-config.json",
            root,
        )
        runner = DockerAgentRunner(
            configuration,
            root,
            settings=DockerRunnerSettings(
                backend="docker",
                image=os.environ["FROG_AGENT_RUNNER_IMAGE"],
                executable="docker",
            ),
            environment=environment,
        )
        registry = RunRegistry()
        identity = RunIdentity(item.source, item.connection_id, item.external_id)
        registry.start(identity)

        self.assertTrue(
            run_persisted_execution(
                runner, execution, local, store, registry=registry
            )
        )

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
        self.assertEqual(registry.get(identity)["status"], "SUCCESS")
        self.assertEqual(list(host_workspace.iterdir()), [])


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

