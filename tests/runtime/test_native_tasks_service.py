"""Control-plane admission and dispatch rules for native tasks."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy.exc import SQLAlchemyError

from app.domain import RunIdentity
from app.native_tasks import (
    NativeTaskAccessError,
    NativeTaskRequest,
    NativeTasks,
)
from app.run_registry import RunRegistry
from app.runtime.agent_runner import DockerRunnerContext, WorkItemInput
from app.runtime.events import RunnerEvent
from app.runtime.task_runtime import ObservationPaused, RuntimeHandle
from app.storage.persistence import (
    NativeTaskAttemptConflict,
    NativeTaskIdempotencyConflict,
    RunStore,
)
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
    registry = RunRegistry()
    service = NativeTasks(configuration, config_root / "config.json", store, registry)
    def prepared_input(execution, local):
        import os
        from app.runtime.task_input import RemoteTaskInput
        from app.runtime.docker_runner import DockerRunnerSettings
        return RemoteTaskInput(configuration, DockerRunnerSettings(), dict(os.environ)).prepare(execution, local)

    monkeypatch.setattr(service, "_runner", lambda *args: SimpleNamespace(prepare_input=prepared_input))

    source_item, base_spec, local = protocol_execution_context.__wrapped__(tmp_path)
    workflow = Workflow(name="change", steps=base_spec.workflow.steps)
    monkeypatch.setattr("app.native_tasks.WorkflowLoader.load", lambda _path: workflow)

    def prepare(item, _plan, _git, *_args, **kwargs):
        identity = RunIdentity(item.source, item.connection_id, item.external_id)
        attempt = kwargs["store"].next_task_execution_attempt(identity)
        spec = base_spec.model_copy(
            update={
                "execution_id": f"service-execution-{attempt}",
                "attempt": attempt,
                "repository": "reports-service",
                "repository_url": "https://example.invalid/reports.git",
                "base_branch": item.base_branch,
                "work_item": WorkItemInput.from_work_item(item),
                # This fixture stubs task preparation; copy the configured value
                # only to exercise native admission's durable spec handling.
                "runner_image": configuration["repositories"][
                    "reports-service"
                ].get("runner_image"),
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
        registry=registry,
        store=store,
        configuration=configuration,
        config_path=config_root / "config.json",
        source_item=source_item,
        local=local,
        base_spec=base_spec,
        docker_context=docker_context,
    )
    store.close()


def test_board_uses_persisted_admissions_and_filters_scope_and_repository(service_setup):
    service = service_setup.service
    from app.native_tasks import NativeTaskRequest

    assert service.admission_options() == {"repositories": ["reports-service"], "workflows": ["change"],
        "evaluation": {"reports-service": {"trigger": "manual", "environment": None}}}
    request = NativeTaskRequest(title="Board test", instructions="Implement safely", repository="reports-service", workflow="change")
    admission = service.submit(request, "board-test-key")
    cards = service.list_executions()
    assert cards["current"][0]["execution_id"] == admission["execution_id"]
    assert cards["current"][0]["title"] == "Board test"
    assert "spec" not in cards["current"][0]
    assert "runtime_metadata" not in cards["current"][0]
    assert service_setup.store.list_native_task_cards("other", service.repositories) == {"current": [], "recent": []}
    assert service_setup.store.list_native_task_cards(service.scope, frozenset({"other"})) == {"current": [], "recent": []}
    service_setup.store.finish_task_execution(admission["execution_id"], "FAILED", error="private detail")
    assert service.list_executions()["current"] == []
    assert service.list_executions()["recent"][0]["status"] == "FAILED"
    assert "private detail" not in str(service.list_executions())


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
    monkeypatch.setattr(setup.service, "_runner", lambda *args: object())
    execution = setup.base_spec
    native_work_item = execution.work_item.model_copy(
        update={
            "source": "native_api",
            "connection_id": "automation-client",
            "external_id": "nt_dispatch",
        }
    )
    spec = execution.model_copy(
        update={
            "execution_id": "dispatch-execution",
            "repository": "reports-service",
            "work_item": native_work_item,
        }
    )
    row = {
        "source": "native_api",
        "runtime_backend": "docker",
        "connection_id": setup.service.scope,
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


def test_restart_replay_dispatches_the_original_durable_execution(
    service_setup, monkeypatch
):
    setup = service_setup
    setup.configuration["repositories"]["reports-service"][
        "runner_image"
    ] = "frog/reports-runner:v1"
    request = _request()
    accepted = setup.service.submit(request, "durable-key")
    original_spec = setup.store.get_task_execution(accepted["execution_id"])["spec"]
    assert original_spec["runner_image"] == "frog/reports-runner:v1"
    from app import native_tasks as native_tasks_module

    original_dispatch = next(
        row
        for row in setup.store.list_native_pending(setup.service.scope)
        if row["execution_id"] == accepted["execution_id"]
    )
    monkeypatch.setattr(
        native_tasks_module,
        "run_admitted_execution",
        Mock(side_effect=OSError("Docker launch unavailable")),
    )
    with pytest.raises(OSError, match="Docker launch unavailable"):
        setup.service._dispatch(original_dispatch)
    assert (
        setup.store.get_task_execution(accepted["execution_id"])["status"] == "QUEUED"
    )

    restarted = NativeTasks(
        setup.configuration, setup.config_path, setup.store, setup.registry
    )
    monkeypatch.setattr(restarted, "_runner", lambda *args: object())
    setup.configuration["repositories"]["reports-service"][
        "runner_image"
    ] = "frog/reports-runner:v2"
    replay = restarted.submit(request, "durable-key")
    pending = setup.store.list_native_pending(setup.service.scope)
    assert len(pending) == 1
    assert pending[0]["execution_id"] == accepted["execution_id"]
    assert pending[0]["spec"]["runner_image"] == "frog/reports-runner:v1"

    launch = Mock(return_value=True)
    monkeypatch.setattr(native_tasks_module, "run_admitted_execution", launch)
    restarted._dispatch(pending[0])

    assert replay == accepted
    assert launch.call_count == 1
    assert launch.call_args.args[1].execution_id == accepted["execution_id"]
    assert launch.call_args.args[1].runner_image == "frog/reports-runner:v1"
    assert setup.store.get_task_execution(accepted["execution_id"])["spec"] == original_spec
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


def test_async_worker_resumes_after_paused_observation_without_relaunch(
    service_setup, monkeypatch
):
    setup = service_setup
    from app import native_tasks as native_tasks_module

    admission = setup.service.submit(_request(), "worker-key")
    monkeypatch.setattr(setup.service, "_runner", lambda *args: object())
    calls = []

    def launch_then_pause(_runner, execution, _policy, store, **_kwargs):
        calls.append(("launch", execution.execution_id))
        store.attach_task_runtime(
            execution.execution_id, "docker", "container-1", {"event_token": "opaque"}
        )
        raise ObservationPaused("Docker observation is temporarily unavailable")

    def resume_and_finish(_runner, execution, store, **_kwargs):
        calls.append(("resume", execution.execution_id))
        store.finish_task_execution(execution.execution_id, "SUCCESS")
        store.mark_runtime_cleaned(execution.execution_id)
        setup.service.stop()
        return True

    async def no_delay(_seconds):
        return None

    monkeypatch.setattr(
        native_tasks_module, "run_admitted_execution", launch_then_pause
    )
    monkeypatch.setattr(
        native_tasks_module, "resume_persisted_execution", resume_and_finish
    )
    monkeypatch.setattr(native_tasks_module.asyncio, "sleep", no_delay)

    asyncio.run(setup.service.run())

    assert calls == [
        ("launch", admission["execution_id"]),
        ("resume", admission["execution_id"]),
    ]
    assert (
        setup.store.get_task_execution(admission["execution_id"])["status"] == "SUCCESS"
    )
    assert setup.store.list_native_pending(setup.service.scope) == []


def test_async_worker_retries_a_transient_pending_queue_read(
    service_setup, monkeypatch
):
    setup = service_setup
    from app import native_tasks as native_tasks_module

    admission = setup.service.submit(_request(), "read-retry-key")
    original_list = setup.store.list_native_pending
    read_attempts = 0
    dispatches = []

    def list_with_transient_failure(scope):
        nonlocal read_attempts
        read_attempts += 1
        if read_attempts == 1:
            raise SQLAlchemyError("temporary database read failure")
        return original_list(scope)

    def launch_and_stop(_runner, execution, _policy, _store, **_kwargs):
        dispatches.append(execution.execution_id)
        setup.service.stop()
        return True

    async def no_delay(_seconds):
        return None

    monkeypatch.setattr(setup.store, "list_native_pending", list_with_transient_failure)
    monkeypatch.setattr(native_tasks_module, "run_admitted_execution", launch_and_stop)
    monkeypatch.setattr(native_tasks_module.asyncio, "sleep", no_delay)
    monkeypatch.setattr(setup.service, "_runner", lambda *args: object())

    asyncio.run(setup.service.run())

    assert read_attempts == 2
    assert dispatches == [admission["execution_id"]]
    assert setup.service.running is False


def _request():
    return NativeTaskRequest(
        title="Task",
        instructions="Do it",
        repository="reports-service",
        workflow="change",
    )


def _finish_attempt(store, execution_id):
    store.update_task_execution(execution_id, "RUNNING")
    store.finish_task_execution(execution_id, "FAILED", "synthetic failure")


def test_retry_after_terminal_attempt_reuses_task_and_creates_next_attempt(
    service_setup,
):
    setup = service_setup
    first = setup.service.submit(_request(), "original-key")
    _finish_attempt(setup.store, first["execution_id"])

    second = setup.service.retry(first["task_id"], "retry-key")

    assert second["task_id"] == first["task_id"]
    assert second["execution_id"] == "service-execution-2"
    assert second["attempt"] == 2
    assert second["status"] == "QUEUED"
    task = setup.store.get_native_task(setup.service.scope, first["task_id"])
    assert (
        task["work_item"]["id"]
        == setup.store.get_native_task(setup.service.scope, second["task_id"])[
            "work_item"
        ]["id"]
    )
    assert [row["attempt"] for row in task["executions"]] == [2, 1]


def test_explicit_retry_persists_new_repository_runner_image_without_changing_prior_attempt(
    service_setup,
):
    setup = service_setup
    setup.configuration["repositories"]["reports-service"][
        "runner_image"
    ] = "frog/reports-runner:v1"
    first = setup.service.submit(_request(), "original-key")
    first_spec = setup.store.get_task_execution(first["execution_id"])["spec"]
    _finish_attempt(setup.store, first["execution_id"])

    setup.configuration["repositories"]["reports-service"][
        "runner_image"
    ] = "frog/reports-runner:v2"
    second = setup.service.retry(first["task_id"], "retry-key")

    second_spec = setup.store.get_task_execution(second["execution_id"])["spec"]
    assert second["attempt"] == 2
    assert first_spec["runner_image"] == "frog/reports-runner:v1"
    assert second_spec["runner_image"] == "frog/reports-runner:v2"
    assert setup.store.get_task_execution(first["execution_id"])["spec"] == first_spec


def test_original_and_retry_replays_keep_their_admitted_execution_after_later_retry(
    service_setup,
):
    setup = service_setup
    first = setup.service.submit(_request(), "original-key")
    _finish_attempt(setup.store, first["execution_id"])
    second = setup.service.retry(first["task_id"], "retry-key")
    _finish_attempt(setup.store, second["execution_id"])
    third = setup.service.retry(first["task_id"], "retry-key-2")

    original_replay = setup.service.submit(_request(), "original-key")
    retry_replay = setup.service.retry(first["task_id"], "retry-key")

    assert original_replay["execution_id"] == first["execution_id"]
    assert original_replay["attempt"] == 1
    assert original_replay["status"] == "FAILED"
    assert retry_replay["execution_id"] == second["execution_id"]
    assert retry_replay["attempt"] == 2
    assert retry_replay["status"] == "FAILED"
    assert third["execution_id"] == "service-execution-3"
    assert third["attempt"] == 3
    assert [row["attempt"] for row in original_replay["executions"]] == [3, 2, 1]
    with setup.store._engine.connect() as connection:
        assert (
            connection.exec_driver_sql("SELECT COUNT(*) FROM work_items").scalar_one()
            == 1
        )
        assert (
            connection.exec_driver_sql(
                "SELECT COUNT(*) FROM task_executions"
            ).scalar_one()
            == 3
        )


@pytest.mark.parametrize("status", ["QUEUED", "RUNNING"])
def test_retry_rejects_an_active_latest_attempt(service_setup, status):
    setup = service_setup
    admission = setup.service.submit(_request(), "original-key")
    if status == "RUNNING":
        setup.store.update_task_execution(admission["execution_id"], "RUNNING")

    with pytest.raises(
        NativeTaskAttemptConflict, match="latest attempt is still active"
    ):
        setup.service.retry(admission["task_id"], "retry-key")

    assert setup.store.get_task_execution(admission["execution_id"])["status"] == status


def test_cancel_queued_attempt_persists_cancellation_without_registry_run(
    service_setup,
):
    setup = service_setup
    admission = setup.service.submit(_request(), "original-key")

    result = setup.service.cancel(admission["execution_id"])

    assert result == {"status": "CANCELLED"}
    assert (
        setup.store.get_task_execution(admission["execution_id"])["status"]
        == "CANCELLED"
    )
    assert setup.registry.list_runs()["current"] == []


def test_cancel_running_attempt_works_outside_an_agent_step(service_setup):
    setup = service_setup
    admission = setup.service.submit(_request(), "original-key")
    setup.store.update_task_execution(admission["execution_id"], "RUNNING")
    identity = RunIdentity("native_api", setup.service.scope, admission["task_id"])
    setup.registry.start(identity)
    setup.registry.update(
        identity,
        "RUNNING",
        execution_id=admission["execution_id"],
    )

    result = setup.service.cancel(admission["execution_id"])

    assert result == {"status": "CANCELLING"}
    assert setup.registry.cancellation_event(identity).is_set()
    current = setup.registry.get(identity)
    assert current["cancellation_requested"] is True
    assert current.get("steps", []) == []
    assert (
        setup.store.get_task_execution(admission["execution_id"])["status"] == "RUNNING"
    )


def test_task_query_exposes_safe_attempt_summary_and_validated_reports(service_setup):
    setup = service_setup
    admission = setup.service.submit(_request(), "original-key")
    event = RunnerEvent(
        execution_id=admission["execution_id"],
        sequence=1,
        type="task_report",
        payload={"operation": "comment", "body": "Progress is saved."},
    )
    setup.store.apply_runner_event(event.model_dump(mode="json"))
    setup.store.apply_runner_event(
        RunnerEvent(
            execution_id=admission["execution_id"],
            sequence=2,
            type="registry",
            payload={
                "operation": "update",
                "fields": {
                    "branch": "agent/native-task",
                    "commit_sha": "b" * 40,
                    "tests_status": "PASS",
                    "push_status": "SUCCESS",
                },
            },
        ).model_dump(mode="json")
    )

    task = setup.service.get_task(admission["task_id"])

    summary = task["executions"][0]
    assert summary["execution_id"] == admission["execution_id"]
    assert summary["attempt"] == 1
    assert summary["status"] == "QUEUED"
    assert set(summary) <= {
        "execution_id",
        "attempt",
        "status",
        "created_at",
        "started_at",
        "finished_at",
        "error",
        "result_branch",
        "result_commit_sha",
        "validation_status",
        "publication_status",
        "pull_request",
    }
    assert summary["result_branch"] == "agent/native-task"
    assert summary["result_commit_sha"] == "b" * 40
    assert summary["validation_status"] == "PASS"
    assert summary["publication_status"] == "PUSHED"
    assert task["reports"] == [
        {
            "sequence": 1,
            "payload": {"operation": "comment", "body": "Progress is saved."},
        }
    ]
    assert (
        setup.store.get_native_task_reports("outside-scope", admission["execution_id"])
        is None
    )


def test_dispatch_finds_and_cleans_orphaned_runtime_for_cancelled_attempt(
    service_setup, monkeypatch
):
    setup = service_setup
    admission = setup.service.submit(_request(), "original-key")
    setup.service.cancel(admission["execution_id"])
    handle = RuntimeHandle("docker", "orphan-container", {"event_token": "opaque"})
    calls = []

    class RecoveringRunner:
        def find(self, execution):
            calls.append(("find", execution.execution_id))
            return handle

        def cancel(self, runtime_id):
            calls.append(("cancel", runtime_id))

        def cleanup(self, runtime_id):
            calls.append(("cleanup", runtime_id))

    monkeypatch.setattr(setup.service, "_runner", lambda *args: RecoveringRunner())
    row = next(
        row
        for row in setup.store.list_native_pending(setup.service.scope)
        if row["execution_id"] == admission["execution_id"]
    )
    assert row["status"] == "CANCELLED"
    assert row["runtime_metadata"] is None

    setup.service._dispatch(row)

    assert calls == [
        ("find", admission["execution_id"]),
        ("cancel", "orphan-container"),
        ("cleanup", "orphan-container"),
    ]
    assert setup.store.get_task_execution(admission["execution_id"])[
        "runtime_cleaned_at"
    ]
    assert setup.store.list_native_pending(setup.service.scope) == []


def test_dispatch_keeps_cancelled_orphan_pending_when_runtime_lookup_fails(
    service_setup, monkeypatch
):
    setup = service_setup
    admission = setup.service.submit(_request(), "original-key")
    setup.service.cancel(admission["execution_id"])
    handle = RuntimeHandle("docker", "orphan-container", {"event_token": "opaque"})
    lookups = 0

    class RecoveringRunner:
        def find(self, _execution):
            nonlocal lookups
            lookups += 1
            if lookups == 1:
                raise ObservationPaused("Docker lookup is temporarily unavailable")
            return handle

        def cancel(self, _runtime_id):
            return None

        def cleanup(self, _runtime_id):
            return None

    monkeypatch.setattr(setup.service, "_runner", lambda *args: RecoveringRunner())
    row = next(
        row
        for row in setup.store.list_native_pending(setup.service.scope)
        if row["execution_id"] == admission["execution_id"]
    )

    with pytest.raises(ObservationPaused):
        setup.service._dispatch(row)
    failed_lookup = setup.store.get_task_execution(admission["execution_id"])
    assert failed_lookup["status"] == "CANCELLED"
    assert failed_lookup["runtime_cleaned_at"] is None
    assert len(setup.store.list_native_pending(setup.service.scope)) == 1

    setup.service._dispatch(row)

    assert lookups == 2
    assert setup.store.get_task_execution(admission["execution_id"])[
        "runtime_cleaned_at"
    ]
    assert setup.store.list_native_pending(setup.service.scope) == []


def test_admission_and_retry_pin_kubernetes_backend(service_setup):
    setup = service_setup
    setup.configuration["agent_runner"]["backend"] = "kubernetes"
    first = setup.service.submit(_request(), "kube-original")
    assert setup.store.get_task_execution(first["execution_id"])["runtime_backend"] == "kubernetes"
    _finish_attempt(setup.store, first["execution_id"])
    second = setup.service.retry(first["task_id"], "kube-retry")
    assert setup.store.get_task_execution(second["execution_id"])["runtime_backend"] == "kubernetes"
    assert setup.service.submit(_request(), "kube-original")["execution_id"] == first["execution_id"]


def test_recovery_rejects_backend_change_before_constructing_runtime(service_setup):
    from app.native_tasks import NativeTaskUnavailable
    setup = service_setup
    with pytest.raises(NativeTaskUnavailable, match="Restore the admitted runtime"):
        NativeTasks._runner(setup.service, "kubernetes")


def test_automatic_evaluation_requires_and_freezes_criteria_before_git(service_setup, monkeypatch):
    from app.native_tasks import NativeTaskRequestError
    setup = service_setup
    setup.configuration["repositories"]["reports-service"]["evaluation"] = {
        "automation": {"trigger": "pull_request", "environment": "preview"},
        "environments": {"preview": {"url": "http://preview.test"}}}
    with pytest.raises(NativeTaskRequestError, match="criterios"):
        setup.service.submit(_request(), "missing-criteria")
    request = _request().model_copy(update={"acceptance_criteria": ["El usuario ve el recibo"]})
    admitted = setup.service.submit(request, "fixed-criteria")
    original = setup.store.get_task_execution(admitted["execution_id"])["spec"]["work_item"]["source_metadata"]["evaluation"]
    assert original["trigger"] == "pull_request"
    assert original["criteria"][0]["description"] == "El usuario ve el recibo"
    _finish_attempt(setup.store, admitted["execution_id"])
    setup.configuration["repositories"]["reports-service"]["evaluation"]["automation"] = {"trigger": "manual"}
    retry = setup.service.retry(admitted["task_id"], "retry-fixed-criteria")
    assert setup.store.get_task_execution(retry["execution_id"])["spec"]["work_item"]["source_metadata"]["evaluation"] == original


def test_empty_criteria_preserve_legacy_request_hash():
    import hashlib, json
    request = _request()
    old_body = {key: value for key, value in request.model_dump().items() if key != "acceptance_criteria"}
    expected = hashlib.sha256(json.dumps(old_body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert NativeTasks._request_hash(request) == expected


def test_native_local_queue_survives_restart_and_running_attempt_is_interrupted(service_setup, monkeypatch):
    from app.runtime.agent_runner import LocalAgentRunner
    from app.storage.recovery import detect_interrupted_runs

    setup = service_setup
    setup.configuration["agent_runner"] = {"backend": "local"}
    runner = LocalAgentRunner()
    monkeypatch.setattr(setup.service, "_runner", lambda *args: runner)
    admitted = setup.service.submit(_request(), "local-queue")
    assert setup.service.submit(_request(), "local-queue")["execution_id"] == admitted["execution_id"]
    detect_interrupted_runs(setup.store)
    row = setup.store.list_native_pending(setup.service.scope)[0]
    assert row["status"] == "QUEUED" and row["runtime_backend"] == "local"
    run = Mock(return_value=True)
    monkeypatch.setattr(runner, "run", run)
    setup.service._dispatch(row)
    assert setup.store.get_task_execution(admitted["execution_id"])["status"] == "SUCCESS"
    context = run.call_args.args[1]
    assert admitted["execution_id"] in str(context.workspace_root)
    next_attempt = setup.service.retry(admitted["task_id"], "local-retry")
    assert setup.store.get_task_execution(next_attempt["execution_id"])["attempt"] == 2
    setup.store.update_task_execution(next_attempt["execution_id"], "RUNNING")
    detect_interrupted_runs(setup.store)
    assert setup.store.get_task_execution(next_attempt["execution_id"])["status"] == "INTERRUPTED"
    setup.service._dispatch(next(row for row in setup.store.list_native_pending(setup.service.scope) if row["execution_id"] == next_attempt["execution_id"]))
    assert run.call_count == 1


def test_cancelled_local_queue_never_starts_agent(service_setup, monkeypatch):
    from app.runtime.agent_runner import LocalAgentRunner

    setup = service_setup
    setup.configuration["agent_runner"] = {"backend": "local"}
    runner = LocalAgentRunner()
    monkeypatch.setattr(setup.service, "_runner", lambda *args: runner)
    run = Mock(return_value=True)
    monkeypatch.setattr(runner, "run", run)
    admitted = setup.service.submit(_request(), "local-cancel")
    queued = setup.store.list_native_pending(setup.service.scope)[0]
    assert setup.service.cancel(admitted["execution_id"])["status"] == "CANCELLED"
    setup.service._dispatch(queued)
    run.assert_not_called()
    assert setup.store.get_task_execution(admitted["execution_id"])["status"] == "CANCELLED"


def test_local_publication_retry_never_reruns_finished_agent(service_setup, monkeypatch):
    from app.runtime.agent_runner import LocalAgentRunner

    setup = service_setup
    setup.configuration["agent_runner"] = {"backend": "local"}
    runner = LocalAgentRunner()
    run = Mock(return_value=True)
    monkeypatch.setattr(runner, "run", run)
    monkeypatch.setattr(setup.service, "_runner", lambda *args: runner)
    publication = Mock(side_effect=[RuntimeError("Provider request needs retry"), None])
    monkeypatch.setattr("app.native_tasks.publish_configured_pull_request", publication)
    admitted = setup.service.submit(_request(), "publication-retry")
    with pytest.raises(ObservationPaused):
        setup.service._dispatch(setup.store.list_native_pending(setup.service.scope)[0])
    row = setup.store.get_task_execution(admitted["execution_id"])
    assert row["status"] == "SUCCESS" and row["runtime_cleaned_at"] is None
    setup.service._dispatch(setup.store.list_native_pending(setup.service.scope)[0])
    assert run.call_count == 1 and publication.call_count == 2
    assert setup.store.get_task_execution(admitted["execution_id"])["runtime_cleaned_at"] is not None


@pytest.mark.parametrize("override", [False, True])
def test_missing_native_base_branch_is_a_safe_request_error_before_admission(service_setup, monkeypatch, override):
    from app.native_tasks import NativeTaskRequestError
    from app.repositories.git.workspace import GitBranchNotFound
    from app.workflows.router import WorkflowRouter

    setup = service_setup
    setup.configuration["repositories"]["reports-service"]["display_name"] = "Equipo / Servicio"
    if override:
        setup.configuration["routing"]["by_source_and_type"]["native_api"]["change"] = {"workflow": "workflows/change.yaml", "base_branch": "missing"}
        setup.service._router = WorkflowRouter(setup.config_path.parent, setup.configuration["routing"])
    def missing(*args, **kwargs):
        raise GitBranchNotFound("missing")
    monkeypatch.setattr("app.native_tasks.prepare_agent_execution", missing)
    with pytest.raises(NativeTaskRequestError) as caught:
        setup.service.submit(_request(), "missing-branch")
    message = str(caught.value)
    assert "missing" in message and "Equipo / Servicio" in message
    assert ("del workflow" if override else "del repositorio") in message
    assert setup.store.list_native_pending(setup.service.scope) == []
