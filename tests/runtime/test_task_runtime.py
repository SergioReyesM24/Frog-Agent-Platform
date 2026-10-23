import json
from unittest.mock import Mock

import pytest
from sqlalchemy import select

from app.domain import RunIdentity
from app.run_registry import RunRegistry
from app.runtime.agent_runner import (
    AgentExecutionSpec,
    resume_persisted_execution,
    run_persisted_execution,
)
from app.runtime.events import EVENT_MARKER, RunnerEvent
from app.runtime.task_runtime import ObservationPaused, RuntimeHandle, RuntimeStatus
from app.storage.persistence import RunStore, _runner_events
from app.storage.recovery import detect_interrupted_runs

from . import test_runner_protocol

execution_context = test_runner_protocol.execution_context
prepare_store = test_runner_protocol.prepare_store


class Runtime:
    runtime_backend = "docker"

    def __init__(self, store, spec):
        self.store, self.spec = store, spec
        self.handle = RuntimeHandle("docker", "container-1", {"event_token": "token"})
        self.actions = []
        self.result = RuntimeStatus("SUCCEEDED", 0)

    def launch(self, execution, local):
        row = self.store.get_task_execution(execution.execution_id)
        assert row["status"] == "QUEUED"
        assert row["runtime_backend"] == "docker"
        assert row["runtime_id"] is None
        self.actions.append("launch")
        return self.handle

    def find(self, execution):
        self.actions.append("find")
        self.found_execution = execution
        return self.handle

    def status(self, runtime_id):
        return self.result

    def observe(self, handle, on_output, cancel_event=None):
        row = self.store.get_task_execution(self.spec.execution_id)
        assert row["status"] == "RUNNING"
        assert row["runtime_id"] == handle.runtime_id
        self.actions.append("observe")
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    def cancel(self, runtime_id):
        self.actions.append("cancel")

    def cleanup(self, runtime_id):
        assert self.store.get_task_execution(self.spec.execution_id)["status"] not in {"QUEUED", "RUNNING"}
        self.actions.append("cleanup")


def test_runtime_identity_is_committed_before_observation(tmp_path, execution_context):
    _, spec, local = execution_context
    store = RunStore(tmp_path / "state.db")
    runtime = Runtime(store, spec)
    assert run_persisted_execution(runtime, spec, local, store)
    assert runtime.actions == ["launch", "observe", "cleanup"]
    assert store.get_task_execution(spec.execution_id)["runtime_cleaned_at"]
    assert store.get_task_execution(spec.execution_id)["runtime_metadata"] == runtime.handle.metadata


def test_paused_observation_preserves_runtime_for_recovery(tmp_path, execution_context):
    _, spec, local = execution_context
    store = RunStore(tmp_path / "state.db")
    runtime = Runtime(store, spec)
    runtime.result = ObservationPaused("Server stopped")
    with pytest.raises(ObservationPaused):
        run_persisted_execution(runtime, spec, local, store)
    assert store.get_task_execution(spec.execution_id)["status"] == "RUNNING"
    assert "cleanup" not in runtime.actions
    runtime.result = RuntimeStatus("SUCCEEDED", 0)
    assert resume_persisted_execution(runtime, spec, store)
    assert runtime.actions.count("launch") == 1
    assert runtime.actions.count("observe") == 2


def test_recovery_adopts_container_created_before_id_was_saved(tmp_path, execution_context):
    item, spec, _local = execution_context
    store = RunStore(tmp_path / "state.db")
    item_id = store.save_work_item(item)
    identity = RunIdentity(item.source, item.connection_id, item.external_id)
    store.create_task_execution(spec.execution_id, identity, 1, spec.base_commit_sha,
                                spec.model_dump(mode="json"), work_item_db_id=item_id)
    store.update_task_execution_runtime(spec.execution_id, "docker")
    runtime = Runtime(store, spec)
    assert resume_persisted_execution(runtime, spec, store)
    assert runtime.actions == ["find", "observe", "cleanup"]


def test_recovery_uses_the_durable_start_commit_without_resolving_remote_head(
    tmp_path, execution_context
):
    item, initial_spec, _local = execution_context
    spec = initial_spec.model_copy(
        update={
            "branch_name": "agent/TASK-1",
            "start_commit_sha": "e" * 40,
            "expected_remote_head_sha": "e" * 40,
            "remote_head_observed": True,
        }
    )
    store, _item_id = prepare_store(tmp_path / "state.db", item, spec)
    persisted_spec = AgentExecutionSpec.model_validate_json(
        json.dumps(store.get_task_execution(spec.execution_id)["spec"])
    )
    runtime = Runtime(store, persisted_spec)

    assert resume_persisted_execution(runtime, persisted_spec, store)

    assert runtime.found_execution.start_commit_sha == "e" * 40
    assert runtime.found_execution.expected_remote_head_sha == "e" * 40
    assert runtime.found_execution.branch_name == "agent/TASK-1"


def test_remote_branch_moved_error_is_durable_and_reported_explicitly(
    tmp_path, execution_context
):
    _item, spec, local = execution_context
    store = RunStore(tmp_path / "state.db")
    moved_message = (
        "REMOTE_BRANCH_MOVED: remote branch agent/TASK-1 expected "
        + "e" * 40
        + " but points to "
        + "g" * 40
    )
    event = RunnerEvent(
        execution_id=spec.execution_id,
        sequence=1,
        type="runner_error",
        payload={
            "phase": "remote_branch_moved",
            "message": moved_message,
        },
    )

    class MovedRuntime(Runtime):
        def observe(self, handle, on_output, cancel_event=None):
            row = self.store.get_task_execution(self.spec.execution_id)
            assert row["status"] == "RUNNING"
            on_output(
                "stdout",
                EVENT_MARKER + "token:" + json.dumps(event.model_dump(mode="json")) + "\n",
            )
            self.actions.append("observe")
            return RuntimeStatus("FAILED", 2, error="container exited with code 2")

    runtime = MovedRuntime(store, spec)
    reporter = Mock()
    try:
        assert not run_persisted_execution(
            runtime,
            spec,
            local,
            store,
            reporter=reporter,
        )

        row = store.get_task_execution(spec.execution_id)
        assert row["status"] == "FAILED"
        assert row["error"] == moved_message
        reporter.failed.assert_called_once()
        assert reporter.failed.call_args.args[2] == "REMOTE_BRANCH_MOVED"
        with store._engine.connect() as connection:
            stored_event = connection.execute(
                select(_runner_events).where(
                    _runner_events.c.execution_id == spec.execution_id,
                    _runner_events.c.type == "runner_error",
                )
            ).mappings().one()
        assert stored_event["payload"]["phase"] == "remote_branch_moved"
        assert stored_event["payload"]["message"] == moved_message
    finally:
        store.close()


def test_startup_recovery_does_not_interrupt_live_docker_children(tmp_path, execution_context):
    item, spec, _ = execution_context
    store, item_id = prepare_store(tmp_path / "state.db", item, spec)
    store.update_task_execution_runtime(spec.execution_id, "docker", "container-1")
    run_id = store.start_workflow(item_id, "change", execution_id=spec.execution_id)
    store.start_step(run_id, "implement", "agent")
    detect_interrupted_runs(store)
    assert store.get_task_execution(spec.execution_id)["status"] == "RUNNING"
    assert store.get_run(run_id)["steps"][0]["status"] == "RUNNING"


def test_missing_runtime_interrupts_execution_and_unfinished_children(tmp_path, execution_context):
    item, spec, _local = execution_context
    store, item_id = prepare_store(tmp_path / "state.db", item, spec)
    runtime = Runtime(store, spec)
    store.attach_task_runtime(spec.execution_id, "docker", runtime.handle.runtime_id, runtime.handle.metadata)
    run_id = store.start_workflow(item_id, "change", execution_id=spec.execution_id)
    store.start_step(run_id, "implement", "agent")
    runtime.result = RuntimeStatus("MISSING", error="Container no longer exists")
    registry = RunRegistry()

    assert not resume_persisted_execution(runtime, spec, store, registry=registry)

    assert runtime.actions == ["observe", "cleanup"]
    assert store.get_task_execution(spec.execution_id)["status"] == "INTERRUPTED"
    assert store.get_run(run_id)["status"] == "INTERRUPTED"
    assert store.get_run(run_id)["steps"][0]["status"] == "INTERRUPTED"
    assert registry.get(RunIdentity(item.source, item.connection_id, item.external_id))["status"] == "INTERRUPTED"
