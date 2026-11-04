import json
from dataclasses import dataclass
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.evaluations.models import EvaluationInput, check_deployment, parse_result
from app.evaluations.service import ChangeEvaluations, EvaluationRequest
from app.evaluations.storage import EvaluationStore
from app.reviews.contracts import PullRequestIdentity
from app.storage.persistence import RunStore

SHA = "a" * 40


def spec():
    return EvaluationInput.model_validate({"environment": {"url": "http://localhost:8101"},
        "head_sha": SHA, "branch": "feature/change", "criteria": [{"id": "AC01", "description": "El usuario confirma desde el front"}]})


def report(outcome="PASS"):
    return json.dumps({"summary": "Recorrido terminado", "limitations": "Evidencia textual",
        "criteria": [{"id": "AC01", "outcome": outcome, "expected": "Confirmación visible",
                      "observed": "Recibo visible", "evidence": "Click en Confirmar y recibo 123"}]})


@pytest.mark.parametrize("outcome", ["PASS", "FAIL", "INCONCLUSIVE"])
def test_functional_outcome_independent_of_execution(outcome):
    assert parse_result(report(outcome), spec()).outcome == outcome


def test_result_rejects_missing_duplicate_and_unknown_criteria():
    payload = json.loads(report())
    payload["criteria"].append(payload["criteria"][0])
    with pytest.raises(ValueError):
        parse_result(json.dumps(payload), spec())
    payload["criteria"] = [{**payload["criteria"][0], "id": "invented"}]
    with pytest.raises(ValueError):
        parse_result(json.dumps(payload), spec())


@pytest.mark.parametrize("url", ["http://user:secret@host", "http://host/?token=secret", "file:///tmp/x"])
def test_environment_rejects_credentials_and_non_http(url):
    with pytest.raises(ValueError):
        EvaluationInput.model_validate({**spec().model_dump(), "environment": {"url": url}})


@dataclass
class Snapshot:
    identity: PullRequestIdentity = PullRequestIdentity("github_pr", "https://api.github.com", "org/app", "3")
    url: str = "https://github.com/org/app/pull/3"
    title: str = "Corregir confirmación"
    description: str = "El ticket completo"
    state: str = "open"
    head_sha: str = SHA
    base_sha: str = "b" * 40
    changed_files: tuple = ("app.py",)
    diff: str = "+fixed"


@pytest.fixture
def service(tmp_path):
    jobs = {}
    task_store = RunStore(tmp_path / "tasks.sqlite")
    actions = SimpleNamespace(
        store=task_store,
        configuration={"repositories": {"app": {"evaluation": {"environments": {"candidate": {"url": "http://localhost:8101"}}}}}},
        catalog=SimpleNamespace(repository=lambda name: name),
        action_store=SimpleNamespace(get_action=jobs.get),
        job=lambda identifier: jobs[identifier], describe=lambda: {"agents": ["reviewer"]},
        branches=lambda repository: [{"name": "feature/change", "sha": SHA}],
    )
    def enqueue(identifier, repository, frozen, prompt):
        jobs[identifier] = {"id": identifier, "repository": repository, "status": "QUEUED", "evaluation": frozen.model_dump()}
        return jobs[identifier]
    actions.enqueue_evaluation = enqueue
    snapshot = Snapshot()
    check = SimpleNamespace(error=None)
    def deployment_check(frozen):
        if check.error:
            raise ValueError(check.error)
    store = EvaluationStore(f"sqlite:///{tmp_path / 'evaluations.sqlite'}")
    instance = ChangeEvaluations(actions, store=store,
        publisher_factory=lambda *args: SimpleNamespace(fetch_snapshot=lambda number: snapshot),
        deployment_check=deployment_check)
    yield instance, jobs, snapshot, check
    store.close()
    task_store.close()


def request():
    return EvaluationRequest(id=uuid4().hex, repository="app", pull_request=3,
        expected_head_sha=SHA, environment="candidate", task_context="Corregir el ticket",
        criteria=spec().criteria)


def test_admission_replay_adopts_original_even_after_head_changes(service):
    instance, jobs, snapshot, _ = service
    body = request()
    first = instance.request(body)
    snapshot.head_sha = "c" * 40
    replay = instance.request(body)
    assert first["id"] == replay["id"]
    assert replay["input"]["head_sha"] == SHA
    with pytest.raises(ValueError, match="otra solicitud"):
        instance.request(body.model_copy(update={"task_context": "Otro ticket"}))


def test_waits_for_revision_then_recovers_same_action_and_preserves_failure(service):
    instance, jobs, snapshot, check = service
    body = request()
    instance.request(body)
    check.error = "Otro commit desplegado"
    instance.advance(body.id)
    assert not jobs
    check.error = None
    instance.advance(body.id)
    assert len(jobs) == 1
    instance.advance(body.id)
    assert len(jobs) == 1
    jobs[body.id].update(status="SUCCESS", report=report("FAIL"))
    instance.advance(body.id)
    result = instance.detail(body.id)
    assert result["status"] == "COMPLETED"
    assert result["outcome"] == "FAIL"
    snapshot.head_sha = "c" * 40
    result = instance.detail(body.id)
    assert result["status"] == "STALE"
    assert result["outcome"] == "FAIL"
    assert result["input"]["head_sha"] == SHA


def test_rejects_changed_pr_and_nonconfigured_environment(service):
    instance, _, snapshot, _ = service
    body = request()
    with pytest.raises(ValueError, match="entorno"):
        instance.request(body.model_copy(update={"environment": "http://untrusted"}))
    snapshot.head_sha = "c" * 40
    with pytest.raises(ValueError, match="ha cambiado"):
        instance.request(body)


def test_structured_result_is_not_accepted_from_successful_but_invalid_agent(service):
    instance, jobs, _, _ = service
    body = request()
    instance.request(body)
    instance.advance(body.id)
    jobs[body.id].update(status="SUCCESS", report="# Looks good")
    instance.advance(body.id)
    result = instance.detail(body.id)
    assert result["status"] == "FAILED"
    assert result["outcome"] is None


def test_recovery_adopts_action_created_before_projection_was_saved(service):
    instance, jobs, _, _ = service
    body = request()
    first = instance.request(body)
    row = instance.store.get(body.id)
    frozen = EvaluationInput.model_validate(row["snapshot"]["input"])
    instance.actions.enqueue_evaluation(body.id, body.repository, frozen, row["snapshot"]["prompt"])
    recovered = ChangeEvaluations(instance.actions, store=instance.store,
        publisher_factory=instance._publisher_factory, deployment_check=instance._check_deployment)
    recovered.advance(body.id)
    assert len(jobs) == 1
    assert recovered.detail(body.id)["status"] == "QUEUED"
    assert instance.store.get(body.id)["progress"]["deadline"] == first["deadline"]


def test_projection_uses_compare_and_swap_and_does_not_modify_admission(service):
    instance, _, _, _ = service
    body = request()
    instance.request(body)
    row = instance.store.get(body.id)
    assert instance.store.advance(row, {**row["progress"], "error": "Primer observador"})
    assert not instance.store.advance(row, {**row["progress"], "error": "Observador antiguo"})
    updated = instance.store.get(body.id)
    assert updated["snapshot"] == row["snapshot"]
    assert updated["progress"]["error"] == "Primer observador"


def test_evaluation_worker_participates_in_server_health(service):
    from fastapi.testclient import TestClient
    from app.web.server import create_app

    instance, _, _, _ = service
    with TestClient(create_app(workers=(instance,))) as client:
        response = client.get("/api/health")
        assert response.status_code == 200
        assert response.json()["status"] == "ok"
        assert instance.running is True
    assert instance.running is False


def published_task(instance, tmp_path, execution_id="task-execution", trigger="pull_request"):
    from tests.runtime.test_runner_protocol import execution_context
    from tests.runtime.test_native_task_runtime import _native_admission
    from app.evaluations.models import task_evaluation_plan
    from sqlalchemy import update
    from app.storage.persistence import _task_executions
    root = tmp_path / execution_id
    root.mkdir()
    _, original, local = execution_context.__wrapped__(root)
    configuration = instance.actions.configuration
    configuration["repositories"]["app"]["evaluation"]["automation"] = {"trigger": trigger, "environment": "candidate"}
    plan = task_evaluation_plan(configuration, "app", "Ticket original", "Objetivo original", ["El usuario confirma desde el front"])
    original = original.model_copy(update={"repository": "app", "work_item": original.work_item.model_copy(update={"source_metadata": {"evaluation": plan}})})
    native, _ = _native_admission(instance.actions.store, original, local)
    # The helper uses a stable fixture ID; expose it to all expectations.
    instance.actions.store.finish_task_execution(native.execution_id, "SUCCESS")
    with instance.actions.store._engine.begin() as connection:
        connection.execute(update(_task_executions).where(_task_executions.c.execution_id == native.execution_id).values(result_commit_sha=SHA))
    instance.actions.store.save_execution_pull_request(native.execution_id, {"url": "https://github.com/org/app/pull/3", "identity": {"pull_request_id": "3"}})
    return native.execution_id, plan


def test_automatic_task_reconciliation_preserves_criteria_and_recovers_one_admission(service, tmp_path):
    instance, jobs, snapshot, check = service
    execution_id, plan = published_task(instance, tmp_path)
    instance.reconcile_tasks()
    result = instance.for_execution(execution_id)["evaluation"]
    assert result["source_execution_id"] == execution_id
    assert result["task_context"] == plan["task_context"]
    assert result["criteria_hash"] == plan["criteria_hash"]
    assert result["status"] == "WAITING_FOR_ENVIRONMENT"
    assert not jobs
    instance._task_cursor = ""  # A new process starts scanning from the beginning.
    snapshot.head_sha = "c" * 40
    instance.reconcile_tasks()
    assert len(instance.store.list()) == 1
    assert instance.for_execution(execution_id)["evaluation"]["id"] == result["id"]


def test_manual_task_never_auto_admits_and_criteria_cannot_be_replaced(service, tmp_path):
    instance, *_ = service
    execution_id, plan = published_task(instance, tmp_path, trigger="manual")
    instance.reconcile_tasks()
    assert instance.store.list() == []
    result = instance.ensure_for_execution(execution_id, "candidate")
    assert result["criteria_hash"] == plan["criteria_hash"]
    with pytest.raises(ValueError, match="criterios originales"):
        instance.request(EvaluationRequest(id=uuid4().hex, repository="app", pull_request=3,
            expected_head_sha=SHA, environment="candidate", task_context=plan["task_context"],
            criteria=[{"id": "AC01", "description": "Criterio cambiado"}], source_execution_id=execution_id))


def test_forge_failure_defers_automatic_admission_without_altering_task(service, tmp_path):
    instance, *_ = service
    execution_id, _ = published_task(instance, tmp_path)
    instance._publisher_factory = lambda *_: (_ for _ in ()).throw(RuntimeError("Forge unavailable"))
    instance.reconcile_tasks()
    assert instance.store.list() == []
    assert instance.actions.store.get_task_execution(execution_id)["status"] == "SUCCESS"
