import hashlib

import pytest
from sqlalchemy import select

from app.runtime.agent_runner import (
    DockerRunnerContext,
    WorkItemInput,
    resume_persisted_execution,
    run_admitted_execution,
    run_persisted_execution,
)
from app.runtime.events import EVENT_MARKER, RunnerEvent
from app.runtime.task_runtime import ObservationPaused, RuntimeHandle, RuntimeStatus
from app.storage.persistence import RunStore, _runner_events

from . import test_runner_protocol

execution_context = test_runner_protocol.execution_context


def _native_admission(store, spec, local, backend="docker"):
    source_item = spec.work_item.to_work_item(
        local.workspace_root / spec.work_item.external_id,
        repository=spec.repository,
        base_branch=spec.base_branch,
        branch=spec.branch_name or f"agent/{spec.work_item.external_id}",
    )
    source_item.source = "native_api"
    source_item.connection_id = "client-a"
    source_item.external_id = "task-1"
    native_spec = spec.model_copy(
        update={
            "execution_id": "native-execution-1",
            "work_item": WorkItemInput.from_work_item(source_item),
        }
    )
    store.admit_native_task(
        "client-a",
        "idempotency-key",
        hashlib.sha256(b"request").hexdigest(),
        "task-1",
        native_spec.execution_id,
        source_item,
        native_spec.model_dump(mode="json"),
        {"backend": backend},
        runtime_backend=backend,
    )
    return native_spec, source_item


def _docker_context():
    return DockerRunnerContext(
        configuration={},
        credential_environment=[],
        git_author_name="Frog",
        git_author_email="frog@example.invalid",
        credential_source="none",
    )


class ReportingRemoteRuntime:
    runtime_backend = "docker"

    def __init__(self, store, spec, *, report=True, on_launch=None):
        self.store = store
        self.spec = spec
        self.report = report
        self.on_launch = on_launch
        self.actions = []
        execution = store.get_task_execution(spec.execution_id)
        self.runtime_backend = execution["runtime_backend"] if execution else "docker"
        self.handle = RuntimeHandle(self.runtime_backend, "container-1", {"event_token": "token"})
        self.launched_execution = None
        self.launched_context = None

    def validate(self, execution, context):
        self.actions.append("validate")
        assert execution == self.spec
        assert isinstance(context, (DockerRunnerContext, test_runner_protocol.LocalRunnerContext))

    def launch(self, execution, context):
        row = self.store.get_task_execution(execution.execution_id)
        assert row["status"] == "QUEUED"
        assert row["runtime_backend"] == self.runtime_backend
        self.actions.append("launch")
        self.launched_execution = execution
        self.launched_context = context
        if self.on_launch is not None:
            self.on_launch()
        return self.handle

    def find(self, execution):
        self.actions.append("find")
        return self.handle

    def status(self, runtime_id):
        return RuntimeStatus("SUCCEEDED", 0)

    def observe(self, handle, on_output, cancel_event=None):
        self.actions.append("observe")
        if self.report:
            event = RunnerEvent(
                execution_id=self.spec.execution_id,
                sequence=1,
                type="task_report",
                payload={
                    "operation": "completed",
                    "report": "Tests PASS",
                    "commit": "b" * 40,
                },
            )
            encoded = EVENT_MARKER + "token:" + event.model_dump_json() + "\n"
            on_output("stdout", encoded)
            on_output("stdout", encoded)
        return RuntimeStatus("SUCCEEDED", 0)

    def cancel(self, runtime_id):
        self.actions.append("cancel")

    def cleanup(self, runtime_id):
        self.actions.append("cleanup")


def test_work_item_input_round_trips_all_supported_sources(execution_context):
    item, _spec, _local = execution_context
    for source in ("jira", "linear", "native_api"):
        item.source = source
        encoded = WorkItemInput.from_work_item(item).model_dump_json()
        decoded = WorkItemInput.model_validate_json(encoded)
        assert decoded.source == source
        assert decoded.to_work_item(
            item.workspace,
            repository=item.repository,
            base_branch="main",
            branch="agent/TASK-1",
        ).source == source


@pytest.mark.parametrize(
    "payload",
    [
        {"external_id": "task"},
        {"source": "bitbucket", "external_id": "task"},
    ],
)
def test_work_item_input_rejects_missing_or_unsupported_source(payload):
    with pytest.raises(ValueError):
        WorkItemInput.model_validate(payload)


def test_from_work_item_rejects_unsupported_source(execution_context):
    item, _spec, _local = execution_context
    item.source = "bitbucket"
    with pytest.raises(ValueError, match="does not support source"):
        WorkItemInput.from_work_item(item)


@pytest.mark.parametrize("backend", ["docker", "kubernetes"])
def test_admitted_native_execution_reuses_durable_rows_and_supervision(
    tmp_path, execution_context, backend
):
    _item, spec, local = execution_context
    store = RunStore(tmp_path / "native.db")
    native_spec, native_item = _native_admission(store, spec, local, backend)
    runtime = ReportingRemoteRuntime(store, native_spec)
    context = _docker_context()

    assert run_admitted_execution(runtime, native_spec, context, store)

    assert runtime.actions == ["validate", "launch", "observe", "cleanup"]
    assert runtime.launched_execution == native_spec
    assert runtime.launched_context is context
    assert store.get_task_execution(native_spec.execution_id)["status"] == "SUCCESS"
    assert store.runner_report_published(native_spec.execution_id, 1)
    with store._engine.connect() as connection:
        reports = connection.execute(
            select(_runner_events).where(
                _runner_events.c.execution_id == native_spec.execution_id,
                _runner_events.c.type == "task_report",
            )
        ).mappings().all()
    assert len(reports) == 1
    assert reports[0]["payload"]["report"] == "Tests PASS"
    assert store.get_task_execution_history(native_spec.execution_id)["execution"][
        "work_item_id"
    ] == native_item.external_id
    with store._engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT COUNT(*) FROM work_items").scalar_one() == 1
        assert connection.exec_driver_sql("SELECT COUNT(*) FROM task_executions").scalar_one() == 1
    store.close()


def test_admitted_execution_requires_matching_queued_docker_spec(
    tmp_path, execution_context
):
    _item, spec, local = execution_context
    store = RunStore(tmp_path / "native.db")
    native_spec, _native_item = _native_admission(store, spec, local)
    runtime = ReportingRemoteRuntime(store, native_spec, report=False)
    forged = native_spec.model_copy(update={"attempt": 2})

    with pytest.raises(ValueError, match="durable queued record"):
        run_admitted_execution(runtime, forged, _docker_context(), store)
    assert runtime.actions == []
    store.close()


@pytest.mark.parametrize("change", ["backend", "status"])
def test_admitted_execution_rejects_wrong_durable_backend_or_status(
    tmp_path, execution_context, change
):
    _item, spec, local = execution_context
    store = RunStore(tmp_path / "native.db")
    native_spec, _native_item = _native_admission(store, spec, local)
    runtime = ReportingRemoteRuntime(store, native_spec, report=False)
    if change == "backend":
        store.update_task_execution_runtime(native_spec.execution_id, "kubernetes")
    else:
        store.update_task_execution(native_spec.execution_id, "RUNNING")

    with pytest.raises(
        ValueError,
        match="durable queued record" if change == "backend" else "not queued",
    ):
        run_admitted_execution(runtime, native_spec, _docker_context(), store)

    assert runtime.actions == []
    store.close()


def test_admitted_execution_skips_runtime_when_already_cancelled(
    tmp_path, execution_context
):
    _item, spec, local = execution_context
    store = RunStore(tmp_path / "native.db")
    native_spec, _native_item = _native_admission(store, spec, local)
    runtime = ReportingRemoteRuntime(store, native_spec)
    assert store.cancel_queued_native_execution("client-a", native_spec.execution_id)

    assert not run_admitted_execution(runtime, native_spec, _docker_context(), store)

    assert runtime.actions == []
    assert store.get_task_execution(native_spec.execution_id)["status"] == "CANCELLED"
    store.close()


@pytest.mark.parametrize("backend", ["docker", "kubernetes"])
def test_cancellation_winning_after_launch_cleans_unattached_runtime(
    tmp_path, execution_context, backend
):
    _item, spec, local = execution_context
    store = RunStore(tmp_path / "native.db")
    native_spec, _native_item = _native_admission(store, spec, local, backend)

    def cancel_queued_execution():
        assert store.cancel_queued_native_execution(
            "client-a", native_spec.execution_id
        )

    runtime = ReportingRemoteRuntime(
        store, native_spec, report=False, on_launch=cancel_queued_execution
    )

    assert not run_admitted_execution(runtime, native_spec, _docker_context(), store)

    row = store.get_task_execution(native_spec.execution_id)
    assert row["status"] == "CANCELLED"
    assert row["runtime_cleaned_at"] is not None
    assert runtime.actions == ["validate", "launch", "cancel", "cleanup"]
    assert store.conversation_for_execution(native_spec.execution_id) is not None
    store.close()


@pytest.mark.parametrize("source", ["jira", "linear"])
def test_tracker_reports_still_require_a_reporter(
    tmp_path, execution_context, source
):
    item, spec, local = execution_context
    item.source = source
    spec = spec.model_copy(
        update={"work_item": spec.work_item.model_copy(update={"source": source})}
    )
    store = RunStore(tmp_path / f"{source}.db")
    runtime = ReportingRemoteRuntime(store, spec)

    with pytest.raises(ObservationPaused, match="TaskReporter"):
        run_persisted_execution(runtime, spec, local, store)

    assert store.get_task_execution(spec.execution_id)["status"] == "RUNNING"
    assert "cleanup" not in runtime.actions
    assert not store.runner_report_published(spec.execution_id, 1)
    store.close()


@pytest.mark.parametrize("backend", ["docker", "kubernetes"])
def test_resume_admitted_running_execution_only_observes(
    tmp_path, execution_context, backend
):
    _item, spec, local = execution_context
    store = RunStore(tmp_path / "native.db")
    native_spec, _native_item = _native_admission(store, spec, local, backend)
    runtime = ReportingRemoteRuntime(store, native_spec, report=False)
    store.attach_task_runtime(
        native_spec.execution_id,
        backend,
        runtime.handle.runtime_id,
        runtime.handle.metadata,
    )

    assert resume_persisted_execution(runtime, native_spec, store)

    assert runtime.actions == ["observe", "cleanup"]
    store.close()
