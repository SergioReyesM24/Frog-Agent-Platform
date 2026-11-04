"""Durability, retention and negative preflight on both supported SQL engines."""

import asyncio
import json
import os
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event, insert, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

from app.agents.checkpoints import ProviderCheckpoint
from app.agents.codex_sessions import (
    restore_codex_session,
    validate_codex_compatibility,
)
from app.agents.conversations import ConversationUnavailable
from app.runtime.agent_runner import ConversationContinuation
from app.storage import persistence as sql
from app.web.conversations import conversation_router

from . import test_conversations as fixtures
from . import test_runner_protocol

ready_session = fixtures.ready_session
execution_context = test_runner_protocol.execution_context


@pytest.fixture(params=["sqlite", "postgresql"])
def hardened_session(request, monkeypatch):
    engine = None
    if request.param == "postgresql":
        url = os.environ.get("STORAGE_TEST_DATABASE_URL")
        if not url:
            pytest.skip(
                "Set STORAGE_TEST_DATABASE_URL for real PostgreSQL hardening coverage"
            )
        engine = create_engine(url)
        schema = "conversations_" + uuid4().hex
        with engine.begin() as connection:
            connection.exec_driver_sql("CREATE SCHEMA " + schema)
        scoped_url = make_url(url).update_query_dict(
            {"options": "-csearch_path=" + schema}
        )
        prepare = fixtures.prepare_store

        def prepare_store(path, *args, **kwargs):
            return prepare(
                scoped_url if path.name == "host.db" else path, *args, **kwargs
            )

        monkeypatch.setattr(fixtures, "prepare_store", prepare_store)
    try:
        yield request.getfixturevalue("ready_session")
    finally:
        if engine is not None:
            with engine.begin() as connection:
                connection.exec_driver_sql("DROP SCHEMA " + schema + " CASCADE")
            engine.dispose()


def next_turn(state, *, cleanup=True):
    store, _, sid, original, checkpoint = state
    session = store.get_agent_conversation(sid)
    previous = session["executions"][-1]
    eid = str(uuid4())
    spec = original.model_copy(
        update={
            "execution_id": eid,
            "attempt": previous["attempt"] + 1,
            "continuation": ConversationContinuation(
                session_id=sid,
                provider_session_id=checkpoint.provider_session_id,
                checkpoint_execution_id=session["checkpoint_execution_id"],
                previous_execution_id=previous["execution_id"],
                agent_role="implementer",
                message="Continue",
            ),
        }
    )
    store.create_conversation_turn(sid, spec.model_dump(mode="json"))
    store.update_task_execution_runtime(eid, "docker", "container-" + eid)
    with store._engine.begin() as connection:
        store._save_session_checkpoint(connection, eid, checkpoint.model_dump())
        connection.execute(
            update(sql._task_executions)
            .where(sql._task_executions.c.execution_id == eid)
            .values(
                publication_status="PUSHED",
                result_commit_sha="b" * 40,
                result_branch="agent/TASK-1",
            )
        )
    store.finish_task_execution(eid, "SUCCESS")
    store.finalize_conversation_turn(eid)
    if cleanup:
        store.mark_runtime_cleaned(eid)
    return eid


@pytest.mark.parametrize("retention", [0, 1, 2])
def test_retention_current_and_previous_idempotent(hardened_session, retention):
    store, _, sid, original, _ = hardened_session
    store.checkpoint_retention_count = retention
    ids = [original.execution_id] + [next_turn(hardened_session) for _ in range(4)]
    assert store.conversation_checkpoint_usage(sid)["count"] == retention + 1
    assert store.conversation_checkpoint_usage(sid)["compressed_bytes"] > 0
    assert store.get_agent_conversation(sid)["checkpoint_execution_id"] == ids[-1]
    assert all(store.get_session_checkpoint(eid) for eid in ids[-retention - 1 :])
    assert store.prune_conversation_checkpoints(sid) == 0
    assert store.prune_conversation_checkpoints(sid) == 0


def test_runtime_pending_cleanup_protects_input_then_releases(hardened_session):
    store, _, sid, original, _ = hardened_session
    store.checkpoint_retention_count = 0
    eid = next_turn(hardened_session, cleanup=False)
    assert store.prune_conversation_checkpoints(sid) == 0
    assert store.get_session_checkpoint(original.execution_id)
    assert store.conversation_checkpoint_usage(sid)["count"] == 2
    store.mark_runtime_cleaned(eid)
    assert store.get_session_checkpoint(original.execution_id) is None
    assert store.get_session_checkpoint(eid)


@pytest.mark.parametrize("damage", ["missing", "corrupt"])
def test_gc_without_valid_current_preserves_older_state(hardened_session, damage):
    store, _, sid, original, _ = hardened_session
    eid = next_turn(hardened_session)
    store.checkpoint_retention_count = 0
    with store._engine.begin() as connection:
        if damage == "missing":
            connection.execute(
                sql.delete(sql._session_checkpoints).where(
                    sql._session_checkpoints.c.execution_id == eid
                )
            )
        else:
            connection.execute(
                update(sql._session_checkpoints)
                .where(sql._session_checkpoints.c.execution_id == eid)
                .values(payload=b"corrupt")
            )
    assert store.prune_conversation_checkpoints(sid) == 0
    assert store.get_session_checkpoint(original.execution_id)


def test_failed_new_checkpoint_never_prunes_old(hardened_session):
    store, _, sid, original, checkpoint = hardened_session
    store.checkpoint_retention_count = 0

    def fail_checkpoint(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT INTO agent_session_checkpoints"):
            raise RuntimeError("injected database outage")

    event.listen(store._engine, "before_cursor_execute", fail_checkpoint)
    try:
        with pytest.raises(RuntimeError, match="outage"):
            next_turn(hardened_session)
    finally:
        event.remove(store._engine, "before_cursor_execute", fail_checkpoint)
    assert (
        store.get_session_checkpoint(original.execution_id) == checkpoint.model_dump()
    )
    assert (
        store.get_agent_conversation(sid)["checkpoint_execution_id"]
        == original.execution_id
    )
    assert store.get_agent_conversation(sid)["active_execution_id"]
    assert store.prune_conversation_checkpoints(sid) == 0
    active = store.get_agent_conversation(sid)["active_execution_id"]
    with pytest.raises(ValueError, match="durably persisted"):
        store.finish_task_execution(
            active, "FAILED", "checkpoint persistence unavailable"
        )
    assert store.get_task_execution(active)["status"] == "QUEUED"


@pytest.mark.parametrize(
    "failure_table", ["agent_conversation_turns", "agent_conversation_messages"]
)
def test_claim_transaction_rolls_back_all_references(hardened_session, failure_table):
    store, _, sid, original, _ = hardened_session

    def fail(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT INTO " + failure_table):
            raise RuntimeError("injected transaction failure")

    event.listen(store._engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(RuntimeError, match="transaction"):
            next_turn(hardened_session)
    finally:
        event.remove(store._engine, "before_cursor_execute", fail)
    session = store.get_agent_conversation(sid)
    assert session["active_execution_id"] is None
    assert session["last_execution_id"] == original.execution_id
    assert len(session["messages"]) == 2
    assert len(session["executions"]) == 1


@pytest.mark.parametrize(
    "damage",
    [
        "checksum",
        "identity",
        "header",
        "version_missing",
        "version_changed",
        "missing",
        "metadata_shape",
    ],
)
def test_unavailable_preflight_does_not_create_execution(hardened_session, damage):
    store, service, sid, spec, checkpoint = hardened_session
    reason = "checkpoint_invalid"
    with store._engine.begin() as connection:
        value = checkpoint.model_dump(exclude={"data"})
        if damage == "checksum":
            value["sha256"] = "0" * 64
        elif damage == "identity":
            value["provider_session_id"] = str(uuid4())
        elif damage == "header":
            bad = ProviderCheckpoint.pack(
                checkpoint.provider_session_id,
                b'{"type":"session_meta","payload":{"id":"other"}}',
                10000,
                provider_version="0.162.1",
            )
            import base64

            connection.execute(
                update(sql._session_checkpoints).values(
                    payload=base64.b64decode(bad.data)
                )
            )
            value = bad.model_dump(exclude={"data"})
        elif damage == "version_missing":
            value.pop("provider_version")
            reason = "provider_version_incompatible"
        elif damage == "version_changed":
            service.configuration["agent_sessions"] = {
                "provider_versions": {"codex_cli": "999.0.0"}
            }
            reason = "provider_version_incompatible"
        elif damage == "metadata_shape":
            connection.execute(
                update(sql._session_checkpoints).values(metadata=["invalid"])
            )
        else:
            connection.execute(sql.delete(sql._session_checkpoints))
            reason = "checkpoint_missing"
        if damage not in {"missing", "metadata_shape"}:
            connection.execute(update(sql._session_checkpoints).values(metadata=value))
    assert service.snapshot(sid)["resume_unavailable_reason"] == reason
    with pytest.raises(ConversationUnavailable, match=reason):
        asyncio.run(service.submit(sid, "Continue"))
    assert len(store.get_agent_conversation(sid)["executions"]) == 1
    assert store.get_task_execution(spec.execution_id)["result_commit_sha"] == "b" * 40
    service._execute.assert_not_called()


def test_existing_foreign_keys_reject_orphans(hardened_session):
    store, _, sid, _, _ = hardened_session
    for table, values in [
        (sql._conversation_turns, {"execution_id": "absent", "session_id": sid}),
        (
            sql._session_checkpoints,
            {"execution_id": "absent", "metadata": {}, "payload": b"x"},
        ),
    ]:
        with pytest.raises(IntegrityError), store._engine.begin() as connection:
            connection.execute(insert(table).values(**values))


def test_finalization_outage_keeps_old_current_and_recoverable_turn(hardened_session):
    store, _, sid, original, _ = hardened_session

    def fail(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("UPDATE agent_conversations SET active_execution_id="):
            raise RuntimeError("injected finalization outage")

    event.listen(store._engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(RuntimeError, match="finalization"):
            next_turn(hardened_session)
    finally:
        event.remove(store._engine, "before_cursor_execute", fail)
    session = store.get_agent_conversation(sid)
    assert session["checkpoint_execution_id"] == original.execution_id
    eid = session["active_execution_id"]
    assert eid and store.get_session_checkpoint(eid)
    assert store.get_task_execution(eid)["runtime_cleaned_at"] is None
    store.finalize_conversation_turn(eid)
    store.mark_runtime_cleaned(eid)
    assert store.get_agent_conversation(sid)["active_execution_id"] is None


@pytest.mark.parametrize(
    "change,expected",
    [
        ("active", "execution_active"),
        ("cleanup", "execution_active"),
        ("provider", "provider_not_supported"),
        ("session_id", "session_state_missing"),
        ("unpublished", "git_state_not_published"),
        ("backend", "runtime_configuration_changed"),
        ("local", "local_legacy_resume_only"),
        ("policy", "runtime_input_missing"),
    ],
)
def test_availability_reasons_are_backend_owned(ready_session, change, expected):
    store, service, sid, spec, _ = ready_session
    with store._engine.begin() as connection:
        if change in {"active", "provider", "session_id", "policy"}:
            values = {
                "active": {"active_execution_id": spec.execution_id},
                "provider": {"provider": "claude_code"},
                "session_id": {"provider_session_id": None},
                "policy": {"runtime_policy": None},
            }[change]
            connection.execute(update(sql._agent_conversations).values(**values))
        else:
            values = {
                "cleanup": {"runtime_cleaned_at": None},
                "unpublished": {"publication_status": "FAILED"},
                "backend": {"runtime_backend": "kubernetes"},
                "local": {"runtime_backend": "local"},
            }[change]
            connection.execute(update(sql._task_executions).values(**values))
    if change == "local":
        service.configuration["agent_runner"]["backend"] = "local"
    assert service.snapshot(sid)["resume_unavailable_reason"] == expected


def test_invalid_compressed_stream_is_a_safe_validation_error():
    import base64
    import hashlib

    compressed = b"not gzip"
    checkpoint = ProviderCheckpoint(
        provider_session_id=str(uuid4()),
        size=10,
        compressed_size=len(compressed),
        sha256=hashlib.sha256(compressed).hexdigest(),
        data=base64.b64encode(compressed).decode(),
    )
    with pytest.raises(ValueError, match="invalid compressed stream"):
        checkpoint.unpack(1000)
    assert checkpoint.data not in repr(checkpoint)


def test_strict_version_and_identity_before_restore(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "home"))
    sid = str(uuid4())
    checkpoint = ProviderCheckpoint.pack(
        sid,
        json.dumps({"type": "session_meta", "payload": {"id": sid}}).encode(),
        1000,
        provider_version="0.162.1",
    )
    validate_codex_compatibility(checkpoint, "0.162.1")
    with pytest.raises(ValueError, match="version_incompatible"):
        validate_codex_compatibility(checkpoint, "0.163.0")
    with pytest.raises(ValueError, match="another provider session"):
        restore_codex_session(checkpoint, 1000, expected_session_id=str(uuid4()))
    assert not (tmp_path / "home").exists()


def test_validation_errors_and_repr_do_not_contain_payload():
    payload = "SENSITIVE_TRANSCRIPT_NOT_FOR_LOGS"
    with pytest.raises(ValueError) as error:
        ProviderCheckpoint.model_validate({"data": payload, "version": 100})
    assert payload not in str(error.value)


def test_cli_version_is_measured_and_unknown_output_is_not_logged(monkeypatch):
    from app.agents import codex_sessions

    detect = codex_sessions.codex_runtime_version
    detect.cache_clear()
    process = Mock(return_value=SimpleNamespace(stdout="codex-cli 0.162.1\n"))
    monkeypatch.setattr(codex_sessions.subprocess, "run", process)
    try:
        assert detect() == "0.162.1"
        assert detect() == "0.162.1"
        process.assert_called_once()
        detect.cache_clear()
        process.return_value.stdout = "UNKNOWN_VERSION_SENSITIVE_OUTPUT"
        with pytest.raises(ValueError) as error:
            detect()
        assert "UNKNOWN_VERSION_SENSITIVE_OUTPUT" not in str(error.value)
    finally:
        detect.cache_clear()


def test_sse_heartbeat_does_not_rebuild_history(ready_session, monkeypatch):
    _, service, sid, _, _ = ready_session
    service.snapshot = Mock(wraps=service.snapshot)
    endpoint = next(
        route.endpoint
        for route in conversation_router(service).routes
        if route.path.endswith("/events")
    )

    async def no_wait(*args):
        return False

    async def consume():
        response = await endpoint(sid, SimpleNamespace(
            is_disconnected=no_wait,
            app=SimpleNamespace(state=SimpleNamespace(configuration_retiring=False)),
        ))
        stream = response.body_iterator
        assert "event: conversation" in await anext(stream)
        calls = service.snapshot.call_count
        assert await anext(stream) == ": heartbeat\n\n"
        assert service.snapshot.call_count == calls
        await stream.aclose()

    monkeypatch.setattr("app.web.conversations.asyncio.sleep", no_wait)
    asyncio.run(consume())
