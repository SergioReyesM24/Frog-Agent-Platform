"""Opt-in Docker integration for native API admission and execution.

Set FROG_NATIVE_AGENT_RUNNER_IMAGE to a locally built current runner image.
The synthetic CLI writes a deterministic file inside the real runner container;
this validates the runtime path without claiming coverage of a hosted agent.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
import uvicorn

from app.native_tasks import NativeTasks
from app.run_registry import RunRegistry
from app.runtime.docker_runner import DockerAgentRunner
from app.runtime.process_runner import ProcessRequest, ProcessRunner
from app.storage.persistence import RunStore
from app.web.composition import create_composed_app


@pytest.mark.skipif(
    not os.environ.get("FROG_NATIVE_AGENT_RUNNER_IMAGE"),
    reason="set FROG_NATIVE_AGENT_RUNNER_IMAGE to run the real Docker integration test",
)
def test_native_api_admits_runs_and_reuses_the_same_docker_attempt(
    tmp_path, monkeypatch, request
):
    image = os.environ["FROG_NATIVE_AGENT_RUNNER_IMAGE"]
    monkeypatch.setenv("FROG_NATIVE_API_TEST_TOKEN", "native-test-client-token")
    remote, daemon, git_port = _start_git_remote(tmp_path)
    request.addfinalizer(lambda: _stop_process(daemon))
    # The host resolves the daemon as loopback; the container uses Docker Desktop's
    # host.docker.internal alias. This per-process Git rewrite only affects host Git.
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv(
        "GIT_CONFIG_KEY_0",
        f"url.git://127.0.0.1:{git_port}/repo.git.insteadOf",
    )
    monkeypatch.setenv(
        "GIT_CONFIG_VALUE_0", f"git://host.docker.internal:{git_port}/repo.git"
    )
    control_port = _free_port()
    root = tmp_path / "control-plane"
    root.mkdir()
    config_path = root / "config.json"
    workflow_path = root / "native-change.yaml"
    workflow_path.write_text(
        "name: native-docker-change\n"
        "steps:\n"
        "  - id: setup\n"
        "    type: command\n"
        "    command: repository_setup\n"
        "  - id: implement\n"
        "    type: agent\n"
        "    agent: implementer\n"
        "  - id: setup-after-agent\n"
        "    type: command\n"
        "    command: repository_setup\n"
        "  - id: tests\n"
        "    type: command\n"
        "    command: repository_tests\n",
        encoding="utf-8",
    )
    configuration = {
        "workspace_root": str(root / "workspaces"),
        "database_path": str(root / "native.db"),
        "repositories": {
            "service": {
                "local_path": str(root / "unused-local-repository"),
                "url": f"git://host.docker.internal:{git_port}/repo.git",
                "base_branch": "main",
                "test_command": [
                    "python",
                    "-c",
                    "from pathlib import Path; assert Path('native-result.txt').read_text() == 'native workflow completed\\n'",
                ],
            }
        },
        "native_api": {
            "token_env": "FROG_NATIVE_API_TEST_TOKEN",
            "scope": "synthetic-docker-client",
            "repositories": ["service"],
        },
        "routing": {
            "default": "native-change.yaml",
            "by_source_and_type": {
                "native_api": {"change": "native-change.yaml"}
            },
        },
        "agents": {"implementer": {"backend": "synthetic_native"}},
        "cli_backends": {
            "synthetic_native": {
                "argv": [
                    "python",
                    "-c",
                    "from pathlib import Path; Path('native-result.txt').write_text('native workflow completed\\n'); print('Synthetic native workflow completed')",
                ],
                "credential_environment": [],
            }
        },
        "agent_runner": {
            "backend": "docker",
            "image": image,
            "control_plane_url": f"http://host.docker.internal:{control_port}",
            "timeout_seconds": 90,
        },
    }
    config_path.write_text(json.dumps(configuration), encoding="utf-8")

    store = RunStore(root / "native.db")
    request.addfinalizer(store.close)
    registry = RunRegistry()
    service = NativeTasks(configuration, config_path, store, registry)
    docker_process = _CountingDockerProcessRunner()

    def build_runner(configuration, config_root, **kwargs):
        return DockerAgentRunner(
            configuration,
            config_root,
            process_runner=docker_process,
            **kwargs,
        )

    import app.native_tasks as native_tasks_module

    monkeypatch.setattr(native_tasks_module, "DockerAgentRunner", build_runner)
    server = uvicorn.Server(
        uvicorn.Config(
            create_composed_app(None, registry, store, native_tasks=service),
            host="0.0.0.0",
            port=control_port,
            log_level="warning",
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        _wait_for_server(control_port, thread)
        base_url = f"http://127.0.0.1:{control_port}"
        request_body = {
            "title": "Run the synthetic native workflow",
            "instructions": "The synthetic CLI writes native-result.txt and the configured tests verify it.",
            "repository": "service",
            "workflow": "change",
        }
        headers = {
            "Authorization": "Bearer native-test-client-token",
            "Idempotency-Key": "native-docker-integration-1",
        }
        admitted = _json_request(base_url, "POST", "/api/tasks", request_body, headers)
        assert admitted["status"] == "QUEUED"
        task_id = admitted["task_id"]
        execution_id = admitted["execution_id"]

        execution = _wait_for_terminal_execution(store, execution_id)
        history = store.get_task_execution_history(execution_id)
        if execution["status"] != "SUCCESS":
            pytest.fail(
                json.dumps(
                    {
                        "execution": {
                            key: execution.get(key)
                            for key in (
                                "status",
                                "validation_status",
                                "publication_status",
                                "runtime_backend",
                                "runtime_id",
                            )
                        },
                        "workflows": [
                            {
                                "status": workflow.get("status"),
                                "current_step": workflow.get("current_step"),
                                "steps": [
                                    {
                                        "step_id": step.get("step_id"),
                                        "status": step.get("status"),
                                        "error": step.get("error"),
                                    }
                                    for step in workflow.get("steps", [])
                                ],
                            }
                            for workflow in (history or {}).get("workflows", [])
                        ],
                        "command_stderr": [
                            {
                                "step_id": log.get("step_id"),
                                "stderr": log.get("stderr"),
                            }
                            for log in (
                                store.get_run_logs(
                                    (history or {}).get("workflows", [{}])[0].get("id", -1)
                                )
                                if (history or {}).get("workflows")
                                else []
                            )
                        ],
                    },
                    default=str,
                )
            )
        assert execution["status"] == "SUCCESS", {
            key: execution.get(key)
            for key in (
                "status",
                "validation_status",
                "publication_status",
                "error",
                "failure_code",
            )
        } | {
            "workflow_statuses": [
                {
                    "status": workflow.get("status"),
                    "error": workflow.get("error"),
                    "steps": [
                        {
                            "step_id": step.get("step_id"),
                            "status": step.get("status"),
                            "error": step.get("error"),
                        }
                        for step in workflow.get("steps", [])
                    ],
                }
                for workflow in (history or {}).get("workflows", [])
            ]
        }
        assert execution["validation_status"] == "PASS"
        assert execution["runtime_backend"] == "docker"
        assert execution["runtime_id"]
        assert execution["runtime_cleaned_at"]

        task = _json_request(
            base_url, "GET", f"/api/tasks/{task_id}", headers=headers
        )
        assert task["task_id"] == task_id
        assert task["source"] == "native_api"
        assert task["connection_id"] == "synthetic-docker-client"
        assert task["repository"] == "service"
        assert task["attempt"] == 1
        assert task["status"] == "SUCCESS"

        detail = _json_request(
            base_url, "GET", f"/api/executions/{execution_id}", headers=headers
        )
        assert detail["status"] == "SUCCESS"
        assert any(
            workflow["workflow_status"] == "SUCCESS"
            for workflow in detail["workflows"]
        )
        assert history is not None
        assert history["execution"]["source"] == "native_api"
        assert history["execution"]["attempt"] == 1
        assert history["workflows"]
        assert store.list_native_pending(service.scope) == []

        repeated = _json_request(
            base_url, "POST", "/api/tasks", request_body, headers
        )
        assert repeated["task_id"] == task_id
        assert repeated["execution_id"] == execution_id
        assert repeated["attempt"] == 1
        assert len(docker_process.create_commands) == 1

        branch = execution["result_branch"]
        result = _git(
            ["--git-dir", str(remote), "show", f"refs/heads/{branch}:native-result.txt"]
        )
        assert result == "native workflow completed"
        containers = subprocess.check_output(
            [
                "docker",
                "ps",
                "-aq",
                "--filter",
                f"label=frog-agent.execution={execution_id}",
            ],
            text=True,
            timeout=10,
        )
        assert containers.strip() == ""
    finally:
        server.should_exit = True
        thread.join(timeout=15)
        service.stop()
        daemon.terminate()
        daemon.wait(timeout=5)
        store.close()


class _CountingDockerProcessRunner(ProcessRunner):
    def __init__(self):
        super().__init__()
        self.create_commands: list[list[str]] = []

    async def run(self, request: ProcessRequest):
        if (
            Path(request.executable).name.casefold() in {"docker", "docker.exe"}
            and request.args
            and request.args[0] == "create"
        ):
            self.create_commands.append(list(request.args))
        return await super().run(request)


def _start_git_remote(root: Path):
    bare_root = root / "git"
    bare_root.mkdir()
    remote = bare_root / "repo.git"
    working = root / "seed"
    working.mkdir()
    _git(["init", "--bare", "--initial-branch=main", str(remote)])
    _git(["init", "--initial-branch=main"], cwd=working)
    _git(["config", "user.name", "Native Docker integration"], cwd=working)
    _git(["config", "user.email", "native-docker@example.invalid"], cwd=working)
    (working / "README.md").write_text("native integration fixture\n", encoding="utf-8")
    (working / "requirements.txt").write_text("", encoding="utf-8")
    (working / ".gitignore").write_text(".venv/\n__pycache__/\n", encoding="utf-8")
    _git(["add", "README.md", "requirements.txt", ".gitignore"], cwd=working)
    _git(["commit", "-m", "native fixture baseline"], cwd=working)
    _git(["remote", "add", "origin", str(remote)], cwd=working)
    _git(["push", "origin", "main"], cwd=working)

    port = _free_port()
    process = subprocess.Popen(
        [
            "git",
            "daemon",
            "--reuseaddr",
            "--export-all",
            "--enable=receive-pack",
            f"--base-path={bare_root}",
            "--listen=0.0.0.0",
            f"--port={port}",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    _wait_for_git_daemon(port, process)
    return remote, process, port


def _json_request(base_url, method, path, payload=None, headers=None):
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        base_url + path,
        data=body,
        headers={"Content-Type": "application/json", **(headers or {})},
        method=method,
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        return json.loads(response.read())


def _wait_for_terminal_execution(store, execution_id):
    deadline = time.monotonic() + 150
    while time.monotonic() < deadline:
        execution = store.get_task_execution(execution_id)
        if (
            execution is not None
            and execution["status"] in {"SUCCESS", "FAILED", "CANCELLED", "INTERRUPTED"}
            and execution["runtime_cleaned_at"]
        ):
            return execution
        time.sleep(0.2)
    raise AssertionError(
        f"Native execution did not finish; latest row: {store.get_task_execution(execution_id)}"
    )


def _wait_for_server(port, thread):
    deadline = time.monotonic() + 20
    url = f"http://127.0.0.1:{port}/health"
    while time.monotonic() < deadline:
        if not thread.is_alive():
            raise AssertionError("Control-plane server exited before becoming ready")
        try:
            with urllib.request.urlopen(url, timeout=1) as response:
                if json.loads(response.read()).get("status") == "ok":
                    return
        except (OSError, urllib.error.URLError):
            time.sleep(0.1)
    raise AssertionError("Control-plane server did not become ready")


def _wait_for_git_daemon(port, process):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise AssertionError("Temporary Git daemon exited before becoming ready")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.05)
    raise AssertionError("Temporary Git daemon did not become ready")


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


def _stop_process(process: subprocess.Popen):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
