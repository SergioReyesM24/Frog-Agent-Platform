import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from app.domain import RunIdentity
from app.runner import main
from app.runtime.agent_runner import DockerAgentRunnerRequest, DockerRunnerContext
from app.runtime.docker_runner import create_docker_agent_runner
from app.runtime.input import download_runtime_input, stage_runtime_input, token_digest
from app.storage.persistence import RunStore
from app.web.server import create_app

from . import test_runner_protocol

execution_context = test_runner_protocol.execution_context


@pytest.fixture
def staged_input(tmp_path, execution_context):
    item, spec, _ = execution_context
    spec = spec.model_copy(update={"agent_provider": {"implementer": "codex_cli"}})
    request = DockerAgentRunnerRequest(execution=spec, docker=DockerRunnerContext(
        configuration={"database_path": "/tmp/state.db"}, credential_environment=[],
        git_author_name="Frog", git_author_email="frog@example.test", credential_source="none",
    ))
    with_store = RunStore(tmp_path / "runtime.db")
    with_store.create_task_execution(spec.execution_id,
        RunIdentity(item.source, item.connection_id, item.external_id), 1, spec.base_commit_sha,
        spec.model_dump(mode="json"))
    token, checkpoint_token = stage_runtime_input(with_store, request)
    yield with_store, request, token, checkpoint_token
    with_store.close()


def test_spec_download_is_scoped_to_token_execution_and_active_lifecycle(staged_input):
    store, request, token, _ = staged_input
    url = f"/runtime/executions/{request.execution.execution_id}/spec"
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(create_app(store=store)) as client:
        for auth in ({}, {"Authorization": "Bearer wrong"}):
            assert client.get(url, headers=auth).status_code == 404
        assert client.get("/runtime/executions/other/spec", headers=headers).status_code == 404
        for state in ("QUEUED", "RUNNING"):
            if state == "RUNNING":
                store.update_task_execution(request.execution.execution_id, state)
            response = client.get(url, headers=headers)
            assert response.json() == request.model_dump(mode="json")
            assert response.headers["cache-control"] == "no-store"
        store.finish_task_execution(request.execution.execution_id, "SUCCESS")
        assert client.get(url, headers=headers).status_code == 404


def test_expired_token_is_rejected_and_only_hash_is_stored(staged_input):
    store, request, token, checkpoint_token = staged_input
    path = store._engine.url.database
    with sqlite3.connect(path) as connection:
        row = connection.execute("SELECT token_digest, payload FROM runtime_inputs").fetchone()
        assert row[0] == token_digest(token)
        assert token not in row[1]
        capability = connection.execute(
            "SELECT token_digest FROM runtime_checkpoint_capabilities WHERE execution_id = ?",
            (request.execution.execution_id,),
        ).fetchone()
        assert capability[0] == token_digest(checkpoint_token)
        assert checkpoint_token not in str(capability)
        connection.execute("UPDATE runtime_inputs SET expires_at = ?", (
            (datetime.now(UTC) - timedelta(seconds=1)).isoformat(),))
    assert store.runtime_input_for_token(request.execution.execution_id, token_digest(token)) is None


def test_staged_input_survives_store_restart_and_is_removed_after_cleanup(staged_input):
    store, request, token, _ = staged_input
    path = store._engine.url.database
    with closing(RunStore(path)) as reopened:
        assert reopened.runtime_input_for_token(request.execution.execution_id, token_digest(token)) == request.model_dump(mode="json")
        reopened.update_task_execution(request.execution.execution_id, "RUNNING")
        reopened.finish_task_execution(request.execution.execution_id, "FAILED")
        reopened.mark_runtime_cleaned(request.execution.execution_id)
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM runtime_inputs").fetchone()[0] == 0
        assert connection.execute(
            "SELECT COUNT(*) FROM runtime_checkpoint_capabilities"
        ).fetchone()[0] == 0


def test_download_retries_unavailable_server_without_transmitting_large_input(staged_input):
    _, request, token, _ = staged_input
    calls = []
    def api(http_request):
        calls.append(http_request)
        assert http_request.headers["Authorization"] == f"Bearer {token}"
        assert not http_request.content
        if len(calls) == 1:
            return httpx.Response(503)
        return httpx.Response(200, json=request.model_dump(mode="json"))
    with patch("app.runtime.input.time.sleep"):
        downloaded = download_runtime_input("https://frog.test", request.execution.execution_id, token,
                                             transport=httpx.MockTransport(api))
    assert downloaded == request
    assert len(calls) == 2


@pytest.mark.parametrize("status", [301, 401, 403, 404])
def test_download_never_redirects_or_retries_denied_access(staged_input, status):
    _, request, token, _ = staged_input
    calls = []
    def api(http_request):
        calls.append(http_request)
        return httpx.Response(status, headers={"Location": "https://another.test"})
    with pytest.raises(RuntimeError, match=f"HTTP {status}"):
        download_runtime_input("https://frog.test", request.execution.execution_id, token,
                               transport=httpx.MockTransport(api))
    assert len(calls) == 1


def test_download_rejects_spec_for_another_execution(staged_input):
    _, request, token, _ = staged_input
    with pytest.raises(ValueError, match="another execution"):
        download_runtime_input("https://frog.test", "other", token,
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json=request.model_dump(mode="json"))))


def test_worker_consumes_bootstrap_token_before_running_agents(staged_input, monkeypatch, tmp_path):
    _, request, token, checkpoint_token = staged_input
    monkeypatch.setenv("FROG_RUNTIME_TOKEN", token)
    monkeypatch.setenv("FROG_CHECKPOINT_TOKEN", checkpoint_token)
    def execute(*args, **kwargs):
        import os
        assert "FROG_RUNTIME_TOKEN" not in os.environ
        assert "FROG_CHECKPOINT_TOKEN" not in os.environ
        assert kwargs["checkpoint_token"] == checkpoint_token
        return True
    with patch("app.runtime.input.download_runtime_input", return_value=request) as download, \
         patch("app.runner._prepare_cli_home_directories"), patch("app.runner.execute_input", side_effect=execute):
        assert main(["--execution-id", request.execution.execution_id, "--control-plane-url", "https://frog.test",
                     "--event-token", "events", "--cancel-file", str(tmp_path / "cancel")]) == 0
    download.assert_called_once_with("https://frog.test", request.execution.execution_id, token)


def test_legacy_metadata_is_migrated_without_loading_old_machine_paths(staged_input):
    store, request, _, _ = staged_input
    execution_id = request.execution.execution_id
    store.update_task_execution_runtime(execution_id, "docker")
    path = store._engine.url.database
    with sqlite3.connect(path) as connection:
        connection.execute("UPDATE task_executions SET runtime_metadata = ? WHERE execution_id = ?", (
            json.dumps({"event_token": "events", "local_context": {"config_path": r"C:\old-machine\config.json"}}), execution_id))
    with closing(RunStore(path)) as reopened:
        assert reopened.get_task_execution(execution_id)["runtime_metadata"] == {"event_token": "events"}
        with pytest.raises(ValueError, match="local runner context"):
            reopened.attach_task_runtime(execution_id, "docker", "container", {"local_context": {}})


@pytest.mark.parametrize("url", ["file:///tmp/spec", "https://user:secret@frog.test", "https://frog.test?token=secret", "https://frog.test/#fragment"])
def test_control_plane_url_rejects_credentials_and_non_http_transports(tmp_path, url):
    with pytest.raises(ValueError, match="control_plane_url"):
        create_docker_agent_runner({"agent_runner": {"backend": "docker", "control_plane_url": url}}, tmp_path)


def test_explicit_runtime_url_takes_precedence_over_default_server_port(tmp_path):
    configured = "https://frog.internal/runtime-gateway"
    runner = create_docker_agent_runner({"agent_runner": {"backend": "docker", "control_plane_url": configured}},
                                        tmp_path, control_plane_url="http://host.docker.internal:8888")
    assert runner._settings.control_plane_url == configured
