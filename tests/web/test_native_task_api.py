from collections.abc import Mapping
from typing import ClassVar

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.native_tasks import (
    NativeTaskAccessError,
    NativeTaskRequestError,
    NativeTaskUnavailable,
)
from app.run_registry import RunRegistry
from app.storage.persistence import (
    NativeTaskAttemptConflict,
    NativeTaskIdempotencyConflict,
)
from app.web.conversations import conversation_router
from app.web.native_tasks import native_tasks_router
from app.web.server import create_app


class _NativeTasks:
    scope = "automation-client"
    repositories = frozenset({"reports-service"})

    def __init__(self):
        self.submissions: list[tuple[object, str]] = []
        self.task: Mapping[str, object] = {
            "task_id": "nt_123",
            "source": "native_api",
            "connection_id": self.scope,
            "repository": "reports-service",
            "title": "Add pagination",
        }
        self.submit_error: Exception | None = None
        self.task_error: Exception | None = None
        self.execution_access = True
        self.retry_error: Exception | None = None
        self.retry_calls: list[tuple[str, str]] = []
        self.cancel_calls: list[str] = []
        self.cancel_status = "CANCELLED"

    def authenticate_token(self, token: str) -> bool:
        return token == "client-secret"

    def admission_options(self):
        return {"repositories": ["reports-service"], "workflows": ["change"]}

    def list_executions(self):
        return {"current": [{"execution_id": "execution-123", "status": "QUEUED"}], "recent": []}

    def submit(self, request, idempotency_key: str) -> dict[str, object]:
        self.submissions.append((request, idempotency_key))
        if self.submit_error is not None:
            raise self.submit_error
        return {
            "task_id": "nt_123",
            "execution_id": "execution-123",
            "status": "QUEUED",
            "attempt": 1,
        }

    def get_task(self, task_id: str) -> Mapping[str, object]:
        if self.task_error is not None:
            raise self.task_error
        if task_id != "nt_123":
            raise LookupError(task_id)
        return self.task

    def can_access_execution(self, execution: Mapping[str, object]) -> bool:
        return self.execution_access

    def retry(self, task_id: str, idempotency_key: str) -> dict[str, object]:
        self.retry_calls.append((task_id, idempotency_key))
        if self.retry_error is not None:
            raise self.retry_error
        return {
            "task_id": task_id,
            "execution_id": "execution-456",
            "status": "QUEUED",
            "attempt": 2,
        }

    def cancel(self, execution_id: str) -> dict[str, str]:
        self.cancel_calls.append(execution_id)
        return {"status": self.cancel_status}


class _ExecutionStore:
    execution: ClassVar[dict[str, object]] = {
        "execution_id": "execution-123",
        "source": "native_api",
        "connection_id": "automation-client",
        "work_item_id": "nt_123",
        "status": "RUNNING",
        "runtime_backend": "docker",
        "spec": {"repository": "reports-service"},
    }

    def __init__(self, status: str = "RUNNING"):
        self.execution = {**type(self).execution, "status": status}

    def get_task_execution_history(self, execution_id):
        if execution_id != self.execution["execution_id"]:
            return None
        return {"execution": dict(self.execution), "workflows": []}

    def get_task_execution(self, execution_id):
        return dict(self.execution) if execution_id == self.execution["execution_id"] else None

    def get_task_execution_logs(self, execution_id):
        return [] if execution_id == self.execution["execution_id"] else None

    def conversation_for_execution(self, execution_id):
        return None

    def get_native_task_reports(self, scope, execution_id):
        return [{"sequence": 1, "report": "validated"}]


class _Conversations:
    def __init__(self):
        self.submissions: list[tuple[str, str]] = []
        self.records = {
            "native-session": {
                "executions": [
                    {
                        **_ExecutionStore.execution,
                        "spec": {"repository": "reports-service"},
                    }
                ]
            },
            "jira-session": {
                "executions": [
                    {"source": "jira", "connection_id": "jira", "spec": {}}
                ]
            },
        }
        self.store = self

    def get_agent_conversation(self, session_id):
        return self.records.get(session_id)

    def list_sessions(self, limit):
        return [{"id": session_id} for session_id in list(self.records)[:limit]]

    def snapshot(self, session_id):
        return {"id": session_id}

    async def submit(self, session_id, message):
        self.submissions.append((session_id, message))
        return {"id": session_id, "message": message}


@pytest.fixture
def native_tasks():
    return _NativeTasks()


@pytest.fixture
def client(native_tasks):
    app = FastAPI()
    app.include_router(native_tasks_router(native_tasks))
    with TestClient(app) as test_client:
        yield test_client


@pytest.mark.parametrize("path", ["/api/tasks", "/api/tasks/options"])
def test_board_endpoints_require_native_token(client, path):
    assert client.get(path).status_code == 401
    assert client.get(path, headers={"Authorization": "Bearer wrong"}).status_code == 401
    response = client.get(path, headers={"Authorization": "Bearer client-secret"})
    assert response.status_code == 200
    assert "client-secret" not in response.text


def test_submit_authenticates_before_parsing_json(client, native_tasks):
    unauthenticated = client.post("/api/tasks", content="{")

    assert unauthenticated.status_code == 401
    assert unauthenticated.headers["www-authenticate"] == "Bearer"

    authenticated = client.post(
        "/api/tasks",
        headers={"Authorization": "Bearer client-secret", "Idempotency-Key": "request-1"},
        content="{",
    )

    assert authenticated.status_code == 422
    assert native_tasks.submissions == []


@pytest.mark.parametrize("key", ["   ", "x" * 129, "line\nbreak"])
def test_submit_rejects_invalid_idempotency_key(client, native_tasks, key):
    response = client.post(
        "/api/tasks",
        headers={"Authorization": "Bearer client-secret", "Idempotency-Key": key},
        json={
            "title": "Task",
            "instructions": "Do it",
            "repository": "reports-service",
            "workflow": "change",
        },
    )

    assert response.status_code == 422
    assert native_tasks.submissions == []


def test_submit_rejects_non_ascii_idempotency_key(client, native_tasks):
    response = client.post(
        "/api/tasks",
        headers=[
            ("Authorization", "Bearer client-secret"),
            ("Idempotency-Key", b"cl\xffent-key"),
        ],
        json={
            "title": "Task",
            "instructions": "Do it",
            "repository": "reports-service",
            "workflow": "change",
        },
    )

    assert response.status_code == 422
    assert native_tasks.submissions == []


def test_submit_bounds_body_size_after_authentication(client, native_tasks):
    response = client.post(
        "/api/tasks",
        headers={"Authorization": "Bearer client-secret", "Idempotency-Key": "request-1"},
        content=b" " * (128 * 1024 + 1),
    )

    assert response.status_code == 413
    assert native_tasks.submissions == []


def test_submit_validates_idempotency_key_and_rejects_extra_client_fields(client, native_tasks):
    headers = {"Authorization": "Bearer client-secret"}
    missing_key = client.post(
        "/api/tasks",
        headers=headers,
        json={"title": "Task", "instructions": "Do it", "repository": "reports-service", "workflow": "change"},
    )
    extra_field = client.post(
        "/api/tasks",
        headers={**headers, "Idempotency-Key": "request-1"},
        json={
            "title": "Task",
            "instructions": "Do it",
            "repository": "reports-service",
            "workflow": "change",
            "argv": ["arbitrary-command"],
        },
    )

    assert missing_key.status_code == 422
    assert extra_field.status_code == 422
    assert native_tasks.submissions == []


def test_submit_returns_durable_acceptance_and_passes_key_to_service(client, native_tasks):
    response = client.post(
        "/api/tasks",
        headers={"Authorization": "Bearer client-secret", "Idempotency-Key": "request-1"},
        json={
            "title": "Task",
            "instructions": "Do it",
            "repository": "reports-service",
            "workflow": "change",
        },
    )

    assert response.status_code == 202
    assert response.json() == {
        "task_id": "nt_123",
        "execution_id": "execution-123",
        "status": "QUEUED",
        "attempt": 1,
    }
    request, key = native_tasks.submissions[0]
    assert request.title == "Task"
    assert key == "request-1"


def test_submit_maps_scope_and_idempotency_errors(client, native_tasks):
    native_tasks.submit_error = NativeTaskAccessError("outside allowed scope")
    forbidden = client.post(
        "/api/tasks",
        headers={"Authorization": "Bearer client-secret", "Idempotency-Key": "request-1"},
        json={
            "title": "Task",
            "instructions": "Do it",
            "repository": "other-repository",
            "workflow": "change",
        },
    )

    assert forbidden.status_code == 403

    native_tasks.submit_error = NativeTaskIdempotencyConflict("request-1")
    conflict = client.post(
        "/api/tasks",
        headers={"Authorization": "Bearer client-secret", "Idempotency-Key": "request-1"},
        json={
            "title": "Task",
            "instructions": "Changed request",
            "repository": "reports-service",
            "workflow": "change",
        },
    )
    assert conflict.status_code == 409

    native_tasks.submit_error = NativeTaskUnavailable("runtime setup unavailable")
    unavailable = client.post(
        "/api/tasks",
        headers={"Authorization": "Bearer client-secret", "Idempotency-Key": "request-1"},
        json={
            "title": "Task",
            "instructions": "Do it",
            "repository": "reports-service",
            "workflow": "change",
        },
    )
    assert unavailable.status_code == 503

    native_tasks.submit_error = NativeTaskRequestError("bad client request")
    invalid = client.post(
        "/api/tasks",
        headers={"Authorization": "Bearer client-secret", "Idempotency-Key": "request-1"},
        json={
            "title": "Task",
            "instructions": "Do it",
            "repository": "reports-service",
            "workflow": "change",
        },
    )
    assert invalid.status_code == 422


def test_get_task_requires_bearer_and_forbids_tasks_outside_allowed_scope(client, native_tasks):
    assert client.get("/api/tasks/nt_123").status_code == 401
    invalid_token = client.get(
        "/api/tasks/nt_123", headers={"Authorization": "Bearer wrong-secret"}
    )
    assert invalid_token.status_code == 401
    assert "wrong-secret" not in invalid_token.text

    native_tasks.task = {
        **native_tasks.task,
        "connection_id": "another-scope",
    }
    response = client.get(
        "/api/tasks/nt_123", headers={"Authorization": "Bearer client-secret"}
    )

    assert response.status_code == 403


def test_get_task_returns_task_and_maps_unknown_task(client):
    response = client.get(
        "/api/tasks/nt_123", headers={"Authorization": "Bearer client-secret"}
    )
    unknown = client.get(
        "/api/tasks/missing", headers={"Authorization": "Bearer client-secret"}
    )

    assert response.status_code == 200
    assert response.json()["task_id"] == "nt_123"
    assert unknown.status_code == 404


@pytest.mark.parametrize("body", [b"", b"{}", b"  \n\t"])
def test_retry_accepts_empty_body_with_authentication_and_idempotency(client, native_tasks, body):
    response = client.post(
        "/api/tasks/nt_123/executions",
        headers={"Authorization": "Bearer client-secret", "Idempotency-Key": "retry-1"},
        content=body,
    )

    assert response.status_code == 202
    assert response.json() == {
        "task_id": "nt_123",
        "execution_id": "execution-456",
        "status": "QUEUED",
        "attempt": 2,
    }
    assert native_tasks.retry_calls == [("nt_123", "retry-1")]


def test_retry_authenticates_before_body_and_rejects_client_configuration(
    client, native_tasks
):
    unauthenticated = client.post(
        "/api/tasks/nt_123/executions", content="{"
    )
    invalid_json = client.post(
        "/api/tasks/nt_123/executions",
        headers={"Authorization": "Bearer client-secret", "Idempotency-Key": "retry-1"},
        content="{",
    )
    missing_key = client.post(
        "/api/tasks/nt_123/executions",
        headers={"Authorization": "Bearer client-secret"},
    )
    configured = client.post(
        "/api/tasks/nt_123/executions",
        headers={
            "Authorization": "Bearer client-secret",
            "Idempotency-Key": "retry-1",
        },
        json={"runtime": "local"},
    )

    assert unauthenticated.status_code == 401
    assert invalid_json.status_code == 422
    assert missing_key.status_code == 422
    assert configured.status_code == 422
    assert native_tasks.retry_calls == []


def test_retry_maps_attempt_conflicts_to_409(client, native_tasks):
    native_tasks.retry_error = NativeTaskAttemptConflict("active")
    response = client.post(
        "/api/tasks/nt_123/executions",
        headers={"Authorization": "Bearer client-secret", "Idempotency-Key": "retry-1"},
    )

    assert response.status_code == 409


def test_openapi_request_schema_comes_from_service_request_model(client):
    operation = client.get("/openapi.json").json()["paths"]["/frog/tasks"]["post"]

    assert operation["requestBody"]["content"]["application/json"]["schema"]


def test_legacy_execution_endpoints_hide_native_without_service_and_require_bearer():
    app = create_app(registry=RunRegistry(), store=_ExecutionStore())
    with TestClient(app) as test_client:
        assert test_client.get("/api/executions/execution-123").status_code == 404
        assert test_client.get("/api/executions/execution-123/logs").status_code == 404
        assert test_client.post("/api/executions/execution-123/cancel").status_code == 404

    native_tasks = _NativeTasks()
    app = create_app(
        registry=RunRegistry(), store=_ExecutionStore(), native_tasks=native_tasks
    )
    with TestClient(app) as test_client:
        assert test_client.get("/api/executions/execution-123").status_code == 401
        assert test_client.get(
            "/api/executions/execution-123/logs",
            headers={"Authorization": "Bearer client-secret"},
        ).status_code == 200
        native_tasks.execution_access = False
        assert test_client.get(
            "/api/executions/execution-123",
            headers={"Authorization": "Bearer client-secret"},
        ).status_code == 403


@pytest.mark.parametrize(
    ("status", "cancel_status"),
    [("QUEUED", "CANCELLED"), ("RUNNING", "CANCELLING")],
)
def test_native_execution_detail_exposes_reports_and_cancel(
    status, cancel_status
):
    native_tasks = _NativeTasks()
    native_tasks.cancel_status = cancel_status
    store = _ExecutionStore(status=status)
    app = create_app(store=store, native_tasks=native_tasks)
    with TestClient(app) as client:
        unauthenticated = client.post("/api/executions/execution-123/cancel")
        headers = {"Authorization": "Bearer client-secret"}
        detail = client.get("/api/executions/execution-123", headers=headers)
        cancelled = client.post("/api/executions/execution-123/cancel", headers=headers)

    assert unauthenticated.status_code == 401
    assert detail.status_code == 200
    assert detail.json()["reports"] == [{"sequence": 1, "report": "validated"}]
    assert detail.json()["available_actions"] == ["cancel"]
    assert detail.json()["source"] == "native_api"
    assert detail.json()["connection_id"] == "automation-client"
    assert detail.json()["work_item_id"] == "nt_123"
    assert cancelled.status_code == 200
    assert cancelled.json() == {"status": cancel_status}
    assert native_tasks.cancel_calls == ["execution-123"]


def test_dashboard_run_list_omits_native_source():
    registry = RunRegistry()
    registry.start("nt_123", source="native_api", connection_id="automation-client")
    registry.start("LIN-4", source="linear", connection_id="team-a")
    with TestClient(create_app(registry=registry)) as client:
        response = client.get("/api/runs")

    assert response.status_code == 200
    assert all(run["source"] != "native_api" for run in response.json()["current"])


def test_conversation_routes_omit_native_list_entries_and_guard_individual_access():
    conversations = _Conversations()
    app = FastAPI()
    app.include_router(conversation_router(conversations))
    with TestClient(app) as client:
        listed = client.get("/api/agent-sessions")
        hidden = client.get("/api/agent-sessions/native-session")
        malformed_message = client.post(
            "/api/agent-sessions/native-session/messages",
            headers={"X-Requested-With": "XMLHttpRequest"},
            content="{",
        )

    assert [session["id"] for session in listed.json()] == ["jira-session"]
    assert hidden.status_code == 404
    assert malformed_message.status_code == 404


def test_native_conversation_requires_authentication_before_message_parsing():
    conversations = _Conversations()
    native_tasks = _NativeTasks()
    app = FastAPI()
    app.include_router(conversation_router(conversations, native_tasks))
    with TestClient(app) as client:
        response = client.post(
            "/api/agent-sessions/native-session/messages",
            headers={"X-Requested-With": "XMLHttpRequest"},
            content="{",
        )

    assert response.status_code == 401


def test_authenticated_native_conversation_rejects_followup_before_body_or_submit():
    conversations = _Conversations()
    native_tasks = _NativeTasks()
    app = FastAPI()
    app.include_router(conversation_router(conversations, native_tasks))
    with TestClient(app) as client:
        response = client.post(
            "/api/agent-sessions/native-session/messages",
            headers={
                "Authorization": "Bearer client-secret",
                "X-Requested-With": "XMLHttpRequest",
            },
            json={"message": "Please add a follow-up change"},
        )

    assert response.status_code == 403
    assert conversations.submissions == []


def test_native_conversation_rejects_invalid_bearer_before_body_parsing():
    conversations = _Conversations()
    native_tasks = _NativeTasks()
    app = FastAPI()
    app.include_router(conversation_router(conversations, native_tasks))
    with TestClient(app) as client:
        response = client.post(
            "/api/agent-sessions/native-session/messages",
            headers={
                "Authorization": "Bearer wrong-secret",
                "X-Requested-With": "XMLHttpRequest",
            },
            content="{",
        )

    assert response.status_code == 401
    assert conversations.submissions == []


def test_legacy_conversation_message_submission_is_unchanged():
    conversations = _Conversations()
    native_tasks = _NativeTasks()
    app = FastAPI()
    app.include_router(conversation_router(conversations, native_tasks))
    with TestClient(app) as client:
        response = client.post(
            "/api/agent-sessions/jira-session/messages",
            headers={"X-Requested-With": "XMLHttpRequest"},
            json={"message": "Please continue the Jira task"},
        )

    assert response.status_code == 202
    assert response.json() == {
        "id": "jira-session",
        "message": "Please continue the Jira task",
    }
    assert conversations.submissions == [
        ("jira-session", "Please continue the Jira task")
    ]


@pytest.mark.parametrize("prefix", ["/frog", "/api"])
def test_frog_and_legacy_routes_preserve_native_authorization(prefix):
    service = _NativeTasks()
    with TestClient(create_app(native_tasks=service, store=_ExecutionStore())) as client:
        for suffix in ("/tasks", "/tasks/options", "/tasks/nt_123", "/executions/execution-123", "/executions/execution-123/logs"):
            assert client.get(prefix + suffix).status_code == 401
            assert client.get(prefix + suffix, headers={"Authorization": "Bearer client-secret"}).status_code == 200
        response = client.post(prefix + "/tasks", headers={"Authorization": "Bearer client-secret", "Idempotency-Key": "same-contract"}, json={"title": "test", "instructions": "test", "repository": "reports-service", "workflow": "change"})
        assert response.status_code == 202
        assert response.json()["task_id"] == "nt_123"
