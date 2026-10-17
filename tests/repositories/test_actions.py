import json
import subprocess
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agents.policy import AgentAccess
from app.domain import AgentResult
from app.repositories.actions import RepositoryActions
from app.run_registry import RunRegistry
from app.runtime.process_runner import ProcessResult
from app.storage.persistence import RunStore
from app.web.repository_actions import repository_actions_router


def git(path, *args):
    return subprocess.run(
        ["git", *args], cwd=path, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def actions(tmp_path, monkeypatch):
    for key in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(key, "Frog Test")
    for key in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(key, "frog@example.test")
    remote, seed = tmp_path / "remote.git", tmp_path / "seed"
    git(tmp_path, "init", "--bare", str(remote))
    git(tmp_path, "init", "-b", "main", str(seed))
    (seed / "example.txt").write_text("bug\n", encoding="utf-8")
    git(seed, "add", ".")
    git(seed, "commit", "-m", "Initial")
    git(seed, "remote", "add", "origin", str(remote))
    git(seed, "push", "origin", "main")
    config = {
        "workspace_root": str(tmp_path / "worktrees"),
        "repositories": {
            "service": {
                "url": str(remote),
                "local_path": str(tmp_path / "clone"),
                "base_branch": "main",
            }
        },
        "agents": {
            role: {"backend": "fake"}
            for role in ("reviewer", "investigator", "implementer")
        },
    }
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    state = SimpleNamespace(
        requests=[],
        publications=[],
        mutate_analysis=False,
        fail_tests=False,
        remote=remote,
    )

    class Agent:
        name = "fake"

        async def execute(self, request):
            state.requests.append(request)
            if (
                request.policy.access is AgentAccess.WORKSPACE_WRITE
                or state.mutate_analysis
            ):
                (request.cwd / "example.txt").write_text("fixed\n", encoding="utf-8")
            text = "# Informe\n\nDefecto comprobado en example.txt:1."
            return AgentResult(True, 0, text, "", text)

    class Profile:
        agent_test_command = ("test",)
        managed_test_runtime = False
        test_writer_context = None

        async def prepare(self, *args, **kwargs):
            return ProcessResult(0, "prepared", "", 0)

        async def validate_repository(self, *args, **kwargs):
            return ProcessResult(1 if state.fail_tests else 0, "tests", "", 0)

    class Publisher:
        def publish(self, *args):
            state.publications.append(args)
            return "https://example.test/pull/1"

    monkeypatch.setattr(
        "app.repositories.actions.create_repository_test_profile",
        lambda *a, **k: Profile(),
    )
    service = RepositoryActions(
        config_path,
        RunStore(tmp_path / "runs.db"),
        RunRegistry(),
        agents_factory=lambda runner: {role: Agent() for role in config["agents"]},
        publisher_factory=lambda config, name: Publisher(),
    )
    return service, state


def test_analysis_is_read_only_and_corrections_are_explicit_tested_and_idempotent(
    actions,
):
    service, state = actions
    report = service.enqueue_analysis("service", "code-review")
    assert service.enqueue_analysis("service", "code-review")["id"] == report["id"]
    service.execute(report["id"])
    report = service.job(report["id"])
    assert report["status"] == "SUCCESS"
    assert report["report"].startswith("# Informe")
    assert state.requests[0].policy.access is AgentAccess.READ_ONLY
    assert (
        git(state.remote, "for-each-ref", "--format=%(refname)", "refs/heads")
        == "refs/heads/main"
    )
    assert not state.publications
    fix = service.enqueue_corrections(report["id"])
    assert service.enqueue_corrections(report["id"])["id"] == fix["id"]
    assert fix["base_sha"] == report["base_sha"]
    service.execute(fix["id"])
    fix = service.job(fix["id"])
    assert fix["status"] == "SUCCESS", fix["error"]
    assert fix["pr_url"] == "https://example.test/pull/1"
    assert fix["branch"].startswith("codex/")
    assert git(state.remote, "show", fix["branch"] + ":example.txt") == "fixed"
    assert git(state.remote, "show", "main:example.txt") == "bug"
    assert state.requests[1].policy.access is AgentAccess.WORKSPACE_WRITE
    assert report["report"] in state.requests[1].prompt
    assert len(state.publications) == 1
    assert service.enqueue_corrections(report["id"])["id"] == fix["id"]
    logs = service.store.get_run_logs(fix["workflow_run_id"])
    assert [step["step_id"] for step in logs] == [
        "setup",
        "correct",
        "tests",
        "publish",
    ]


def test_failed_tests_prevent_push_and_pr_publication(actions):
    service, state = actions
    report = service.enqueue_analysis("service", "bug-search")
    service.execute(report["id"])
    fix = service.enqueue_corrections(report["id"])
    state.fail_tests = True
    service.execute(fix["id"])
    fix = service.job(fix["id"])
    assert fix["status"] == "FAILED"
    assert not state.publications
    assert (
        git(state.remote, "for-each-ref", "--format=%(refname)", "refs/heads")
        == "refs/heads/main"
    )
    assert service.store.get_run(fix["workflow_run_id"])["status"] == "FAILED"


def test_analysis_that_mutates_files_is_rejected_and_persisted_as_failed(actions):
    service, state = actions
    state.mutate_analysis = True
    job = service.enqueue_analysis("service", "dead-code")
    service.execute(job["id"])
    job = service.job(job["id"])
    assert job["status"] == "FAILED"
    assert "modificó" in job["error"]
    assert job["report"] is None
    assert service.store.get_run(job["workflow_run_id"])["status"] == "FAILED"
    with pytest.raises(ValueError):
        service.enqueue_corrections(job["id"])


def test_prompt_inheritance_snapshots_and_restart_recovery(actions):
    service, state = actions
    common = {"prompt": "Common analysis", "agent": "reviewer", "timeout_minutes": 5}
    custom = {**common, "prompt": "Specific service instructions"}
    service.save_template("code-review", common)
    assert (
        service.describe()["repositories"][0]["actions"][0]["prompt"]
        == common["prompt"]
    )
    service.save_template("code-review", custom, "service")
    job = service.enqueue_analysis("service", "code-review")
    service.save_template(
        "code-review", {**custom, "prompt": "Changed after enqueue"}, "service"
    )
    service.execute(job["id"])
    assert custom["prompt"] in state.requests[0].prompt
    assert "Changed after enqueue" not in state.requests[0].prompt
    service.save_template("code-review", None, "service")
    assert (
        service.describe()["repositories"][0]["actions"][0]["prompt"]
        == common["prompt"]
    )
    interrupted = service.enqueue_analysis("service", "dead-code")
    path = service.root / f"job-{interrupted['id']}.json"
    interrupted["status"] = "RUNNING"
    path.write_text(json.dumps(interrupted), encoding="utf-8")
    queued = service.enqueue_analysis("service", "bug-search")
    restored = RepositoryActions(
        service.config_path,
        service.store,
        RunRegistry(),
        agents_factory=service._agents_factory,
        publisher_factory=service._publisher_factory,
    )
    assert restored.job(interrupted["id"])["status"] == "INTERRUPTED"
    assert restored.job(job["id"])["report"] == service.job(job["id"])["report"]
    assert (
        restored.describe()["repositories"][0]["actions"][0]["prompt"]
        == common["prompt"]
    )
    assert restored.registry.list_runs()["current"][0]["external_id"] == queued["id"]
    restored.execute(queued["id"])
    assert restored.job(queued["id"])["status"] == "SUCCESS"


def test_publication_retry_reuses_pushed_branch_without_rerunning_agent(actions):
    service, state = actions
    original = service._publisher_factory
    calls = []

    class FailingPublisher:
        def publish(self, *args):
            calls.append(args)
            raise ValueError("Forge temporarily unavailable")

    report = service.enqueue_analysis("service", "code-review")
    service.execute(report["id"])
    fix = service.enqueue_corrections(report["id"])
    service._publisher_factory = lambda *args: FailingPublisher()
    service.execute(fix["id"])
    failed = service.job(fix["id"])
    assert failed["status"] == "FAILED"
    assert failed["branch_pushed"] is True
    assert "Forge temporarily unavailable" in failed["error"]
    requests_before = len(state.requests)
    service._publisher_factory = original
    retry = service.enqueue_corrections(report["id"])
    assert retry["id"] == fix["id"]
    service.execute(retry["id"])
    completed = service.job(retry["id"])
    assert completed["status"] == "SUCCESS"
    assert len(state.requests) == requests_before
    assert completed["branch"] == failed["branch"]
    assert completed["commit_sha"] == failed["commit_sha"]
    assert service.store.get_run(failed["workflow_run_id"])["status"] == "FAILED"
    assert service.store.get_run(completed["workflow_run_id"])["status"] == "SUCCESS"


def test_action_api_validation_and_reports(actions):
    service, state = actions
    app = FastAPI()
    app.include_router(repository_actions_router(service))
    with TestClient(app) as client:
        assert (
            client.get("/api/repository-actions").json()["repositories"][0]["name"]
            == "service"
        )
        assert (
            client.post(
                "/api/repository-actions/runs",
                json={"repository": "unknown", "action": "code-review"},
            ).status_code
            == 400
        )
        assert (
            client.get("/api/repository-actions/runs/../../config.json").status_code
            == 404
        )
        assert client.get("/api/repository-actions/runs/missing").status_code == 404
        assert (
            client.put(
                "/api/repository-actions/templates",
                json={
                    "action": "code-review",
                    "template": {"prompt": " ", "agent": "reviewer"},
                },
            ).status_code
            == 400
        )
        assert (
            client.put(
                "/api/repository-actions/templates",
                json={
                    "action": "code-review",
                    "template": {"prompt": "Review", "agent": "unknown"},
                },
            ).status_code
            == 400
        )
        job = client.post(
            "/api/repository-actions/runs",
            json={"repository": "service", "action": "code-review"},
        ).json()
        assert (
            client.post(
                f"/api/repository-actions/runs/{job['id']}/corrections"
            ).status_code
            == 400
        )
        service.execute(job["id"])
        report = client.get(f"/api/repository-actions/runs/{job['id']}").json()
        assert report["status"] == "SUCCESS"
        assert "prompt" not in client.get("/api/repository-actions/runs").json()[0]
