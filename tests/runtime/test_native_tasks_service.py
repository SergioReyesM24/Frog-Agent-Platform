"""Control-plane admission and dispatch rules for native tasks."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.native_tasks import (
    NativeTaskAccessError,
    NativeTaskRequest,
    NativeTasks,
)
from app.run_registry import RunRegistry
from app.runtime.agent_runner import DockerRunnerContext, WorkItemInput
from app.storage.persistence import NativeTaskIdempotencyConflict, RunStore
from app.workflows.models import Workflow
from tests.runtime.test_runner_protocol import (
    execution_context as protocol_execution_context,
)


@pytest.fixture
def service_setup(tmp_path, monkeypatch):
    monkeypatch.setenv("FROG_TEST_NATIVE_API_TOKEN", "client-only-secret")
    config_root = tmp_path / "config"
    config_root.mkdir()
    workflows = config_root / "workflows"
    workflows.mkdir()
    (workflows / "default.yaml").write_text(
        "name: default\nsteps: []\n", encoding="utf-8"
    )
    (workflows / "change.yaml").write_text(
        "name: change\nsteps: []\n", encoding="utf-8"
    )
    repository_path = tmp_path / "repo"
    repository_path.mkdir()
    configuration = {
        "workspace_root": str(tmp_path / "workspaces"),
        "repositories": {
            "reports-service": {
                "local_path": str(repository_path),
                "base_branch": "main",
                "remote_url": "https://example.invalid/reports.git",
                "test_command": ["python", "-m", "pytest"],
            }
        },
        "native_api": {
            "token_env": "FROG_TEST_NATIVE_API_TOKEN",
            "scope": "automation-client",
            "repositories": ["reports-service"],
        },
        "routing": {
            "default": "workflows/default.yaml",
            "by_source_and_type": {"native_api": {"change": "workflows/change.yaml"}},
        },
        "agent_runner": {"backend": "docker"},
    }
    store = RunStore(tmp_path / "native.sqlite")
    service = NativeTasks(
        configuration, config_root / "config.json", store, RunRegistry()
    )
    monkeypatch.setattr(service, "_runner", lambda: SimpleNamespace(validate=Mock()))

    source_item, base_spec, local = protocol_execution_context.__wrapped__(tmp_path)
    workflow = Workflow(name="change", steps=base_spec.workflow.steps)
    monkeypatch.setattr("app.native_tasks.WorkflowLoader.load", lambda _path: workflow)

    def prepare(item, _plan, _git, *_args, **_kwargs):
        spec = base_spec.model_copy(
            update={
                "execution_id": "service-execution-1",
                "repository": "reports-service",
                "repository_url": "https://example.invalid/reports.git",
                "base_branch": item.base_branch,
                "work_item": WorkItemInput.from_work_item(item),
            }
        )
        return spec, local

    monkeypatch.setattr("app.native_tasks.prepare_agent_execution", prepare)
    docker_context = DockerRunnerContext(
        configuration={},
        credential_environment=[],
        git_author_name="Frog",
        git_author_email="frog@example.invalid",
        credential_source="none",
    )

    class PreparedInput:
        def __init__(self, _configuration, _settings, environment, shutdown_event=None):
            self.environment = environment

        def prepare(self, _execution, _local):
            context = docker_context.model_copy(deep=True)
            context.credential_environment = list(
                self.environment.get("test_credentials", [])
            )
            return SimpleNamespace(docker=context)

    monkeypatch.setattr("app.runtime.task_input.RemoteTaskInput", PreparedInput)
    yield SimpleNamespace(
        service=service,
        store=store,
        configuration=configuration,
        config_path=config_root / "config.json",
        source_item=source_item,
        local=local,
        base_spec=base_spec,
        docker_context=docker_context,
    )
    store.close()


@pytest.mark.parametrize(
    ("settings", "environment", "message"),
    [
        (None, "client-only-secret", "native_api must be an object"),
        (
            {
                "token_env": "FROG_MISSING",
                "scope": "scope",
                "repositories": ["reports-service"],
            },
            None,
            "credential is unavailable",
        ),
        (
            {
                "token_env": "FROG_TEST_NATIVE_API_TOKEN",
                "repositories": ["reports-service"],
            },
            "client-only-secret",
            "scope must be a nonempty string",
        ),
        (
            {
                "token_env": "FROG_TEST_NATIVE_API_TOKEN",
                "scope": "scope",
                "repositories": [],
            },
            "client-only-secret",
            "repositories must contain",
        ),
    ],
)
def test_configuration_fails_closed(
    tmp_path, monkeypatch, settings, environment, message
):
    monkeypatch.delenv("FROG_TEST_NATIVE_API_TOKEN", raising=False)
    if environment is not None:
        monkeypatch.setenv("FROG_TEST_NATIVE_API_TOKEN", environment)
    configuration = {
        "workspace_root": str(tmp_path / "workspaces"),
        "repositories": {
            "reports-service": {
                "local_path": str(tmp_path),
                "base_branch": "main",
                "remote_url": "https://example.invalid/reports.git",
            }
        },
        "native_api": settings,
        "agent_runner": {"backend": "docker"},
    }
    store = RunStore(tmp_path / "db.sqlite")
    try:
        with pytest.raises((TypeError, ValueError), match=message):
            NativeTasks(configuration, tmp_path / "config.json", store, RunRegistry())
    finally:
        store.close()


def test_submit_enforces_repository_and_explicit_workflow_allowlists(
    service_setup, monkeypatch
):
    setup = service_setup
    request = NativeTaskRequest(
        title="Task",
        instructions="Do it",
        repository="other-repository",
        workflow="change",
    )
    with pytest.raises(NativeTaskAccessError):
        setup.service.submit(request, "key-1")

    request.repository = "reports-service"
    request.workflow = "unlisted"
    with pytest.raises(ValueError, match="Workflow is not available"):
        setup.service.submit(request, "key-2")

    assert setup.store.get_native_task("automation-client", "anything") is None


def test_authenticated_client_credential_is_never_forwarded(service_setup, monkeypatch):
    setup = service_setup
    monkeypatch.setenv("FROG_TEST_NATIVE_API_TOKEN", "client-only-secret")
    monkeypatch.setattr(
        "app.runtime.task_input.RemoteTaskInput",
        lambda *args, **kwargs: SimpleNamespace(
            prepare=lambda *_: SimpleNamespace(
                docker=setup.docker_context.model_copy(
                    update={"credential_environment": ["FROG_TEST_NATIVE_API_TOKEN"]}
                )
            )
        ),
    )
    request = NativeTaskRequest(
        title="Task",
        instructions="Do it",
        repository="reports-service",
        workflow="change",
    )

    with pytest.raises(NativeTaskAccessError, match="cannot be forwarded"):
        setup.service.submit(request, "key-1")

    assert setup.store.get_native_task("automation-client", "nt_missing") is None


def test_submit_replay_skips_preflight_and_conflicting_replay_is_rejected(
    service_setup, monkeypatch
):
    setup = service_setup
    from app import native_tasks as native_tasks_module

    # Count the already-installed deterministic preparation function without replacing its result.
    original_prepare = native_tasks_module.prepare_agent_execution
    counted = Mock(side_effect=original_prepare)
    monkeypatch.setattr(native_tasks_module, "prepare_agent_execution", counted)
    request = NativeTaskRequest(
        title="Task",
        instructions="Do it",
        repository="reports-service",
        workflow="change",
    )
    first = setup.service.submit(request, "same-key")
    replay = setup.service.submit(request, "same-key")

    assert replay == first
    assert counted.call_count == 1
    with pytest.raises(NativeTaskIdempotencyConflict):
        setup.service.submit(
            request.model_copy(update={"title": "Changed"}), "same-key"
        )
    assert counted.call_count == 1
    assert setup.store.get_task_execution(first["execution_id"])["status"] == "QUEUED"


def test_dispatch_routes_queued_to_admission_and_running_to_resume_only(
    service_setup, monkeypatch
):
    setup = service_setup
    from app import native_tasks as native_tasks_module

    admitted = Mock(return_value=True)
    resumed = Mock(return_value=True)
    monkeypatch.setattr(native_tasks_module, "run_admitted_execution", admitted)
    monkeypatch.setattr(native_tasks_module, "resume_persisted_execution", resumed)
    monkeypatch.setattr(setup.service, "_runner", lambda: object())
    execution = setup.base_spec
    native_work_item = execution.work_item.model_copy(
        update={
            "source": "native_api",
            "connection_id": "automation-client",
            "external_id": "nt_dispatch",
        }
    )
    spec = execution.model_copy(
        update={"execution_id": "dispatch-execution", "work_item": native_work_item}
    )
    row = {
        "spec": spec.model_dump(mode="json"),
        "runtime_policy": setup.docker_context.model_dump(mode="json"),
        "runtime_metadata": {},
        "status": "QUEUED",
    }

    setup.service._dispatch(row)
    assert admitted.call_count == 1
    assert resumed.call_count == 0
    admitted.reset_mock()
    row["status"] = "RUNNING"

    setup.service._dispatch(row)

    assert admitted.call_count == 0
    assert resumed.call_count == 1
    assert resumed.call_args.args[1] == spec


def test_restart_replay_keeps_single_durable_admission(service_setup):
    setup = service_setup
    request = NativeTaskRequest(
        title="Task",
        instructions="Do it",
        repository="reports-service",
        workflow="change",
    )
    accepted = setup.service.submit(request, "durable-key")
    before = setup.store.list_native_pending("automation-client")
    replay = setup.service.submit(request, "durable-key")
    after = setup.store.list_native_pending("automation-client")

    assert replay == accepted
    assert [row["execution_id"] for row in before] == [
        row["execution_id"] for row in after
    ]
    assert len(after) == 1
    with setup.store._engine.connect() as connection:
        assert (
            connection.exec_driver_sql("SELECT COUNT(*) FROM work_items").scalar_one()
            == 1
        )
        assert (
            connection.exec_driver_sql(
                "SELECT COUNT(*) FROM task_executions"
            ).scalar_one()
            == 1
        )
