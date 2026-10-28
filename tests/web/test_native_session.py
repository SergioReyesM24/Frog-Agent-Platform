import hashlib
import json
import time

import pytest
from fastapi.testclient import TestClient

from app.product_configuration import ProductConfiguration, initialize_product_configuration
from app.web.configuration_admin import COOKIE
from app.web.server import create_app
from tests.web.test_native_task_api import _ExecutionStore, _NativeTasks


@pytest.fixture
def session_client(tmp_path):
    path = tmp_path / "config.json"
    initialize_product_configuration(path)
    product = ProductConfiguration(path)
    token = product.admin_token()
    product.close()
    native = _NativeTasks()
    with TestClient(create_app(setup_path=path, native_tasks=native, store=_ExecutionStore())) as client:
        yield path, token, native, client


def login(token, client):
    assert client.post("/api/admin/login", json={"token": token}).status_code == 200


def test_session_authenticates_board_creation_detail_logs_cancel_and_retry(session_client):
    _, token, native, client = session_client
    assert client.get("/api/tasks/options").status_code == 401
    login(token, client)
    assert client.get("/api/tasks/options").status_code == 200
    assert client.get("/api/tasks").status_code == 200
    assert client.get("/api/tasks/nt_123").status_code == 200
    headers = {"Origin": "http://testserver", "Idempotency-Key": "session-test"}
    response = client.post("/api/tasks", headers=headers, json={"title": "Session task", "instructions": "Implement tests", "repository": "reports-service", "workflow": "change"})
    assert response.status_code == 202
    assert len(native.submissions) == 1
    assert client.get("/api/executions/execution-123").status_code == 200
    assert client.get("/api/executions/execution-123/logs").status_code == 200
    assert client.post("/api/executions/execution-123/cancel", headers=headers).status_code == 200
    assert client.post("/api/tasks/nt_123/executions", headers=headers, json={}).status_code == 202
    assert native.retry_calls == [("nt_123", "session-test")]
    assert token not in response.text
    assert "client-secret" not in response.text


@pytest.mark.parametrize("origin", [None, "https://attacker.invalid"])
@pytest.mark.parametrize("route", ["/api/tasks", "/api/tasks/nt_123/executions", "/api/executions/execution-123/cancel"])
def test_session_mutations_require_same_origin_before_processing_body(session_client, origin, route):
    _, token, native, client = session_client
    login(token, client)
    response = client.post(route, content="{", headers={"Origin": origin} if origin else {})
    assert response.status_code == 403
    assert not native.submissions and not native.retry_calls and not native.cancel_calls


def test_invalid_bearer_does_not_fall_back_to_cookie_and_scope_still_applies(session_client):
    _, token, native, client = session_client
    login(token, client)
    for bearer in ["wrong", token]:
        assert client.get("/api/tasks/options", headers={"Authorization": "Bearer " + bearer}).status_code == 401
    native.execution_access = False
    assert client.get("/api/executions/execution-123").status_code == 403
    assert client.get("/api/executions/execution-123/logs").status_code == 403
    assert client.post("/api/executions/execution-123/cancel", headers={"Origin": "http://testserver"}).status_code == 403
    native.task = {**native.task, "repository": "unauthorized"}
    assert client.get("/api/tasks/nt_123").status_code == 403


def test_invalid_expired_and_logged_out_sessions_cannot_access_native_api(session_client):
    path, token, _, client = session_client
    product = ProductConfiguration(path)
    try:
        expired = product.cipher.encrypt_at_time(json.dumps({"purpose": "configuration-admin", "admin_digest": hashlib.sha256(token.encode()).hexdigest()}).encode(), int(time.time()) - 7200).decode()
    finally:
        product.close()
    for cookie in ["invalid", expired]:
        client.cookies.clear()
        client.cookies.set(COOKIE, cookie)
        assert client.get("/api/tasks/options").status_code == 401
    client.cookies.clear()
    login(token, client)
    assert client.post("/api/admin/logout", headers={"Origin": "http://testserver"}).status_code == 200
    assert client.get("/api/tasks/options").status_code == 401


def test_login_return_path_is_local_and_allowlisted(session_client):
    *_, client = session_client
    assert 'location.href="/runs"' in client.get("/admin/login?next=/runs").text
    assert 'location.href="/setup"' in client.get("/admin/login?next=https://attacker.invalid").text
