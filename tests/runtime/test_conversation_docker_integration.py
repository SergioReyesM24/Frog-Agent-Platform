"""Opt-in real Codex/Azure, Git, HTTP bootstrap and disposable Docker turns."""

import json
import os
import secrets
import subprocess
import threading
import time
from http.server import ThreadingHTTPServer
from itertools import pairwise
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
import uvicorn

from app.agents import conversations as conversations_module
from app.agents.conversations import AgentConversations
from app.domain import WorkItem
from app.integrations.forges.publication import publish_configured_pull_request
from app.repositories.git.workspace import GitWorkspace
from app.run_registry import RunRegistry
from app.runtime.agent_runner import (
    AgentExecutionSpec,
    LocalRunnerContext,
    run_persisted_execution,
)
from app.runtime.docker_runner import DockerAgentRunner
from app.storage.persistence import RunStore
from app.web.server import create_app
from app.workflows.models import AgentStep, CommandStep, Workflow
from app.workflows.tasks import TaskExecutionPlan

from .github_publication_server import GitHubHandler
from .test_docker_runner_integration import (
    _free_port,
    _git,
    _stop_process,
    _wait_for_port,
)

pytestmark = pytest.mark.skipif(
    not os.getenv("FROG_CODEX_CONVERSATION_IMAGE"),
    reason="set FROG_CODEX_CONVERSATION_IMAGE and AZURE_OPENAI_API_KEY for real Codex conversation E2E",
)


def test_real_codex_three_turns_without_retained_runtime_or_workspace(
    tmp_path, monkeypatch
):
    assert os.environ.get("AZURE_OPENAI_API_KEY"), "Real Azure credential required"
    bare_root, seed = tmp_path / "git", tmp_path / "seed"
    bare_root.mkdir()
    seed.mkdir()
    remote = bare_root / "repo.git"
    _git(["init", "--bare", "--initial-branch=main", str(remote)])
    _git(["init", "--initial-branch=main"], cwd=seed)
    _git(["config", "user.name", "Conversation E2E"], cwd=seed)
    _git(["config", "user.email", "test@example.invalid"], cwd=seed)
    (seed / "README.md").write_text("base\n")
    (seed / "requirements.txt").write_text("")
    (seed / ".gitignore").write_text(".venv/\n__pycache__/\n")
    _git(["add", "."], cwd=seed)
    _git(["commit", "-m", "base"], cwd=seed)
    _git(["remote", "add", "origin", str(remote)], cwd=seed)
    _git(["push", "origin", "main"], cwd=seed)
    base = _git(["rev-parse", "HEAD"], cwd=seed)
    port, control_port = _free_port(), _free_port()
    daemon = subprocess.Popen(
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
    _wait_for_port(port, daemon)
    store = RunStore(tmp_path / "state.db", checkpoint_retention_count=1)
    registry = RunRegistry()
    nonce = "FROG_CONTEXT_" + secrets.token_hex(12)
    config = {
        "agents": {"implementer": {"backend": "codex_cli"}},
        "agent_runner": {
            "backend": "docker",
            "image": os.environ["FROG_CODEX_CONVERSATION_IMAGE"],
            "control_plane_url": f"http://host.docker.internal:{control_port}",
            "timeout_seconds": 240.0,
        },
        "codex_cli": {
            "provider": "azure",
            "model": "gpt-6-luna",
            "base_url": "https://pruebatasacionpermisos.openai.azure.com/openai/v1",
        },
    }
    GitHubHandler.remote = remote
    GitHubHandler.pulls = []
    GitHubHandler.comments = []
    forge = ThreadingHTTPServer(("127.0.0.1", 0), GitHubHandler)
    forge_thread = threading.Thread(target=forge.serve_forever, daemon=True)
    forge_thread.start()
    monkeypatch.setenv("GITHUB_TOKEN", "synthetic-forge-token")
    config["repositories"] = {
        "backend": {
            "pull_request": {
                "provider": "github",
                "owner": "owner",
                "repository": "repo",
                "api_url": f"http://127.0.0.1:{forge.server_port}",
                "connection_id": "conversation-e2e",
            }
        }
    }
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps(config))
    service = AgentConversations(store, registry, config, config_path)
    server = uvicorn.Server(
        uvicorn.Config(
            create_app(store=store, registry=registry, conversations=service),
            host="0.0.0.0",
            port=control_port,
            log_level="warning",
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started
    try:
        remote_url = f"git://host.docker.internal:{port}/repo.git"
        git = GitWorkspace(
            tmp_path / "never-cloned", "main", tmp_path / "never-worktrees", remote_url
        )
        item = WorkItem(
            source="linear",
            connection_id="conversation-e2e",
            external_id="CONV-1",
            type="Task",
            state="ready",
            title="Implement a tiny change",
            description=f"Remember this verification nonce: {nonce}. Never write the nonce to any file. Create change.txt containing first. Do not commit; Frog owns commit/push. Reply briefly.",
            repository="backend",
            branch="agent/CONV-1",
            workspace=tmp_path / "never-worktrees" / "CONV-1",
        )
        workflow = Workflow(
            name="conversation-e2e",
            steps=[
                CommandStep(id="setup", type="command", command="repository_setup"),
                AgentStep(id="implement", type="agent", agent="implementer"),
                CommandStep(id="tests", type="command", command="repository_tests"),
            ],
        )
        plan = TaskExecutionPlan(
            workflow_route=None,
            workflow=workflow,
            test_command=(
                "python",
                "-c",
                "from pathlib import Path; assert Path('change.txt').is_file()",
            ),
            branch_name=item.branch,
        )
        spec = AgentExecutionSpec.from_task(
            item,
            plan,
            git,
            config,
            base_commit_sha=base,
            start_commit_sha=base,
            expected_remote_head_sha=None,
            remote_head_observed=True,
            execution_id=str(uuid4()),
            attempt=1,
        )
        local = LocalRunnerContext.from_task(
            git, "backend", config, "linear", config_path, tmp_path
        )
        runner = DockerAgentRunner(config, tmp_path, input_store=store)
        docker_logs = {}
        checkpoint_payloads = {}
        runtime_capabilities = {}
        cleanup_container = runner.cleanup

        def capture_logs_before_cleanup(runtime_id, cleanup=cleanup_container):
            inspection = subprocess.run(
                ["docker", "inspect", runtime_id],
                capture_output=True,
                text=True,
                check=True,
            )
            container = json.loads(inspection.stdout)[0]
            execution_id = container["Config"]["Labels"]["frog-agent.execution"]
            runtime_capabilities[execution_id] = [
                value.partition("=")[2]
                for value in container["Config"].get("Env", [])
                if value.startswith(("FROG_RUNTIME_TOKEN=", "FROG_CHECKPOINT_TOKEN="))
            ]
            logs = subprocess.run(
                ["docker", "logs", runtime_id], capture_output=True, text=True, check=True
            )
            docker_logs[execution_id] = logs.stdout + logs.stderr
            if any(
                capability in docker_logs[execution_id]
                for capability in runtime_capabilities[execution_id]
            ):
                raise AssertionError("Runtime capability leaked into Docker logs")
            checkpoint_row = store.get_session_checkpoint(execution_id)
            if checkpoint_row is not None:
                checkpoint_payloads[execution_id] = checkpoint_row["data"]
            cleanup(runtime_id)

        def capture_runner_cleanup(conversation_runner):
            cleanup = conversation_runner.cleanup
            conversation_runner.cleanup = lambda runtime_id: capture_logs_before_cleanup(
                runtime_id, cleanup
            )
            return conversation_runner

        runner.cleanup = capture_logs_before_cleanup
        publish = lambda eid: publish_configured_pull_request(config, store, eid)
        assert run_persisted_execution(
            runner,
            spec,
            local,
            store,
            registry=registry,
            reporter=Mock(),
            pull_request_publisher=publish,
        )
        session_id = store.conversation_for_execution(spec.execution_id)
        endpoint = f"http://127.0.0.1:{control_port}/api/agent-sessions/{session_id}"
        first = store.get_task_execution(spec.execution_id)
        assert first["runtime_cleaned_at"]
        assert (
            subprocess.run(
                ["docker", "inspect", first["runtime_id"]],
                capture_output=True,
                check=False,
            ).returncode
            != 0
        )
        provider_session_id = service.snapshot(session_id)["provider_session_id"]
        assert service.snapshot(session_id)["resume_available"]
        assert len(GitHubHandler.pulls) == 1
        original_factory = conversations_module.create_agent_runner

        def create_capturing_runner(*args, **kwargs):
            return capture_runner_cleanup(original_factory(*args, **kwargs))

        monkeypatch.setattr(
            conversations_module, "create_agent_runner", create_capturing_runner
        )
        ids = [first["runtime_id"]]
        commits = [first["result_commit_sha"]]
        for prompt in [
            "Write the verification nonce I gave you in our first turn to resumed.txt. Do not infer it from files; use our conversation. Keep change.txt. Do not commit.",
            "Append a line containing third to change.txt. Preserve resumed.txt and do not commit.",
        ]:
            response = httpx.post(
                endpoint + "/messages",
                json={"message": prompt},
                headers={"X-Requested-With": "XMLHttpRequest"},
                timeout=10,
            )
            assert response.status_code == 202, response.text
            eid = response.json()["execution_id"]
            deadline = time.monotonic() + 240
            while time.monotonic() < deadline:
                current = store.get_task_execution(eid)
                if current["runtime_cleaned_at"]:
                    break
                time.sleep(0.2)
            assert current["status"] == "SUCCESS", current
            assert current["runtime_cleaned_at"], current
            ids.append(current["runtime_id"])
            commits.append(current["result_commit_sha"])
            assert store.conversation_for_execution(eid) == session_id
            assert (
                service.snapshot(session_id)["provider_session_id"]
                == provider_session_id
            )
            assert (
                current["pull_request"]["identity"] == first["pull_request"]["identity"]
            )
            assert current["result_branch"] == first["result_branch"]
            assert store.get_session_checkpoint(eid)
            assert (
                subprocess.run(
                    ["docker", "inspect", current["runtime_id"]],
                    capture_output=True,
                    check=False,
                ).returncode
                != 0
            )
        assert store.conversation_checkpoint_usage(session_id)["count"] == 2
        assert store.get_session_checkpoint(first["execution_id"]) is None
        assert len(set(ids)) == 3
        assert len(set(commits)) == 3
        assert len(docker_logs) == 3, "Expected logs captured before each container cleanup"
        assert len(checkpoint_payloads) == 3, "Expected a durable checkpoint for every turn"
        for execution_id, payload in checkpoint_payloads.items():
            assert payload not in docker_logs[execution_id], "Checkpoint payload leaked into Docker logs"
        assert all(
            capability not in docker_logs[execution_id]
            for execution_id, capabilities in runtime_capabilities.items()
            for capability in capabilities
        ), "Runtime capability leaked into Docker logs"
        for parent, child in pairwise(commits):
            _git(["merge-base", "--is-ancestor", parent, child], cwd=remote)
        assert len(GitHubHandler.pulls) == 1
        assert _git(["show", "agent/CONV-1:resumed.txt"], cwd=remote).strip() == nonce
        assert "third" in _git(["show", "agent/CONV-1:change.txt"], cwd=remote)
        assert not git.repo.exists() and not git.workspace_root.exists()
        assert len(httpx.get(endpoint).json()["messages"]) == 6
        assert any(
            activity["events"] for activity in service.snapshot(session_id)["activity"]
        )
        proof_path = Path(os.environ["FROG_CONVERSATION_PROOF_DIR"]) if os.environ.get("FROG_CONVERSATION_PROOF_DIR") else tmp_path
        (proof_path / "agent-conversations-docker-hardening.json").write_text(
            json.dumps(
                {
                    "session_id": session_id,
                    "provider_session_id": provider_session_id,
                    "runtime_ids": ids,
                    "turns": 3,
                    "retained_checkpoints": store.conversation_checkpoint_usage(session_id)["count"],
                    "provider_version": store.get_session_checkpoint(eid)["provider_version"],
                    "commits": commits,
                    "same_branch": first["result_branch"],
                    "pull_requests": len(GitHubHandler.pulls),
                    "all_containers_removed": True,
                    "docker_logs_checkpoint_free": True,
                    "docker_logs_capability_free": True,
                    "context_verified": True,
                },
                indent=2,
            )
        )
    finally:
        server.should_exit = True
        thread.join(timeout=20)
        forge.shutdown()
        forge.server_close()
        forge_thread.join(timeout=5)
        _stop_process(daemon)
        store.close()
