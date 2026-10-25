import asyncio
import base64
import gzip
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

import app.agents.conversations as conversations_module
from app.agents.checkpoints import ProviderCheckpoint
from app.agents.codex_sessions import capture_codex_session, restore_codex_session
from app.agents.conversations import AgentConversations, ConversationUnavailable
from app.runtime.agent_runner import ConversationContinuation
from app.runtime.events import RunnerEvent
from app.runtime.task_input import RemoteTaskInput, RemoteTaskSettings
from app.storage.persistence import RunStore, TaskExecutionAttemptConflict
from app.web.server import create_app

from . import test_runner_protocol

execution_context = test_runner_protocol.execution_context
prepare_store = test_runner_protocol.prepare_store


@pytest.fixture
def ready_session(tmp_path, execution_context, monkeypatch):
    monkeypatch.setattr("app.agents.codex_sessions.codex_runtime_version", lambda: "0.162.1")
    item, spec, local = execution_context
    spec = spec.model_copy(
        update={
            "agent_provider": {"implementer": "codex_cli"},
            "branch_name": "agent/TASK-1",
            "runner_image": "frog/backend-runner:initial",
        }
    )
    configuration = {
        "agents": {"implementer": {"backend": "codex_cli"}},
        "agent_runner": {"backend": "docker"},
        "repositories": {"backend": {"runner_image": "frog/backend-runner:initial"}},
    }
    monkeypatch.setenv("OPENAI_API_KEY", "test-provider-key")
    host, _ = prepare_store(tmp_path / "host.db", item, spec)
    worker, item_id = prepare_store(tmp_path / "worker.db", item, spec)
    host.update_task_execution_runtime(spec.execution_id, "docker", "container-a")
    session_id = host.ensure_agent_conversation(spec.execution_id)
    policy = RemoteTaskInput(
        configuration, RemoteTaskSettings(), {"OPENAI_API_KEY": "test-provider-key"}
    ).prepare(spec, local)
    host.save_conversation_runtime_policy(
        spec.execution_id, policy.docker.model_dump(mode="json")
    )
    run = worker.start_workflow(item_id, "change", execution_id=spec.execution_id)
    step = worker.start_step(run, "implement", "agent")
    sid = str(uuid4())
    worker.record_agent_run(
        step,
        "codex_cli",
        "implementer",
        "initial prompt",
        "I implemented it",
        {},
        0,
        "2026-10-20T00:00:00Z",
        "2026-10-20T00:01:00Z",
        session_id=sid,
    )
    worker.finish_step(step, "SUCCESS", 0, "I implemented it")
    worker.finish_workflow(run, "SUCCESS")
    raw = (
        json.dumps({"type": "session_meta", "payload": {"id": sid}}).encode()
        + b"\nopaque provider transcript\n"
    )
    checkpoint = ProviderCheckpoint.pack(sid, raw, host.checkpoint_max_bytes, provider_version="0.162.1")
    history = worker.export_execution_history(spec.execution_id)
    host.apply_runner_event(
        RunnerEvent(
            execution_id=spec.execution_id,
            sequence=1,
            type="execution_history",
            payload=history,
        ).model_dump()
    )
    host.save_session_checkpoint(spec.execution_id, checkpoint.model_dump(mode="json"))
    host.apply_runner_event(
        RunnerEvent(
            execution_id=spec.execution_id,
            sequence=2,
            type="registry",
            payload={
                "operation": "update",
                "fields": {
                    "branch": "agent/TASK-1",
                    "commit_sha": "b" * 40,
                    "push_status": "SUCCESS",
                },
            },
        ).model_dump()
    )
    host.finish_task_execution(spec.execution_id, "SUCCESS")
    host.finalize_conversation_turn(spec.execution_id)
    host.mark_runtime_cleaned(spec.execution_id)
    service = AgentConversations(host, None, configuration, local.config_path)
    service._execute = Mock()
    yield host, service, session_id, spec, checkpoint
    worker.close()
    host.close()


def test_session_history_checkpoint_and_messages_survive_reopen(ready_session):
    store, service, sid, spec, checkpoint = ready_session
    view = service.snapshot(sid)
    assert view["resume_available"]
    assert view["provider_session_id"] == checkpoint.provider_session_id
    assert [message["role"] for message in view["messages"]] == ["user", "assistant"]
    assert view["messages"][1]["content"] == "I implemented it"
    assert "data" not in json.dumps(view)
    saved = store.get_session_checkpoint(spec.execution_id)
    assert ProviderCheckpoint.model_validate(saved).unpack(
        store.checkpoint_max_bytes
    ) == checkpoint.unpack(store.checkpoint_max_bytes)
    policy = store.get_agent_conversation(sid)["runtime_policy"]
    assert not {"workspace_root", "repository_path", "config_root"} & policy.keys()
    reopened = RunStore(store._engine.url)
    assert reopened.get_session_checkpoint(spec.execution_id) == saved
    assert reopened.conversation_for_execution(spec.execution_id) == sid
    reopened.close()


def test_new_turn_same_session_atomic_claim_and_portable_spec(ready_session):
    store, service, sid, original, _ = ready_session
    service.configuration["repositories"]["backend"][
        "runner_image"
    ] = "frog/backend-runner:updated"

    async def submit():
        result = await service.submit(sid, "Handle NaN")
        await asyncio.gather(*service._tasks)
        return result

    result = asyncio.run(submit())
    assert result["execution_id"] != original.execution_id
    execution = store.get_task_execution(result["execution_id"])
    assert execution["spec"]["runner_image"] == "frog/backend-runner:initial"
    assert execution["spec"]["base_commit_sha"] == original.base_commit_sha
    assert execution["spec"]["start_commit_sha"] == "b" * 40
    assert execution["spec"]["expected_remote_head_sha"] == "b" * 40
    assert execution["spec"]["branch_name"] == "agent/TASK-1"
    assert store.conversation_for_execution(result["execution_id"]) == sid
    assert service.snapshot(sid)["resume_unavailable_reason"] == "execution_active"
    assert service.snapshot(sid)["messages"][-1]["content"] == "Handle NaN"
    assert "checkpoint" not in execution["spec"]
    assert str(service.config_path.parent) not in json.dumps(execution["spec"])
    with pytest.raises(ValueError, match="execution_active"):
        asyncio.run(service.submit(sid, "Second concurrent message"))


@pytest.mark.parametrize(
    "runner",
    [object(), SimpleNamespace(validate=None)],
    ids=["missing", "non_callable"],
)
def test_submit_rejects_runner_without_callable_validation(
    ready_session, monkeypatch, runner
):
    store, service, sid, original, _ = ready_session
    monkeypatch.setattr(
        conversations_module, "create_agent_runner", lambda *args, **kwargs: runner
    )

    with pytest.raises(ConversationUnavailable) as error:
        asyncio.run(service.submit(sid, "Continue"))

    assert str(error.value) == "runtime_validation_unavailable"
    assert error.value.status_code == 409
    assert error.value.__cause__ is None
    session = store.get_agent_conversation(sid)
    assert session["active_execution_id"] is None
    assert [execution["execution_id"] for execution in session["executions"]] == [
        original.execution_id
    ]
    assert len(session["messages"]) == 2
    assert service._tasks == set()
    service._execute.assert_not_called()


def test_submit_validates_runner_before_persisting_turn(ready_session, monkeypatch):
    store, service, sid, original, _ = ready_session
    sequence = []
    runner = SimpleNamespace(validate=lambda spec, context: sequence.append("validate"))
    monkeypatch.setattr(
        conversations_module, "create_agent_runner", lambda *args, **kwargs: runner
    )
    create_turn = store.create_conversation_turn

    def record_create_turn(*args, **kwargs):
        sequence.append("persist")
        return create_turn(*args, **kwargs)

    monkeypatch.setattr(store, "create_conversation_turn", record_create_turn)

    async def submit_and_wait():
        result = await service.submit(sid, "Continue")
        await asyncio.gather(*service._tasks)
        return result

    result = asyncio.run(submit_and_wait())

    assert sequence == ["validate", "persist"]
    assert result["execution_id"] != original.execution_id
    service._execute.assert_called_once()


def test_submit_preserves_runner_validation_value_error(ready_session, monkeypatch):
    store, service, sid, original, _ = ready_session
    validation_error = ValueError("runner rejected the execution")

    def reject(spec, context):
        raise validation_error

    runner = SimpleNamespace(validate=reject)
    monkeypatch.setattr(
        conversations_module, "create_agent_runner", lambda *args, **kwargs: runner
    )

    with pytest.raises(ConversationUnavailable) as error:
        asyncio.run(service.submit(sid, "Continue"))

    assert str(error.value) == str(validation_error)
    assert error.value.__cause__ is validation_error
    assert error.value.status_code == 409
    session = store.get_agent_conversation(sid)
    assert session["active_execution_id"] is None
    assert [execution["execution_id"] for execution in session["executions"]] == [
        original.execution_id
    ]
    assert len(session["messages"]) == 2
    assert service._tasks == set()
    service._execute.assert_not_called()


def test_api_rejects_runner_without_validation_before_creating_turn(
    ready_session, monkeypatch
):
    store, service, sid, original, _ = ready_session
    monkeypatch.setattr(
        conversations_module,
        "create_agent_runner",
        lambda *args, **kwargs: object(),
    )

    with TestClient(create_app(store=store, conversations=service)) as client:
        response = client.post(
            f"/api/agent-sessions/{sid}/messages",
            headers={"X-Requested-With": "XMLHttpRequest"},
            json={"message": "Continue"},
        )

    assert response.status_code == 409
    assert response.json()["detail"] == "runtime_validation_unavailable"
    session = store.get_agent_conversation(sid)
    assert session["active_execution_id"] is None
    assert [execution["execution_id"] for execution in session["executions"]] == [
        original.execution_id
    ]
    assert len(session["messages"]) == 2
    assert service._tasks == set()
    service._execute.assert_not_called()


def test_two_database_claimants_cannot_start_two_turns(ready_session):
    store, _, sid, spec, checkpoint = ready_session

    def claim(_):
        candidate = spec.model_copy(
            update={
                "execution_id": str(uuid4()),
                "attempt": 2,
                "continuation": ConversationContinuation(
                    session_id=sid,
                    provider_session_id=checkpoint.provider_session_id,
                    checkpoint_execution_id=spec.execution_id,
                    previous_execution_id=spec.execution_id,
                    agent_role="implementer",
                    message="new message",
                ),
            }
        )
        try:
            store.create_conversation_turn(sid, candidate.model_dump(mode="json"))
            return "claimed"
        except TaskExecutionAttemptConflict:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(claim, range(2))) == ["claimed", "conflict"]
    assert len(store.get_agent_conversation(sid)["executions"]) == 2


def test_api_snapshot_submit_validation_and_capability_secrecy(ready_session):
    store, service, sid, _, _ = ready_session
    with TestClient(create_app(store=store, conversations=service)) as client:
        response = client.get(f"/api/agent-sessions/{sid}")
        assert response.status_code == 200
        assert "runtime_policy" not in response.json()
        assert "checkpoint" not in response.text
        assert client.get("/api/agent-sessions/missing").status_code == 404
        url = f"/api/agent-sessions/{sid}/messages"
        assert client.post(url, json={"message": "hello"}).status_code == 403
        headers = {"X-Requested-With": "XMLHttpRequest"}
        assert (
            client.post(url, headers=headers, json={"message": "  "}).status_code == 422
        )
        assert (
            client.post(
                url, headers=headers, json={"message": "hello", "extra": True}
            ).status_code
            == 422
        )
        assert (
            client.post(
                url,
                headers={**headers, "Origin": "https://evil.invalid"},
                json={"message": "hello"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                url, headers=headers, json={"message": "Handle Infinity"}
            ).status_code
            == 202
        )
        assert (
            client.post(url, headers=headers, json={"message": "duplicate"}).status_code
            == 409
        )


def test_codec_checks_corruption_size_and_decompression_bombs():
    checkpoint = ProviderCheckpoint.pack(str(uuid4()), b"opaque" * 100, 1000)
    with pytest.raises(ValueError, match="limit"):
        checkpoint.unpack(100)
    with pytest.raises(ValueError, match="checksum"):
        checkpoint.model_copy(update={"sha256": "0" * 64}).unpack(1000)
    compressed = gzip.compress(b"x" * 100_000)
    bomb = checkpoint.model_copy(
        update={
            "data": base64.b64encode(compressed).decode(),
            "size": 10,
            "compressed_size": len(compressed),
            "sha256": hashlib.sha256(compressed).hexdigest(),
        }
    )
    with pytest.raises(ValueError, match="declared size"):
        bomb.unpack(1000)


def test_provider_capture_restores_only_one_rollout(tmp_path, monkeypatch):
    monkeypatch.setattr("app.agents.codex_sessions.codex_runtime_version", lambda: "0.162.1")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "home"))
    sid = str(uuid4())
    raw = (
        json.dumps({"type": "session_meta", "payload": {"id": sid}}).encode()
        + b"\nopaque\n"
    )
    checkpoint = ProviderCheckpoint.pack(sid, raw, 10000, provider_version="0.162.1")
    restore_codex_session(checkpoint, 10000, expected_session_id=sid)
    (tmp_path / "home" / "auth.json").write_text("must not be captured")
    captured = capture_codex_session(sid, 10000)
    assert captured.unpack(10000) == raw
    assert b"must not be captured" not in captured.unpack(10000)


def test_provider_configuration_change_is_unavailable(ready_session):
    _, service, sid, _, _ = ready_session
    service.configuration["codex_cli"] = {"provider": "azure"}
    assert (
        service.snapshot(sid)["resume_unavailable_reason"]
        == "provider_configuration_changed"
    )


def test_capture_rejects_credentials_without_mutating_the_rollout(
    tmp_path, monkeypatch
):
    monkeypatch.setattr("app.agents.codex_sessions.codex_runtime_version", lambda: "0.162.1")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("OPENAI_API_KEY", "known-secret-not-for-checkpoints")
    sid = str(uuid4())
    raw = (
        json.dumps({"type": "session_meta", "payload": {"id": sid}}).encode()
        + b"\nknown-secret-not-for-checkpoints\n"
    )
    restore_codex_session(ProviderCheckpoint.pack(sid, raw, 10000, provider_version="0.162.1"), 10000, expected_session_id=sid)
    with pytest.raises(ValueError, match="credential"):
        capture_codex_session(sid, 10000)
    assert next((tmp_path / "home" / "sessions").rglob("*.jsonl")).read_bytes() == raw


def test_cli_activity_is_application_events_not_chat_stdout():
    from app.agents.backend import _CodexStreamOutput

    activity = []
    output = _CodexStreamOutput(None, activity.append)
    output(
        "stdout",
        json.dumps(
            {
                "type": "item.completed",
                "item": {
                    "type": "command_execution",
                    "command": "pytest",
                    "status": "completed",
                    "exit_code": 0,
                    "aggregated_output": "48 passed",
                },
            }
        )
        + "\n",
    )
    output(
        "stdout",
        json.dumps(
            {
                "type": "item.completed",
                "item": {"type": "agent_message", "text": "Done"},
            }
        )
        + "\n",
    )
    assert output.finish("") == "Done"
    assert activity == [
        {
            "type": "command",
            "summary": "pytest",
            "status": "completed",
            "exit_code": 0,
            "output": "48 passed",
        }
    ]


def test_recovery_does_not_reconstruct_checkpoint_from_runner_history(ready_session):
    from app.runtime.agent_runner import (
        AgentExecutionSpec,
        _supervise_execution,
        resume_persisted_execution,
    )
    from app.runtime.task_runtime import ObservationPaused, RuntimeHandle, RuntimeStatus

    store, service, sid, original, checkpoint = ready_session

    async def reserve():
        result = await service.submit(sid, "Continue")
        await asyncio.gather(*service._tasks)
        return result["execution_id"]

    eid = asyncio.run(reserve())
    spec = AgentExecutionSpec.model_validate_json(
        json.dumps(store.get_task_execution(eid)["spec"])
    )
    history = store.export_execution_history(original.execution_id)

    class Runtime:
        runtime_backend = "docker"
        launches = 0
        cleaned = False

        def launch(self, execution, local):
            self.launches += 1
            return self.find(execution)

        def find(self, execution):
            return RuntimeHandle("docker", "container-b", {"event_token": "probe"})

        def status(self, runtime_id):
            return RuntimeStatus("SUCCEEDED", 0)

        def observe(self, handle, on_output, cancel_event=None):
            event = RunnerEvent(
                execution_id=eid, sequence=1, type="execution_history", payload=history
            )
            on_output(
                "stdout",
                "\x1eFROG_AGENT_RUNNER:probe:" + event.model_dump_json() + "\n",
            )
            return self.status(handle.runtime_id)

        def cancel(self, runtime_id):
            raise AssertionError("Recovery must not cancel the existing runtime")

        def cleanup(self, runtime_id):
            assert store.get_session_checkpoint(eid)
            assert store.get_task_execution(eid)["status"] == "SUCCESS"
            current = store.get_agent_conversation(sid)
            assert current["active_execution_id"] is None
            assert current["messages"][-1]["role"] == "assistant"
            self.cleaned = True

    runtime = Runtime()
    with pytest.raises(ObservationPaused):
        _supervise_execution(runtime, spec, None, store)
    assert not runtime.cleaned and runtime.launches == 1
    assert store.get_task_execution(eid)["status"] == "RUNNING"
    assert store.get_session_checkpoint(eid) is None
    # A normal RunnerEvent replay contains no checkpoint and cannot recover one.
    store.save_session_checkpoint(eid, checkpoint.model_dump(mode="json"))
    assert resume_persisted_execution(runtime, spec, store)
    assert runtime.cleaned and runtime.launches == 1
