"""Durable progress and host-owned reporting across a disposable worker boundary."""

import asyncio
import copy
import hashlib
import json
import sqlite3
from unittest.mock import Mock, patch

import pytest
from fastapi.testclient import TestClient

from app.domain import RunIdentity, WorkItem
from app.integrations.trackers.jira.task_reporting import JiraTaskReporter
from app.integrations.trackers.linear.task_reporting import LinearTaskReporter
from app.run_registry import RunRegistry
from app.runtime.agent_runner import (
    AgentExecutionSpec,
    DockerRunnerContext,
    LocalRunnerContext,
    WorkItemInput,
    _RegistryEventChannel,
    _workflow_version,
    run_persisted_execution,
)
from app.runtime.events import EVENT_MARKER, RunnerEvent
from app.runtime.recovery import RuntimeRecoveryWorker
from app.runtime.reporting import EventTaskReporter
from app.storage.persistence import RunStore
from app.web.server import create_app
from app.workflows.models import AgentStep, Workflow


@pytest.fixture
def execution_context(tmp_path):
    item = WorkItem(
        source="linear", connection_id="test", external_id="TASK-1", type="Task",
        state="ready", title="Fix", description="Details", repository="backend",
        base_branch="main", branch="agent/TASK-1", workspace=tmp_path / "workspace",
        source_metadata={"linear": {"issue_id": "uuid-1"}},
    )
    workflow = Workflow(name="change", steps=[AgentStep(
        id="implement", type="agent", agent="implementer"
    )])
    spec = AgentExecutionSpec(
        schema_version=2, execution_id="execution-1", attempt=1, repository="backend",
        repository_url="https://example.invalid/repo.git", base_branch="main",
        base_commit_sha="a" * 40, start_commit_sha="a" * 40,
        expected_remote_head_sha=None, remote_head_observed=True,
        work_item=WorkItemInput.from_work_item(item),
        workflow_id=workflow.name, workflow_version=_workflow_version(workflow),
        workflow=workflow, test_command=["python", "-m", "pytest"],
        agent_provider={"implementer": "synthetic"},
    )
    local = LocalRunnerContext(
        config_path=tmp_path / "config.json", config_root=tmp_path,
        repository_path=tmp_path / "repo", workspace_root=tmp_path / "workspace",
        ticket_env_source=tmp_path / ".env.agent",
        repository_source=spec.repository_url, default_branch_prefix="agent",
        credential_source="none", command_timeout=30,
    )
    return item, spec, local


def prepare_store(path, item, spec, **options):
    store = RunStore(path, **options)
    item_id = store.save_work_item(item)
    store.create_task_execution(
        spec.execution_id, RunIdentity(item.source, item.connection_id, item.external_id),
        spec.attempt, spec.base_commit_sha, spec.model_dump(mode="json"),
        work_item_db_id=item_id,
    )
    store.update_task_execution(spec.execution_id, "RUNNING")
    return store, item_id


def _malformed_history(history, case):
    malformed = copy.deepcopy(history)
    if case == "runs_not_list":
        malformed["runs"] = None
    elif case == "events_not_list":
        malformed["events"] = None
    elif case == "run_row_not_mapping":
        malformed["runs"][0] = None
    elif case == "event_row_not_mapping":
        malformed["events"][0] = None
    elif case == "workflow_id_bool":
        malformed["runs"][0]["id"] = True
    elif case == "workflow_id_not_int":
        malformed["runs"][0]["id"] = "1"
    elif case == "steps_not_list":
        malformed["runs"][0]["steps"] = None
    elif case == "step_row_not_mapping":
        malformed["runs"][0]["steps"][0] = None
    elif case == "step_id_bool":
        malformed["runs"][0]["steps"][0]["id"] = True
    elif case == "step_id_not_int":
        malformed["runs"][0]["steps"][0]["id"] = "1"
    elif case == "agent_runs_not_list":
        malformed["runs"][0]["agent_runs"] = None
    elif case == "agent_row_not_mapping":
        malformed["runs"][0]["agent_runs"].append([])
    elif case == "agent_step_id_bool":
        malformed["runs"][0]["agent_runs"][0]["step_run_id"] = True
    elif case == "agent_step_id_not_int":
        malformed["runs"][0]["agent_runs"][0]["step_run_id"] = "1"
    else:
        raise AssertionError(f"Unknown malformed history case: {case}")
    return malformed


@pytest.mark.parametrize(
    "case",
    [
        "runs_not_list",
        "events_not_list",
        "run_row_not_mapping",
        "event_row_not_mapping",
        "workflow_id_bool",
        "workflow_id_not_int",
        "steps_not_list",
        "step_row_not_mapping",
        "step_id_bool",
        "step_id_not_int",
        "agent_runs_not_list",
        "agent_row_not_mapping",
        "agent_step_id_bool",
        "agent_step_id_not_int",
    ],
)
def test_rejected_runner_history_is_atomic_and_same_sequence_can_retry(
    tmp_path, execution_context, case
):
    item, spec, _ = execution_context
    host, _ = prepare_store(tmp_path / "host.db", item, spec)
    worker, item_id = prepare_store(tmp_path / "worker.db", item, spec)
    try:
        run_id = worker.start_workflow(item_id, "change", execution_id=spec.execution_id)
        step_id = worker.start_step(run_id, "implement", "agent")
        worker.record_agent_run(
            step_id,
            "synthetic",
            "implementer",
            "prompt",
            "answer",
            {},
            0,
            "2026-10-17T00:00:00Z",
            "2026-10-17T00:01:00Z",
        )
        worker.record_event(item_id, "step_started", {
            "run_id": run_id, "step_id": "implement",
        })
        valid_history = worker.export_execution_history(spec.execution_id)
        rejected = RunnerEvent(
            execution_id=spec.execution_id,
            sequence=1,
            type="execution_history",
            payload=_malformed_history(valid_history, case),
        ).model_dump(mode="json")
        retry = RunnerEvent(
            execution_id=spec.execution_id,
            sequence=1,
            type="execution_history",
            payload=valid_history,
        ).model_dump(mode="json")

        with pytest.raises(ValueError):
            host.apply_runner_event(rejected)
        assert host.list_runs() == []

        assert host.apply_runner_event(retry)
        assert not host.apply_runner_event(retry)
        snapshot = host.get_run(host.list_runs()[0]["id"])
        assert len(snapshot["steps"]) == len(snapshot["agent_runs"]) == 1
        assert len(snapshot["events"]) == 1
    finally:
        host.close()
        worker.close()


def test_non_history_runner_event_still_deduplicates(tmp_path, execution_context):
    item, spec, _ = execution_context
    host, _ = prepare_store(tmp_path / "host.db", item, spec)
    event = RunnerEvent(
        execution_id=spec.execution_id,
        sequence=1,
        type="runner_error",
        payload={"message": "worker lost"},
    ).model_dump(mode="json")
    try:
        assert host.apply_runner_event(event)
        assert not host.apply_runner_event(event)
    finally:
        host.close()


def test_progress_survives_worker_loss_without_final_history(tmp_path, execution_context):
    item, spec, _ = execution_context
    host, _ = prepare_store(tmp_path / "host.db", item, spec)
    sequence = 0

    def transfer(event_id):
        nonlocal sequence
        sequence += 1
        event = RunnerEvent(
            execution_id=spec.execution_id, sequence=sequence, type="execution_history",
            payload=worker.export_runner_change(spec.execution_id, event_id),
        ).model_dump(mode="json")
        assert host.apply_runner_event(event)
        assert not host.apply_runner_event(event)

    worker, item_id = prepare_store(tmp_path / "worker.db", item, spec, on_event=transfer)
    run_id = worker.start_workflow(item_id, "change", execution_id=spec.execution_id)
    worker.record_event(item_id, "workflow_started", {"run_id": run_id})
    worker.start_step(run_id, "implement", "agent")
    worker.record_event(item_id, "step_started", {"run_id": run_id, "step_id": "implement"})
    host_run_id = host.list_runs()[0]["id"]
    assert host.get_run(host_run_id)["steps"][0]["status"] == "RUNNING"

    worker.close()  # No finally export; the last received start is already durable.
    host.close()
    host = RunStore(tmp_path / "host.db")
    host.finish_task_execution(spec.execution_id, "FAILED", "Worker was killed")
    snapshot = host.get_run(host_run_id)
    assert snapshot["status"] == "FAILED"
    assert snapshot["steps"][0]["status"] == "FAILED"
    assert len(snapshot["events"]) == 2
    host.close()


def test_incremental_history_updates_same_rows_and_retains_agent_result(tmp_path, execution_context):
    item, spec, _ = execution_context
    host, _ = prepare_store(tmp_path / "host.db", item, spec)
    worker, item_id = prepare_store(tmp_path / "worker.db", item, spec)
    run_id = worker.start_workflow(item_id, "change", execution_id=spec.execution_id)
    step_id = worker.start_step(run_id, "implement", "agent")

    def send(sequence, payload):
        host.apply_runner_event(RunnerEvent(
            execution_id=spec.execution_id, sequence=sequence,
            type="execution_history", payload=payload,
        ).model_dump(mode="json"))

    start_event = worker.record_event(item_id, "step_started", {
        "run_id": run_id, "step_id": "implement",
    })
    send(1, worker.export_runner_change(spec.execution_id, start_event))
    worker.record_agent_run(step_id, "synthetic", "implementer", "prompt", "answer", {},
                            0, "2026-10-17T00:00:00Z", "2026-10-17T00:01:00Z")
    agent_event = worker.record_event(item_id, "agent_finished", {
        "run_id": run_id, "step_run_id": step_id,
    })
    send(2, worker.export_runner_change(spec.execution_id, agent_event))
    worker.finish_step(step_id, "SUCCESS", 0, "answer")
    worker.finish_workflow(run_id, "SUCCESS")
    send(3, worker.export_execution_history(spec.execution_id))
    send(4, worker.export_execution_history(spec.execution_id))
    assert len(host.list_runs()) == 1
    snapshot = host.get_run(host.list_runs()[0]["id"])
    assert len(snapshot["steps"]) == len(snapshot["agent_runs"]) == 1
    assert snapshot["steps"][0]["status"] == "SUCCESS"
    assert len(snapshot["events"]) == 2
    assert host.get_run_logs(snapshot["id"])[0]["stdout"] == "answer"
    host.close()
    worker.close()


def test_cursor_advances_only_after_commit_and_retries_in_order(execution_context):
    item, spec, _ = execution_context
    received = []
    fail = True

    def persist(value):
        if fail:
            raise OSError("DB unavailable")
        received.append(value["sequence"])

    channel = _RegistryEventChannel(
        "test", None, RunIdentity(item.source, item.connection_id, item.external_id),
        spec.execution_id, event_handler=persist,
    )

    def feed(sequence):
        event = RunnerEvent(execution_id=spec.execution_id, sequence=sequence,
                            type="runner_error", payload={"message": "worker lost"})
        channel.on_output("stdout", EVENT_MARKER + "test:" + event.model_dump_json() + "\n")

    feed(1)
    assert channel.last_sequence == 0
    assert channel.error is None
    fail = False
    feed(2)
    assert received == [1, 2]
    assert channel.last_sequence == 2
    assert channel.persistence_error is None
    feed(1)
    assert received == [1, 2]


def test_chunked_history_can_finish_after_receiver_restart(tmp_path, execution_context):
    item, spec, _ = execution_context
    host, _ = prepare_store(tmp_path / "host.db", item, spec)
    encoded = json.dumps({"runs": [], "events": []})
    frames = [
        ("execution_history_start", {"chunks": 1, "sha256": hashlib.sha256(encoded.encode()).hexdigest()}),
        ("execution_history_chunk", {"index": 0, "data": encoded}),
        ("execution_history_end", {"chunks": 1}),
    ]
    for sequence, (kind, payload) in enumerate(frames, 1):
        if sequence == 3:
            host.close()
            host = RunStore(tmp_path / "host.db")
        host.apply_runner_event(RunnerEvent(
            execution_id=spec.execution_id, sequence=sequence, type=kind, payload=payload,
        ).model_dump(mode="json"))
    host.close()


@pytest.mark.parametrize("source", ["linear", "jira"])
def test_reports_are_published_by_host_and_replayed_once(tmp_path, execution_context, source):
    item, spec, local = execution_context
    spec = spec.model_copy(update={"work_item": spec.work_item.model_copy(update={"source": source})})
    client = Mock()
    reporter = LinearTaskReporter(client) if source == "linear" else JiraTaskReporter(client)

    class ReportingRunner:
        runtime_backend = "docker"
        runtime_id = "container-id"

        def run(self, execution, local, *, registry, event_handler):
            value = RunnerEvent(
                execution_id=execution.execution_id, sequence=1, type="task_report",
                payload={"operation": "completed", "report": "Tests PASS", "commit": "b" * 40},
            ).model_dump(mode="json")
            event_handler(value)
            event_handler(value)
            assert client.ensure_comment.call_count == 1
            return True

    store = RunStore(tmp_path / "host.db")
    assert run_persisted_execution(ReportingRunner(), spec, local, store, reporter=reporter)
    published = client.ensure_comment
    assert published.call_args.args[0] == ("uuid-1" if source == "linear" else item.external_id)
    assert "Execution: SUCCESS" in published.call_args.args[1]
    assert store.runner_report_published(spec.execution_id, 1)
    store.close()


@pytest.mark.parametrize("source", ["linear", "jira"])
def test_container_task_never_constructs_tracker_clients(execution_context, source):
    import threading

    from app.runner import _run_container_task

    item, spec, _ = execution_context
    item.source = source
    emitter = Mock()
    registry = Mock()
    registry.cancellation_event.return_value = threading.Event()
    context = DockerRunnerContext(
        configuration={}, credential_environment=[], git_author_name="Frog",
        git_author_email="frog@example.invalid", credential_source="none",
    )

    def execute(item, plan, git, task_context):
        assert isinstance(task_context.reporter, EventTaskReporter)
        task_context.reporter.completed(item, "Tests PASS", "b" * 40)
        return True

    with (
        patch("app.runner.JiraClient.from_environment", side_effect=AssertionError("Jira in worker")),
        patch("app.integrations.trackers.linear.client.LinearClient", side_effect=AssertionError("Linear in worker")),
        patch("app.runner.execute_task", side_effect=execute),
    ):
        assert _run_container_task(spec, context, registry, Mock(), Mock(), item, Mock(), {}, emitter)
    assert emitter.emit.call_args.args[0] == "task_report"
    assert emitter.emit.call_args.args[1]["operation"] == "completed"


def test_durable_validation_and_publication_are_independent_in_api(tmp_path, execution_context):
    item, spec, _ = execution_context
    host, item_id = prepare_store(tmp_path / "host.db", item, spec)
    run_id = host.start_workflow(item_id, "change", execution_id=spec.execution_id)
    host.update_task_execution_runtime(spec.execution_id, "docker", "container-id")
    host.apply_runner_event(RunnerEvent(
        execution_id=spec.execution_id, sequence=1, type="registry", payload={
            "operation": "update", "fields": {"tests_status": "FAILED", "push_status": "SUCCESS"},
        },
    ).model_dump(mode="json"))
    host.finish_workflow(run_id, "FAILED")
    host.finish_task_execution(spec.execution_id, "FAILED")
    with TestClient(create_app(store=host, default_scope=(item.source, item.connection_id))) as client:
        response = client.get(f"/api/executions/{spec.execution_id}")
        assert response.status_code == 200
        run = response.json()
        assert run["execution_status"] == "FAILED"
        assert run["validation_status"] == "FAILED"
        assert run["publication_status"] == "PUSHED"
        assert run["runtime_id"] == "container-id"
    host.close()


def test_worker_emits_progress_before_task_returns(tmp_path, execution_context):
    from app.runner import execute_input

    item, spec, local = execution_context
    host, _ = prepare_store(tmp_path / "host.db", item, spec)
    local.config_path.write_text(json.dumps({"database_path": str(tmp_path / "host.db")}), encoding="utf-8")
    emitter = Mock()

    def execute(execution, local, registry, store, control_store, git, item, plan, config):
        item_id = store.save_work_item(item)
        run_id = store.start_workflow(item_id, "change", execution_id=execution.execution_id)
        store.record_event(item_id, "workflow_started", {"run_id": run_id})
        store.start_step(run_id, "implement", "agent")
        store.record_event(item_id, "step_started", {"run_id": run_id, "step_id": "implement"})
        # The worker is still inside the task: no terminal history has been exported.
        assert emitter.emit_history.call_count == 2
        for sequence, call in enumerate(emitter.emit_history.call_args_list, 1):
            host.apply_runner_event(RunnerEvent(
                execution_id=execution.execution_id, sequence=sequence,
                type="execution_history", payload=call.args[0],
            ).model_dump(mode="json"))
        assert host.get_run(host.list_runs()[0]["id"])["steps"][0]["status"] == "RUNNING"
        return False

    with patch("app.runner._run_linear", side_effect=execute):
        assert not execute_input(spec, local, emitter, tmp_path / "cancel")
    host.close()


def test_live_workflow_uses_host_identity_after_incremental_import(tmp_path, execution_context):
    item, spec, local = execution_context
    store = RunStore(tmp_path / "host.db")
    item_id = store.save_work_item(item)
    previous_run = store.start_workflow(item_id, "previous")
    store.finish_workflow(previous_run, "SUCCESS")
    worker, worker_item = prepare_store(tmp_path / "worker.db", item, spec)
    worker_run = worker.start_workflow(worker_item, "change", execution_id=spec.execution_id)
    registry = RunRegistry()
    reporter = Mock()
    identity = RunIdentity(item.source, item.connection_id, item.external_id)
    registry.start(identity)

    class ProgressRunner:
        def run(self, execution, local, *, registry, event_handler):
            channel = _RegistryEventChannel("test", registry, identity, spec.execution_id,
                                            event_handler=event_handler)
            events = [
                ("execution_history", worker.export_execution_history(spec.execution_id)),
                ("registry", {"identity": {"source": item.source, "connection_id": item.connection_id,
                                           "external_id": item.external_id},
                              "operation": "workflow_event", "change": {
                                  "kind": "workflow_started", "run_id": worker_run,
                                  "workflow": "change", "status": "RUNNING",
                              }}),
                ("task_report", {"operation": "failed", "phase": "tests",
                                 "code": "TESTS_FAILED", "details": "Tests failed",
                                 "run_id": worker_run}),
            ]
            for sequence, (kind, payload) in enumerate(events, 1):
                event = RunnerEvent(execution_id=execution.execution_id, sequence=sequence,
                                    type=kind, payload=payload)
                channel.on_output("stdout", EVENT_MARKER + "test:" + event.model_dump_json() + "\n")
            assert registry.get(identity)["workflow_run_id"] == store.list_runs()[0]["id"]
            assert registry.get(identity)["workflow_run_id"] != worker_run
            assert reporter.failed.call_args.kwargs["run_id"] == store.list_runs()[0]["id"]
            return False

    assert not run_persisted_execution(
        ProgressRunner(), spec, local, store, registry=registry, reporter=reporter
    )
    worker.close()
    store.close()


def test_legacy_executions_migrate_without_inventing_outcomes(tmp_path, execution_context):
    item, spec, _ = execution_context
    path = tmp_path / "legacy.db"
    store, _ = prepare_store(path, item, spec)
    store.close()
    with sqlite3.connect(path) as connection:
        for column in ("validation_status", "publication_status", "result_branch", "result_commit_sha"):
            connection.execute(f"ALTER TABLE task_executions DROP COLUMN {column}")
    store = RunStore(path)
    snapshot = store.get_task_execution(spec.execution_id)
    assert snapshot["status"] == "RUNNING"
    assert snapshot["validation_status"] == snapshot["publication_status"] == "UNKNOWN"
    assert snapshot["result_commit_sha"] is None
    store.close()


def test_runtime_recovery_rejects_legacy_spec_as_unsupported(
    tmp_path, execution_context, caplog
):
    item, spec, _local = execution_context
    legacy = spec.model_dump(mode="json")
    legacy["schema_version"] = 1
    legacy.pop("start_commit_sha")
    legacy.pop("expected_remote_head_sha")
    legacy.pop("remote_head_observed")

    store = RunStore(tmp_path / "state.db")
    store.create_task_execution(
        spec.execution_id,
        RunIdentity(item.source, item.connection_id, item.external_id),
        spec.attempt,
        spec.base_commit_sha,
        legacy,
    )
    store.update_task_execution(spec.execution_id, "RUNNING")
    store.update_task_execution_runtime(spec.execution_id, "docker", "container-1")
    backend_factory = Mock()
    recovery = RuntimeRecoveryWorker(
        store,
        RunRegistry(),
        backend_factory,
        Mock(),
    )

    async def recover_snapshot():
        await recovery._recover_until_done(recovery._pending[0])

    try:
        asyncio.run(recover_snapshot())
    finally:
        store.close()

    backend_factory.assert_not_called()
    assert "unsupported execution spec" in caplog.text
    assert "schema_version=1" in caplog.text
