"""Exercise tracker adapters with an independently selected GitHub remote."""

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import httpx

from app.agents.backend import FakeAgentBackend
from app.domain import AgentResult, RunIdentity
from app.integrations.trackers.jira.client import JiraClient
from app.integrations.trackers.jira.orchestrator import run as run_jira_issue
from app.integrations.trackers.jira.repository_routing import (
    ConfiguredJiraRepositoryResolver,
)
from app.integrations.trackers.linear.client import LinearClient
from app.integrations.trackers.linear.composition import run_linear_issue
from app.repositories.git.execution import GitCommandRunner
from app.run_registry import RunRegistry
from app.storage.persistence import RunStore

GITHUB_URL = "https://github.com/acme/repo.git"
TASK_ID = "ENG-42"


def _git(cwd: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", *arguments],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _initialize_remote(root: Path) -> Path:
    remote = root / "github-repo.git"
    seed = root / "seed"
    _git(root, "init", "--bare", str(remote))
    _git(root, "init", "-b", "main", str(seed))
    _git(seed, "config", "user.name", "Integration Test")
    _git(seed, "config", "user.email", "integration@example.invalid")
    (seed / "README.md").write_text("seed\n", encoding="utf-8")
    _git(seed, "add", "README.md")
    _git(seed, "commit", "-m", "Initial")
    _git(seed, "remote", "add", "origin", str(remote))
    _git(seed, "push", "origin", "main")
    return remote


def _install_local_github_transport(remote: Path, invocations: list[tuple]):
    real_run = GitCommandRunner.run

    def run_with_test_configuration(
        runner,
        cwd,
        environment,
        *arguments,
        timeout=180,
        cancel_event=None,
    ):
        arguments = (
            "-c",
            f"url.{remote.as_uri()}.insteadOf={GITHUB_URL}",
            "-c",
            "user.name=Integration Test",
            "-c",
            "user.email=integration@example.invalid",
            *arguments,
        )
        invocations.append((arguments, dict(environment)))
        return real_run(
            runner,
            cwd,
            environment,
            *arguments,
            timeout=timeout,
            cancel_event=cancel_event,
        )

    return patch.object(GitCommandRunner, "run", run_with_test_configuration)


def _write_agent():
    class WritingAgent(FakeAgentBackend):
        async def execute(self, request):
            result = await super().execute(request)
            (request.cwd / "github-change.txt").write_text(
                "published through GitHub remote\n", encoding="utf-8"
            )
            return result

    return WritingAgent(
        AgentResult(
            True,
            0,
            "Commit summary: publish integration change",
            "",
            "publish integration change",
        )
    )


def _workflow(root: Path) -> None:
    (root / "integration-change.yaml").write_text(
        "name: integration-change\n"
        "steps:\n"
        "  - id: implement\n"
        "    type: agent\n"
        "    agent: implementer\n",
        encoding="utf-8",
    )


def _repository_config(root: Path) -> dict:
    return {
        "workspace_root": str(root / "workspaces"),
        "repositories": {
            "service": {
                "local_path": str(root / "seed"),
                "remote_url": GITHUB_URL,
                "base_branch": "main",
                "test_command": ["python", "-m", "pytest"],
            }
        },
        "routing": {"default": "integration-change.yaml"},
        "database_path": str(root / "runs.db"),
    }


def _assert_published(
    *,
    remote: Path,
    store: RunStore,
    source: str,
    connection_id: str,
    tracker_report: str,
) -> None:
    identity = RunIdentity(source, connection_id, TASK_ID)
    workspaces = store.workspaces_for_run(identity)
    assert len(workspaces) == 1
    record = workspaces[0]
    repository = Path(record["repository_path"])
    assert _git(repository, "config", "--get", "remote.origin.url") == GITHUB_URL

    branch = record["branch"]
    commit = _git(remote, "rev-parse", f"refs/heads/{branch}")
    content = _git(remote, "show", f"{commit}:github-change.txt")
    assert content == "published through GitHub remote"
    assert "Execution: SUCCESS" in tracker_report
    assert f"Commit: {commit}" in tracker_report
    assert "Push: SUCCESS" in tracker_report


def test_jira_task_clones_and_publishes_to_configured_github_remote(tmp_path):
    remote = _initialize_remote(tmp_path)
    _workflow(tmp_path)
    requests = []
    comments = []
    git_invocations = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "GET" and request.url.path.endswith(f"/issue/{TASK_ID}"):
            return httpx.Response(
                200,
                json={
                    "key": TASK_ID,
                    "fields": {
                        "summary": "Update the service",
                        "description": "Publish a small source change.",
                        "issuetype": {"name": "Task"},
                        "components": [],
                    },
                },
            )
        if request.method == "GET" and request.url.path.endswith(
            f"/issue/{TASK_ID}/comment"
        ):
            return httpx.Response(200, json={"comments": [], "total": 0})
        if request.method == "POST" and request.url.path.endswith(
            f"/issue/{TASK_ID}/comment"
        ):
            body = request.read().decode("utf-8")
            comments.append(json.loads(body)["body"])
            return httpx.Response(201, json={"id": "jira-comment"})
        return httpx.Response(404)

    root_config = _repository_config(tmp_path)
    root_config["jira_projects"] = {"ENG": {"repository": "service"}}
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps(root_config), encoding="utf-8")
    resolver = ConfiguredJiraRepositoryResolver(root_config)
    jira = JiraClient("https://jira.invalid", "integration-jira-token")
    store = RunStore(tmp_path / "runs.db")
    registry = RunRegistry()
    agent = _write_agent()
    real_http_client = httpx.Client

    def jira_http_client(*args, **kwargs):
        return real_http_client(
            *args, transport=httpx.MockTransport(handle), **kwargs
        )

    with _install_local_github_transport(remote, git_invocations), patch(
        "app.integrations.trackers.jira.client.httpx.Client", side_effect=jira_http_client
    ), patch(
        "app.integrations.trackers.jira.orchestrator.create_configured_agents",
        return_value={"implementer": agent},
    ):
        assert run_jira_issue(
            TASK_ID,
            resolver,
            registry=registry,
            jira_client=jira,
            config_path=config_path,
            store=store,
        )

    assert requests
    assert all(request.url.host == "jira.invalid" for request in requests)
    assert all(
        request.headers["authorization"] == "Bearer integration-jira-token"
        for request in requests
    )
    assert len(comments) == 1
    assert any(
        any(GITHUB_URL in argument for argument in arguments)
        for arguments, _env in git_invocations
    )
    assert any("push" in arguments for arguments, _env in git_invocations)
    assert all(
        "integration-jira-token" not in environment.values()
        and not any("JIRA" in name for name in environment)
        for _arguments, environment in git_invocations
    )
    _assert_published(
        remote=remote,
        store=store,
        source="jira",
        connection_id=jira.connection_id,
        tracker_report=comments[0],
    )


def test_linear_task_clones_and_publishes_to_configured_github_remote(
    tmp_path, monkeypatch
):
    remote = _initialize_remote(tmp_path)
    _workflow(tmp_path)
    requests = []
    comments = []
    git_invocations = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        body = json.loads(request.content)
        if "AgentIssue" in body["query"]:
            return httpx.Response(
                200,
                json={
                    "data": {
                        "issue": {
                            "id": "linear-issue-uuid",
                            "identifier": TASK_ID,
                            "title": "Update the service",
                            "description": "Publish a small source change.",
                            "url": "https://linear.app/acme/issue/ENG-42",
                            "team": {
                                "id": "team-uuid",
                                "name": "Engineering",
                                "key": "ENG",
                            },
                            "project": {"id": "project-uuid", "name": "Service"},
                            "state": {
                                "id": "state-uuid",
                                "name": "Todo",
                                "type": "unstarted",
                            },
                            "labels": {"nodes": [{"id": "label", "name": "Change"}]},
                            "comments": {
                                "nodes": [],
                                "pageInfo": {
                                    "hasNextPage": False,
                                    "endCursor": None,
                                },
                            },
                        }
                    }
                },
            )
        if "AgentCommentCreate" in body["query"]:
            comment = body["variables"]["input"]["body"]
            comments.append(comment)
            return httpx.Response(
                200,
                json={
                    "data": {
                        "commentCreate": {
                            "success": True,
                            "comment": {"id": "linear-comment", "body": comment},
                        }
                    }
                },
            )
        return httpx.Response(400)

    config = _repository_config(tmp_path)
    config["linear"] = {
        "token_env": "INTEGRATION_LINEAR_TOKEN",
        "connection_id": "linear-integration",
        "endpoint": "https://linear.invalid/graphql",
        "repositories": [
            {
                "team_id": "team-uuid",
                "project_id": "project-uuid",
                "repository": "service",
            }
        ],
    }
    monkeypatch.setenv("INTEGRATION_LINEAR_TOKEN", "integration-linear-token")
    store = RunStore(tmp_path / "runs.db")
    registry = RunRegistry()
    agent = _write_agent()
    real_linear_client = LinearClient

    def linear_client(token, **kwargs):
        return real_linear_client(
            token,
            transport=httpx.MockTransport(handle),
            **kwargs,
        )

    with _install_local_github_transport(remote, git_invocations), patch(
        "app.integrations.trackers.linear.composition.LinearClient", side_effect=linear_client
    ), patch(
        "app.integrations.trackers.linear.composition.create_configured_agents",
        return_value={"implementer": agent},
    ):
        assert run_linear_issue(
            "linear-issue-uuid",
            config,
            tmp_path,
            registry=registry,
            store=store,
        )

    assert requests
    assert all(request.url.host == "linear.invalid" for request in requests)
    assert all(
        request.headers["authorization"] == "integration-linear-token"
        for request in requests
    )
    assert len(comments) == 1
    assert any(
        any(GITHUB_URL in argument for argument in arguments)
        for arguments, _env in git_invocations
    )
    assert any("push" in arguments for arguments, _env in git_invocations)
    assert all(
        "integration-linear-token" not in environment.values()
        and not any("LINEAR" in name for name in environment)
        for _arguments, environment in git_invocations
    )
    _assert_published(
        remote=remote,
        store=store,
        source="linear",
        connection_id=config["linear"]["connection_id"],
        tracker_report=comments[0],
    )
