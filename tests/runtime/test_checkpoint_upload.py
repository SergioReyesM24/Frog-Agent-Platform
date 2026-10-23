import asyncio
import json
import logging
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event
from unittest.mock import Mock, patch
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app.agents.checkpoints import ProviderCheckpoint
from app.domain import RunIdentity
from app.runtime.agent_runner import (
    DockerRunnerContext,
    _CheckpointDeliveryCancellation,
)
from app.runtime.events import RunnerEventEmitter
from app.runtime.input import token_digest, upload_runtime_checkpoint
from app.web.server import create_app

from . import test_conversation_hardening, test_conversations, test_runner_protocol

hardened_session = test_conversation_hardening.hardened_session
ready_session = test_conversations.ready_session
execution_context = test_runner_protocol.execution_context


@pytest.fixture
def checkpoint_upload(hardened_session):
    store, service, session_id, _, original_checkpoint = hardened_session

    async def reserve():
        turn = await service.submit(session_id, "Continue securely")
        await asyncio.gather(*service._tasks)
        return turn["execution_id"]

    execution_id = asyncio.run(reserve())
    store.get_task_execution(execution_id)
    bootstrap_token = secrets.token_urlsafe(32)
    checkpoint_token = secrets.token_urlsafe(32)
    expires = (datetime.now(UTC) + timedelta(minutes=15)).isoformat()
    store.stage_runtime_input(
        execution_id,
        {"docker": {}, "checkpoint": original_checkpoint.model_dump(mode="json")},
        token_digest(bootstrap_token),
        expires,
        token_digest(checkpoint_token),
    )
    store.attach_task_runtime(
        execution_id, "docker", "container-upload", {"event_token": "events"}
    )
    raw = (
        json.dumps({"type": "session_meta", "payload": {"id": original_checkpoint.provider_session_id}}).encode()
        + b"\nnew checkpoint transcript\n"
    )
    checkpoint = ProviderCheckpoint.pack(
        original_checkpoint.provider_session_id,
        raw,
        store.checkpoint_max_bytes,
        provider_version="0.162.1",
    )
    yield store, service, session_id, execution_id, checkpoint_token, checkpoint


def _headers(token):
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def _put(client, execution_id, token, checkpoint, revision=1):
    return client.put(
        f"/runtime/executions/{execution_id}/checkpoint",
        headers=_headers(token),
        json={"revision": revision, "checkpoint": checkpoint.model_dump(mode="json")},
    )


def test_checkpoint_upload_is_execution_scoped_and_acknowledged_after_commit(checkpoint_upload):
    store, service, session_id, execution_id, token, checkpoint = checkpoint_upload
    app = create_app(store=store, conversations=service)
    with TestClient(app) as client:
        response = _put(client, execution_id, token, checkpoint)
        assert response.status_code == 204
        assert response.content == b""
        saved = store.get_session_checkpoint(execution_id)
        assert saved is not None
        assert ProviderCheckpoint.model_validate(saved).unpack(store.checkpoint_max_bytes) == checkpoint.unpack(store.checkpoint_max_bytes)
        public = client.get(f"/api/agent-sessions/{session_id}")
        assert public.status_code == 200
        assert checkpoint.data not in public.text
        assert client.put(
            f"/api/runtime/executions/{execution_id}/checkpoint",
            headers=_headers(token),
            json={"revision": 1, "checkpoint": checkpoint.model_dump(mode="json")},
        ).status_code == 404


def test_checkpoint_upload_rejects_invalid_or_cross_execution_capability(checkpoint_upload):
    store, _, _, execution_id, token, checkpoint = checkpoint_upload
    with TestClient(create_app(store=store)) as client:
        assert _put(client, execution_id, "wrong-token", checkpoint).status_code == 404
        assert _put(client, "another-execution", token, checkpoint).status_code == 404
        assert client.put(
            f"/runtime/executions/{execution_id}/checkpoint",
            headers=_headers(token),
            json={"revision": 1, "checkpoint": {**checkpoint.model_dump(), "format": "unknown"}},
        ).status_code == 422


@pytest.mark.parametrize("revision", [True, "1", None])
def test_checkpoint_upload_rejects_non_integer_revision_without_mutation(
    checkpoint_upload, revision
):
    store, _, _, execution_id, token, checkpoint = checkpoint_upload
    with TestClient(create_app(store=store)) as client:
        assert _put(client, execution_id, token, checkpoint).status_code == 204
        saved_before = store.get_session_checkpoint(execution_id)

        response = _put(client, execution_id, token, checkpoint, revision=revision)

    assert response.status_code == 422
    assert store.get_session_checkpoint(execution_id) == saved_before


def test_checkpoint_upload_rejects_session_version_checksum_and_oversize(checkpoint_upload):
    store, _, _, execution_id, token, checkpoint = checkpoint_upload
    other_session = str(uuid4())
    wrong_session = ProviderCheckpoint.pack(
        other_session,
        json.dumps({"type": "session_meta", "payload": {"id": other_session}}).encode(),
        store.checkpoint_max_bytes,
        provider_version="0.162.1",
    )
    wrong_version = ProviderCheckpoint.pack(
        checkpoint.provider_session_id,
        json.dumps({"type": "session_meta", "payload": {"id": checkpoint.provider_session_id}}).encode(),
        store.checkpoint_max_bytes,
        provider_version="0.162.2",
    )
    bad_checksum = checkpoint.model_copy(update={"sha256": "0" * 64})
    with TestClient(create_app(store=store)) as client:
        assert _put(client, execution_id, token, wrong_session).status_code == 422
        assert _put(client, execution_id, token, wrong_version).status_code == 422
        assert _put(client, execution_id, token, bad_checksum).status_code == 422
        too_large = client.put(
            f"/runtime/executions/{execution_id}/checkpoint",
            headers={**_headers(token), "Content-Length": str(store.checkpoint_max_bytes * 2)},
            content=b"{}",
        )
        assert too_large.status_code == 413
    assert store.get_session_checkpoint(execution_id) is None


def test_checkpoint_upload_idempotency_and_revision_conflicts(checkpoint_upload):
    store, _, _, execution_id, token, checkpoint = checkpoint_upload
    different = ProviderCheckpoint.pack(
        checkpoint.provider_session_id,
        json.dumps({"type": "session_meta", "payload": {"id": checkpoint.provider_session_id}}).encode()
        + b"\nsecond snapshot\n",
        store.checkpoint_max_bytes,
        provider_version="0.162.1",
    )
    with TestClient(create_app(store=store)) as client:
        assert _put(client, execution_id, token, checkpoint).status_code == 204
        assert _put(client, execution_id, token, checkpoint).status_code == 204
        assert _put(client, execution_id, token, different).status_code == 409
        # A later agent_finished event in the same active execution may advance
        # its snapshot. The revision makes an old retry unable to overwrite it.
        assert _put(client, execution_id, token, different, revision=2).status_code == 204
        assert _put(client, execution_id, token, checkpoint).status_code == 409
    saved = store.get_session_checkpoint(execution_id)
    assert saved is not None and saved["sha256"] == different.sha256


def test_concurrent_different_checkpoint_payloads_have_one_winner(checkpoint_upload):
    store, _, _, execution_id, token, checkpoint = checkpoint_upload
    different = ProviderCheckpoint.pack(
        checkpoint.provider_session_id,
        json.dumps({"type": "session_meta", "payload": {"id": checkpoint.provider_session_id}}).encode()
        + b"\nconcurrent snapshot\n",
        store.checkpoint_max_bytes,
        provider_version="0.162.1",
    )
    app = create_app(store=store)

    def upload(value):
        with TestClient(app) as client:
            return _put(client, execution_id, token, value).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(upload, [checkpoint, different]))
    assert sorted(statuses) == [204, 409]
    assert store.get_session_checkpoint(execution_id) is not None


def test_commit_before_lost_ack_is_recovered_by_identical_retry(checkpoint_upload, monkeypatch, caplog):
    store, _, _, execution_id, token, checkpoint = checkpoint_upload
    app = create_app(store=store)
    calls = 0

    def lose_first_ack(request):
        nonlocal calls
        calls += 1
        with TestClient(app) as client:
            response = client.put(
                request.url.path,
                headers={"Authorization": request.headers["Authorization"], "Content-Type": "application/json"},
                content=request.content,
            )
        if calls == 1:
            assert store.get_session_checkpoint(execution_id) is not None
            raise httpx.ReadError("simulated lost ACK")
        return httpx.Response(response.status_code)

    monkeypatch.setattr("app.runtime.input.time.sleep", lambda _: None)
    caplog.set_level(logging.INFO, logger="app.runtime.input")
    upload_runtime_checkpoint(
        "http://frog.test",
        execution_id,
        token,
        1,
        checkpoint.model_dump(mode="json"),
        transport=httpx.MockTransport(lose_first_ack),
    )
    assert calls == 2
    assert store.get_session_checkpoint(execution_id) is not None
    assert "acknowledged" in caplog.text
    assert checkpoint.data not in caplog.text
    assert token not in caplog.text


def test_database_failure_never_returns_success_ack(checkpoint_upload, monkeypatch):
    store, _, _, execution_id, token, checkpoint = checkpoint_upload
    monkeypatch.setattr(
        store,
        "save_runtime_checkpoint",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("database unavailable")),
    )
    with TestClient(create_app(store=store)) as client:
        response = _put(client, execution_id, token, checkpoint)
    assert response.status_code == 503
    assert checkpoint.data not in response.text
    assert store.get_session_checkpoint(execution_id) is None


def test_runner_history_emitter_rejects_checkpoint_payload(capsys):
    emitter = RunnerEventEmitter("event-token", "execution-1")
    with pytest.raises(ValueError, match="runtime upload channel"):
        emitter.emit_history({"runs": [], "events": [], "session_checkpoint": {"data": "secret"}})
    emitter.emit_history({"runs": [], "events": []})
    assert "session_checkpoint" not in capsys.readouterr().out


def test_runtime_cancellation_waits_for_checkpoint_ack():
    requested = Event()
    cancellation = _CheckpointDeliveryCancellation(requested)
    assert not cancellation.is_set()
    requested.set()
    assert cancellation.is_set()
    cancellation.begin_delivery()
    assert not cancellation.is_set()
    cancellation.acknowledge_delivery()
    assert cancellation.is_set()


def test_execution_timeout_excludes_checkpoint_delivery_then_resumes(
    tmp_path, execution_context, monkeypatch
):
    from app.runner import execute_input

    item, original, _ = execution_context
    execution = original.model_copy(
        update={"agent_provider": {"implementer": "codex_cli"}}
    )
    context = DockerRunnerContext(
        control_plane_url="http://control-plane.invalid",
        configuration={"database_path": str(tmp_path / "worker.db")},
        credential_environment=[],
        git_author_name="Test Runner",
        git_author_email="runner@example.invalid",
        credential_source="none",
    )
    emitter = Mock()
    cancellation_events = []
    during_upload = []

    checkpoint = {
        "provider_session_id": "provider-session",
        "provider_version": "0.162.1",
        "format": "codex-rollout-v1",
        "size": 32,
        "compressed_size": 24,
        "sha256": "a" * 64,
        "data": "H4sI",
    }

    def upload(*_args, **_kwargs):
        time.sleep(2.2)
        during_upload.append(cancellation_events[0].is_set())

    def execute(_execution, _local, registry, store, *_args):
        identity = RunIdentity(item.source, item.connection_id, item.external_id)
        cancellation_events.append(registry.cancellation_event(identity))
        item_id = store.save_work_item(item)
        run_id = store.start_workflow(
            item_id, "change", execution_id=execution.execution_id
        )
        step_id = store.start_step(run_id, "implement", "agent")
        store.record_agent_run(
            step_id,
            "codex_cli",
            "implementer",
            "prompt",
            "answer",
            None,
            0,
            "2026-10-20T00:00:00Z",
            "2026-10-20T00:00:01Z",
            "provider-session",
        )
        store.record_event(
            item_id,
            "agent_finished",
            {"run_id": run_id, "step_run_id": step_id},
        )
        time.sleep(2.0)
        return True

    monkeypatch.setattr("app.runner._checkpoint_conversation", lambda *_: checkpoint)
    monkeypatch.setattr("app.runtime.input.upload_runtime_checkpoint", upload)
    with patch("app.runner._run_container_task", side_effect=execute):
        assert execute_input(
            execution,
            context,
            emitter,
            tmp_path / "cancel",
            control_plane_url=context.control_plane_url,
            checkpoint_token="checkpoint-capability",
            execution_timeout_seconds=2.0,
        )

    assert during_upload == [False]
    assert cancellation_events[0].is_set()
