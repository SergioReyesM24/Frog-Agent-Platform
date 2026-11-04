import asyncio
import json
import subprocess
from types import SimpleNamespace
from typing import ClassVar

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agents.policy import AgentAccess
from app.domain import AgentResult
from app.repositories.action_runtime import RepositoryActionWorkerResult
from app.repositories.actions import RepositoryActions, _PublicationBackend
from app.run_registry import RunRegistry
from app.runtime.process_runner import ProcessCancelled, ProcessResult
from app.runtime.task_runtime import ObservationPaused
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
        observed_shas=[],
        publications=[],
        mutate_analysis=False,
        fail_tests=False,
        remote=remote,
    )

    class Agent:
        name = "fake"

        async def execute(self, request):
            state.requests.append(request)
            state.observed_shas.append(git(request.cwd, "rev-parse", "HEAD"))
            if (
                request.policy.access is AgentAccess.WORKSPACE_WRITE
                or state.mutate_analysis
            ):
                (request.cwd / "example.txt").write_text("fixed\n", encoding="utf-8")
            text = "# Informe\n\nDefecto comprobado en example.txt:1."
            return AgentResult(True, 0, "Agent progress and tool logs", "diagnostics", "raw logs", final_response=text)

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


def test_evaluation_admission_keeps_branch_separate_from_pinned_sha(actions):
    from app.evaluations.models import EvaluationInput

    service, state = actions
    sha = git(state.remote, "rev-parse", "refs/heads/main")
    frozen = EvaluationInput.model_validate({
        "environment": {"url": "http://application:8080", "agent": "investigator"},
        "branch": "main", "head_sha": sha,
        "criteria": [{"id": "A", "description": "Real browser criterion"}],
    })
    first = service.enqueue_evaluation("a" * 32, "service", frozen, "Return evaluation JSON")
    second = service.enqueue_evaluation("a" * 32, "service", frozen, "Return evaluation JSON")
    assert first["id"] == second["id"]
    assert first["base_branch"] == "main"
    assert first["base_sha"] == sha
    assert first["evaluation"] == frozen.model_dump()
    with pytest.raises(ValueError, match="desde una PR"):
        service.enqueue_analysis("service", "change-evaluation")
    with pytest.raises(ValueError, match="análisis completado"):
        service.enqueue_corrections(first["id"])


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


def test_completed_dead_code_analysis_has_a_report_without_task_execution_id(actions):
    from app.web.server import create_app

    service, _ = actions
    job = service.enqueue_analysis("service", "dead-code")
    service.execute(job["id"])
    client = TestClient(create_app(service.registry, service.store, repository_actions=service))
    snapshot = client.get("/api/runs").json()
    card = next(run for run in snapshot["recent"] if run["external_id"] == job["id"])
    assert card["source"] == "repository_action"
    assert card["status"] == "SUCCESS"
    assert card["repository_key"] == "service"
    assert not card.get("execution_id")
    report = client.get(f"/api/repository-actions/runs/{card['external_id']}")
    assert report.status_code == 200
    assert report.json()["report"].startswith("# Informe")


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
    interrupted["status"] = "RUNNING"
    service.action_store.save_action(interrupted)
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


def test_publication_backend_redacts_failures_and_propagates_cancellation(monkeypatch):
    from app.runtime.redaction import RedactionRegistry

    secret = "publication-backend-test-secret"
    registry = RedactionRegistry()
    registry.register_secret(secret, purpose="publication backend test")
    monkeypatch.setattr("app.runtime.redaction.redactions", registry)

    def fail_publication():
        raise RuntimeError(f"forge response included {secret}")

    result = asyncio.run(_PublicationBackend(fail_publication).execute(None))
    assert not result.success
    assert result.exit_code == 1
    assert "[redacted]" in result.error
    assert secret not in result.error

    def cancel_publication():
        raise ProcessCancelled()

    with pytest.raises(ProcessCancelled):
        asyncio.run(_PublicationBackend(cancel_publication).execute(None))


def test_action_api_validation_and_reports(actions):
    service, _ = actions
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


def test_unavailable_actions_still_describe_configured_repositories():
    app = FastAPI()
    app.include_router(repository_actions_router(
        None,
        repository_catalog=[{
            "name": "service",
            "display_name": "Service",
            "base_branch": "main",
        }],
    ))
    with TestClient(app) as client:
        result = client.get("/api/repository-actions").json()
        assert result["available"] is False
        assert result["reason"] == "remote_actions_not_configured"
        assert result["repositories"] == [{
            "name": "service",
            "display_name": "Service",
            "base_branch": "main",
        }]


def test_action_storage_ignores_legacy_json_state(actions):
    service, _ = actions
    legacy = {
        "id": "legacy-action",
        "repository": "service",
        "action": "code-review",
        "title": "Revisión de código",
        "status": "SUCCESS",
        "created_at": "2026-01-01T00:00:00+00:00",
        "base_branch": "main",
        "base_sha": "a" * 40,
        "prompt": "legacy prompt",
        "agent": "reviewer",
        "timeout_minutes": 30,
        "report": "legacy report",
    }
    legacy_root = service.config_path.parent / "data" / "repository-actions"
    legacy_root.mkdir(parents=True, exist_ok=True)
    (legacy_root / "settings.json").write_text(json.dumps({
        "templates": {"code-review": {"prompt": "legacy template", "agent": "reviewer", "timeout_minutes": 7}},
        "repositories": {},
    }), encoding="utf-8")
    (legacy_root / "job-legacy-action.json").write_text(json.dumps(legacy), encoding="utf-8")

    restored = RepositoryActions(
        service.config_path,
        service.store,
        RunRegistry(),
        agents_factory=service._agents_factory,
        publisher_factory=service._publisher_factory,
    )
    assert restored.action_store.get_action("legacy-action") is None
    assert restored.action_store.templates() == {"templates": {}, "repositories": {}}


def test_remote_actions_publish_corrections_from_the_control_plane(actions):
    service, state = actions
    base_sha = git(state.remote.parent, "--git-dir", str(state.remote), "rev-parse", "refs/heads/main")

    class RemoteRunner:
        runtime_backend = "kubernetes"
        environment: ClassVar[dict[str, str]] = {}

        @staticmethod
        def execution_id(action_id, attempt):
            return f"remote-{action_id}-{attempt}"

        def run(self, job, parent, repository, *, cancel_event=None, on_change=None):
            if job["action"] == "corrections":
                return RepositoryActionWorkerResult(
                    execution_id=self.execution_id(job["id"], job["attempt"]),
                    action_id=job["id"],
                    attempt=job["attempt"],
                    status="SUCCESS",
                    base_sha=base_sha,
                    report="Correction summary",
                    branch="codex/manual-correction",
                    commit_sha="b" * 40,
                    branch_pushed=True,
                )
            return RepositoryActionWorkerResult(
                execution_id=self.execution_id(job["id"], job["attempt"]),
                action_id=job["id"],
                attempt=job["attempt"],
                status="SUCCESS",
                base_sha=base_sha,
                report="# Verified report",
            )

    remote_service = RepositoryActions(
        service.config_path,
        service.store,
        RunRegistry(),
        agents_factory=service._agents_factory,
        publisher_factory=service._publisher_factory,
        remote_runner=RemoteRunner(),
    )
    report = remote_service.enqueue_analysis("service", "code-review")
    remote_service.execute(report["id"])
    assert remote_service.job(report["id"])["status"] == "SUCCESS"

    correction = remote_service.enqueue_corrections(report["id"])
    remote_service.execute(correction["id"])
    correction = remote_service.job(correction["id"])
    assert correction["status"] == "SUCCESS"
    assert correction["publication_status"] == "PUBLISHED"
    assert correction["pr_url"] == "https://example.test/pull/1"
    assert state.publications[0][0:2] == ("codex/manual-correction", "main")


def test_remote_report_is_recovered_after_control_plane_restart(actions):
    service, state = actions
    base_sha = git(state.remote.parent, "--git-dir", str(state.remote), "rev-parse", "refs/heads/main")

    class RemoteRunner:
        runtime_backend = "kubernetes"
        environment: ClassVar[dict[str, str]] = {}

        def __init__(self):
            self.results = {}
            self.calls = 0

        @staticmethod
        def execution_id(action_id, attempt):
            return f"remote-{action_id}-{attempt}"

        def run(self, job, parent, repository, *, cancel_event=None, on_change=None):
            self.calls += 1
            result = self.results.setdefault(job["id"], RepositoryActionWorkerResult(
                execution_id=self.execution_id(job["id"], job["attempt"]),
                action_id=job["id"],
                attempt=job["attempt"],
                status="SUCCESS",
                base_sha=base_sha,
                report="# Persisted report",
            ))
            if self.calls == 1:
                raise ObservationPaused("simulated control-plane restart after worker result")
            return result

    remote = RemoteRunner()
    first = RepositoryActions(
        service.config_path,
        service.store,
        RunRegistry(),
        remote_runner=remote,
    )
    queued = first.enqueue_analysis("service", "code-review")
    with pytest.raises(ObservationPaused):
        first.execute(queued["id"])
    assert first.job(queued["id"])["status"] == "RUNNING"

    restarted = RepositoryActions(
        service.config_path,
        service.store,
        RunRegistry(),
        remote_runner=remote,
    )
    restarted.execute(queued["id"])
    restored = restarted.job(queued["id"])
    assert restored["status"] == "SUCCESS"
    assert restored["report"] == "# Persisted report"
    assert len(restarted.jobs()) == 1
    assert remote.calls == 2


def test_remote_pr_publication_is_idempotent_after_control_plane_restart(actions):
    service, state = actions
    base_sha = git(state.remote.parent, "--git-dir", str(state.remote), "rev-parse", "refs/heads/main")

    class RemoteRunner:
        runtime_backend = "kubernetes"
        environment: ClassVar[dict[str, str]] = {}

        @staticmethod
        def execution_id(action_id, attempt):
            return f"remote-{action_id}-{attempt}"

        def run(self, job, parent, repository, *, cancel_event=None, on_change=None):
            correction = job["action"] == "corrections"
            return RepositoryActionWorkerResult(
                execution_id=self.execution_id(job["id"], job["attempt"]),
                action_id=job["id"],
                attempt=job["attempt"],
                status="SUCCESS",
                base_sha=base_sha,
                report="# Correction report" if correction else "# Analysis report",
                branch="codex/manual-correction" if correction else None,
                commit_sha="b" * 40 if correction else None,
                branch_pushed=correction,
            )

    class IdempotentPublisher:
        def publish(self, *args):
            state.publication_calls = getattr(state, "publication_calls", 0) + 1
            if not state.publications:
                state.publications.append(args)
            if state.publication_calls == 1:
                raise ObservationPaused("simulated lost response after the PR was created")
            return "https://example.test/pull/1"

    remote = RemoteRunner()
    first = RepositoryActions(
        service.config_path,
        service.store,
        RunRegistry(),
        remote_runner=remote,
        publisher_factory=lambda config, name: IdempotentPublisher(),
    )
    report = first.enqueue_analysis("service", "code-review")
    first.execute(report["id"])
    correction = first.enqueue_corrections(report["id"])
    with pytest.raises(ObservationPaused):
        first.execute(correction["id"])
    interrupted = first.job(correction["id"])
    assert interrupted["status"] == "RUNNING"
    assert interrupted["branch_pushed"] is True
    assert interrupted["pr_url"] is None

    restarted = RepositoryActions(
        service.config_path,
        service.store,
        RunRegistry(),
        remote_runner=remote,
        publisher_factory=lambda config, name: IdempotentPublisher(),
    )
    restarted.execute(correction["id"])
    published = restarted.job(correction["id"])
    assert published["status"] == "SUCCESS"
    assert published["publication_status"] == "PUBLISHED"
    assert published["pr_url"] == "https://example.test/pull/1"
    assert len(state.publications) == 1
    assert state.publication_calls == 2


def test_custom_type_survives_reload_and_deletion_preserves_queued_snapshot(actions):
    service, state = actions
    definition = {"title": "Auditoría propia", "prompt": "Inspect evidence only", "agent": "reviewer", "timeout_minutes": 12}
    custom = service.save_analysis_type(definition)
    assert custom["id"].startswith("custom-")
    # Reopen the SQL-backed service rather than relying on its in-memory settings.
    reopened = RepositoryActions(service.config_path, service.store, RunRegistry(), agents_factory=service._agents_factory, publisher_factory=service._publisher_factory)
    assert custom["id"] in {item["id"] for item in reopened.describe()["templates"]}
    queued = reopened.enqueue_analysis("service", custom["id"], "main")
    assert queued["base_sha"] == git(state.remote, "rev-parse", "main")
    reopened.save_analysis_type({**definition, "title": "Otro nombre", "prompt": "New instructions"}, custom["id"])
    reopened.save_template(custom["id"], {"prompt": "Repo override", "agent": "reviewer", "timeout_minutes": 5}, "service")
    reopened.delete_analysis_type(custom["id"])
    assert custom["id"] not in reopened.action_store.templates()["templates"]
    assert custom["id"] not in reopened.action_store.templates()["repositories"].get("service", {})
    assert reopened.job(queued["id"])["title"] == "Auditoría propia"
    assert reopened.job(queued["id"])["prompt"] == "Inspect evidence only"
    with pytest.raises(ValueError, match="desconocida"):
        reopened.enqueue_analysis("service", custom["id"])
    reopened.execute(queued["id"])
    assert reopened.job(queued["id"])["status"] == "SUCCESS"
    assert state.requests[0].policy.access is AgentAccess.READ_ONLY
    assert "Inspect evidence only" in state.requests[0].prompt
    reopened.action_store.close()


def test_branch_discovery_and_admission_are_pinned_and_deduplicated_per_branch(actions):
    service, state = actions
    original = git(state.remote, "rev-parse", "main")
    git(state.remote, "update-ref", "refs/heads/feature/audit", original)
    assert service.branches("service") == [{"name": "feature/audit", "sha": original}, {"name": "main", "sha": original}]
    main = service.enqueue_analysis("service", "dead-code", "main")
    feature = service.enqueue_analysis("service", "dead-code", "feature/audit")
    assert main["id"] != feature["id"]
    assert service.enqueue_analysis("service", "dead-code", "feature/audit")["id"] == feature["id"]
    seed = service.config_path.parent / "seed"
    (seed / "example.txt").write_text("new head", encoding="utf-8")
    git(seed, "add", "."); git(seed, "commit", "-m", "Advance main"); git(seed, "push", "origin", "main")
    assert main["base_sha"] == original
    service.execute(main["id"])
    assert service.job(main["id"])["base_sha"] == original
    assert service.job(main["id"])["status"] == "SUCCESS"
    assert state.observed_shas == [original]


@pytest.mark.parametrize("branch", ["", "--help", "missing", "main;echo bad"])
def test_invalid_branches_do_not_create_actions(actions, branch):
    from app.repositories.git.workspace import GitError
    service, _ = actions
    with pytest.raises((ValueError, GitError)):
        service.enqueue_analysis("service", "dead-code", branch)
    assert service.jobs("service") == []


def test_custom_type_http_crud_and_builtins_cannot_be_deleted(actions):
    service, _ = actions
    app = FastAPI(); app.include_router(repository_actions_router(service))
    definition = {"title": "Mi análisis", "prompt": "Check this repository", "agent": "reviewer", "timeout_minutes": 5}
    with TestClient(app) as client:
        created = client.post("/api/repository-actions/types", json=definition)
        assert created.status_code == 201
        action = created.json()["id"]
        assert client.get("/api/repository-actions/branches", params={"repository": "service"}).json()[0]["name"] == "main"
        assert client.put(f"/api/repository-actions/types/{action}", json={**definition, "title": "Editado"}).status_code == 200
        assert client.delete("/api/repository-actions/types/dead-code").status_code == 404
        assert client.delete(f"/api/repository-actions/types/{action}").status_code == 204
        assert client.put(f"/api/repository-actions/types/{action}", json=definition).status_code == 404
        assert client.post("/api/repository-actions/types", json={**definition, "title": "   "}).status_code == 400
        assert client.post("/api/repository-actions/types", json={**definition, "agent": "not-configured"}).status_code == 400


def test_custom_types_require_admin_and_cookie_writes_require_same_origin(actions, tmp_path, monkeypatch):
    from app.product_configuration import initialize_product_configuration
    from app.web.configuration_admin import configuration_admin_router
    service, _ = actions
    admin_path = tmp_path / "managed.json"
    monkeypatch.setenv("FROG_DATA_DIR", str(tmp_path / "managed-data"))
    monkeypatch.setenv("FROG_ADMIN_TOKEN", "synthetic-admin-test-with-at-least-32-characters")
    initialize_product_configuration(admin_path)
    app = FastAPI(); app.state.configuration_path = admin_path
    app.include_router(repository_actions_router(service)); app.include_router(configuration_admin_router(admin_path))
    definition = {"title": "Autenticado", "prompt": "Inspect", "agent": "reviewer", "timeout_minutes": 5}
    with TestClient(app) as client:
        assert client.get("/api/repository-actions/branches", params={"repository": "service"}).status_code == 401
        assert client.post("/api/repository-actions/types", json=definition).status_code == 401
        assert client.post("/api/admin/login", json={"token": "synthetic-admin-test-with-at-least-32-characters"}, headers={"Origin": "http://testserver"}).status_code == 200
        assert client.post("/api/repository-actions/types", json=definition, headers={"Origin": "http://other.test"}).status_code == 403
        created = client.post("/api/repository-actions/types", json=definition, headers={"Origin": "http://testserver"})
        assert created.status_code == 201
        assert client.delete("/api/repository-actions/types/" + created.json()["id"], headers={"Origin": "http://testserver"}).status_code == 204


def test_corrections_use_fixed_defaults_and_reject_template_edits(actions):
    from app.repositories.actions import DEFAULT_TEMPLATES
    service, _ = actions
    old = {"prompt": "Legacy customized corrections", "agent": "reviewer", "timeout_minutes": 2}
    service.action_store.save_template("corrections", old)
    service.action_store.save_template("corrections", old, "service")
    reopened = RepositoryActions(service.config_path, service.store, RunRegistry(), agents_factory=service._agents_factory, publisher_factory=service._publisher_factory)
    report = reopened.enqueue_analysis("service", "dead-code")
    reopened.execute(report["id"])
    correction = reopened.enqueue_corrections(report["id"])
    assert correction["prompt"] == DEFAULT_TEMPLATES["corrections"][2]
    assert correction["agent"] == "implementer"
    assert correction["timeout_minutes"] == 30
    assert "corrections" not in {item["id"] for item in reopened.describe()["templates"]}
    assert "corrections" not in {item["id"] for item in reopened.describe()["repositories"][0]["actions"]}
    app = FastAPI(); app.include_router(repository_actions_router(reopened))
    with TestClient(app) as client:
        for repository in (None, "service"):
            for template in (old, None):
                assert client.put("/api/repository-actions/templates", json={"action": "corrections", "repository": repository, "template": template}).status_code == 400
    # Existing admitted work remains a snapshot even if legacy rows still exist.
    assert reopened.job(correction["id"])["prompt"] == correction["prompt"]
    reopened.action_store.close()


def test_remote_action_logs_remain_accessible_after_runtime_cleanup(actions):
    from app.runtime.events import RunnerEvent
    from app.web.server import create_app

    service, _ = actions
    job = service.enqueue_analysis("service", "code-review")
    execution_id = "repository-action-log-test"
    job["runtime_execution_id"] = execution_id
    service.action_store.save_action(job)
    service.store.create_repository_action_execution(execution_id, job["id"], 1, {
        "agent": job["agent"], "agent_provider": "codex_cli", "base_sha": job["base_sha"],
    })
    for sequence, (stream, text) in enumerate([("stdout", "Inspecting"), ("stderr", "diagnostic"), ("stdout", " completed")], 1):
        service.store.persist_repository_action_event(execution_id, RunnerEvent(
            execution_id=execution_id, sequence=sequence, type="repository_action_output",
            payload={"step_id": "analyze", "stream": stream, "text": text},
        ))
    service.store.finish_repository_action_execution(execution_id, "SUCCESS")
    service.store.mark_repository_action_runtime_cleaned(execution_id)
    client = TestClient(create_app(service.registry, service.store, repository_actions=service))
    card = client.get("/api/runs").json()["current"][0]
    assert card["execution_id"] == execution_id
    detail = client.get(f"/api/executions/{execution_id}")
    assert detail.status_code == 200
    assert detail.json()["external_id"] == job["id"]
    logs = client.get(f"/api/executions/{execution_id}/logs").json()
    assert logs["steps"][0]["stdout"] == "Inspecting completed"
    assert logs["steps"][0]["stderr"] == "diagnostic"
    assert service.job(job["id"])["report"] is None
    job.update(status="FAILED", error="Publication failed")
    service.action_store.save_action(job)
    detail = client.get(f"/api/executions/{execution_id}").json()
    assert detail["execution_status"] == "FAILED"
    assert detail["error"] == "Publication failed"


def test_control_plane_git_uses_credentials_instead_of_runner_secret_references(actions, monkeypatch):
    service, _ = actions
    config = json.loads(service.config_path.read_text(encoding="utf-8"))
    config["repositories"]["service"]["credentials"] = {"username_env": "CONTROL_GIT_USERNAME", "password_env": "CONTROL_GIT_TOKEN"}
    service.config_path.write_text(json.dumps(config), encoding="utf-8")
    monkeypatch.setenv("CONTROL_GIT_USERNAME", "actual-control-plane-user")
    monkeypatch.setenv("CONTROL_GIT_TOKEN", "actual-control-plane-token")
    remote = SimpleNamespace(environment={"CONTROL_GIT_USERNAME": "cluster-secret-reference", "CONTROL_GIT_TOKEN": "cluster-secret-reference"})
    remote_service = RepositoryActions(service.config_path, service.store, RunRegistry(), remote_runner=remote)
    for catalog in [remote_service.catalog, remote_service.validate_configuration_change(config)]:
        credentials = catalog.repository("service").git.git_credentials
        assert credentials.username == "actual-control-plane-user"
        assert credentials.password == "actual-control-plane-token"
