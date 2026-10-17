import pytest

from .test_runner_protocol import execution_context, prepare_store
from app.domain import RunIdentity
from app.run_registry import RunRegistry
from app.runtime.agent_runner import run_persisted_execution, resume_persisted_execution
from app.runtime.task_runtime import RuntimeHandle, RuntimeStatus, ObservationPaused
from app.storage.persistence import RunStore
from app.storage.recovery import detect_interrupted_runs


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
    item, spec, local = execution_context
    store = RunStore(tmp_path / "state.db")
    item_id = store.save_work_item(item)
    identity = RunIdentity(item.source, item.connection_id, item.external_id)
    store.create_task_execution(spec.execution_id, identity, 1, spec.base_commit_sha,
                                spec.model_dump(mode="json"), work_item_db_id=item_id)
    store.update_task_execution_runtime(spec.execution_id, "docker")
    runtime = Runtime(store, spec)
    assert resume_persisted_execution(runtime, spec, store)
    assert runtime.actions == ["find", "observe", "cleanup"]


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
    item, spec, local = execution_context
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
