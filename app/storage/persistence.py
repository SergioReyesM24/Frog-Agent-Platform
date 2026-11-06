"""Durable work-item and workflow history for supported SQL databases."""

import hashlib
import json
import os
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from typing import Any
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Column,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    PrimaryKeyConstraint,
    String,
    Table,
    UniqueConstraint,
    create_engine,
    delete,
    event,
    false,
    func,
    insert,
    select,
    update,
)
from sqlalchemy import inspect as sqlalchemy_inspect
from sqlalchemy.dialects.postgresql import Insert as PostgreSQLInsert
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import Insert as SQLiteInsert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import URL, Connection, make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import NullPool

from app.agents.checkpoints import (
    DEFAULT_CHECKPOINT_LIMIT,
    DEFAULT_CHECKPOINT_RETENTION,
)
from app.agents.policy import CONVERSATION_AGENT_ROLE
from app.configuration import ConfigurationConflict
from app.domain import RunIdentity, WorkItem, WorkKind
from app.evidence.models import EvidenceBundle
from app.reviews.contracts import PullRequestIdentity
from app.runtime.redaction import redact_output

_metadata = MetaData()
_product_configuration = Table(
    "product_configuration", _metadata,
    Column("id", Integer, primary_key=True),
    Column("revision", Integer, nullable=False),
    Column("configuration", JSON, nullable=False),
    Column("encrypted_secrets", LargeBinary, nullable=False),
    Column("active_configuration", JSON),
    Column("active_encrypted_secrets", LargeBinary),
    Column("active_revision", Integer),
    Column("import_digest", String),
)
_demo_evaluations = Table(
    "demo_evaluations", _metadata,
    Column("id", String, primary_key=True),
    Column("request", JSON, nullable=False),
    Column("result", JSON),
    Column("created_at", String, nullable=False),
)
_environment_observations = Table(
    "environment_observations",
    _metadata,
    Column("id", String, primary_key=True),
    Column("request", JSON, nullable=False),
    Column("snapshot", JSON, nullable=False),
    Column("version", Integer, nullable=False),
)
_work_items = Table(
    "work_items",
    _metadata,
    Column("id", Integer, primary_key=True),
    Column("source", String, nullable=False),
    Column("connection_id", String, nullable=False, default="default"),
    Column("external_id", String, nullable=False),
    Column("source_revision", String),
    Column("type", String, nullable=False),
    Column("kind", String, nullable=False, default="change"),
    Column("state", String, nullable=False),
    Column("title", String, nullable=False),
    Column("description", String, nullable=False),
    Column("repository", String, nullable=False),
    Column("base_branch", String),
    Column("branch", String, nullable=False),
    Column("workspace", String, nullable=False),
    Column("source_metadata", JSON),
    Column("created_at", String, nullable=False),
    Column("updated_at", String, nullable=False),
)
_task_executions = Table(
    "task_executions",
    _metadata,
    Column("execution_id", String, primary_key=True),
    Column("source", String, nullable=False),
    Column("connection_id", String, nullable=False),
    Column("work_item_id", String, nullable=False),
    Column("work_item_db_id", ForeignKey("work_items.id")),
    Column("attempt", Integer, nullable=False),
    Column("base_commit_sha", String, nullable=False),
    Column("spec", JSON, nullable=False),
    Column("status", String, nullable=False),
    Column("error", String),
    Column("runtime_backend", String),
    Column("runtime_id", String),
    Column("runtime_metadata", JSON),
    Column("runtime_cleaned_at", String),
    Column("tracker_finalized_at", String),
    Column("pull_request", JSON),
    Column("validation_status", String, nullable=False, default="NOT_RUN"),
    Column("publication_status", String, nullable=False, default="NOT_PUSHED"),
    Column("result_branch", String),
    Column("result_commit_sha", String),
    Column("created_at", String, nullable=False),
    Column("started_at", String),
    Column("finished_at", String),
)
_native_task_requests = Table(
    "native_task_requests",
    _metadata,
    Column("scope", String, primary_key=True),
    Column("key_hash", String, primary_key=True),
    Column("request_hash", String, nullable=False),
    Column("task_id", String, nullable=False),
    Column(
        "execution_id",
        ForeignKey("task_executions.execution_id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    ),
    Column("runtime_policy", JSON, nullable=False),
)
_runtime_inputs = Table(
    "runtime_inputs", _metadata,
    Column("execution_id", ForeignKey("task_executions.execution_id", ondelete="CASCADE"), primary_key=True),
    Column("payload", JSON, nullable=False),
    Column("token_digest", String, nullable=False),
    Column("expires_at", String, nullable=False),
)
_runtime_checkpoint_capabilities = Table(
    "runtime_checkpoint_capabilities",
    _metadata,
    Column("execution_id", ForeignKey("task_executions.execution_id", ondelete="CASCADE"), primary_key=True),
    Column("token_digest", String, nullable=False),
    Column("revision", Integer, nullable=False, default=0),
    Column("created_at", String, nullable=False),
)
_agent_conversations = Table(
    "agent_conversations", _metadata,
    Column("id", String, primary_key=True),
    Column("initial_execution_id", ForeignKey("task_executions.execution_id"), nullable=False, unique=True),
    Column("last_execution_id", String, nullable=False),
    Column("active_execution_id", String),
    Column("provider", String),
    Column("provider_session_id", String),
    Column("agent_role", String),
    Column("checkpoint_execution_id", String),
    Column("runtime_policy", JSON),
    Column("created_at", String, nullable=False),
    Column("updated_at", String, nullable=False),
)
_conversation_turns = Table(
    "agent_conversation_turns", _metadata,
    Column("execution_id", ForeignKey("task_executions.execution_id"), primary_key=True),
    Column("session_id", ForeignKey("agent_conversations.id"), nullable=False, index=True),
)
_conversation_messages = Table(
    "agent_conversation_messages", _metadata,
    Column("id", Integer, primary_key=True),
    Column("session_id", ForeignKey("agent_conversations.id"), nullable=False, index=True),
    Column("execution_id", ForeignKey("task_executions.execution_id"), nullable=False),
    Column("role", String, nullable=False),
    Column("content", String, nullable=False),
    Column("created_at", String, nullable=False),
    UniqueConstraint("execution_id", "role"),
)
_session_checkpoints = Table(
    "agent_session_checkpoints", _metadata,
    Column("execution_id", ForeignKey("task_executions.execution_id"), primary_key=True),
    Column("metadata", JSON, nullable=False),
    Column("payload", LargeBinary, nullable=False),
    Column("created_at", String, nullable=False),
)
_review_executions = Table(
    "review_executions",
    _metadata,
    Column("execution_id", String, primary_key=True),
    Column("source", String, nullable=False),
    Column("connection_id", String, nullable=False),
    Column("repository_id", String, nullable=False),
    Column("pull_request_id", String, nullable=False),
    Column("attempt", Integer, nullable=False),
    Column("spec", JSON, nullable=False),
    Column("status", String, nullable=False),
    Column("error", String),
    Column("runtime_backend", String),
    Column("runtime_id", String),
    Column("runtime_metadata", JSON),
    Column("result", JSON),
    Column("runtime_cleaned_at", String),
    Column("created_at", String, nullable=False),
    Column("started_at", String),
    Column("finished_at", String),
)
_review_runtime_inputs = Table(
    "review_runtime_inputs",
    _metadata,
    Column("execution_id", ForeignKey("review_executions.execution_id", ondelete="CASCADE"), primary_key=True),
    Column("payload", JSON, nullable=False),
    Column("token_digest", String, nullable=False),
    Column("expires_at", String, nullable=False),
)
Index(
    "ix_review_executions_identity_attempt",
    _review_executions.c.source,
    _review_executions.c.connection_id,
    _review_executions.c.repository_id,
    _review_executions.c.pull_request_id,
    _review_executions.c.attempt,
)
Index(
    "ix_review_executions_runtime_cleanup",
    _review_executions.c.runtime_backend,
    _review_executions.c.runtime_cleaned_at,
)
_repository_action_executions = Table(
    "repository_action_executions",
    _metadata,
    Column("execution_id", String, primary_key=True),
    Column("action_id", String, nullable=False),
    Column("attempt", Integer, nullable=False),
    Column("spec", JSON, nullable=False),
    Column("status", String, nullable=False),
    Column("error", String),
    Column("runtime_backend", String),
    Column("runtime_id", String),
    Column("runtime_metadata", JSON),
    Column("result", JSON),
    Column("runtime_cleaned_at", String),
    Column("created_at", String, nullable=False),
    Column("started_at", String),
    Column("finished_at", String),
    UniqueConstraint("action_id", "attempt"),
)
Index(
    "ix_repository_action_executions_runtime_cleanup",
    _repository_action_executions.c.runtime_backend,
    _repository_action_executions.c.runtime_cleaned_at,
)
_repository_action_runtime_inputs = Table(
    "repository_action_runtime_inputs",
    _metadata,
    Column("execution_id", ForeignKey("repository_action_executions.execution_id", ondelete="CASCADE"), primary_key=True),
    Column("payload", JSON, nullable=False),
    Column("token_digest", String, nullable=False),
    Column("expires_at", String, nullable=False),
)
_repository_action_events = Table(
    "repository_action_execution_events",
    _metadata,
    Column("execution_id", ForeignKey("repository_action_executions.execution_id", ondelete="CASCADE"), primary_key=True),
    Column("sequence", Integer, primary_key=True),
    Column("schema_version", Integer, nullable=False),
    Column("type", String, nullable=False),
    Column("payload", JSON, nullable=False),
    Column("payload_hash", String, nullable=False),
    Column("received_at", String, nullable=False),
)
_runner_events = Table(
    "runner_events",
    _metadata,
    Column(
        "execution_id",
        ForeignKey("task_executions.execution_id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("sequence", Integer, primary_key=True),
    Column("schema_version", Integer, nullable=False),
    Column("type", String, nullable=False),
    Column("payload", JSON, nullable=False),
    Column("payload_hash", String, nullable=False),
    Column("received_at", String, nullable=False),
)
_runner_entities = Table(
    "runner_entities",
    _metadata,
    Column("execution_id", ForeignKey("task_executions.execution_id", ondelete="CASCADE"), primary_key=True),
    Column("entity", String, primary_key=True),
    Column("runner_id", Integer, primary_key=True),
    Column("host_id", Integer, nullable=False),
)
_runner_report_deliveries = Table(
    "runner_report_deliveries",
    _metadata,
    Column("execution_id", ForeignKey("task_executions.execution_id", ondelete="CASCADE"), primary_key=True),
    Column("sequence", Integer, primary_key=True),
    Column("published_at", String, nullable=False),
)
Index(
    "uq_task_executions_work_item_attempt",
    _task_executions.c.source,
    _task_executions.c.connection_id,
    _task_executions.c.work_item_id,
    _task_executions.c.attempt,
    unique=True,
)
_workflow_runs = Table(
    "workflow_runs",
    _metadata,
    Column("id", Integer, primary_key=True),
    Column("work_item_id", ForeignKey("work_items.id"), nullable=False),
    Column("workflow_name", String, nullable=False),
    Column("status", String, nullable=False),
    Column("workflow_family", String),
    Column("parent_run_id", Integer),
    Column("group_id", String),
    Column("execution_kind", String),
    Column("execution_id", ForeignKey("task_executions.execution_id")),
    Column("gate_status", String),
    Column("current_step", String),
    Column("started_at", String, nullable=False),
    Column("finished_at", String),
    Column("error", String),
)
_step_runs = Table(
    "step_runs",
    _metadata,
    Column("id", Integer, primary_key=True),
    Column("workflow_run_id", ForeignKey("workflow_runs.id"), nullable=False),
    Column("step_id", String, nullable=False),
    Column("step_type", String, nullable=False),
    Column("status", String, nullable=False),
    Column("started_at", String, nullable=False),
    Column("finished_at", String),
    Column("attempt", Integer, nullable=False),
    Column("exit_code", Integer),
    Column("stdout", String),
    Column("stderr", String),
    Column("error", String),
)
_agent_runs = Table(
    "agent_runs",
    _metadata,
    Column("id", Integer, primary_key=True),
    Column("step_run_id", ForeignKey("step_runs.id"), nullable=False),
    Column("backend", String, nullable=False),
    Column("role", String, nullable=False),
    Column("prompt", String, nullable=False),
    Column("raw_output", String, nullable=False),
    Column("parsed_output", JSON),
    Column("exit_code", Integer),
    Column("session_id", String),
    Column("active_pid", Integer),
    Column("started_at", String, nullable=False),
    Column("finished_at", String, nullable=False),
)
_workspace_retention = Table(
    "workspace_retention",
    _metadata,
    Column("workspace", String, primary_key=True),
    Column("source", String, nullable=False),
    Column("connection_id", String, nullable=False, default="default"),
    Column("external_id", String, nullable=False),
    Column("repository_path", String, nullable=False),
    Column("workspace_root", String, nullable=False),
    Column("base_branch", String, nullable=False),
    Column("branch", String, nullable=False),
    Column("outcome", String),
    Column("retained_at", String),
    Column("last_used_at", String),
    Column("retention_days", Integer),
    Column("pinned", Integer, nullable=False, default=0),
)
_events = Table(
    "events",
    _metadata,
    Column("id", Integer, primary_key=True),
    Column("work_item_id", ForeignKey("work_items.id"), nullable=False),
    Column("type", String, nullable=False),
    Column("payload", JSON, nullable=False),
    Column("created_at", String, nullable=False),
)
_poll_cursors = Table(
    "poll_cursors",
    _metadata,
    Column("source", String, nullable=False),
    Column("connection_id", String, nullable=False, default="default"),
    Column("external_id", String, nullable=False),
    Column("initialized", Integer, nullable=False),
    Column("activity_id", String, key="cursor", nullable=False),
    Column("updated_at", String, nullable=False),
    PrimaryKeyConstraint("connection_id", "source", "external_id"),
)
_bug_followups = Table(
    "bug_followups",
    _metadata,
    Column("id", Integer, primary_key=True),
    Column("work_item_id", ForeignKey("work_items.id"), nullable=False),
    Column("parent_run_id", ForeignKey("workflow_runs.id"), nullable=False),
    Column("connection_id", String, nullable=False, default="default"),
    Column("source", String, nullable=False),
    Column("issue_key", String, nullable=False),
    Column("finding", JSON, nullable=False),
    Column("status", String, nullable=False),
    Column("run_id", ForeignKey("workflow_runs.id")),
    Column("error", String),
    Column("created_at", String, nullable=False),
    Column("started_at", String),
    Column("finished_at", String),
)
_pr_fixes = Table(
    "pr_fixes",
    _metadata,
    Column("source", String, nullable=False),
    Column("connection_id", String, nullable=False),
    Column("external_id", String, nullable=False),
    Column("comment_id", String, nullable=False),
    Column("occurrence_id", String, nullable=False),
    Column("payload", JSON, nullable=False),
    Column("status", String, nullable=False),
    Column("claimed_status", String),
    Column("delivery", JSON, nullable=False),
    Column("result", String),
    Column("retryable", Integer, nullable=False, default=0),
    PrimaryKeyConstraint("source", "connection_id", "external_id", "comment_id"),
)
Index(
    "uq_bug_followups_active_issue",
    _bug_followups.c.source,
    _bug_followups.c.connection_id,
    _bug_followups.c.issue_key,
    unique=True,
    sqlite_where=_bug_followups.c.status.in_(("PENDING", "RUNNING")),
    postgresql_where=_bug_followups.c.status.in_(("PENDING", "RUNNING")),
)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _redact_json(value: Any) -> Any:
    if isinstance(value, str):
        return redact_output(value)
    if isinstance(value, dict):
        return {key: _redact_json(part) for key, part in value.items()}
    if isinstance(value, list):
        return [_redact_json(part) for part in value]
    return value


def _insert_id(connection, table: Table, **values: Any) -> int:
    return int(
        connection.execute(insert(table).values(**values)).inserted_primary_key[0]
    )


def _insert_work_item(connection: Connection, item: WorkItem) -> int:
    timestamp = _now()
    return _insert_id(
        connection,
        _work_items,
        source=item.source,
        connection_id=item.connection_id,
        external_id=item.external_id,
        source_revision=getattr(item, "source_revision", None),
        type=item.type,
        kind=item.kind.value,
        state=item.state,
        title=redact_output(item.title),
        description=redact_output(item.description),
        repository=item.repository,
        base_branch=item.base_branch,
        branch=item.branch,
        workspace=str(item.workspace),
        source_metadata=_redact_json(getattr(item, "source_metadata", None) or {}),
        created_at=timestamp,
        updated_at=timestamp,
    )


def _validate_native_execution_spec(
    scope: str,
    task_id: str,
    execution_id: str,
    spec: Mapping[str, Any],
    expected_attempt: int,
) -> str:
    if not isinstance(spec, Mapping):
        raise TypeError("Native task execution spec must be an object")
    spec_work_item = spec.get("work_item")
    if not isinstance(spec_work_item, Mapping):
        raise TypeError("Native task execution spec must include its work item")
    if (
        spec_work_item.get("source") != "native_api"
        or spec_work_item.get("connection_id") != scope
        or spec_work_item.get("external_id") != task_id
    ):
        raise ValueError("Native task, scope, and execution spec identities must match")
    if spec.get("execution_id") != execution_id:
        raise ValueError("Native execution ID does not match the execution spec")
    attempt = spec.get("attempt")
    if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt != expected_attempt:
        raise ValueError("Native execution spec attempt does not match the expected attempt")
    base_commit_sha = spec.get("base_commit_sha")
    if not isinstance(base_commit_sha, str) or not base_commit_sha:
        raise ValueError("Native execution spec must include its base commit SHA")
    return base_commit_sha


def _insert_native_execution(
    connection: Connection,
    *,
    execution_id: str,
    scope: str,
    task_id: str,
    work_item_db_id: int,
    attempt: int,
    base_commit_sha: str,
    spec: Mapping[str, Any],
    runtime_backend: str,
) -> None:
    if runtime_backend not in {"local", "docker", "kubernetes"}:
        raise ValueError("Unsupported native task runtime backend")
    connection.execute(
        insert(_task_executions).values(
            execution_id=execution_id,
            source="native_api",
            connection_id=scope,
            work_item_id=task_id,
            work_item_db_id=work_item_db_id,
            attempt=attempt,
            base_commit_sha=base_commit_sha,
            spec=dict(spec),
            status="QUEUED",
            runtime_backend=runtime_backend,
            created_at=_now(),
        )
    )


def _insert_native_task_request(
    connection: Connection,
    *,
    scope: str,
    key_hash: str,
    request_hash: str,
    task_id: str,
    execution_id: str,
    runtime_policy: Mapping[str, Any],
) -> None:
    connection.execute(
        insert(_native_task_requests).values(
            scope=scope,
            key_hash=key_hash,
            request_hash=request_hash,
            task_id=task_id,
            execution_id=execution_id,
            runtime_policy=dict(runtime_policy),
        )
    )


def _require_mapping(value: Any, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"Runner history {name} must be an object")
    return value


def _runner_history_rows(
    payload: Mapping[str, Any],
) -> tuple[list[Any], list[Any]]:
    runs = payload.get("runs")
    events = payload.get("events")
    if not isinstance(runs, list) or not isinstance(events, list):
        raise ValueError("Runner history payload is invalid")
    return runs, events


def _required_string(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"Runner history {name} must be a nonempty string")
    return value


def _required_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"Runner history {name} must be an integer")
    return value


def _remap_runner_ids(
    value: Any, run_ids: Mapping[int, int], step_ids: Mapping[int, int]
) -> Any:
    if isinstance(value, list):
        return [_remap_runner_ids(item, run_ids, step_ids) for item in value]
    if not isinstance(value, Mapping):
        return value
    result: dict[str, Any] = {}
    for key, item in value.items():
        if key in {"run_id", "parent_run_id"} and isinstance(item, int):
            result[key] = run_ids.get(item, item)
        elif key in {"step_run_id", "agent_run_id"} and isinstance(item, int):
            result[key] = step_ids.get(item, item)
        else:
            result[key] = _remap_runner_ids(item, run_ids, step_ids)
    return result


def _upsert(
    connection,
    table: Table,
    values: dict[str, Any],
    keys: list[str],
    updates: dict[str, Any] | None = None,
) -> None:
    dialect = connection.dialect.name
    statement: SQLiteInsert | PostgreSQLInsert
    if dialect == "sqlite":
        statement = sqlite_insert(table)
    elif dialect == "postgresql":
        statement = postgresql_insert(table)
    else:
        raise ValueError(f"Database dialect {dialect!r} is not supported")
    insert_statement = statement.values(**values)
    if updates is None:
        insert_statement = insert_statement.on_conflict_do_nothing(index_elements=keys)
    else:
        insert_statement = insert_statement.on_conflict_do_update(
            index_elements=keys,
            set_=updates,
        )
    connection.execute(insert_statement)


def _migrate_pr_fixes(connection: Connection) -> None:
    inspector = sqlalchemy_inspect(connection)
    if "pr_fixes" not in inspector.get_table_names():
        return
    columns = {column["name"] for column in inspector.get_columns("pr_fixes")}
    if "source" in columns:
        return
    primary_key = inspector.get_pk_constraint("pr_fixes").get("name")
    if connection.dialect.name == "sqlite":
        legacy_expressions = {
            "connection_id": "connection_id" if "connection_id" in columns else "''",
            "occurrence_id": "occurrence_id" if "occurrence_id" in columns else "''",
            "payload": "payload" if "payload" in columns else "comment",
            "claimed_status": "claimed_status"
            if "claimed_status" in columns
            else "NULL",
            "delivery": "delivery" if "delivery" in columns else "'{}'",
            "result": "result" if "result" in columns else "NULL",
            "retryable": "retryable" if "retryable" in columns else "0",
            "comment_id": "CAST(comment_id AS VARCHAR)"
            if "comment_id" in columns
            else "comment_id",
        }
        connection.exec_driver_sql("ALTER TABLE pr_fixes RENAME TO pr_fixes_legacy")
        _pr_fixes.create(connection)
        connection.exec_driver_sql(
            "INSERT INTO pr_fixes "
            "(source, connection_id, external_id, comment_id, occurrence_id, payload, status, "
            "claimed_status, delivery, result, retryable) SELECT 'bitbucket_pr', "
            f"{legacy_expressions['connection_id']}, external_id, "
            f"{legacy_expressions['comment_id']}, {legacy_expressions['occurrence_id']}, "
            f"{legacy_expressions['payload']}, status, {legacy_expressions['claimed_status']}, "
            f"{legacy_expressions['delivery']}, {legacy_expressions['result']}, "
            f"{legacy_expressions['retryable']} FROM pr_fixes_legacy"
        )
        connection.exec_driver_sql("DROP TABLE pr_fixes_legacy")
        return
    if connection.dialect.name == "postgresql":
        if "connection_id" not in columns:
            connection.exec_driver_sql(
                "ALTER TABLE pr_fixes ADD COLUMN connection_id VARCHAR NOT NULL DEFAULT ''"
            )
            connection.exec_driver_sql(
                "ALTER TABLE pr_fixes ADD COLUMN occurrence_id VARCHAR NOT NULL DEFAULT ''"
            )
            connection.exec_driver_sql(
                "ALTER TABLE pr_fixes ADD COLUMN retryable INTEGER NOT NULL DEFAULT 0"
            )
        connection.exec_driver_sql(
            "ALTER TABLE pr_fixes ADD COLUMN source VARCHAR NOT NULL DEFAULT 'bitbucket_pr'"
        )
        if "claimed_status" not in columns:
            connection.exec_driver_sql(
                "ALTER TABLE pr_fixes ADD COLUMN claimed_status VARCHAR"
            )
        if "comment" in columns:
            connection.exec_driver_sql(
                "ALTER TABLE pr_fixes RENAME COLUMN comment TO payload"
            )
        connection.exec_driver_sql(
            "ALTER TABLE pr_fixes ALTER COLUMN comment_id TYPE VARCHAR USING comment_id::VARCHAR"
        )
        if primary_key:
            connection.exec_driver_sql(
                f'ALTER TABLE pr_fixes DROP CONSTRAINT "{primary_key}"'
            )
        connection.exec_driver_sql(
            "ALTER TABLE pr_fixes ADD PRIMARY KEY (source, connection_id, external_id, comment_id)"
        )
        return
    raise ValueError(f"Database dialect {connection.dialect.name!r} is not supported")


def _migrate_connection_scopes(connection: Connection) -> None:
    inspector = sqlalchemy_inspect(connection)
    tables = set(inspector.get_table_names())
    if "workspace_retention" in tables:
        columns = {
            column["name"] for column in inspector.get_columns("workspace_retention")
        }
        if "connection_id" not in columns:
            connection.exec_driver_sql(
                "ALTER TABLE workspace_retention ADD COLUMN connection_id VARCHAR "
                "NOT NULL DEFAULT 'default'"
            )
    if "bug_followups" in tables:
        columns = {column["name"] for column in inspector.get_columns("bug_followups")}
        if "connection_id" not in columns:
            connection.exec_driver_sql(
                "ALTER TABLE bug_followups ADD COLUMN connection_id VARCHAR "
                "NOT NULL DEFAULT 'default'"
            )
        if "source" not in columns:
            connection.exec_driver_sql(
                "ALTER TABLE bug_followups ADD COLUMN source VARCHAR NOT NULL DEFAULT 'default'"
            )
            connection.exec_driver_sql(
                "UPDATE bug_followups SET source = (SELECT source FROM work_items "
                "WHERE work_items.id = bug_followups.work_item_id)"
            )
        connection.exec_driver_sql("DROP INDEX IF EXISTS uq_bug_followups_active_issue")
        next(
            index
            for index in _bug_followups.indexes
            if index.name == "uq_bug_followups_active_issue"
        ).create(connection, checkfirst=True)
    if "poll_cursors" not in tables:
        return
    columns = {column["name"] for column in inspector.get_columns("poll_cursors")}
    if "connection_id" in columns:
        return
    if connection.dialect.name == "sqlite":
        connection.exec_driver_sql(
            "ALTER TABLE poll_cursors RENAME TO poll_cursors_legacy"
        )
        _poll_cursors.create(connection)
        connection.exec_driver_sql(
            "INSERT INTO poll_cursors "
            "(source, connection_id, external_id, initialized, activity_id, updated_at) "
            "SELECT source, 'default', external_id, initialized, activity_id, updated_at "
            "FROM poll_cursors_legacy"
        )
        connection.exec_driver_sql("DROP TABLE poll_cursors_legacy")
        return
    if connection.dialect.name == "postgresql":
        constraint = inspector.get_pk_constraint("poll_cursors").get("name")
        connection.exec_driver_sql(
            "ALTER TABLE poll_cursors ADD COLUMN connection_id VARCHAR "
            "NOT NULL DEFAULT 'default'"
        )
        if constraint:
            connection.exec_driver_sql(
                f'ALTER TABLE poll_cursors DROP CONSTRAINT "{constraint}"'
            )
        connection.exec_driver_sql(
            "ALTER TABLE poll_cursors ADD PRIMARY KEY (connection_id, source, external_id)"
        )
        return
    raise ValueError(f"Database dialect {connection.dialect.name!r} is not supported")


def _backfill_legacy_task_executions(connection: Connection) -> None:
    """Give historical standalone workflows stable top-level execution IDs."""
    rows = connection.execute(
        select(
            _workflow_runs.c.id,
            _workflow_runs.c.status,
            _workflow_runs.c.started_at,
            _workflow_runs.c.finished_at,
            _workflow_runs.c.error,
            _work_items.c.id.label("work_item_db_id"),
            _work_items.c.source,
            _work_items.c.connection_id,
            _work_items.c.external_id,
            _work_items.c.source_revision,
            _workflow_runs.c.workflow_name,
        )
        .join(_work_items, _work_items.c.id == _workflow_runs.c.work_item_id)
        .where(_workflow_runs.c.execution_id.is_(None))
        .order_by(_workflow_runs.c.id)
    ).mappings()
    attempts: dict[tuple[str, str, str], int] = {}
    for row in rows:
        key = (row["source"], row["connection_id"], row["external_id"])
        if key not in attempts:
            attempts[key] = connection.execute(
                select(func.max(_task_executions.c.attempt))
                .where(_task_executions.c.source == key[0])
                .where(_task_executions.c.connection_id == key[1])
                .where(_task_executions.c.work_item_id == key[2])
            ).scalar_one() or 0
        attempts[key] += 1
        workflow_status = row["status"]
        status = workflow_status if workflow_status in {
            "RUNNING", "SUCCESS", "FAILED", "CANCELLED", "INTERRUPTED"
        } else "FAILED"
        execution_id = uuid4().hex
        connection.execute(insert(_task_executions).values(
            execution_id=execution_id,
            source=key[0],
            connection_id=key[1],
            work_item_id=key[2],
            work_item_db_id=row["work_item_db_id"],
            attempt=attempts[key],
            base_commit_sha=row["source_revision"] or "unknown",
            spec={"workflow_name": row["workflow_name"], "legacy_backfill": True},
            status=status,
            error=row["error"],
            created_at=row["started_at"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
        ))
        connection.execute(
            update(_workflow_runs)
            .where(_workflow_runs.c.id == row["id"])
            .values(execution_id=execution_id)
        )


def _configure_sqlite_transactions(engine) -> None:
    """Make SQLAlchemy transaction scopes real before SQLite DDL executes."""

    @event.listens_for(engine, "connect")
    def configure_connection(dbapi_connection, connection_record) -> None:
        # sqlite3's legacy mode otherwise autocommits DDL even inside begin().
        dbapi_connection.isolation_level = None
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    @event.listens_for(engine, "begin")
    def begin_transaction(connection) -> None:
        connection.exec_driver_sql("BEGIN")


def _record_protected_test_reset(
    connection: Connection,
    source: str,
    external_id: str,
    connection_id: str = "default",
) -> None:
    work_item_id = connection.execute(
        select(_work_items.c.id)
        .where(_work_items.c.source == source)
        .where(_work_items.c.connection_id == connection_id)
        .where(_work_items.c.external_id == external_id)
        .order_by(_work_items.c.id.desc())
        .limit(1)
    ).scalar_one_or_none()
    if work_item_id is not None:
        _insert_id(
            connection,
            _events,
            work_item_id=work_item_id,
            type="regression_test_protections_reset",
            payload={"reason": "workspace_removed"},
            created_at=_now(),
        )


_run_columns = (
    _workflow_runs.c.id,
    _workflow_runs.c.work_item_id,
    _work_items.c.source,
    _work_items.c.connection_id,
    _work_items.c.external_id,
    _work_items.c.source_revision,
    _work_items.c.type,
    _work_items.c.state,
    _work_items.c.repository,
    _work_items.c.base_branch,
    _work_items.c.branch,
    _work_items.c.workspace,
    _workflow_runs.c.workflow_name,
    _workflow_runs.c.status,
    _workflow_runs.c.workflow_family,
    _workflow_runs.c.parent_run_id,
    _workflow_runs.c.group_id,
    _workflow_runs.c.execution_kind,
    _workflow_runs.c.execution_id,
    _workflow_runs.c.gate_status,
    _workflow_runs.c.current_step,
    _workflow_runs.c.started_at,
    _workflow_runs.c.finished_at,
    _workflow_runs.c.error,
)


class TaskExecutionAttemptConflict(ValueError):
    """A concurrent execution already claimed this work item's attempt number."""


class NativeTaskIdempotencyConflict(ValueError):
    """A native request reused its scoped idempotency key with another body."""


class NativeTaskAttemptConflict(ValueError):
    """A native execution retry lost to an active or newer attempt."""


@dataclass(frozen=True)
class NativeTaskAdmission:
    task_id: str
    execution_id: str


class RuntimeCheckpointUnauthorized(ValueError):
    """The capability is not valid for a live conversation execution."""


class RuntimeCheckpointConflict(ValueError):
    """The upload conflicts with the durable checkpoint revision."""


@dataclass(frozen=True)
class NormalizedFixRequest:
    identity: RunIdentity
    comment_id: str
    occurrence_id: str
    payload: Mapping[str, Any]


class RunStore:
    """Persist workflow executions; public snapshots omit captured agent text."""

    def get_product_configuration(self) -> dict[str, Any] | None:
        with self._engine.connect() as connection:
            row = connection.execute(select(_product_configuration).where(
                _product_configuration.c.id == 1,
            )).mappings().first()
        return dict(row) if row is not None else None

    def product_configuration_exists(self) -> bool:
        with self._engine.connect() as connection:
            if not sqlalchemy_inspect(connection).has_table(_product_configuration.name):
                return False
            return connection.execute(select(_product_configuration.c.id).limit(1)).first() is not None

    def commit_product_configuration(
        self, configuration: dict[str, Any], encrypted_secrets: bytes,
        revision: int | None, import_digest: str | None,
    ) -> None:
        """Commit the configuration and secret envelope together, with revision fencing."""
        try:
            with self._engine.begin() as connection:
                if revision is None:
                    connection.execute(insert(_product_configuration).values(
                        id=1, revision=1, configuration=configuration,
                        encrypted_secrets=encrypted_secrets, import_digest=import_digest,
                    ))
                else:
                    result = connection.execute(update(_product_configuration).where(
                        _product_configuration.c.id == 1,
                        _product_configuration.c.revision == revision,
                    ).values(revision=revision + 1, configuration=configuration,
                             encrypted_secrets=encrypted_secrets, import_digest=import_digest))
                    if result.rowcount != 1:
                        raise ConfigurationConflict("Configuration changed concurrently; reload and retry")
        except IntegrityError:
            raise ConfigurationConflict("Configuration changed concurrently; reload and retry") from None

    def activate_product_configuration(self, revision: int) -> None:
        with self._engine.begin() as connection:
            result = connection.execute(update(_product_configuration).where(
                _product_configuration.c.id == 1,
                _product_configuration.c.revision == revision,
            ).values(active_configuration=_product_configuration.c.configuration,
                     active_encrypted_secrets=_product_configuration.c.encrypted_secrets,
                     active_revision=revision))
            if result.rowcount != 1:
                raise ValueError("Configuration changed during activation; reload and retry")

    def restore_active_product_configuration(self, previous: dict[str, Any], activated_revision: int) -> None:
        """Rollback only our activation, preserving the saved draft and secrets."""
        with self._engine.begin() as connection:
            result = connection.execute(update(_product_configuration).where(
                _product_configuration.c.id == 1,
                _product_configuration.c.active_revision == activated_revision,
            ).values(active_configuration=previous["active_configuration"],
                     active_encrypted_secrets=previous["active_encrypted_secrets"],
                     active_revision=previous["active_revision"]))
            if result.rowcount != 1:
                raise ValueError("Active configuration changed during rollback")

    def ensure_demo_evaluation(self, evaluation_id: str, request: dict[str, Any]) -> dict[str, Any]:
        try:
            with self._engine.begin() as connection:
                connection.execute(insert(_demo_evaluations).values(
                    id=evaluation_id, request=request, created_at=_now(),
                ))
        except IntegrityError:
            existing = self.get_demo_evaluation(evaluation_id)
            if existing is None:
                raise
            if existing["request"] != request:
                raise ValueError("evaluation id already bound to another request") from None
        result = self.get_demo_evaluation(evaluation_id)
        assert result is not None
        return result

    def get_demo_evaluation(self, evaluation_id: str) -> dict[str, Any] | None:
        with self._engine.connect() as connection:
            row = connection.execute(select(_demo_evaluations).where(
                _demo_evaluations.c.id == evaluation_id,
            )).mappings().first()
        return dict(row) if row is not None else None

    def finish_demo_evaluation(self, evaluation_id: str, result: dict[str, Any]) -> None:
        with self._engine.begin() as connection:
            connection.execute(update(_demo_evaluations).where(
                _demo_evaluations.c.id == evaluation_id,
                _demo_evaluations.c.result.is_(None),
            ).values(result=result))

    def list_demo_evaluations(self) -> list[dict[str, Any]]:
        with self._engine.connect() as connection:
            return [dict(row) for row in connection.execute(
                select(_demo_evaluations).order_by(_demo_evaluations.c.created_at.desc()).limit(100),
            ).mappings()]

    def ensure_environment_observation(
        self, observation_id: str, request: dict[str, Any], snapshot: dict[str, Any],
    ) -> dict[str, Any]:
        """Admit an observation once; a retry cannot change its pinned request."""
        try:
            with self._engine.begin() as connection:
                connection.execute(insert(_environment_observations).values(
                    id=observation_id, request=request, snapshot=snapshot, version=0,
                ))
        except IntegrityError:
            existing = self.get_environment_observation(observation_id)
            if existing is None:
                raise
            if existing["request"] != request:
                raise ValueError("observation id already bound to another request") from None
            return existing
        return {"id": observation_id, "request": request, "snapshot": snapshot, "version": 0}

    def get_environment_observation(self, observation_id: str) -> dict[str, Any] | None:
        with self._engine.connect() as connection:
            row = connection.execute(select(_environment_observations).where(
                _environment_observations.c.id == observation_id,
            )).mappings().first()
        return dict(row) if row is not None else None

    def advance_environment_observation(
        self, observation_id: str, version: int, snapshot: dict[str, Any],
    ) -> None:
        """Fence stale poll results, including polls started before expiry/failure."""
        with self._engine.begin() as connection:
            connection.execute(update(_environment_observations).where(
                _environment_observations.c.id == observation_id,
                _environment_observations.c.version == version,
            ).values(snapshot=snapshot, version=version + 1))

    def ensure_agent_conversation(self, execution_id: str) -> str:
        """Create a durable conversation for a task before launching its runtime."""
        with self._engine.begin() as connection:
            existing = connection.execute(select(_conversation_turns.c.session_id).where(
                _conversation_turns.c.execution_id == execution_id)).scalar_one_or_none()
            if existing:
                return existing
            row = connection.execute(select(_task_executions).where(
                _task_executions.c.execution_id == execution_id)).mappings().one()
            spec = row["spec"]
            timestamp = _now()
            session_id = str(uuid4())
            connection.execute(insert(_agent_conversations).values(
                id=session_id, initial_execution_id=execution_id, last_execution_id=execution_id,
                active_execution_id=execution_id, created_at=timestamp, updated_at=timestamp))
            connection.execute(insert(_conversation_turns).values(execution_id=execution_id, session_id=session_id))
            item = spec["work_item"]
            connection.execute(insert(_conversation_messages).values(session_id=session_id, execution_id=execution_id,
                role="user", content=redact_output(item["title"] + "\n\n" + item["description"]), created_at=timestamp))
            return session_id

    def conversation_for_execution(self, execution_id: str) -> str | None:
        with self._engine.connect() as connection:
            return connection.execute(select(_conversation_turns.c.session_id).where(
                _conversation_turns.c.execution_id == execution_id)).scalar_one_or_none()

    def save_conversation_runtime_policy(self, execution_id: str, policy: Mapping[str, Any]) -> None:
        # Only portable policy; literal worker paths are reconstructed by its envelope.
        safe = {name: value for name, value in policy.items() if name not in {
            "config_root", "repository_path", "workspace_root", "control_plane_url"}}
        safe["configuration"] = {key: value for key, value in safe.get("configuration", {}).items()
                                 if key not in {"workspace_root", "database_path"}}
        with self._engine.begin() as connection:
            connection.execute(update(_agent_conversations).where(_agent_conversations.c.id.in_(
                select(_conversation_turns.c.session_id).where(_conversation_turns.c.execution_id == execution_id)
            )).values(runtime_policy=safe, updated_at=_now()))

    def get_agent_conversation(self, session_id: str) -> dict[str, Any] | None:
        with self._engine.connect() as connection:
            row = connection.execute(select(_agent_conversations).where(_agent_conversations.c.id == session_id)).mappings().first()
            if row is None:
                return None
            result = dict(row)
            result["messages"] = [dict(x) for x in connection.execute(select(_conversation_messages).where(
                _conversation_messages.c.session_id == session_id).order_by(_conversation_messages.c.id)).mappings()]
            result["executions"] = [dict(x) for x in connection.execute(select(_task_executions).join(
                _conversation_turns, _conversation_turns.c.execution_id == _task_executions.c.execution_id
            ).where(_conversation_turns.c.session_id == session_id).order_by(_task_executions.c.attempt)).mappings()]
            return result

    def get_session_checkpoint(self, execution_id: str) -> dict[str, Any] | None:
        import base64

        with self._engine.connect() as connection:
            row = connection.execute(select(_session_checkpoints).where(
                _session_checkpoints.c.execution_id == execution_id)).mappings().first()
            if row is None:
                return None
            if not isinstance(row["metadata"], Mapping):
                raise ValueError("Provider checkpoint metadata is invalid")
            return {**row["metadata"], "data": base64.b64encode(row["payload"]).decode("ascii")}

    def session_checkpoint_available(self, execution_id: str) -> bool:
        with self._engine.connect() as connection:
            metadata = connection.execute(select(_session_checkpoints.c.metadata).where(
                _session_checkpoints.c.execution_id == execution_id)).scalar_one_or_none()
            return metadata is not None and metadata["size"] <= self.checkpoint_max_bytes

    def conversation_checkpoint_usage(self, session_id: str) -> dict[str, int]:
        """Physical retained bytes, without reading or exposing transcripts."""
        with self._engine.connect() as connection:
            count, size = connection.execute(select(func.count(), func.coalesce(func.sum(
                func.length(_session_checkpoints.c.payload)), 0)).select_from(_session_checkpoints.join(
                    _conversation_turns, _conversation_turns.c.execution_id == _session_checkpoints.c.execution_id
                )).where(_conversation_turns.c.session_id == session_id)).one()
            return {"count": count, "compressed_bytes": size}

    def prune_conversation_checkpoints(self, session_id: str) -> int:
        """Idempotent GC; current and recoverable references always win over retention."""
        with self._engine.begin() as connection:
            return self._prune_conversation_checkpoints(connection, session_id)

    def _prune_conversation_checkpoints(self, connection: Connection, session_id: str) -> int:
        # Serialize with the session CAS/finalization, including on SQLite (write first).
        connection.execute(update(_agent_conversations).where(
            _agent_conversations.c.id == session_id).values(id=session_id))
        current = connection.execute(select(_agent_conversations.c.checkpoint_execution_id).where(
            _agent_conversations.c.id == session_id)).scalar_one_or_none()
        if current is None:
            return 0  # No replacement was confirmed: never garbage-collect the last valid state.
        replacement = connection.execute(select(_session_checkpoints).where(
            _session_checkpoints.c.execution_id == current)).mappings().first()
        if replacement is None or not isinstance(replacement["metadata"], Mapping):
            return 0
        # Damage discovered later must not turn maintenance into loss of an older valid state.
        import base64

        from app.agents.checkpoints import ProviderCheckpoint
        from app.agents.codex_sessions import validate_codex_checkpoint
        try:
            validate_codex_checkpoint(ProviderCheckpoint.model_validate({**replacement["metadata"],
                "data": base64.b64encode(replacement["payload"]).decode("ascii")}), self.checkpoint_max_bytes)
        except ValueError:
            return 0
        protected = set(connection.execute(select(_agent_conversations.c.checkpoint_execution_id)).scalars())
        protected.update(connection.execute(select(_agent_conversations.c.active_execution_id)).scalars())
        for row in connection.execute(select(_task_executions.c.execution_id, _task_executions.c.spec).where(
            (_task_executions.c.status.in_(("QUEUED", "RUNNING"))) |
            ((_task_executions.c.runtime_backend.in_(("docker", "kubernetes"))) &
             _task_executions.c.runtime_cleaned_at.is_(None)))).mappings():
            protected.add(row["execution_id"])
            continuation = row["spec"].get("continuation")
            if continuation:
                protected.add(continuation["checkpoint_execution_id"])
        candidates = list(connection.execute(select(_session_checkpoints.c.execution_id).join(
            _conversation_turns, _conversation_turns.c.execution_id == _session_checkpoints.c.execution_id
        ).join(_task_executions, _task_executions.c.execution_id == _session_checkpoints.c.execution_id).where(
            _conversation_turns.c.session_id == session_id).order_by(_task_executions.c.attempt.desc())).scalars())
        previous = [eid for eid in candidates if eid != current]
        protected.update(previous[:self.checkpoint_retention_count])
        obsolete = set(candidates) - protected
        if not obsolete:
            return 0
        return connection.execute(delete(_session_checkpoints).where(
            _session_checkpoints.c.execution_id.in_(obsolete))).rowcount

    def list_agent_conversations(self, limit: int = 50) -> list[str]:
        with self._engine.connect() as connection:
            return list(connection.execute(select(_agent_conversations.c.id).order_by(
                _agent_conversations.c.updated_at.desc()).limit(limit)).scalars())

    def conversation_revision(self, session_id: str) -> str:
        """Cheap durable SSE change detection; no history, logs or checkpoint blobs."""
        with self._engine.connect() as connection:
            session = connection.execute(select(_agent_conversations.c.updated_at).where(
                _agent_conversations.c.id == session_id)).scalar_one_or_none()
            turns = select(_conversation_turns.c.execution_id).where(_conversation_turns.c.session_id == session_id)
            executions = connection.execute(select(_task_executions.c.execution_id, _task_executions.c.status,
                _task_executions.c.runtime_id, _task_executions.c.runtime_cleaned_at, _task_executions.c.publication_status,
                _task_executions.c.validation_status, _task_executions.c.result_commit_sha,
                _task_executions.c.error).where(_task_executions.c.execution_id.in_(turns)).order_by(
                    _task_executions.c.execution_id)).all()
            workflows = connection.execute(select(_workflow_runs.c.id, _workflow_runs.c.status,
                _workflow_runs.c.finished_at, _workflow_runs.c.current_step).where(
                    _workflow_runs.c.execution_id.in_(turns)).order_by(_workflow_runs.c.id)).all()
            steps = connection.execute(select(_step_runs.c.id, _step_runs.c.status, _step_runs.c.exit_code).join(
                _workflow_runs, _step_runs.c.workflow_run_id == _workflow_runs.c.id).where(
                    _workflow_runs.c.execution_id.in_(turns)).order_by(_step_runs.c.id)).all()
            events = connection.execute(select(func.max(_events.c.id)).where(_events.c.work_item_id.in_(
                select(_task_executions.c.work_item_db_id).where(_task_executions.c.execution_id.in_(turns))
            ))).scalar_one()
            return hashlib.sha256(repr((session, executions, workflows, steps, events)).encode()).hexdigest()

    def _validate_session_checkpoint(
        self, connection: Connection, execution_id: str, value: Mapping[str, Any]
    ):
        from app.agents.checkpoints import ProviderCheckpoint
        from app.agents.codex_sessions import validate_codex_checkpoint

        checkpoint = ProviderCheckpoint.model_validate(value)
        session = connection.execute(select(_agent_conversations).join(_conversation_turns,
            _conversation_turns.c.session_id == _agent_conversations.c.id).where(
            _conversation_turns.c.execution_id == execution_id)).mappings().first()
        if session is None:
            raise ValueError("Execution does not belong to an agent conversation")
        execution = connection.execute(select(_task_executions.c.spec, _task_executions.c.status,
            _task_executions.c.runtime_backend).where(
            _task_executions.c.execution_id == execution_id)).mappings().one()
        continuation = execution["spec"].get("continuation")
        if continuation and continuation["session_id"] != session["id"]:
            raise ValueError("Checkpoint execution belongs to another conversation")
        role = continuation["agent_role"] if continuation else CONVERSATION_AGENT_ROLE
        providers = execution["spec"].get("agent_provider", {})
        if providers.get(role) != "codex_cli":
            raise ValueError("Checkpoint provider does not match the execution")
        previous = connection.execute(select(_session_checkpoints.c.metadata,
            _session_checkpoints.c.payload).where(
            _session_checkpoints.c.execution_id == execution_id)).first()
        expected_session_id = (
            continuation["provider_session_id"] if continuation else session["provider_session_id"]
        )
        if previous is not None:
            previous_metadata = previous[0]
            if not isinstance(previous_metadata, Mapping):
                raise ValueError("Stored provider checkpoint metadata is invalid")
            expected_session_id = expected_session_id or previous_metadata.get("provider_session_id")
        expected_provider_version = None
        if continuation:
            input_checkpoint = connection.execute(select(_session_checkpoints.c.metadata).where(
                _session_checkpoints.c.execution_id == continuation["checkpoint_execution_id"]
            )).scalar_one_or_none()
            if not isinstance(input_checkpoint, Mapping):
                raise ValueError("Conversation input checkpoint is missing")
            expected_provider_version = input_checkpoint.get("provider_version")
        elif previous is not None:
            expected_provider_version = previous[0].get("provider_version")
        validate_codex_checkpoint(
            checkpoint,
            self.checkpoint_max_bytes,
            expected_session_id=expected_session_id,
            expected_provider_version=expected_provider_version,
        )
        agent_sessions = connection.execute(select(_agent_runs.c.session_id).join(
            _step_runs, _step_runs.c.id == _agent_runs.c.step_run_id
        ).join(_workflow_runs, _workflow_runs.c.id == _step_runs.c.workflow_run_id).where(
            _workflow_runs.c.execution_id == execution_id,
            _agent_runs.c.role == role,
            _agent_runs.c.backend == "codex_cli",
            _agent_runs.c.session_id.is_not(None),
        )).scalars().all()
        if agent_sessions and checkpoint.provider_session_id not in agent_sessions:
            raise ValueError("Checkpoint does not match an agent session in this execution")
        return checkpoint, execution, previous

    def _write_session_checkpoint(
        self, connection: Connection, execution_id: str, checkpoint, status: str,
        previous: tuple | None,
    ) -> None:
        import base64

        metadata = checkpoint.model_dump(exclude={"data"})
        if previous:
            previous_metadata, previous_payload = previous
            payload = base64.b64decode(checkpoint.data)
            if previous_metadata == metadata and previous_payload == payload:
                return
            if status not in {"QUEUED", "RUNNING"}:
                raise ValueError("A terminal execution checkpoint cannot be replaced")
            connection.execute(update(_session_checkpoints).where(
                _session_checkpoints.c.execution_id == execution_id
            ).values(metadata=metadata, payload=payload))
        else:
            connection.execute(insert(_session_checkpoints).values(execution_id=execution_id,
                metadata=metadata, payload=base64.b64decode(checkpoint.data), created_at=_now()))

    def _save_session_checkpoint(self, connection: Connection, execution_id: str, value: Mapping[str, Any]) -> None:
        checkpoint, execution, previous = self._validate_session_checkpoint(
            connection, execution_id, value
        )
        self._write_session_checkpoint(
            connection, execution_id, checkpoint, execution["status"], previous
        )

    def save_session_checkpoint(self, execution_id: str, value: Mapping[str, Any]) -> None:
        """Durably save a checkpoint from a process-local conversation runner."""
        with self._engine.begin() as connection:
            self._save_session_checkpoint(connection, execution_id, value)

    def runtime_checkpoint_authorized(self, execution_id: str, capability_digest: str) -> bool:
        """Check a checkpoint-only capability before reading its bounded request body."""
        with self._engine.connect() as connection:
            return connection.execute(select(_runtime_checkpoint_capabilities.c.execution_id).join(
                _task_executions,
                _task_executions.c.execution_id == _runtime_checkpoint_capabilities.c.execution_id,
            ).join(_conversation_turns,
                _conversation_turns.c.execution_id == _task_executions.c.execution_id,
            ).where(
                _runtime_checkpoint_capabilities.c.execution_id == execution_id,
                _runtime_checkpoint_capabilities.c.token_digest == capability_digest,
                _task_executions.c.status == "RUNNING",
                _task_executions.c.runtime_backend.in_(("docker", "kubernetes")),
            )).first() is not None

    def save_runtime_checkpoint(
        self,
        execution_id: str,
        capability_digest: str,
        revision: int,
        value: Mapping[str, Any],
    ) -> bool:
        """Commit one ordered, execution-scoped upload before its HTTP ACK."""
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
            raise ValueError("Checkpoint revision is invalid")
        with self._sqlite_runner_write_lock, self._engine.begin() as connection:
            # Acquire a row write lock on both PostgreSQL and SQLite before the
            # capability/revision read, so concurrent uploads serialize.
            locked = connection.execute(update(_task_executions).where(
                _task_executions.c.execution_id == execution_id
            ).values(execution_id=_task_executions.c.execution_id)).rowcount
            capability = connection.execute(select(
                _runtime_checkpoint_capabilities.c.revision,
                _runtime_checkpoint_capabilities.c.token_digest,
                _task_executions.c.status,
                _task_executions.c.runtime_backend,
            ).join(_task_executions,
                _task_executions.c.execution_id == _runtime_checkpoint_capabilities.c.execution_id,
            ).join(_conversation_turns,
                _conversation_turns.c.execution_id == _task_executions.c.execution_id,
            ).where(
                _runtime_checkpoint_capabilities.c.execution_id == execution_id,
                _runtime_checkpoint_capabilities.c.token_digest == capability_digest,
            )).first()
            if locked != 1 or capability is None or capability.status != "RUNNING" or capability.runtime_backend not in {"docker", "kubernetes"}:
                raise RuntimeCheckpointUnauthorized("Runtime checkpoint capability is unavailable")

            checkpoint, execution, previous = self._validate_session_checkpoint(
                connection, execution_id, value
            )
            if revision == capability.revision:
                import base64

                if previous is not None and previous[0] == checkpoint.model_dump(exclude={"data"}) and previous[1] == base64.b64decode(checkpoint.data):
                    return True
                raise RuntimeCheckpointConflict("Checkpoint revision conflicts with the durable value")
            if revision != capability.revision + 1:
                raise RuntimeCheckpointConflict("Checkpoint revision is out of order")
            if previous is not None and previous[0].get("provider_session_id") != checkpoint.provider_session_id:
                raise RuntimeCheckpointConflict("A different provider session already has a durable checkpoint")
            self._write_session_checkpoint(
                connection, execution_id, checkpoint, execution["status"], previous
            )
            connection.execute(update(_runtime_checkpoint_capabilities).where(
                _runtime_checkpoint_capabilities.c.execution_id == execution_id
            ).values(revision=revision))
        return True

    def create_conversation_turn(self, session_id: str, spec: Mapping[str, Any]) -> None:
        """Claim the conversation, save the message and create a new execution atomically."""
        if spec["continuation"]["session_id"] != session_id:
            raise ValueError("Continuation belongs to another conversation")
        execution_id = spec["execution_id"]
        with self._engine.begin() as connection:
            # Write first: SQLite must not upgrade two competing read transactions.
            # PostgreSQL also evaluates this compare-and-set under its row lock.
            claim = connection.execute(update(_agent_conversations).where(
                _agent_conversations.c.id == session_id,
                _agent_conversations.c.active_execution_id.is_(None),
                _agent_conversations.c.last_execution_id == spec["continuation"]["previous_execution_id"],
                _agent_conversations.c.provider_session_id == spec["continuation"]["provider_session_id"],
                _agent_conversations.c.checkpoint_execution_id == spec["continuation"]["checkpoint_execution_id"],
            ).values(active_execution_id=execution_id, last_execution_id=execution_id, updated_at=_now()))
            if claim.rowcount != 1:
                raise TaskExecutionAttemptConflict("Conversation already has an active turn or changed; refresh and retry")
            session = connection.execute(select(_agent_conversations).where(
                _agent_conversations.c.id == session_id)).mappings().one()
            initial = connection.execute(select(_task_executions).where(
                _task_executions.c.execution_id == session["initial_execution_id"])).mappings().one()
            # CAS protects concurrency; validate both references before committing a new turn.
            owned = set(connection.execute(select(_conversation_turns.c.execution_id).where(
                _conversation_turns.c.session_id == session_id)).scalars())
            if not {spec["continuation"]["previous_execution_id"], spec["continuation"]["checkpoint_execution_id"]} <= owned:
                raise ValueError("Continuation references another conversation")
            if connection.execute(select(_session_checkpoints.c.execution_id).where(
                _session_checkpoints.c.execution_id == spec["continuation"]["checkpoint_execution_id"])).first() is None:
                raise ValueError("Continuation checkpoint is missing")
            connection.execute(insert(_task_executions).values(execution_id=execution_id,
                source=initial["source"], connection_id=initial["connection_id"], work_item_id=initial["work_item_id"],
                work_item_db_id=initial["work_item_db_id"], attempt=spec["attempt"], base_commit_sha=spec["base_commit_sha"],
                spec=dict(spec), status="QUEUED", runtime_backend=initial["runtime_backend"],
                pull_request=connection.execute(select(_task_executions.c.pull_request).where(
                    _task_executions.c.execution_id == spec["continuation"]["previous_execution_id"])).scalar_one(),
                created_at=_now()))
            connection.execute(insert(_conversation_turns).values(session_id=session_id, execution_id=execution_id))
            connection.execute(insert(_conversation_messages).values(session_id=session_id, execution_id=execution_id,
                role="user", content=redact_output(spec["continuation"]["message"]), created_at=_now()))

    def finalize_conversation_turn(self, execution_id: str) -> None:
        """Publish task and conversation results before runtime cleanup."""
        with self._engine.begin() as connection:
            session = connection.execute(select(_agent_conversations).join(_conversation_turns,
                _conversation_turns.c.session_id == _agent_conversations.c.id).where(
                _conversation_turns.c.execution_id == execution_id)).mappings().first()
            if session is None or session["last_execution_id"] != execution_id:
                return
            execution = connection.execute(select(_task_executions).where(
                _task_executions.c.execution_id == execution_id)).mappings().one()
            if execution["status"] in {"QUEUED", "RUNNING"}:
                raise ValueError("Cannot finalize an active conversation turn")
            checkpoint = connection.execute(select(_session_checkpoints.c.metadata).where(
                _session_checkpoints.c.execution_id == execution_id)).scalar_one_or_none()
            agents = connection.execute(select(_agent_runs).join(_step_runs, _agent_runs.c.step_run_id == _step_runs.c.id)
                .join(_workflow_runs, _step_runs.c.workflow_run_id == _workflow_runs.c.id).where(
                _workflow_runs.c.execution_id == execution_id).order_by(_agent_runs.c.id)).mappings().all()
            resumed = execution["spec"].get("continuation")
            self._require_conversation_checkpoint(connection, execution_id)
            agent = next((a for a in reversed(agents) if checkpoint and a["session_id"] == checkpoint["provider_session_id"]), None)
            if checkpoint and agent is None and resumed is None:
                raise ValueError("Provider checkpoint does not match a recorded agent invocation")
            if agent is None:
                agent = next((a for a in reversed(agents) if a["role"] == CONVERSATION_AGENT_ROLE), None)
            if agent and agent["raw_output"].strip() and not connection.execute(select(_conversation_messages.c.id).where(
                _conversation_messages.c.execution_id == execution_id, _conversation_messages.c.role == "assistant")).first():
                connection.execute(insert(_conversation_messages).values(session_id=session["id"], execution_id=execution_id,
                    role="assistant", content=agent["raw_output"], created_at=_now()))
            values = {"active_execution_id": None, "updated_at": _now(),
                      "checkpoint_execution_id": execution_id if checkpoint else None}
            if checkpoint:
                values.update(provider=checkpoint["provider"], provider_session_id=checkpoint["provider_session_id"],
                              agent_role=agent["role"] if agent else resumed["agent_role"])
            elif resumed:
                # A failed turn with unknown provider state must never resume an older checkpoint silently.
                values.update(
                    provider=agent["backend"] if agent else session["provider"],
                    provider_session_id=agent["session_id"] if agent else None,
                )
            elif agent:
                values.update(
                    provider=agent["backend"],
                    provider_session_id=agent["session_id"],
                )
            connection.execute(update(_agent_conversations).where(_agent_conversations.c.id == session["id"]).values(**values))
            self._prune_conversation_checkpoints(connection, session["id"])

    def _require_conversation_checkpoint(self, connection: Connection, execution_id: str) -> None:
        execution = connection.execute(select(_task_executions).join(_conversation_turns,
            _conversation_turns.c.execution_id == _task_executions.c.execution_id).where(
            _task_executions.c.execution_id == execution_id)).mappings().first()
        if execution is None or execution["runtime_backend"] not in {"docker", "kubernetes"}:
            return
        resumable = connection.execute(select(_agent_runs.c.id).join(_step_runs,
            _agent_runs.c.step_run_id == _step_runs.c.id).join(_workflow_runs,
            _step_runs.c.workflow_run_id == _workflow_runs.c.id).where(
            _workflow_runs.c.execution_id == execution_id, _agent_runs.c.backend == "codex_cli",
            _agent_runs.c.role == CONVERSATION_AGENT_ROLE, _agent_runs.c.session_id.is_not(None)).limit(1)).first()
        checkpoint = connection.execute(select(_session_checkpoints.c.execution_id).where(
            _session_checkpoints.c.execution_id == execution_id)).first()
        if (resumable or execution["spec"].get("continuation") and execution["runtime_id"]) and checkpoint is None:
            raise ValueError("Provider checkpoint has not been durably persisted")

    def adopt_legacy_connection(self, source: str, connection_id: str) -> int:
        """Assign legacy default-scoped history to one explicitly known connection.

        Composition must call this only when ownership is unambiguous. Conflicting
        cursor state is rejected; adoption never picks which cursor wins.
        """
        RunIdentity(source, connection_id, "validation")
        if connection_id == "default":
            return 0
        with self._engine.begin() as connection:
            legacy_ids = select(_poll_cursors.c.external_id).where(
                _poll_cursors.c.source == source,
                _poll_cursors.c.connection_id == "default",
            )
            conflict = connection.execute(
                select(_poll_cursors.c.external_id)
                .where(
                    _poll_cursors.c.source == source,
                    _poll_cursors.c.connection_id == connection_id,
                    _poll_cursors.c.external_id.in_(legacy_ids),
                )
                .limit(1)
            ).first()
            if conflict is not None:
                raise ValueError(
                    "Legacy polling cursors conflict with connection-scoped state"
                )
            count = 0
            for table in (
                _poll_cursors,
                _work_items,
                _workspace_retention,
                _bug_followups,
            ):
                result = connection.execute(
                    update(table)
                    .where(
                        table.c.source == source,
                        table.c.connection_id == "default",
                    )
                    .values(connection_id=connection_id)
                )
                count += result.rowcount
            return count

    def request_fix(self, request: "NormalizedFixRequest") -> None:
        identity = request.identity
        with self._engine.begin() as connection:
            where_request = (
                _pr_fixes.c.source == identity.source,
                _pr_fixes.c.connection_id == identity.connection_id,
                _pr_fixes.c.external_id == identity.external_id,
                _pr_fixes.c.comment_id == request.comment_id,
            )
            previous = (
                connection.execute(select(_pr_fixes).where(*where_request))
                .mappings()
                .first()
            )
            if previous is not None:
                if (
                    previous["occurrence_id"] != request.occurrence_id
                    and previous["status"] == "DONE"
                    and previous["retryable"]
                ):
                    connection.execute(
                        update(_pr_fixes)
                        .where(*where_request)
                        .where(_pr_fixes.c.status == "DONE")
                        .values(
                            occurrence_id=request.occurrence_id,
                            payload=_redact_json(dict(request.payload)),
                            status="PENDING",
                            delivery={},
                            result=None,
                            retryable=0,
                        )
                    )
                return
            connection.execute(
                insert(_pr_fixes).values(
                    source=identity.source,
                    connection_id=identity.connection_id,
                    external_id=identity.external_id,
                    comment_id=request.comment_id,
                    occurrence_id=request.occurrence_id,
                    payload=_redact_json(dict(request.payload)),
                    status="PENDING",
                    delivery={},
                    retryable=0,
                )
            )

    def pending_fixes(self, identity: RunIdentity) -> list[dict[str, Any]]:
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(_pr_fixes)
                .where(_pr_fixes.c.source == identity.source)
                .where(_pr_fixes.c.connection_id == identity.connection_id)
                .where(_pr_fixes.c.external_id == identity.external_id)
                .where(_pr_fixes.c.status.in_(("PENDING", "COMMITTED", "RESULT_READY")))
                .order_by(_pr_fixes.c.comment_id)
            )
            return [dict(row._mapping) for row in rows]

    def claim_fix(
        self, identity: RunIdentity, comment_id: str
    ) -> dict[str, Any] | None:
        with self._engine.begin() as connection:
            where_request = (
                _pr_fixes.c.source == identity.source,
                _pr_fixes.c.connection_id == identity.connection_id,
                _pr_fixes.c.external_id == identity.external_id,
                _pr_fixes.c.comment_id == comment_id,
            )
            claimed = connection.execute(
                update(_pr_fixes)
                .where(*where_request)
                .where(_pr_fixes.c.status.in_(("PENDING", "COMMITTED", "RESULT_READY")))
                .values(status="RUNNING", claimed_status=_pr_fixes.c.status)
            )
            if claimed.rowcount != 1:
                return None
            row = (
                connection.execute(select(_pr_fixes).where(*where_request))
                .mappings()
                .one()
            )
            request = dict(row)
            request["status"] = request["claimed_status"]
            request["claimed_status"] = None
            return request

    def release_fix_claim(self, identity: RunIdentity, comment_id: str) -> None:
        with self._engine.begin() as connection:
            connection.execute(
                update(_pr_fixes)
                .where(_pr_fixes.c.source == identity.source)
                .where(_pr_fixes.c.connection_id == identity.connection_id)
                .where(_pr_fixes.c.external_id == identity.external_id)
                .where(_pr_fixes.c.comment_id == comment_id)
                .where(_pr_fixes.c.status == "RUNNING")
                .where(_pr_fixes.c.claimed_status.is_not(None))
                .values(status=_pr_fixes.c.claimed_status, claimed_status=None)
            )

    def recover_fix_claims(self, source: str, connection_id: str) -> None:
        """Release abandoned claims for one configured provider connection."""
        RunIdentity(source, connection_id, "fix-claim-recovery")
        with self._engine.begin() as connection:
            connection.execute(
                update(_pr_fixes)
                .where(_pr_fixes.c.source == source)
                .where(_pr_fixes.c.connection_id == connection_id)
                .where(_pr_fixes.c.status == "RUNNING")
                .where(_pr_fixes.c.claimed_status.is_not(None))
                .values(status=_pr_fixes.c.claimed_status, claimed_status=None)
            )

    def fix_identities_with_pending(self) -> list[RunIdentity]:
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(
                    _pr_fixes.c.source,
                    _pr_fixes.c.connection_id,
                    _pr_fixes.c.external_id,
                )
                .distinct()
                .where(
                    _pr_fixes.c.status.in_(
                        ("PENDING", "RUNNING", "COMMITTED", "RESULT_READY")
                    )
                )
            )
            return [
                RunIdentity(row.source, row.connection_id, row.external_id)
                for row in rows
            ]

    def update_fix(
        self,
        identity: RunIdentity,
        comment_id: str,
        status: str,
        *,
        delivery: dict[str, Any] | None = None,
        result: str | None = None,
        retryable: bool | None = None,
    ) -> None:
        values: dict[str, Any] = {"status": status, "claimed_status": None}
        if delivery is not None:
            values["delivery"] = _redact_json(delivery)
        if result is not None:
            values["result"] = redact_output(result)
        if retryable is not None:
            values["retryable"] = int(retryable)
        with self._engine.begin() as connection:
            connection.execute(
                update(_pr_fixes)
                .where(_pr_fixes.c.source == identity.source)
                .where(_pr_fixes.c.connection_id == identity.connection_id)
                .where(_pr_fixes.c.external_id == identity.external_id)
                .where(_pr_fixes.c.comment_id == comment_id)
                .values(**values)
            )

    def __init__(
        self, database: Path | str | URL, *, initialize_schema: bool = True,
        on_event: Callable[[int], None] | None = None,
        checkpoint_max_bytes: int = DEFAULT_CHECKPOINT_LIMIT,
        checkpoint_retention_count: int = DEFAULT_CHECKPOINT_RETENTION,
    ):
        if type(checkpoint_max_bytes) is not int or not 0 < checkpoint_max_bytes <= 64 * 1024 * 1024:
            raise ValueError("agent_sessions.checkpoint_max_bytes must be between 1 and 67108864")
        self.checkpoint_max_bytes = checkpoint_max_bytes
        if type(checkpoint_retention_count) is not int or not 0 <= checkpoint_retention_count <= 100:
            raise ValueError("agent_sessions.checkpoint_retention_count must be between 0 and 100")
        self.checkpoint_retention_count = checkpoint_retention_count
        self._on_event = on_event
        database_url: str | URL
        if isinstance(database, URL) or isinstance(database, str) and "://" in database:
            database_url = database
        else:
            db_path = Path(database)
            db_path.parent.mkdir(parents=True, exist_ok=True)
            database_url = URL.create("sqlite", database=str(db_path))
        self._engine = create_engine(database_url, poolclass=NullPool)

        self._sqlite_runner_write_lock: AbstractContextManager[Any] = nullcontext()
        if self._engine.dialect.name == "sqlite":
            _configure_sqlite_transactions(self._engine)
            # Event imports and checkpoint PUTs reach this store on different
            # threads; SQLite permits only one writer at a time.
            self._sqlite_runner_write_lock = RLock()

        if not initialize_schema:
            return
        _metadata.create_all(self._engine)
        with self._engine.begin() as connection:
            tables = set(sqlalchemy_inspect(connection).get_table_names())
            if "work_items" in tables:
                item_columns = {
                    column["name"]
                    for column in sqlalchemy_inspect(connection).get_columns(
                        "work_items"
                    )
                }
                if "connection_id" not in item_columns:
                    connection.exec_driver_sql(
                        "ALTER TABLE work_items ADD COLUMN connection_id VARCHAR "
                        "NOT NULL DEFAULT 'default'"
                    )
                if "kind" not in item_columns:
                    connection.exec_driver_sql(
                        "ALTER TABLE work_items ADD COLUMN kind VARCHAR NOT NULL DEFAULT 'change'"
                    )
            if "workflow_runs" in tables:
                columns = {
                    column["name"]
                    for column in sqlalchemy_inspect(connection).get_columns(
                        "workflow_runs"
                    )
                }
                if "gate_status" not in columns:
                    connection.exec_driver_sql(
                        "ALTER TABLE workflow_runs ADD COLUMN gate_status VARCHAR"
                    )
                for name, sql_type in (
                    ("workflow_family", "VARCHAR"),
                    ("parent_run_id", "INTEGER"),
                    ("group_id", "VARCHAR"),
                    ("execution_kind", "VARCHAR"),
                ):
                    if name not in columns:
                        connection.exec_driver_sql(
                            f"ALTER TABLE workflow_runs ADD COLUMN {name} {sql_type}"
                        )
                if "execution_id" not in columns:
                    connection.exec_driver_sql(
                        "ALTER TABLE workflow_runs ADD COLUMN execution_id VARCHAR"
                    )
                if "error" not in columns:
                    connection.exec_driver_sql(
                        "ALTER TABLE workflow_runs ADD COLUMN error VARCHAR"
                    )
            if "step_runs" in tables:
                step_columns = {
                    column["name"]
                    for column in sqlalchemy_inspect(connection).get_columns(
                        "step_runs"
                    )
                }
                if "error" not in step_columns:
                    connection.exec_driver_sql(
                        "ALTER TABLE step_runs ADD COLUMN error VARCHAR"
                    )
            if "task_executions" in tables:
                execution_columns = {
                    column["name"]
                    for column in sqlalchemy_inspect(connection).get_columns(
                        "task_executions"
                    )
                }
                for name, sql_type in (
                    ("runtime_backend", "VARCHAR"),
                    ("runtime_id", "VARCHAR"),
                    ("runtime_metadata", "JSON"),
                    ("runtime_cleaned_at", "VARCHAR"),
                    ("tracker_finalized_at", "VARCHAR"),
                    ("pull_request", "JSON"),
                    ("work_item_db_id", "INTEGER"),
                    ("validation_status", "VARCHAR NOT NULL DEFAULT 'UNKNOWN'"),
                    ("publication_status", "VARCHAR NOT NULL DEFAULT 'UNKNOWN'"),
                    ("result_branch", "VARCHAR"),
                    ("result_commit_sha", "VARCHAR"),
                ):
                    if name not in execution_columns:
                        connection.exec_driver_sql(
                            f"ALTER TABLE task_executions ADD COLUMN {name} {sql_type}"
                        )
            # Older Docker executions carried host paths that recovery no longer needs.
            for row in connection.execute(select(
                _task_executions.c.execution_id, _task_executions.c.runtime_metadata,
            ).where(_task_executions.c.runtime_backend == "docker")):
                metadata = row.runtime_metadata
                if isinstance(metadata, dict) and "local_context" in metadata:
                    connection.execute(update(_task_executions).where(
                        _task_executions.c.execution_id == row.execution_id,
                    ).values(runtime_metadata={key: value for key, value in metadata.items() if key != "local_context"}))
            if "agent_runs" in tables:
                agent_columns = {
                    column["name"]
                    for column in sqlalchemy_inspect(connection).get_columns(
                        "agent_runs"
                    )
                }
                if "session_id" not in agent_columns:
                    connection.exec_driver_sql(
                        "ALTER TABLE agent_runs ADD COLUMN session_id VARCHAR"
                    )
                if "active_pid" not in agent_columns:
                    connection.exec_driver_sql(
                        "ALTER TABLE agent_runs ADD COLUMN active_pid INTEGER"
                    )
            _migrate_pr_fixes(connection)
            _migrate_connection_scopes(connection)
            _backfill_legacy_task_executions(connection)
            # Historical completed bug gates are semantic evidence of their kind.
            if "kind" not in item_columns:
                connection.execute(
                    update(_work_items)
                    .where(
                        _work_items.c.id.in_(
                            select(_workflow_runs.c.work_item_id).where(
                                _workflow_runs.c.gate_status == "BUG_COMPLETED"
                            )
                        )
                    )
                    .values(kind=WorkKind.BUG.value)
                )

    def close(self) -> None:
        """Release the database engine and its pooled resources."""
        self._engine.dispose()

    @property
    def database_url(self) -> URL:
        """Expose the selected database to a sibling domain-specific store."""
        return self._engine.url

    def save_work_item(self, item: WorkItem) -> int:
        """Create a work item record; separate revisions retain separate history."""
        with self._engine.begin() as connection:
            return _insert_work_item(connection, item)

    @staticmethod
    def _native_request_key_hash(scope: str, idempotency_key: str) -> tuple[str, str]:
        if not isinstance(scope, str) or not scope.strip():
            raise ValueError("Native task scope must be a nonempty string")
        if not isinstance(idempotency_key, str) or not idempotency_key:
            raise ValueError("Native task idempotency key must be a nonempty string")
        return scope, hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()

    @staticmethod
    def _native_admission_from_connection(
        connection: Connection,
        scope: str,
        key_hash: str,
        request_hash: str,
    ) -> NativeTaskAdmission | None:
        row = connection.execute(
            select(
                _native_task_requests.c.request_hash,
                _native_task_requests.c.task_id,
                _native_task_requests.c.execution_id,
            ).where(
                _native_task_requests.c.scope == scope,
                _native_task_requests.c.key_hash == key_hash,
            )
        ).first()
        if row is None:
            return None
        if row.request_hash != request_hash:
            raise NativeTaskIdempotencyConflict(
                "Idempotency key was already used for a different native task request"
            )
        return NativeTaskAdmission(row.task_id, row.execution_id)

    def find_native_task_request(
        self, scope: str, idempotency_key: str, request_hash: str
    ) -> NativeTaskAdmission | None:
        """Resolve a retry before preparing a new execution contract."""
        scope, key_hash = self._native_request_key_hash(scope, idempotency_key)
        if not isinstance(request_hash, str) or len(request_hash) != 64:
            raise ValueError("Native task request hash must be a SHA-256 hex digest")
        if any(character not in "0123456789abcdef" for character in request_hash):
            raise ValueError("Native task request hash must be a SHA-256 hex digest")
        with self._engine.connect() as connection:
            return self._native_admission_from_connection(
                connection, scope, key_hash, request_hash
            )

    def admit_native_task(
        self,
        scope: str,
        idempotency_key: str,
        request_hash: str,
        task_id: str,
        execution_id: str,
        work_item: WorkItem,
        spec: Mapping[str, Any],
        runtime_policy: Mapping[str, Any],
        *,
        runtime_backend: str = "docker",
    ) -> NativeTaskAdmission:
        """Atomically persist a native task, its first attempt, and request key."""
        scope, key_hash = self._native_request_key_hash(scope, idempotency_key)
        existing = self.find_native_task_request(scope, idempotency_key, request_hash)
        if existing is not None:
            return existing
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError("Native task ID must be a nonempty string")
        if not isinstance(execution_id, str) or not execution_id.strip():
            raise ValueError("Native execution ID must be a nonempty string")
        if not isinstance(runtime_policy, Mapping):
            raise TypeError("Native task runtime policy must be an object")
        if work_item.source != "native_api" or work_item.connection_id != scope or work_item.external_id != task_id:
            raise ValueError("Native task, scope, and execution spec identities must match")
        base_commit_sha = _validate_native_execution_spec(
            scope, task_id, execution_id, spec, expected_attempt=1
        )
        try:
            with self._engine.begin() as connection:
                work_item_db_id = _insert_work_item(connection, work_item)
                _insert_native_execution(
                    connection,
                    execution_id=execution_id,
                    scope=scope,
                    task_id=task_id,
                    work_item_db_id=work_item_db_id,
                    attempt=1,
                    base_commit_sha=base_commit_sha,
                    spec=spec,
                    runtime_backend=runtime_backend,
                )
                _insert_native_task_request(
                    connection,
                    scope=scope,
                    key_hash=key_hash,
                    request_hash=request_hash,
                    task_id=task_id,
                    execution_id=execution_id,
                    runtime_policy=runtime_policy,
                )
        except IntegrityError:
            # The transaction above has rolled back before the winner is read.
            with self._engine.connect() as connection:
                winner = self._native_admission_from_connection(
                    connection, scope, key_hash, request_hash
                )
            if winner is not None:
                return winner
            raise
        return NativeTaskAdmission(task_id, execution_id)

    def retry_native_task(
        self,
        scope: str,
        idempotency_key: str,
        request_hash: str,
        task_id: str,
        execution_id: str,
        spec: Mapping[str, Any],
        runtime_policy: Mapping[str, Any],
        *,
        runtime_backend: str = "docker",
    ) -> NativeTaskAdmission:
        """Atomically admit the next attempt for a completed native task."""
        scope, key_hash = self._native_request_key_hash(scope, idempotency_key)
        existing = self.find_native_task_request(scope, idempotency_key, request_hash)
        if existing is not None:
            return existing
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError("Native task ID must be a nonempty string")
        if not isinstance(execution_id, str) or not execution_id.strip():
            raise ValueError("Native execution ID must be a nonempty string")
        if not isinstance(runtime_policy, Mapping):
            raise TypeError("Native task runtime policy must be an object")
        spec_attempt = spec.get("attempt") if isinstance(spec, Mapping) else None
        if isinstance(spec_attempt, bool) or not isinstance(spec_attempt, int) or spec_attempt < 2:
            raise ValueError("Native retry spec must contain a positive next attempt")
        base_commit_sha = _validate_native_execution_spec(
            scope, task_id, execution_id, spec, expected_attempt=spec_attempt
        )

        try:
            with self._sqlite_runner_write_lock, self._engine.begin() as connection:
                # This no-op update serializes read-then-insert retries on SQLite
                # and takes a row lock on PostgreSQL before checking the latest attempt.
                connection.execute(
                    update(_task_executions)
                    .where(_task_executions.c.source == "native_api")
                    .where(_task_executions.c.connection_id == scope)
                    .where(_task_executions.c.work_item_id == task_id)
                    .values(execution_id=_task_executions.c.execution_id)
                )
                winner = self._native_admission_from_connection(
                    connection, scope, key_hash, request_hash
                )
                if winner is not None:
                    return winner
                latest = connection.execute(
                    select(_task_executions)
                    .where(_task_executions.c.source == "native_api")
                    .where(_task_executions.c.connection_id == scope)
                    .where(_task_executions.c.work_item_id == task_id)
                    .order_by(_task_executions.c.attempt.desc())
                    .limit(1)
                ).mappings().first()
                if latest is None:
                    raise ValueError("Native task does not exist in this scope")
                if latest["status"] not in {
                    "SUCCESS",
                    "FAILED",
                    "CANCELLED",
                    "INTERRUPTED",
                }:
                    raise NativeTaskAttemptConflict(
                        "Cannot retry a native task until its latest attempt is terminal"
                    )
                expected_attempt = latest["attempt"] + 1
                if spec_attempt != expected_attempt:
                    raise NativeTaskAttemptConflict(
                        "Native task changed; refresh its latest attempt before retrying"
                    )
                work_item_db_id = latest["work_item_db_id"]
                if isinstance(work_item_db_id, bool) or not isinstance(work_item_db_id, int):
                    raise TypeError("Native task has no durable work item record")
                _insert_native_execution(
                    connection,
                    execution_id=execution_id,
                    scope=scope,
                    task_id=task_id,
                    work_item_db_id=work_item_db_id,
                    attempt=spec_attempt,
                    base_commit_sha=base_commit_sha,
                    spec=spec,
                    runtime_backend=runtime_backend,
                )
                _insert_native_task_request(
                    connection,
                    scope=scope,
                    key_hash=key_hash,
                    request_hash=request_hash,
                    task_id=task_id,
                    execution_id=execution_id,
                    runtime_policy=runtime_policy,
                )
        except IntegrityError as error:
            with self._engine.connect() as connection:
                winner = self._native_admission_from_connection(
                    connection, scope, key_hash, request_hash
                )
                if winner is not None:
                    return winner
                latest_attempt = connection.execute(
                    select(_task_executions.c.attempt, _task_executions.c.status)
                    .where(_task_executions.c.source == "native_api")
                    .where(_task_executions.c.connection_id == scope)
                    .where(_task_executions.c.work_item_id == task_id)
                    .order_by(_task_executions.c.attempt.desc())
                    .limit(1)
                ).first()
            if latest_attempt is not None and (
                latest_attempt.attempt >= spec_attempt
                or latest_attempt.status in {"QUEUED", "RUNNING"}
            ):
                raise NativeTaskAttemptConflict(
                    "Native task changed; refresh its latest attempt before retrying"
                ) from error
            raise
        return NativeTaskAdmission(task_id, execution_id)

    def cancel_queued_native_execution(self, scope: str, execution_id: str) -> bool:
        """Cancel one scoped native attempt only if it is still queued."""
        with self._engine.begin() as connection:
            result = connection.execute(
                update(_task_executions)
                .where(_task_executions.c.execution_id == execution_id)
                .where(_task_executions.c.source == "native_api")
                .where(_task_executions.c.connection_id == scope)
                .where(_task_executions.c.status == "QUEUED")
                .values(status="CANCELLED", finished_at=_now())
            )
        return result.rowcount == 1

    def start_workflow(
        self,
        work_item_id: int,
        workflow_name: str,
        *,
        workflow_family: str | None = None,
        parent_run_id: int | None = None,
        group_id: str | None = None,
        execution_kind: str | None = None,
        execution_id: str | None = None,
    ) -> int:
        with self._engine.begin() as connection:
            return _insert_id(
                connection,
                _workflow_runs,
                work_item_id=work_item_id,
                workflow_name=workflow_name,
                status="RUNNING",
                workflow_family=workflow_family,
                parent_run_id=parent_run_id,
                group_id=group_id,
                execution_kind=execution_kind,
                execution_id=execution_id,
                started_at=_now(),
            )

    def next_task_execution_attempt(
        self, identity: RunIdentity
    ) -> int:
        """Return the next durable attempt number for one external work item."""
        with self._engine.connect() as connection:
            latest = connection.execute(
                select(func.max(_task_executions.c.attempt))
                .where(_task_executions.c.source == identity.source)
                .where(_task_executions.c.connection_id == identity.connection_id)
                .where(_task_executions.c.work_item_id == identity.external_id)
            ).scalar_one()
        return (latest or 0) + 1

    def create_task_execution(
        self,
        execution_id: str,
        identity: RunIdentity,
        attempt: int,
        base_commit_sha: str,
        spec: dict[str, Any],
        *,
        work_item_db_id: int | None = None,
    ) -> None:
        """Persist the portable execution contract before a runner is launched."""
        if attempt < 1:
            raise ValueError("Task execution attempt must be positive")
        try:
            with self._engine.begin() as connection:
                connection.execute(
                    insert(_task_executions).values(
                        execution_id=execution_id,
                        source=identity.source,
                        connection_id=identity.connection_id,
                        work_item_id=identity.external_id,
                        work_item_db_id=work_item_db_id,
                        attempt=attempt,
                        base_commit_sha=base_commit_sha,
                        spec=spec,
                        status="QUEUED",
                        created_at=_now(),
                    )
                )
        except IntegrityError as error:
            with self._engine.connect() as connection:
                claimed = connection.execute(
                    select(_task_executions.c.execution_id)
                    .where(_task_executions.c.source == identity.source)
                    .where(_task_executions.c.connection_id == identity.connection_id)
                    .where(_task_executions.c.work_item_id == identity.external_id)
                    .where(_task_executions.c.attempt == attempt)
                ).scalar_one_or_none()
            if claimed is not None and claimed != execution_id:
                raise TaskExecutionAttemptConflict(
                    "Task execution attempt was claimed concurrently"
                ) from error
            raise

    def update_task_execution(
        self, execution_id: str, status: str, error: str | None = None
    ) -> None:
        """Advance the lifecycle of a persisted execution attempt."""
        if status not in {"RUNNING", "SUCCESS", "FAILED", "CANCELLED"}:
            raise ValueError("Unsupported task execution status")
        values: dict[str, Any] = {"status": status, "error": error}
        if status == "RUNNING":
            values["started_at"] = _now()
            expected_status = "QUEUED"
        else:
            values["finished_at"] = _now()
            expected_status = "RUNNING"
        with self._engine.begin() as connection:
            result = connection.execute(
                update(_task_executions)
                .where(_task_executions.c.execution_id == execution_id)
                .where(_task_executions.c.status == expected_status)
                .values(**values)
            )
            if result.rowcount != 1:
                raise ValueError("Task execution status transition is invalid")

    def finish_task_execution(
        self, execution_id: str, status: str, error: str | None = None
    ) -> None:
        """Close the execution and any child workflow/step left running atomically."""
        if status not in {"SUCCESS", "FAILED", "CANCELLED", "INTERRUPTED"}:
            raise ValueError("Unsupported terminal task execution status")
        safe_error = redact_output(error)[-4000:] if error else None
        timestamp = _now()
        child_status = "INTERRUPTED" if status in {"CANCELLED", "INTERRUPTED"} else "FAILED"
        child_error = safe_error or (
            "Runner terminated before workflow state was finalized"
        )
        with self._engine.begin() as connection:
            self._require_conversation_checkpoint(connection, execution_id)
            result = connection.execute(
                update(_task_executions)
                .where(_task_executions.c.execution_id == execution_id)
                .where(_task_executions.c.status.in_(("QUEUED", "RUNNING")))
                .values(status=status, error=safe_error, finished_at=timestamp)
            )
            if result.rowcount != 1:
                existing = connection.execute(select(_task_executions.c.status).where(
                    _task_executions.c.execution_id == execution_id
                )).scalar_one_or_none()
                if existing != status:
                    raise ValueError("Task execution status transition is invalid")
            running_workflows = select(_workflow_runs.c.id).where(
                _workflow_runs.c.execution_id == execution_id,
                _workflow_runs.c.status == "RUNNING",
            )
            connection.execute(
                update(_step_runs)
                .where(_step_runs.c.workflow_run_id.in_(running_workflows))
                .where(_step_runs.c.status == "RUNNING")
                .values(
                    status=child_status,
                    error=child_error,
                    finished_at=timestamp,
                )
            )
            connection.execute(
                update(_workflow_runs)
                .where(_workflow_runs.c.execution_id == execution_id)
                .where(_workflow_runs.c.status == "RUNNING")
                .values(
                    status=child_status,
                    error=child_error,
                    finished_at=timestamp,
                )
            )

    def apply_runner_event(self, value: Mapping[str, Any]) -> bool:
        """Atomically persist a runtime event and update its durable projections."""
        from app.runtime.events import RunnerEvent

        event = RunnerEvent.model_validate(dict(value))
        payload = _redact_json(event.payload)
        if event.type == "task_report":
            from app.runtime.reporting import task_report

            task_report.validate_python(payload)
        canonical = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )
        payload_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        if event.type == "execution_history":
            runs, events = _runner_history_rows(payload)
            stored_payload = {"run_count": len(runs), "event_count": len(events)}
        else:
            stored_payload = payload
        with self._sqlite_runner_write_lock, self._engine.begin() as connection:
            execution = connection.execute(
                select(_task_executions.c.execution_id).where(
                    _task_executions.c.execution_id == event.execution_id
                )
            ).scalar_one_or_none()
            if execution is None:
                raise ValueError("Runner event does not match a persisted execution")
            existing = connection.execute(
                select(_runner_events.c.payload_hash)
                .where(_runner_events.c.execution_id == event.execution_id)
                .where(_runner_events.c.sequence == event.sequence)
            ).scalar_one_or_none()
            if existing is not None:
                if existing != payload_hash:
                    raise ValueError("Runner event sequence was reused with new data")
                return False
            connection.execute(
                insert(_runner_events).values(
                    execution_id=event.execution_id,
                    sequence=event.sequence,
                    schema_version=event.schema_version,
                    type=event.type,
                    payload=stored_payload,
                    payload_hash=payload_hash,
                    received_at=_now(),
                )
            )
            if event.type == "execution_history":
                self._import_runner_history(
                    connection, event.execution_id, payload
                )
            elif event.type == "execution_history_end":
                history = self._assemble_runner_history(connection, event)
                self._import_runner_history(
                    connection, event.execution_id, history
                )
                if history.get("session_checkpoint") is not None:
                    # Keep replay hashes, but retain the binary checkpoint only
                    # once after its transaction commits. Unfinished transfers
                    # still keep all chunks for crash recovery.
                    connection.execute(update(_runner_events).where(
                        _runner_events.c.execution_id == event.execution_id,
                        _runner_events.c.type == "execution_history_chunk",
                        _runner_events.c.sequence < event.sequence,
                    ).values(payload={"imported": True}))
            elif event.type == "registry" and payload.get("operation") == "update":
                self._project_runner_outcome(connection, event.execution_id, payload.get("fields", {}))
        return True

    def _project_runner_outcome(
        self, connection: Connection, execution_id: str, fields: Mapping[str, Any]
    ) -> None:
        values: dict[str, Any] = {}
        tests = fields.get("tests_status")
        if tests in {"RUNNING", "PASS", "FAILED"}:
            values["validation_status"] = tests
        push = fields.get("push_status")
        if push in {"RUNNING", "SUCCESS", "FAILED"}:
            values["publication_status"] = {
                "RUNNING": "PUSHING", "SUCCESS": "PUSHED", "FAILED": "FAILED",
            }[push]
        for source, target in (("branch", "result_branch"), ("commit_sha", "result_commit_sha")):
            if isinstance(fields.get(source), str):
                values[target] = fields[source]
        if values:
            connection.execute(update(_task_executions)
                               .where(_task_executions.c.execution_id == execution_id).values(**values))

    def _assemble_runner_history(self, connection: Connection, event) -> Mapping[str, Any]:
        """Assemble committed frames; an incomplete transfer cannot commit its end."""
        header = connection.execute(
            select(_runner_events)
            .where(_runner_events.c.execution_id == event.execution_id)
            .where(_runner_events.c.type == "execution_history_start")
            .where(_runner_events.c.sequence < event.sequence)
            .order_by(_runner_events.c.sequence.desc()).limit(1)
        ).mappings().first()
        if header is None:
            raise ValueError("Runner history has no header")
        count = header["payload"].get("chunks")
        if isinstance(count, bool) or not isinstance(count, int) or not 0 < count <= 100_000:
            raise ValueError("Runner history chunk count is invalid")
        rows = connection.execute(
            select(_runner_events.c.payload)
            .where(_runner_events.c.execution_id == event.execution_id)
            .where(_runner_events.c.type == "execution_history_chunk")
            .where(_runner_events.c.sequence > header["sequence"])
            .where(_runner_events.c.sequence < event.sequence)
            .order_by(_runner_events.c.sequence)
        ).scalars().all()
        if len(rows) != count or type(event.payload.get("chunks")) is not int or event.payload["chunks"] != count:
            raise ValueError("Runner history is incomplete")
        for index, row in enumerate(rows):
            if type(row.get("index")) is not int or row["index"] != index or not isinstance(row.get("data"), str):
                raise ValueError("Runner history chunk is invalid")
        encoded = "".join(row["data"] for row in rows)
        if hashlib.sha256(encoded.encode("utf-8")).hexdigest() != header["payload"].get("sha256"):
            raise ValueError("Runner history checksum mismatch")
        return _require_mapping(json.loads(encoded), "history")

    def runner_report_published(self, execution_id: str, sequence: int) -> bool:
        with self._engine.connect() as connection:
            return connection.execute(select(_runner_report_deliveries.c.sequence).where(
                _runner_report_deliveries.c.execution_id == execution_id,
                _runner_report_deliveries.c.sequence == sequence,
            )).scalar_one_or_none() is not None

    def get_native_task_reports(
        self, scope: str, execution_id: str
    ) -> list[dict[str, Any]] | None:
        """Return validated durable reports when the execution belongs to scope."""
        with self._engine.connect() as connection:
            is_scoped_native = connection.execute(
                select(_native_task_requests.c.execution_id)
                .join(
                    _task_executions,
                    _task_executions.c.execution_id
                    == _native_task_requests.c.execution_id,
                )
                .where(_native_task_requests.c.scope == scope)
                .where(_task_executions.c.source == "native_api")
                .where(_task_executions.c.execution_id == execution_id)
            ).scalar_one_or_none()
            if is_scoped_native is None:
                return None
            rows = connection.execute(
                select(_runner_events.c.sequence, _runner_events.c.payload)
                .where(_runner_events.c.execution_id == execution_id)
                .where(_runner_events.c.type == "task_report")
                .order_by(_runner_events.c.sequence)
            ).mappings().all()
        from app.runtime.reporting import task_report

        return [
            {
                "sequence": row["sequence"],
                "payload": task_report.validate_python(row["payload"]).model_dump(
                    mode="json"
                ),
            }
            for row in rows
        ]

    def runner_failure_reported(self, execution_id: str) -> bool:
        if self.runner_report_published(execution_id, 0):
            return True
        with self._engine.connect() as connection:
            rows = connection.execute(select(_runner_events.c.payload).join(
                _runner_report_deliveries,
                (_runner_events.c.execution_id == _runner_report_deliveries.c.execution_id)
                & (_runner_events.c.sequence == _runner_report_deliveries.c.sequence),
            ).where(_runner_events.c.execution_id == execution_id,
                    _runner_events.c.type == "task_report")).scalars()
            return any(row.get("operation") == "failed" for row in rows)

    def mark_runner_report_published(self, execution_id: str, sequence: int) -> None:
        with self._engine.begin() as connection:
            _upsert(connection, _runner_report_deliveries, {
                "execution_id": execution_id, "sequence": sequence, "published_at": _now(),
            }, ["execution_id", "sequence"])

    def runner_workflow_id(self, execution_id: str, runner_id: int) -> int | None:
        with self._engine.connect() as connection:
            return connection.execute(select(_runner_entities.c.host_id).where(
                _runner_entities.c.execution_id == execution_id,
                _runner_entities.c.entity == "workflow",
                _runner_entities.c.runner_id == runner_id,
            )).scalar_one_or_none()

    def export_execution_history(
        self, execution_id: str
    ) -> dict[str, Any]:
        """Return only workflow rows belonging to one disposable worker execution."""
        return self._export_runner_history(execution_id)

    def export_runner_change(self, execution_id: str, event_id: int) -> dict[str, Any]:
        """Export the event and affected rows, without resending previous output."""
        with self._engine.connect() as connection:
            change = connection.execute(
                select(_events).where(_events.c.id == event_id)
            ).mappings().one()
        return self._export_runner_history(execution_id, dict(change))

    def _export_runner_history(
        self, execution_id: str, change: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        with self._engine.connect() as connection:
            run_query = (
                select(_workflow_runs)
                .where(_workflow_runs.c.execution_id == execution_id)
                .order_by(_workflow_runs.c.id)
            )
            if change is not None:
                run_query = run_query.where(
                    _workflow_runs.c.id == change["payload"].get("run_id")
                )
            runs = connection.execute(run_query).mappings()
            snapshots: list[dict[str, Any]] = []
            local_work_item_ids: set[int] = set()
            for row in runs:
                run = dict(row)
                local_run_id = run["id"]
                local_work_item_ids.add(run["work_item_id"])
                step_query = (
                    select(_step_runs)
                    .where(_step_runs.c.workflow_run_id == local_run_id)
                    .order_by(_step_runs.c.id)
                )
                if change is not None:
                    payload = change["payload"]
                    if "step_run_id" in payload:
                        step_query = step_query.where(_step_runs.c.id == payload["step_run_id"])
                    elif "step_id" in payload:
                        step_query = step_query.where(_step_runs.c.step_id == payload["step_id"])
                    else:
                        step_query = step_query.where(false())
                steps = connection.execute(step_query).mappings()
                run["steps"] = []
                run["agent_runs"] = []
                for step_row in steps:
                    step = dict(step_row)
                    run["steps"].append(step)
                    agent_rows = connection.execute(
                        select(_agent_runs)
                        .where(_agent_runs.c.step_run_id == step["id"])
                        .order_by(_agent_runs.c.id)
                    ).mappings()
                    run["agent_runs"].extend(dict(agent) for agent in agent_rows)
                snapshots.append(run)
            event_rows: list[dict[str, Any]] = []
            for work_item_id in sorted(local_work_item_ids):
                event_query = (
                    select(_events)
                    .where(_events.c.work_item_id == work_item_id)
                    .order_by(_events.c.id)
                )
                if change is not None:
                    event_query = event_query.where(_events.c.id == change["id"])
                rows = connection.execute(
                    event_query
                ).mappings()
                event_rows.extend(dict(row) for row in rows)
        return {
            "runs": snapshots,
            "events": event_rows,
        }

    def _import_runner_history(
        self, connection: Connection, execution_id: str, payload: Mapping[str, Any]
    ) -> None:
        if "session_checkpoint" in payload:
            raise ValueError("Runner history cannot contain provider checkpoints")
        runs, events = _runner_history_rows(payload)
        work_item_db_id = connection.execute(
            select(_task_executions.c.work_item_db_id).where(
                _task_executions.c.execution_id == execution_id
            )
        ).scalar_one_or_none()
        if isinstance(work_item_db_id, bool) or not isinstance(work_item_db_id, int):
            raise ValueError("Execution has no durable work item record")
        existing_entities = connection.execute(
            select(_runner_entities).where(_runner_entities.c.execution_id == execution_id)
        ).mappings().all()
        if connection.execute(
            select(_work_items.c.id).where(_work_items.c.id == work_item_db_id)
        ).scalar_one_or_none() is None:
            raise ValueError("Runner history refers to an unknown work item")
        if not existing_entities and connection.execute(
            select(_workflow_runs.c.id)
            .where(_workflow_runs.c.execution_id == execution_id)
            .limit(1)
        ).scalar_one_or_none() is not None:
            return

        entity_ids = {
            (row["entity"], row["runner_id"]): row["host_id"] for row in existing_entities
        }

        def merge(entity: str, table: Table, runner_id: int, **values: Any) -> int:
            key = (entity, runner_id)
            host_id = entity_ids.get(key)
            if host_id is None:
                host_id = _insert_id(connection, table, **values)
                connection.execute(insert(_runner_entities).values(
                    execution_id=execution_id, entity=entity, runner_id=runner_id, host_id=host_id
                ))
                entity_ids[key] = host_id
            else:
                connection.execute(update(table).where(table.c.id == host_id).values(**values))
            return host_id

        run_ids = {key[1]: value for key, value in entity_ids.items() if key[0] == "workflow"}
        step_ids = {key[1]: value for key, value in entity_ids.items() if key[0] == "step"}
        for raw_run in runs:
            run = _require_mapping(raw_run, "workflow run")
            old_id = _required_int(run.get("id"), "workflow run id")
            values = {
                "work_item_id": work_item_db_id,
                "workflow_name": _required_string(run.get("workflow_name"), "workflow name"),
                "status": _required_string(run.get("status"), "workflow status"),
                "workflow_family": run.get("workflow_family"),
                "parent_run_id": run.get("parent_run_id"),
                "group_id": run.get("group_id"),
                "execution_kind": run.get("execution_kind"),
                "execution_id": execution_id,
                "gate_status": run.get("gate_status"),
                "current_step": run.get("current_step"),
                "started_at": _required_string(run.get("started_at"), "workflow started_at"),
                "finished_at": run.get("finished_at"),
                "error": redact_output(run["error"])[-4000:]
                if isinstance(run.get("error"), str)
                else None,
            }
            run_ids[old_id] = merge("workflow", _workflow_runs, old_id, **values)

        for raw_run in runs:
            run = _require_mapping(raw_run, "workflow run")
            new_run_id = run_ids[_required_int(run.get("id"), "workflow run id")]
            raw_steps = run.get("steps")
            raw_agents = run.get("agent_runs")
            if not isinstance(raw_steps, list) or not isinstance(raw_agents, list):
                raise ValueError("Runner history child rows are invalid")
            for raw_step in raw_steps:
                step = _require_mapping(raw_step, "step run")
                old_id = _required_int(step.get("id"), "step run id")
                step_ids[old_id] = merge(
                    "step",
                    _step_runs,
                    old_id,
                    workflow_run_id=new_run_id,
                    step_id=_required_string(step.get("step_id"), "step id"),
                    step_type=_required_string(step.get("step_type"), "step type"),
                    status=_required_string(step.get("status"), "step status"),
                    started_at=_required_string(step.get("started_at"), "step started_at"),
                    finished_at=step.get("finished_at"),
                    attempt=_required_int(step.get("attempt"), "step attempt"),
                    exit_code=step.get("exit_code"),
                    stdout=redact_output(step.get("stdout") or ""),
                    stderr=redact_output(step.get("stderr") or ""),
                    error=redact_output(step["error"])[-4000:]
                    if isinstance(step.get("error"), str)
                    else None,
                )
            for raw_agent in raw_agents:
                agent = _require_mapping(raw_agent, "agent run")
                local_step_id = _required_int(agent.get("step_run_id"), "agent step id")
                if local_step_id not in step_ids:
                    raise ValueError("Agent run refers to an unknown step")
                merge(
                    "agent",
                    _agent_runs,
                    _required_int(agent.get("id"), "agent run id"),
                    step_run_id=step_ids[local_step_id],
                    backend=_required_string(agent.get("backend"), "agent backend"),
                    role=_required_string(agent.get("role"), "agent role"),
                    prompt=redact_output(agent.get("prompt") or ""),
                    raw_output=redact_output(agent.get("raw_output") or ""),
                    parsed_output=_redact_json(agent.get("parsed_output")),
                    exit_code=agent.get("exit_code"),
                    session_id=agent.get("session_id") if agent.get("backend") in {"codex_cli", "claude_code"} else None,
                    active_pid=None,
                    started_at=_required_string(agent.get("started_at"), "agent started_at"),
                    finished_at=_required_string(agent.get("finished_at"), "agent finished_at"),
                )

        for raw_event in events:
            event_row = _require_mapping(raw_event, "workflow event")
            local_work_item_id = _required_int(
                event_row.get("work_item_id"), "event work item id"
            )
            if local_work_item_id not in {
                _required_int(_require_mapping(run, "workflow run").get("work_item_id"), "run work item id")
                for run in runs
            }:
                raise ValueError("Runner event refers to an unknown work item")
            event_payload = _remap_runner_ids(
                event_row.get("payload"), run_ids, step_ids
            )
            event_type = _required_string(event_row.get("type"), "event type")
            if event_type == "agent_activity":
                from app.runtime.events import AgentActivity

                AgentActivity.model_validate(event_payload.get("activity"))
            facts = {
                "tests_completed": {"tests_status": "PASS"},
                "tests_failed": {"tests_status": "FAILED"},
                "push_completed": {"push_status": "SUCCESS"},
                "push_failed": {"push_status": "FAILED"},
                "commit_created": {"commit_sha": event_payload.get("sha")},
            }
            self._project_runner_outcome(connection, execution_id, facts.get(event_type, {}))
            merge(
                "event",
                _events,
                _required_int(event_row.get("id"), "event id"),
                work_item_id=work_item_db_id,
                type=_required_string(event_row.get("type"), "event type"),
                payload=_redact_json(event_payload),
                created_at=_required_string(event_row.get("created_at"), "event created_at"),
            )

    def update_task_execution_runtime(
        self, execution_id: str, backend: str, runtime_id: str | None = None
    ) -> None:
        """Persist the selected backend and its runtime identifier while running."""
        if backend not in {"local", "docker", "kubernetes"}:
            raise ValueError("Unsupported task execution runtime backend")
        if runtime_id is not None and (
            not runtime_id.strip()
            or any(character in runtime_id for character in "\r\n\0")
        ):
            raise ValueError("Task execution runtime ID is invalid")
        with self._engine.begin() as connection:
            result = connection.execute(
                update(_task_executions)
                .where(_task_executions.c.execution_id == execution_id)
                .where(_task_executions.c.status.in_(("QUEUED", "RUNNING")))
                .values(runtime_backend=backend, runtime_id=runtime_id)
            )
            if result.rowcount != 1:
                raise ValueError("Task execution runtime can only change while running")

    def attach_task_runtime(self, execution_id: str, backend: str, runtime_id: str, metadata: Mapping[str, Any]) -> None:
        """Make runtime identity durable before starting or observing any work."""
        if backend not in {"docker", "kubernetes"} or not runtime_id.strip():
            raise ValueError("Invalid task runtime identity")
        if "local_context" in metadata:
            raise ValueError("Remote runtime metadata cannot contain a local runner context")
        with self._engine.begin() as connection:
            result = connection.execute(update(_task_executions).where(
                _task_executions.c.execution_id == execution_id,
                _task_executions.c.status.in_(("QUEUED", "RUNNING")),
            ).values(runtime_backend=backend, runtime_id=runtime_id, runtime_metadata=dict(metadata),
                     status="RUNNING", started_at=func.coalesce(_task_executions.c.started_at, _now())))
            if result.rowcount != 1:
                raise ValueError("Cannot attach a runtime to a terminal execution")

    def recoverable_task_runtimes(self) -> list[dict[str, Any]]:
        with self._engine.connect() as connection:
            rows = connection.execute(select(_task_executions).where(
                _task_executions.c.runtime_backend.in_(("docker", "kubernetes")),
                _task_executions.c.source != "native_api",
                (_task_executions.c.runtime_cleaned_at.is_(None)
                 | _task_executions.c.tracker_finalized_at.is_(None)),
            )).mappings()
            return [dict(row) for row in rows]

    def get_native_task(self, scope: str, task_id: str) -> dict[str, Any] | None:
        """Return one scoped native task and its durable attempts, newest first."""
        with self._engine.connect() as connection:
            work_item = connection.execute(
                select(_work_items)
                .where(_work_items.c.source == "native_api")
                .where(_work_items.c.connection_id == scope)
                .where(_work_items.c.external_id == task_id)
                .where(
                    _work_items.c.id.in_(
                        select(_task_executions.c.work_item_db_id)
                        .join(
                            _native_task_requests,
                            _native_task_requests.c.execution_id
                            == _task_executions.c.execution_id,
                        )
                        .where(_native_task_requests.c.scope == scope)
                        .where(_native_task_requests.c.task_id == task_id)
                    )
                )
                .order_by(_work_items.c.id.desc())
                .limit(1)
            ).mappings().first()
            if work_item is None:
                return None
            executions = connection.execute(
                select(_task_executions)
                .where(_task_executions.c.source == "native_api")
                .where(_task_executions.c.connection_id == scope)
                .where(_task_executions.c.work_item_id == task_id)
                .order_by(_task_executions.c.attempt.desc())
            ).mappings()
            attempts = [dict(row) for row in executions]
        return {
            "work_item": dict(work_item),
            "latest_execution": attempts[0] if attempts else None,
            "executions": attempts,
        }

    def list_native_task_cards(self, scope: str, repositories: frozenset[str]) -> dict[str, list[dict[str, Any]]]:
        """Bounded board projection; never return specs, credentials or runtime metadata."""
        query = select(
            _task_executions.c.execution_id, _task_executions.c.work_item_id,
            _task_executions.c.source, _task_executions.c.connection_id,
            _task_executions.c.status, _task_executions.c.attempt,
            _task_executions.c.created_at, _task_executions.c.started_at,
            _task_executions.c.finished_at,
            _work_items.c.title, _work_items.c.repository.label("repository_key"),
        ).join(_work_items, _work_items.c.id == _task_executions.c.work_item_db_id).where(
            _task_executions.c.source == "native_api",
            _task_executions.c.connection_id == scope,
            _work_items.c.repository.in_(repositories),
        )
        active = _task_executions.c.status.in_(("QUEUED", "RUNNING"))
        with self._engine.connect() as connection:
            return {
                group: [dict(row) for row in connection.execute(
                    query.where(condition).order_by(_task_executions.c.created_at.desc()).limit(100)
                ).mappings()]
                for group, condition in (("current", active), ("recent", ~active))
            }

    def list_native_pending(self, scope: str) -> list[dict[str, Any]]:
        """List native attempts needing dispatch or runtime cleanup for one scope."""
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(_task_executions, _native_task_requests.c.runtime_policy)
                .join(
                    _native_task_requests,
                    _native_task_requests.c.execution_id
                    == _task_executions.c.execution_id,
                )
                .where(_native_task_requests.c.scope == scope)
                .where(_task_executions.c.source == "native_api")
                .where(
                    _task_executions.c.status.in_(("QUEUED", "RUNNING"))
                    | _task_executions.c.runtime_cleaned_at.is_(None)
                )
                .order_by(_task_executions.c.created_at, _task_executions.c.attempt)
            ).mappings()
            return [dict(row) for row in rows]

    def published_native_evaluation_tasks(self, after: str = "", limit: int = 50) -> list[dict[str, Any]]:
        """Scan immutable opt-in task plans without coupling task cleanup to evaluation."""
        with self._engine.connect() as connection:
            rows = connection.execute(select(_task_executions).where(
                _task_executions.c.source == "native_api",
                _task_executions.c.status == "SUCCESS",
                _task_executions.c.execution_id > after,
                _task_executions.c.spec["work_item"]["source_metadata"]["evaluation"]["trigger"].as_string() == "pull_request",
            ).order_by(_task_executions.c.execution_id).limit(limit)).mappings()
            return [dict(row) for row in rows]

    def create_review_execution(
        self,
        execution_id: str,
        identity: PullRequestIdentity,
        attempt: int,
        spec: Mapping[str, Any],
    ) -> None:
        """Persist a PR review runtime independently from task executions."""
        if attempt < 1:
            raise ValueError("Review execution attempt must be positive")
        with self._engine.begin() as connection:
            connection.execute(insert(_review_executions).values(
                execution_id=execution_id,
                source=identity.source,
                connection_id=identity.connection_id,
                repository_id=identity.repository_id,
                pull_request_id=identity.pull_request_id,
                attempt=attempt,
                spec=dict(spec),
                status="QUEUED",
                created_at=_now(),
            ))

    def get_review_execution(self, execution_id: str) -> dict[str, Any] | None:
        with self._engine.connect() as connection:
            row = connection.execute(select(_review_executions).where(
                _review_executions.c.execution_id == execution_id
            )).mappings().first()
            return dict(row) if row is not None else None

    def latest_review_execution(
        self,
        identity: PullRequestIdentity,
        *,
        snapshot_input: Mapping[str, Any],
        workflow_version: str,
        repository_url: str,
    ) -> dict[str, Any] | None:
        with self._engine.connect() as connection:
            rows = connection.execute(select(_review_executions).where(
                _review_executions.c.source == identity.source,
                _review_executions.c.connection_id == identity.connection_id,
                _review_executions.c.repository_id == identity.repository_id,
                _review_executions.c.pull_request_id == identity.pull_request_id,
            ).order_by(_review_executions.c.attempt.desc())).mappings()
            for row in rows:
                value = dict(row)
                spec = value.get("spec") or {}
                saved_snapshot = spec.get("snapshot") or {}
                if (
                    saved_snapshot == dict(snapshot_input)
                    and spec.get("workflow_version") == workflow_version
                    and spec.get("repository_url") == repository_url
                ):
                    return value
            return None

    def recoverable_review_runtimes(self) -> list[dict[str, Any]]:
        with self._engine.connect() as connection:
            rows = connection.execute(select(_review_executions).where(
                _review_executions.c.runtime_backend.in_(("docker", "kubernetes")),
                _review_executions.c.runtime_cleaned_at.is_(None),
            )).mappings()
            return [dict(row) for row in rows]

    def attach_review_runtime(
        self, execution_id: str, runtime_id: str, metadata: Mapping[str, Any], *, backend: str = "docker"
    ) -> None:
        if backend not in {"docker", "kubernetes"} or not runtime_id.strip() or "local_context" in metadata:
            raise ValueError("Invalid review runtime identity")
        with self._engine.begin() as connection:
            result = connection.execute(update(_review_executions).where(
                _review_executions.c.execution_id == execution_id,
                _review_executions.c.status.in_(("QUEUED", "RUNNING")),
            ).values(
                runtime_backend=backend,
                runtime_id=runtime_id,
                runtime_metadata=dict(metadata),
                status="RUNNING",
                started_at=func.coalesce(_review_executions.c.started_at, _now()),
            ))
            if result.rowcount != 1:
                raise ValueError("Cannot attach a runtime to a terminal review")

    def mark_review_runtime_backend(self, execution_id: str, backend: str) -> None:
        if backend not in {"docker", "kubernetes"}:
            raise ValueError("Unsupported review runtime backend")
        with self._engine.begin() as connection:
            result = connection.execute(update(_review_executions).where(
                _review_executions.c.execution_id == execution_id,
                _review_executions.c.status == "QUEUED",
            ).values(runtime_backend=backend))
            if result.rowcount != 1:
                raise ValueError("Review runtime backend can only change while queued")

    def finish_review_execution(
        self,
        execution_id: str,
        status: str,
        *,
        result: Mapping[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        if status not in {"SUCCESS", "FAILED", "CANCELLED", "INTERRUPTED"}:
            raise ValueError("Invalid review execution status")
        with self._engine.begin() as connection:
            updated = connection.execute(update(_review_executions).where(
                _review_executions.c.execution_id == execution_id,
                _review_executions.c.status.in_(("QUEUED", "RUNNING")),
            ).values(
                status=status,
                result=dict(result) if result is not None else None,
                error=error,
                finished_at=_now(),
            ))
            if updated.rowcount != 1:
                current = connection.execute(select(_review_executions.c.status).where(
                    _review_executions.c.execution_id == execution_id
                )).scalar_one_or_none()
                if current != status:
                    raise ValueError("Review execution is already terminal")

    def stage_review_runtime_input(
        self,
        execution_id: str,
        payload: Mapping[str, Any],
        token_digest: str,
        expires_at: str,
    ) -> None:
        with self._engine.begin() as connection:
            status = connection.execute(select(_review_executions.c.status).where(
                _review_executions.c.execution_id == execution_id
            )).scalar_one_or_none()
            if status != "QUEUED":
                raise ValueError("Review runtime input can only be staged while queued")
            connection.execute(delete(_review_runtime_inputs).where(
                _review_runtime_inputs.c.execution_id == execution_id
            ))
            connection.execute(insert(_review_runtime_inputs).values(
                execution_id=execution_id,
                payload=dict(payload),
                token_digest=token_digest,
                expires_at=expires_at,
            ))

    def review_runtime_input_for_token(
        self, execution_id: str, token_digest: str
    ) -> dict[str, Any] | None:
        with self._engine.connect() as connection:
            row = connection.execute(select(
                _review_runtime_inputs.c.payload,
                _review_executions.c.spec,
            ).join(
                _review_executions,
                _review_executions.c.execution_id == _review_runtime_inputs.c.execution_id,
            ).where(
                _review_runtime_inputs.c.execution_id == execution_id,
                _review_runtime_inputs.c.token_digest == token_digest,
                _review_runtime_inputs.c.expires_at > _now(),
                _review_executions.c.status.in_(("QUEUED", "RUNNING")),
            )).first()
            return {**row.payload, "execution": row.spec} if row is not None else None

    def mark_review_runtime_cleaned(self, execution_id: str) -> None:
        with self._engine.begin() as connection:
            connection.execute(update(_review_executions).where(
                _review_executions.c.execution_id == execution_id,
                _review_executions.c.status.not_in(("QUEUED", "RUNNING")),
            ).values(runtime_cleaned_at=_now()))
            connection.execute(delete(_review_runtime_inputs).where(
                _review_runtime_inputs.c.execution_id == execution_id,
                _review_runtime_inputs.c.execution_id.in_(select(
                    _review_executions.c.execution_id
                ).where(_review_executions.c.status.not_in(("QUEUED", "RUNNING")))),
            ))

    def create_repository_action_execution(
        self, execution_id: str, action_id: str, attempt: int,
        spec: Mapping[str, Any],
    ) -> None:
        if not execution_id or not action_id or attempt < 1:
            raise ValueError("Repository action execution identity is invalid")
        with self._engine.begin() as connection:
            existing = connection.execute(select(_repository_action_executions).where(
                _repository_action_executions.c.execution_id == execution_id
            )).mappings().first()
            if existing is not None:
                if (existing["action_id"], existing["attempt"], existing["spec"]) != (
                    action_id, attempt, dict(spec)
                ):
                    raise ValueError("Repository action execution identity was reused")
                return
            connection.execute(insert(_repository_action_executions).values(
                execution_id=execution_id, action_id=action_id, attempt=attempt,
                spec=dict(spec), status="QUEUED", created_at=_now(),
            ))

    def get_repository_action_execution(self, execution_id: str) -> dict[str, Any] | None:
        with self._engine.connect() as connection:
            row = connection.execute(select(_repository_action_executions).where(
                _repository_action_executions.c.execution_id == execution_id
            )).mappings().first()
        return dict(row) if row is not None else None

    def recoverable_repository_action_executions(self) -> list[dict[str, Any]]:
        with self._engine.connect() as connection:
            rows = connection.execute(select(_repository_action_executions).where(
                _repository_action_executions.c.runtime_backend.in_(("docker", "kubernetes")),
                _repository_action_executions.c.runtime_cleaned_at.is_(None),
            ).order_by(_repository_action_executions.c.created_at)).mappings()
            return [dict(row) for row in rows]

    def mark_repository_action_runtime_backend(self, execution_id: str, backend: str) -> None:
        if backend not in {"docker", "kubernetes"}:
            raise ValueError("Unsupported repository action runtime backend")
        with self._engine.begin() as connection:
            updated = connection.execute(update(_repository_action_executions).where(
                _repository_action_executions.c.execution_id == execution_id,
                _repository_action_executions.c.status == "QUEUED",
            ).values(runtime_backend=backend))
            if updated.rowcount != 1:
                raise ValueError("Repository action runtime backend can only change while queued")

    def attach_repository_action_runtime(
        self, execution_id: str, backend: str, runtime_id: str,
        metadata: Mapping[str, Any],
    ) -> None:
        if backend not in {"docker", "kubernetes"} or not runtime_id.strip():
            raise ValueError("Invalid repository action runtime identity")
        if "local_context" in metadata:
            raise ValueError("Remote runtime metadata cannot contain a local runner context")
        with self._engine.begin() as connection:
            updated = connection.execute(update(_repository_action_executions).where(
                _repository_action_executions.c.execution_id == execution_id,
                _repository_action_executions.c.status.in_(("QUEUED", "RUNNING")),
            ).values(runtime_backend=backend, runtime_id=runtime_id,
                runtime_metadata=dict(metadata), status="RUNNING",
                started_at=func.coalesce(_repository_action_executions.c.started_at, _now())))
            if updated.rowcount != 1:
                raise ValueError("Cannot attach a runtime to a terminal repository action")

    def finish_repository_action_execution(
        self, execution_id: str, status: str, *,
        result: Mapping[str, Any] | None = None, error: str | None = None,
    ) -> None:
        if status not in {"SUCCESS", "FAILED", "CANCELLED", "INTERRUPTED"}:
            raise ValueError("Invalid repository action execution status")
        with self._engine.begin() as connection:
            updated = connection.execute(update(_repository_action_executions).where(
                _repository_action_executions.c.execution_id == execution_id,
                _repository_action_executions.c.status.in_(("QUEUED", "RUNNING")),
            ).values(status=status, result=_redact_json(dict(result)) if result is not None else None,
                error=redact_output(error)[:4000] if error else None, finished_at=_now()))
            if updated.rowcount != 1:
                existing = connection.execute(select(
                    _repository_action_executions.c.status,
                    _repository_action_executions.c.result,
                ).where(_repository_action_executions.c.execution_id == execution_id)).first()
                if existing is None or existing.status != status or (
                    result is not None and existing.result != _redact_json(dict(result))
                ):
                    raise ValueError("Repository action execution is already terminal")

    def stage_repository_action_runtime_input(
        self, execution_id: str, payload: Mapping[str, Any],
        token_digest: str, expires_at: str,
    ) -> None:
        with self._engine.begin() as connection:
            status = connection.execute(select(_repository_action_executions.c.status).where(
                _repository_action_executions.c.execution_id == execution_id
            )).scalar_one_or_none()
            if status != "QUEUED":
                raise ValueError("Repository action runtime input can only be staged while queued")
            connection.execute(delete(_repository_action_runtime_inputs).where(
                _repository_action_runtime_inputs.c.execution_id == execution_id
            ))
            connection.execute(insert(_repository_action_runtime_inputs).values(
                execution_id=execution_id, payload=dict(payload), token_digest=token_digest,
                expires_at=expires_at,
            ))

    def repository_action_runtime_input_for_token(
        self, execution_id: str, token_digest: str,
    ) -> dict[str, Any] | None:
        with self._engine.connect() as connection:
            row = connection.execute(select(
                _repository_action_runtime_inputs.c.payload,
                _repository_action_executions.c.spec,
            ).join(_repository_action_executions,
                _repository_action_executions.c.execution_id == _repository_action_runtime_inputs.c.execution_id
            ).where(
                _repository_action_runtime_inputs.c.execution_id == execution_id,
                _repository_action_runtime_inputs.c.token_digest == token_digest,
                _repository_action_runtime_inputs.c.expires_at > _now(),
                _repository_action_executions.c.status.in_(("QUEUED", "RUNNING")),
            )).first()
            return {**row.payload, "execution": row.spec} if row is not None else None

    def persist_repository_action_event(self, execution_id: str, event: Any) -> bool:
        from app.runtime.events import RunnerEvent

        parsed = RunnerEvent.model_validate(event)
        if parsed.execution_id != execution_id:
            raise ValueError("Repository action event belongs to another execution")
        payload = parsed.model_dump(mode="json")
        digest = hashlib.sha256(json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        ).encode("utf-8")).hexdigest()
        with self._engine.begin() as connection:
            existing = connection.execute(select(_repository_action_events.c.payload_hash).where(
                _repository_action_events.c.execution_id == execution_id,
                _repository_action_events.c.sequence == parsed.sequence,
            )).scalar_one_or_none()
            if existing is not None:
                if existing != digest:
                    raise ValueError("Repository action event sequence was reused")
                return False
            latest = connection.execute(select(_repository_action_events.c.sequence).where(
                _repository_action_events.c.execution_id == execution_id,
            ).order_by(_repository_action_events.c.sequence.desc()).limit(1)).scalar_one_or_none()
            if latest is not None and parsed.sequence <= latest:
                return False
            connection.execute(insert(_repository_action_events).values(
                execution_id=execution_id, sequence=parsed.sequence,
                schema_version=parsed.schema_version, type=parsed.type,
                payload=_redact_json(parsed.payload), payload_hash=digest, received_at=_now(),
            ))
        return True

    def repository_action_execution_events(self, execution_id: str) -> list[dict[str, Any]]:
        with self._engine.connect() as connection:
            rows = connection.execute(select(_repository_action_events).where(
                _repository_action_events.c.execution_id == execution_id,
            ).order_by(_repository_action_events.c.sequence)).mappings()
            return [dict(row) for row in rows]

    def mark_repository_action_runtime_cleaned(self, execution_id: str) -> None:
        with self._engine.begin() as connection:
            connection.execute(update(_repository_action_executions).where(
                _repository_action_executions.c.execution_id == execution_id,
                _repository_action_executions.c.status.not_in(("QUEUED", "RUNNING")),
            ).values(runtime_cleaned_at=_now()))
            connection.execute(delete(_repository_action_runtime_inputs).where(
                _repository_action_runtime_inputs.c.execution_id == execution_id,
                _repository_action_runtime_inputs.c.execution_id.in_(select(
                    _repository_action_executions.c.execution_id
                ).where(_repository_action_executions.c.status.not_in(("QUEUED", "RUNNING")))),
            ))

    def stage_runtime_input(
        self,
        execution_id: str,
        payload: Mapping[str, Any],
        token_digest: str,
        expires_at: str,
        checkpoint_token_digest: str | None = None,
    ) -> None:
        """Stage worker configuration before creating its runtime; the spec stays in task_executions."""
        with self._engine.begin() as connection:
            execution = connection.execute(select(_task_executions.c.status).where(
                _task_executions.c.execution_id == execution_id,
            )).scalar_one_or_none()
            if execution != "QUEUED":
                raise ValueError("Runtime input can only be staged for a queued execution")
            connection.execute(delete(_runtime_inputs).where(_runtime_inputs.c.execution_id == execution_id))
            connection.execute(delete(_runtime_checkpoint_capabilities).where(
                _runtime_checkpoint_capabilities.c.execution_id == execution_id
            ))
            connection.execute(insert(_runtime_inputs).values(
                execution_id=execution_id, payload=dict(payload), token_digest=token_digest, expires_at=expires_at,
            ))
            if checkpoint_token_digest is not None:
                connection.execute(insert(_runtime_checkpoint_capabilities).values(
                    execution_id=execution_id,
                    token_digest=checkpoint_token_digest,
                    revision=0,
                    created_at=_now(),
                ))

    def runtime_input_for_token(self, execution_id: str, token_digest: str) -> dict | None:
        """Authorize one active execution without exposing its token or other tasks."""
        with self._engine.connect() as connection:
            row = connection.execute(select(_runtime_inputs.c.payload, _task_executions.c.spec).join(
                _task_executions, _task_executions.c.execution_id == _runtime_inputs.c.execution_id,
            ).where(
                _runtime_inputs.c.execution_id == execution_id,
                _runtime_inputs.c.token_digest == token_digest,
                _runtime_inputs.c.expires_at > _now(),
                _task_executions.c.status.in_(("QUEUED", "RUNNING")),
            )).first()
            return {**row.payload, "execution": row.spec} if row is not None else None

    def mark_runtime_cleaned(self, execution_id: str) -> None:
        with self._engine.begin() as connection:
            connection.execute(update(_task_executions).where(
                _task_executions.c.execution_id == execution_id,
                _task_executions.c.status.not_in(("QUEUED", "RUNNING")),
            ).values(runtime_cleaned_at=_now()))
            connection.execute(delete(_runtime_inputs).where(
                _runtime_inputs.c.execution_id == execution_id,
                _runtime_inputs.c.execution_id.in_(select(_task_executions.c.execution_id).where(
                    _task_executions.c.status.not_in(("QUEUED", "RUNNING")),
                )),
            ))
            connection.execute(delete(_runtime_checkpoint_capabilities).where(
                _runtime_checkpoint_capabilities.c.execution_id == execution_id,
                _runtime_checkpoint_capabilities.c.execution_id.in_(select(
                    _task_executions.c.execution_id
                ).where(_task_executions.c.status.not_in(("QUEUED", "RUNNING")))),
            ))
            session_id = connection.execute(select(_conversation_turns.c.session_id).where(
                _conversation_turns.c.execution_id == execution_id)).scalar_one_or_none()
            if session_id:
                self._prune_conversation_checkpoints(connection, session_id)

    def save_execution_pull_request(self, execution_id: str, value: Mapping[str, Any]) -> None:
        """Keep the publication identity immutable while allowing draft promotion."""
        with self._engine.begin() as connection:
            result = connection.execute(update(_task_executions).where(
                _task_executions.c.execution_id == execution_id,
                _task_executions.c.pull_request.is_(None),
            ).values(pull_request=dict(value)))
            if result.rowcount != 1:
                existing = connection.execute(select(_task_executions.c.pull_request).where(
                    _task_executions.c.execution_id == execution_id
                )).scalar_one_or_none()
                if existing and existing.get("draft") is True and {**existing, "draft": False} == dict(value):
                    connection.execute(update(_task_executions).where(
                        _task_executions.c.execution_id == execution_id,
                    ).values(pull_request=dict(value)))
                elif existing != dict(value):
                    raise ValueError("Execution pull request identity cannot be replaced")

    def mark_tracker_finalized(self, identity: RunIdentity) -> None:
        with self._engine.begin() as connection:
            connection.execute(update(_task_executions).where(
                _task_executions.c.source == identity.source,
                _task_executions.c.connection_id == identity.connection_id,
                _task_executions.c.work_item_id == identity.external_id,
                _task_executions.c.status.not_in(("QUEUED", "RUNNING")),
            ).values(tracker_finalized_at=_now()))

    def get_task_execution(self, execution_id: str) -> dict[str, Any] | None:
        with self._engine.connect() as connection:
            row = connection.execute(
                select(_task_executions).where(
                    _task_executions.c.execution_id == execution_id
                )
            ).first()
        return dict(row._mapping) if row is not None else None

    def find_latest_task_execution(
        self, source: str, external_id: str, *, connection_id: str = "default"
    ) -> dict[str, Any] | None:
        with self._engine.connect() as connection:
            row = connection.execute(
                select(_task_executions)
                .where(_task_executions.c.source == source)
                .where(_task_executions.c.connection_id == connection_id)
                .where(_task_executions.c.work_item_id == external_id)
                .order_by(_task_executions.c.attempt.desc())
                .limit(1)
            ).first()
        return dict(row._mapping) if row is not None else None

    def get_task_execution_history(self, execution_id: str) -> dict[str, Any] | None:
        """Return one task execution with every persisted workflow and its steps."""
        execution = self.get_task_execution(execution_id)
        if execution is None:
            return None
        with self._engine.connect() as connection:
            run_ids = list(connection.execute(
                select(_workflow_runs.c.id)
                .where(_workflow_runs.c.execution_id == execution_id)
                .order_by(_workflow_runs.c.id)
            ).scalars())
        workflows = [snapshot for run_id in run_ids
                     if (snapshot := self.get_run(run_id)) is not None]
        return {"execution": execution, "workflows": workflows}

    def get_task_execution_logs(self, execution_id: str) -> list[dict[str, Any]] | None:
        """Return ordered step logs tagged with their containing workflow."""
        history = self.get_task_execution_history(execution_id)
        if history is None:
            return None
        logs = []
        for workflow in history["workflows"]:
            workflow_run_id = workflow.get("workflow_run_id", workflow["id"])
            for step in self.get_run_logs(workflow_run_id):
                logs.append({
                    **step,
                    "workflow_run_id": workflow_run_id,
                    "workflow_name": workflow["workflow_name"],
                })
        return logs

    def interrupt_incomplete_task_executions(self) -> int:
        """Close queued or running executions left by a stopped control process."""
        with self._engine.begin() as connection:
            result = connection.execute(
                update(_task_executions)
                .where(_task_executions.c.status.in_(("QUEUED", "RUNNING")))
                .where((_task_executions.c.runtime_backend.not_in(("docker", "kubernetes"))) | _task_executions.c.runtime_backend.is_(None))
                .where(~((_task_executions.c.source == "native_api") & (_task_executions.c.status == "QUEUED")))
                .values(
                    status="INTERRUPTED",
                    error="Control process stopped before execution completed",
                    finished_at=_now(),
                )
            )
        return result.rowcount

    def start_step(
        self, run_id: int, step_id: str, step_type: str, attempt: int = 1
    ) -> int:
        with self._engine.begin() as connection:
            result = connection.execute(
                update(_workflow_runs)
                .where(_workflow_runs.c.id == run_id)
                .where(_workflow_runs.c.status == "RUNNING")
                .values(current_step=step_id)
            )
            if result.rowcount != 1:
                raise ValueError("Workflow run is not running")
            return _insert_id(
                connection,
                _step_runs,
                workflow_run_id=run_id,
                step_id=step_id,
                step_type=step_type,
                status="RUNNING",
                started_at=_now(),
                attempt=attempt,
            )

    def finish_step(
        self,
        step_run_id: int,
        status: str,
        exit_code: int | None = None,
        stdout: str = "",
        stderr: str = "",
    ) -> None:
        if status not in {"SUCCESS", "FAILED", "INTERRUPTED", "NEEDS_EVIDENCE"}:
            raise ValueError(
                "Step status must be SUCCESS, FAILED, INTERRUPTED or NEEDS_EVIDENCE"
            )
        with self._engine.begin() as connection:
            result = connection.execute(
                update(_step_runs)
                .where(_step_runs.c.id == step_run_id)
                .where(_step_runs.c.status == "RUNNING")
                .values(
                    status=status,
                    exit_code=exit_code,
                    stdout=redact_output(stdout),
                    stderr=redact_output(stderr),
                    finished_at=_now(),
                )
            )
            if result.rowcount != 1:
                raise ValueError("Step run is not running")

    def append_step_output(self, step_run_id: int, stream: str, output: str) -> None:
        if stream not in {"stdout", "stderr"}:
            raise ValueError("Output stream must be stdout or stderr")
        if not output:
            return
        column = _step_runs.c[stream]
        with self._engine.begin() as connection:
            result = connection.execute(
                update(_step_runs)
                .where(_step_runs.c.id == step_run_id)
                .where(_step_runs.c.status == "RUNNING")
                .values({stream: func.coalesce(column, "") + redact_output(output)})
            )
            if result.rowcount != 1:
                raise ValueError("Step run is not running")

    def record_agent_run(
        self,
        step_run_id: int,
        backend: str,
        role: str,
        prompt: str,
        raw_output: str,
        parsed_output: Any,
        exit_code: int | None,
        started_at: datetime | str,
        finished_at: datetime | str,
        session_id: str | None = None,
    ) -> int:
        with self._engine.begin() as connection:
            return _insert_id(
                connection,
                _agent_runs,
                step_run_id=step_run_id,
                backend=backend,
                role=role,
                prompt=redact_output(prompt),
                raw_output=redact_output(raw_output),
                parsed_output=_redact_json(parsed_output),
                exit_code=exit_code,
                session_id=session_id,
                started_at=(
                    started_at.isoformat()
                    if isinstance(started_at, datetime)
                    else started_at
                ),
                finished_at=(
                    finished_at.isoformat()
                    if isinstance(finished_at, datetime)
                    else finished_at
                ),
            )

    def finish_workflow(self, run_id: int, status: str) -> None:
        if status not in {"SUCCESS", "FAILED", "INTERRUPTED", "NEEDS_EVIDENCE"}:
            raise ValueError(
                "Workflow status must be SUCCESS, FAILED, INTERRUPTED or NEEDS_EVIDENCE"
            )
        with self._engine.begin() as connection:
            result = connection.execute(
                update(_workflow_runs)
                .where(_workflow_runs.c.id == run_id)
                .where(_workflow_runs.c.status == "RUNNING")
                .values(status=status, finished_at=_now())
            )
            if result.rowcount != 1:
                raise ValueError("Workflow run is not running")

    def set_workflow_gate_status(self, run_id: int, status: str) -> None:
        """Persist the latest domain gate independently of process execution status."""
        if status not in {
            "RED_CONFIRMED",
            "PROTECTED_TEST_MODIFIED",
            "FIX_FAILED",
            "GREEN_CONFIRMED",
            "REGRESSION_FAILED",
            "FIX_VERIFIED",
            "REVIEWER_MODIFIED_FILES",
            "NEEDS_CHANGES",
            "REVIEW_FAILED",
            "REVIEW_APPROVED",
            "COMMIT_SUCCESS",
            "PUSH_SUCCESS",
            "BUG_COMPLETED",
        }:
            raise ValueError("Invalid workflow gate status")
        with self._engine.begin() as connection:
            result = connection.execute(
                update(_workflow_runs)
                .where(_workflow_runs.c.id == run_id)
                .values(gate_status=status)
            )
            if result.rowcount != 1:
                raise ValueError("Workflow run does not exist")

    def fail_successful_workflow(self, run_id: int) -> None:
        """Record a gate failure discovered after the workflow steps completed."""
        with self._engine.begin() as connection:
            result = connection.execute(
                update(_workflow_runs)
                .where(_workflow_runs.c.id == run_id)
                .where(_workflow_runs.c.status == "SUCCESS")
                .values(status="FAILED", finished_at=_now())
            )
            if result.rowcount != 1:
                raise ValueError("Workflow run is not successful")

    def record_event(self, work_item_id: int, type: str, payload: dict) -> int:
        with self._engine.begin() as connection:
            event_id = _insert_id(
                connection,
                _events,
                work_item_id=work_item_id,
                type=type,
                payload=_redact_json(payload),
                created_at=_now(),
            )
        if self._on_event is not None:
            self._on_event(event_id)
        return event_id

    def enqueue_bug_followup(
        self,
        identity: RunIdentity,
        finding: Mapping[str, Any],
    ) -> dict:
        """Queue a follow-up for a completed bug on its retained workspace."""
        issue_key, connection_id = identity.external_id, identity.connection_id
        timestamp = _now()
        normalized_finding = _redact_json(dict(finding))
        try:
            with self._engine.begin() as connection:
                active = connection.execute(
                    select(
                        _bug_followups.c.id,
                        _bug_followups.c.finding,
                        _bug_followups.c.status,
                    )
                    .where(_bug_followups.c.issue_key == issue_key)
                    .where(_bug_followups.c.source == identity.source)
                    .where(_bug_followups.c.connection_id == connection_id)
                    .where(_bug_followups.c.status.in_(("PENDING", "RUNNING")))
                    .limit(1)
                ).first()
                if active is not None:
                    if active.finding == normalized_finding:
                        return {
                            "id": active.id,
                            "issue_key": issue_key,
                            "status": active.status,
                        }
                    raise ValueError("A follow-up is already active for this work item")

                latest_run_id = (
                    select(_workflow_runs.c.id)
                    .join(_work_items)
                    .where(_work_items.c.source == identity.source)
                    .where(_work_items.c.connection_id == connection_id)
                    .where(_work_items.c.external_id == issue_key)
                    .order_by(_workflow_runs.c.id.desc())
                    .limit(1)
                    .scalar_subquery()
                )
                item = connection.execute(
                    select(
                        _work_items.c.id,
                        _workflow_runs.c.id.label("parent_run_id"),
                        _work_items.c.workspace.label("parent_workspace"),
                        _work_items.c.repository,
                        _work_items.c.base_branch,
                        _work_items.c.branch,
                    )
                    .join(_workflow_runs)
                    .where(_workflow_runs.c.id == latest_run_id)
                    .where(_work_items.c.source == identity.source)
                    .where(_work_items.c.connection_id == connection_id)
                    .where(_work_items.c.external_id == issue_key)
                    .where(_work_items.c.kind == WorkKind.BUG.value)
                    .where(_workflow_runs.c.status == "SUCCESS")
                    .where(_workflow_runs.c.gate_status == "BUG_COMPLETED")
                ).first()
                if item is None:
                    raise LookupError("A completed bug review is required")

                workspace = connection.execute(
                    select(_workspace_retention.c.workspace)
                    .where(_workspace_retention.c.source == identity.source)
                    .where(_workspace_retention.c.connection_id == connection_id)
                    .where(_workspace_retention.c.external_id == issue_key)
                    .where(
                        _workspace_retention.c.workspace
                        == str(Path(item.parent_workspace).resolve())
                    )
                    .where(_workspace_retention.c.retained_at.is_not(None))
                    .limit(1)
                ).first()
                if workspace is None:
                    raise LookupError(
                        "The completed bug workspace is no longer retained"
                    )
                followup_id = _insert_id(
                    connection,
                    _bug_followups,
                    work_item_id=item.id,
                    parent_run_id=item.parent_run_id,
                    connection_id=connection_id,
                    source=identity.source,
                    issue_key=issue_key,
                    finding=normalized_finding,
                    status="PENDING",
                    created_at=timestamp,
                )
                _insert_id(
                    connection,
                    _events,
                    work_item_id=item.id,
                    type="bug_followup_queued",
                    payload={
                        "followup_id": followup_id,
                        "parent_run_id": item.parent_run_id,
                        "finding": normalized_finding,
                    },
                    created_at=timestamp,
                )
                return {
                    "id": followup_id,
                    "issue_key": issue_key,
                    "status": "PENDING",
                }
        except Exception as error:
            queued_followup = self._active_bug_followup(identity)
            if queued_followup is not None:
                if queued_followup["finding"] == normalized_finding:
                    return {
                        "id": queued_followup["id"],
                        "issue_key": issue_key,
                        "status": queued_followup["status"],
                    }
                raise ValueError(
                    "A follow-up is already active for this work item"
                ) from error
            raise

    def _active_bug_followup(self, identity: RunIdentity) -> dict | None:
        with self._engine.connect() as connection:
            row = connection.execute(
                select(
                    _bug_followups.c.id,
                    _bug_followups.c.finding,
                    _bug_followups.c.status,
                )
                .where(_bug_followups.c.issue_key == identity.external_id)
                .where(_bug_followups.c.connection_id == identity.connection_id)
                .where(_bug_followups.c.source == identity.source)
                .where(_bug_followups.c.status.in_(("PENDING", "RUNNING")))
                .limit(1)
            ).first()
        if row is None:
            return None
        return {
            "id": row.id,
            "issue_key": identity.external_id,
            "finding": row.finding,
            "status": row.status,
        }

    def claim_bug_followup(
        self, connection_id: str = "default", *, source: str = "default"
    ) -> dict | None:
        """Claim the oldest pending follow-up for the single local worker."""
        with self._engine.begin() as connection:
            pending = (
                connection.execute(
                    select(
                        _bug_followups,
                        _work_items.c.workspace.label("followup_workspace"),
                        _work_items.c.repository,
                        _work_items.c.base_branch,
                        _work_items.c.branch,
                    )
                    .join(
                        _work_items,
                        _bug_followups.c.work_item_id == _work_items.c.id,
                    )
                    .where(_bug_followups.c.status == "PENDING")
                    .where(_bug_followups.c.connection_id == connection_id)
                    .where(_bug_followups.c.source == source)
                    .order_by(_bug_followups.c.id)
                    .limit(1)
                )
                .mappings()
                .first()
            )
            if pending is None:
                return None
            started_at = _now()
            result = connection.execute(
                update(_bug_followups)
                .where(_bug_followups.c.id == pending["id"])
                .where(_bug_followups.c.status == "PENDING")
                .values(status="RUNNING", started_at=started_at)
            )
            if result.rowcount != 1:
                return None
            return {**dict(pending), "status": "RUNNING", "started_at": started_at}

    def finish_bug_followup(
        self,
        followup_id: int,
        *,
        run_id: int | None,
        success: bool,
        error: str | None = None,
    ) -> None:
        status = "SUCCESS" if success else "FAILED"
        timestamp = _now()
        safe_error = redact_output(error)[:2000] if error else None
        with self._engine.begin() as connection:
            followup = connection.execute(
                select(_bug_followups.c.work_item_id, _bug_followups.c.issue_key).where(
                    _bug_followups.c.id == followup_id
                )
            ).first()
            if followup is None:
                raise ValueError("Bug follow-up does not exist")
            result = connection.execute(
                update(_bug_followups)
                .where(_bug_followups.c.id == followup_id)
                .where(_bug_followups.c.status == "RUNNING")
                .values(
                    status=status,
                    run_id=run_id,
                    error=safe_error,
                    finished_at=timestamp,
                )
            )
            if result.rowcount != 1:
                raise ValueError("Bug follow-up is not running")
            _insert_id(
                connection,
                _events,
                work_item_id=followup.work_item_id,
                type="bug_followup_finished",
                payload={
                    "followup_id": followup_id,
                    "run_id": run_id,
                    "status": status,
                    "error": safe_error,
                },
                created_at=timestamp,
            )

    def defer_bug_followup(self, followup_id: int) -> None:
        """Return an unstarted job to the queue when the worker shuts down."""
        with self._engine.begin() as connection:
            connection.execute(
                update(_bug_followups)
                .where(_bug_followups.c.id == followup_id)
                .where(_bug_followups.c.status == "RUNNING")
                .values(status="PENDING", started_at=None)
            )

    def recover_interrupted_bug_followups(self) -> int:
        """Mark jobs interrupted by a server restart; they need a fresh submission."""
        timestamp = _now()
        with self._engine.begin() as connection:
            result = connection.execute(
                update(_bug_followups)
                .where(_bug_followups.c.status == "RUNNING")
                .values(
                    status="FAILED",
                    error="Orchestrator restarted while the follow-up was running",
                    finished_at=timestamp,
                )
            )
        return result.rowcount

    def protected_regression_tests(
        self,
        source: str,
        external_id: str,
        *,
        connection_id: str = "default",
    ) -> list[dict]:
        """Return the latest verified RED hash for each protected test path."""
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(_events.c.type, _events.c.payload)
                .join(_work_items, _events.c.work_item_id == _work_items.c.id)
                .where(_work_items.c.source == source)
                .where(_work_items.c.connection_id == connection_id)
                .where(_work_items.c.external_id == external_id)
                .where(
                    _events.c.type.in_(
                        (
                            "regression_test_protected",
                            "regression_test_protections_reset",
                        )
                    )
                )
                .order_by(_events.c.id)
            )
            tests: dict[str, str] = {}
            for row in rows:
                payload = row.payload
                if row.type == "regression_test_protections_reset":
                    tests.clear()
                    continue
                if (
                    isinstance(payload, dict)
                    and payload.get("verification") == "RED"
                    and isinstance(payload.get("path"), str)
                    and isinstance(payload.get("sha256"), str)
                ):
                    tests[payload["path"]] = payload["sha256"]
        return [{"path": path, "sha256": sha256} for path, sha256 in tests.items()]

    def reset_protected_regression_tests(
        self,
        source: str,
        external_id: str,
        *,
        connection_id: str = "default",
    ) -> None:
        """Invalidate workspace-bound test hashes while retaining their event history."""
        with self._engine.begin() as connection:
            _record_protected_test_reset(connection, source, external_id, connection_id)

    def record_evidence(self, work_item_id: int, evidence: EvidenceBundle) -> int:
        """Store query metadata while keeping log documents out of SQLite."""
        payload = {
            "source": evidence.source,
            "status": evidence.status.value,
            "identifiers": evidence.identifiers,
            "record_count": len(evidence.records),
            "human_url": evidence.human_url,
            "error": redact_output(evidence.error) if evidence.error else None,
            "retrieved_at": evidence.retrieved_at,
        }
        with self._engine.begin() as connection:
            return _insert_id(
                connection,
                _events,
                work_item_id=work_item_id,
                type="evidence_collected",
                payload=payload,
                created_at=_now(),
            )

    def list_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        if limit < 0:
            raise ValueError("limit must be nonnegative")
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(*_run_columns)
                .join(_work_items)
                .order_by(_workflow_runs.c.id.desc())
                .limit(limit)
            )
            return [dict(row._mapping) for row in rows]

    def get_run(self, run_id: int) -> dict[str, Any] | None:
        with self._engine.connect() as connection:
            run = connection.execute(
                select(*_run_columns)
                .join(_work_items)
                .where(_workflow_runs.c.id == run_id)
            ).first()
            if run is None:
                return None
            snapshot = dict(run._mapping)
            if snapshot.get("execution_id"):
                execution = connection.execute(select(_task_executions).where(
                    _task_executions.c.execution_id == snapshot["execution_id"]
                )).mappings().first()
                snapshot["execution"] = dict(execution) if execution is not None else None
            steps = connection.execute(
                select(
                    _step_runs.c.id,
                    _step_runs.c.step_id,
                    _step_runs.c.step_type,
                    _step_runs.c.status,
                    _step_runs.c.attempt,
                    _step_runs.c.exit_code,
                    _step_runs.c.started_at,
                    _step_runs.c.finished_at,
                    _step_runs.c.error,
                )
                .where(_step_runs.c.workflow_run_id == run_id)
                .order_by(_step_runs.c.id)
            )
            snapshot["steps"] = [dict(row._mapping) for row in steps]
            agent_runs = connection.execute(
                select(
                    _agent_runs.c.id,
                    _agent_runs.c.step_run_id,
                    _agent_runs.c.backend,
                    _agent_runs.c.role,
                    _agent_runs.c.session_id,
                    _agent_runs.c.active_pid,
                    _agent_runs.c.exit_code,
                    _agent_runs.c.started_at,
                    _agent_runs.c.finished_at,
                )
                .join(_step_runs)
                .where(_step_runs.c.workflow_run_id == run_id)
                .order_by(_agent_runs.c.id)
            )
            snapshot["agent_runs"] = [dict(row._mapping) for row in agent_runs]
            events = connection.execute(
                select(
                    _events.c.id,
                    _events.c.type,
                    _events.c.payload,
                    _events.c.created_at,
                )
                .where(_events.c.work_item_id == snapshot["work_item_id"])
                .order_by(_events.c.id)
            )
            snapshot["events"] = [dict(row._mapping) for row in events]
            return snapshot

    def get_run_logs(self, run_id: int) -> list[dict[str, Any]]:
        """Return captured stdout and stderr for each step attempt in a run."""
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(
                    _step_runs.c.step_id,
                    _step_runs.c.step_type,
                    _step_runs.c.attempt,
                    _step_runs.c.status,
                    _step_runs.c.exit_code,
                    _step_runs.c.started_at,
                    _step_runs.c.finished_at,
                    _step_runs.c.stdout,
                    _step_runs.c.stderr,
                    _agent_runs.c.backend,
                    _agent_runs.c.role,
                )
                .where(_step_runs.c.workflow_run_id == run_id)
                .outerjoin(
                    _agent_runs,
                    _agent_runs.c.step_run_id == _step_runs.c.id,
                )
                .order_by(_step_runs.c.id)
            )
            return [dict(row._mapping) for row in rows]

    def register_workspace(
        self,
        *,
        source: str,
        connection_id: str = "default",
        external_id: str,
        workspace: Path,
        repository_path: Path,
        workspace_root: Path,
        base_branch: str,
        branch: str,
    ) -> None:
        if not connection_id:
            raise ValueError("connection_id must be nonempty")
        values = {
            "workspace": str(workspace.resolve()),
            "source": source,
            "connection_id": connection_id,
            "external_id": external_id,
            "repository_path": str(repository_path.resolve()),
            "workspace_root": str(workspace_root.resolve()),
            "base_branch": base_branch,
            "branch": branch,
            "outcome": None,
            "retained_at": None,
            "last_used_at": None,
            "retention_days": None,
        }
        with self._engine.begin() as connection:
            _upsert(
                connection,
                _workspace_retention,
                values,
                ["workspace"],
                {
                    name: value
                    for name, value in values.items()
                    if name
                    not in {"workspace", "source", "connection_id", "external_id"}
                },
            )

    def workspaces_for_run(self, identity: RunIdentity) -> list[dict[str, Any]]:
        """Return prior local workspace registrations for one durable run identity."""
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(_workspace_retention)
                .where(_workspace_retention.c.source == identity.source)
                .where(_workspace_retention.c.connection_id == identity.connection_id)
                .where(_workspace_retention.c.external_id == identity.external_id)
                .order_by(_workspace_retention.c.last_used_at.desc())
            )
            records = [dict(row._mapping) for row in rows]
        for record in records:
            record["pinned"] = bool(record["pinned"])
        return records

    def retain_workspace(
        self,
        source: str,
        external_id: str,
        outcome: str,
        retention_days: int,
        *,
        connection_id: str = "default",
    ) -> bool:
        if not connection_id:
            raise ValueError("connection_id must be nonempty")
        if outcome not in {"completed", "failed"}:
            raise ValueError("Workspace outcome must be completed or failed")
        timestamp = _now()
        with self._engine.begin() as connection:
            result = connection.execute(
                update(_workspace_retention)
                .where(_workspace_retention.c.source == source)
                .where(_workspace_retention.c.connection_id == connection_id)
                .where(_workspace_retention.c.external_id == external_id)
                .where(_workspace_retention.c.retained_at.is_(None))
                .values(
                    outcome=outcome,
                    retained_at=timestamp,
                    last_used_at=timestamp,
                    retention_days=retention_days,
                )
            )
            return result.rowcount > 0

    def get_retained_workspace(
        self, source: str, external_id: str, *, connection_id: str = "default"
    ) -> dict[str, Any] | None:
        with self._engine.connect() as connection:
            row = connection.execute(
                select(_workspace_retention)
                .where(_workspace_retention.c.source == source)
                .where(_workspace_retention.c.connection_id == connection_id)
                .where(_workspace_retention.c.external_id == external_id)
                .where(_workspace_retention.c.retained_at.is_not(None))
                .order_by(_workspace_retention.c.retained_at.desc())
                .limit(1)
            ).first()
        if row is None:
            return None
        workspace = dict(row._mapping)
        workspace["pinned"] = bool(workspace["pinned"])
        return workspace

    def list_retained_workspaces(
        self, *, connection_id: str = "default"
    ) -> list[dict[str, Any]]:
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(_workspace_retention)
                .where(_workspace_retention.c.retained_at.is_not(None))
                .where(_workspace_retention.c.connection_id == connection_id)
                .order_by(_workspace_retention.c.last_used_at)
            )
            workspaces = [dict(row._mapping) for row in rows]
        for workspace in workspaces:
            workspace["pinned"] = bool(workspace["pinned"])
        return workspaces

    def touch_workspace(self, workspace: str) -> None:
        with self._engine.begin() as connection:
            connection.execute(
                update(_workspace_retention)
                .where(_workspace_retention.c.workspace == workspace)
                .where(_workspace_retention.c.retained_at.is_not(None))
                .values(last_used_at=_now())
            )

    def set_workspace_pinned(
        self,
        source: str,
        external_id: str,
        pinned: bool,
        workspace: str | None = None,
        *,
        connection_id: str = "default",
    ) -> bool:
        with self._engine.begin() as connection:
            statement = (
                update(_workspace_retention)
                .where(_workspace_retention.c.source == source)
                .where(_workspace_retention.c.connection_id == connection_id)
                .where(_workspace_retention.c.external_id == external_id)
                .where(_workspace_retention.c.retained_at.is_not(None))
            )
            if workspace is not None:
                statement = statement.where(
                    _workspace_retention.c.workspace == workspace
                )
            result = connection.execute(
                statement.values(pinned=int(pinned), last_used_at=_now())
            )
            return result.rowcount > 0

    def delete_workspace_retention(self, workspace: str) -> None:
        with self._engine.begin() as connection:
            retained = connection.execute(
                select(
                    _workspace_retention.c.source,
                    _workspace_retention.c.connection_id,
                    _workspace_retention.c.external_id,
                ).where(_workspace_retention.c.workspace == workspace)
            ).first()
            if retained is not None:
                _record_protected_test_reset(
                    connection,
                    retained.source,
                    retained.external_id,
                    retained.connection_id,
                )
            connection.execute(
                delete(_workspace_retention).where(
                    _workspace_retention.c.workspace == workspace
                )
            )

    def latest_agent_sessions(
        self,
        source: str,
        external_id: str,
        workspace: str | None = None,
        *,
        connection_id: str = "default",
    ) -> list[dict[str, Any]]:
        """Return resumable sessions from the most recent workflow for this issue."""
        with self._engine.connect() as connection:
            latest_workflow = (
                select(_workflow_runs.c.id)
                .join(_work_items, _workflow_runs.c.work_item_id == _work_items.c.id)
                .where(_work_items.c.source == source)
                .where(_work_items.c.connection_id == connection_id)
                .where(_work_items.c.external_id == external_id)
            )
            if workspace is not None:
                latest_workflow = latest_workflow.where(
                    _work_items.c.workspace == workspace
                )
            latest_workflow_id = (
                latest_workflow.order_by(_workflow_runs.c.id.desc())
                .limit(1)
                .scalar_subquery()
            )
            statement = (
                select(
                    _agent_runs.c.id.label("agent_run_id"),
                    _agent_runs.c.backend,
                    _agent_runs.c.role,
                    _agent_runs.c.session_id,
                    _agent_runs.c.active_pid,
                    _workflow_runs.c.workflow_name,
                    _workflow_runs.c.gate_status,
                    _work_items.c.type.label("work_item_type"),
                    _work_items.c.kind.label("work_item_kind"),
                )
                .join(_step_runs, _agent_runs.c.step_run_id == _step_runs.c.id)
                .join(
                    _workflow_runs,
                    _step_runs.c.workflow_run_id == _workflow_runs.c.id,
                )
                .join(
                    _work_items,
                    _workflow_runs.c.work_item_id == _work_items.c.id,
                )
                .where(_workflow_runs.c.id == latest_workflow_id)
                .where(_agent_runs.c.session_id.is_not(None))
                .order_by(_agent_runs.c.id.desc())
            )
            rows = connection.execute(statement)
            sessions: dict[str, dict[str, Any]] = {}
            for row in rows:
                session = dict(row._mapping)
                if session["backend"] not in sessions:
                    sessions[session["backend"]] = session
        return list(sessions.values())

    def active_agent_sessions(
        self, workspace: str, *, connection_id: str = "default"
    ) -> list[dict[str, int]]:
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(
                    _agent_runs.c.id.label("agent_run_id"),
                    _agent_runs.c.active_pid,
                )
                .join(_step_runs, _agent_runs.c.step_run_id == _step_runs.c.id)
                .join(
                    _workflow_runs,
                    _step_runs.c.workflow_run_id == _workflow_runs.c.id,
                )
                .join(_work_items, _workflow_runs.c.work_item_id == _work_items.c.id)
                .where(_work_items.c.workspace == workspace)
                .where(_work_items.c.connection_id == connection_id)
                .where(_agent_runs.c.active_pid.is_not(None))
            )
            return [dict(row._mapping) for row in rows]

    def set_agent_session_pid(self, agent_run_id: int, pid: int | None) -> None:
        with self._engine.begin() as connection:
            connection.execute(
                update(_agent_runs)
                .where(_agent_runs.c.id == agent_run_id)
                .values(active_pid=pid)
            )

    def find_latest_run(
        self, source: str, external_id: str, *, connection_id: str = "default"
    ) -> dict[str, Any] | None:
        """Return the newest workflow for a work item, across its revisions."""
        with self._engine.connect() as connection:
            run_id = connection.execute(
                select(_workflow_runs.c.id)
                .join(_work_items)
                .where(_work_items.c.source == source)
                .where(_work_items.c.connection_id == connection_id)
                .where(_work_items.c.external_id == external_id)
                .order_by(_workflow_runs.c.id.desc())
                .limit(1)
            ).scalar_one_or_none()
        return self.get_run(run_id) if run_id is not None else None

    def find_by_external_id(
        self, source: str, external_id: str, *, connection_id: str = "default"
    ) -> dict | None:
        with self._engine.connect() as connection:
            row = connection.execute(
                select(_work_items)
                .where(_work_items.c.source == source)
                .where(_work_items.c.connection_id == connection_id)
                .where(_work_items.c.external_id == external_id)
                .order_by(_work_items.c.id.desc())
                .limit(1)
            ).first()
            if row is None:
                return None
            return dict(row._mapping)

    def get_poll_cursor(
        self, source: str, external_id: str, *, connection_id: str = "default"
    ) -> dict[str, Any] | None:
        if not connection_id:
            raise ValueError("connection_id must be nonempty")
        with self._engine.connect() as connection:
            row = connection.execute(
                select(
                    _poll_cursors.c.source,
                    _poll_cursors.c.connection_id,
                    _poll_cursors.c.external_id,
                    _poll_cursors.c.initialized,
                    _poll_cursors.c.cursor.label("cursor"),
                    _poll_cursors.c.updated_at,
                )
                .where(_poll_cursors.c.source == source)
                .where(_poll_cursors.c.connection_id == connection_id)
                .where(_poll_cursors.c.external_id == external_id)
            ).first()
        return dict(row._mapping) if row is not None else None

    def list_poll_cursors(
        self, source: str, *, connection_id: str = "default"
    ) -> list[dict[str, Any]]:
        if not connection_id:
            raise ValueError("connection_id must be nonempty")
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(
                    _poll_cursors.c.source,
                    _poll_cursors.c.connection_id,
                    _poll_cursors.c.external_id,
                    _poll_cursors.c.initialized,
                    _poll_cursors.c.cursor.label("cursor"),
                    _poll_cursors.c.updated_at,
                )
                .where(_poll_cursors.c.source == source)
                .where(_poll_cursors.c.connection_id == connection_id)
                .order_by(_poll_cursors.c.external_id)
            )
            return [dict(row._mapping) for row in rows]

    def set_poll_cursor(
        self,
        source: str,
        external_id: str,
        initialized: bool,
        cursor: str,
        *,
        connection_id: str = "default",
    ) -> None:
        if not connection_id:
            raise ValueError("connection_id must be nonempty")
        values = {
            "source": source,
            "connection_id": connection_id,
            "external_id": external_id,
            "initialized": int(initialized),
            "cursor": cursor,
            "updated_at": _now(),
        }
        with self._engine.begin() as connection:
            _upsert(
                connection,
                _poll_cursors,
                values,
                ["connection_id", "source", "external_id"],
                {
                    name: value
                    for name, value in values.items()
                    if name not in {"connection_id", "source", "external_id"}
                },
            )

    def delete_poll_cursor(
        self, source: str, external_id: str, *, connection_id: str = "default"
    ) -> None:
        if not connection_id:
            raise ValueError("connection_id must be nonempty")
        from sqlalchemy import delete

        with self._engine.begin() as connection:
            connection.execute(
                delete(_poll_cursors)
                .where(_poll_cursors.c.source == source)
                .where(_poll_cursors.c.connection_id == connection_id)
                .where(_poll_cursors.c.external_id == external_id)
            )

    def incomplete_runs(self) -> list[dict[str, Any]]:
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(*_run_columns)
                .join(_work_items)
                .where(_workflow_runs.c.status == "RUNNING")
                .order_by(_workflow_runs.c.id.desc())
            )
            return [dict(row._mapping) for row in rows]


def open_run_store(
    config: Mapping[str, Any],
    config_root: Path,
    *,
    recover: bool = True,
    initialize_schema: bool = True,
    on_event: Callable[[int], None] | None = None,
) -> RunStore:
    """Open configured history, optionally recovering workflows left by a stopped process.

    Worker processes share the server's store and must pass ``recover=False``
    and ``initialize_schema=False``; schema creation and recovery belong to the
    control process that owns startup, not every opener.
    """
    database_url = config.get("database_url")
    database_url_env = config.get("database_url_env")
    if database_url_env is not None:
        if (
            not isinstance(database_url_env, str)
            or not database_url_env.isidentifier()
        ):
            raise ValueError("database_url_env must name an environment variable")
        if database_url is not None:
            raise ValueError("Configure either database_url or database_url_env, not both")
        database_url = os.environ.get(database_url_env)
        if not database_url:
            raise ValueError(
                f"Database environment variable {database_url_env!r} is empty"
            )
    if database_url is not None:
        if not isinstance(database_url, str) or not database_url.strip():
            raise ValueError("database_url must be a nonempty SQLAlchemy URL")
        store = RunStore(make_url(database_url), initialize_schema=initialize_schema, on_event=on_event,
                         checkpoint_max_bytes=config.get("agent_sessions", {}).get("checkpoint_max_bytes", DEFAULT_CHECKPOINT_LIMIT),
                         checkpoint_retention_count=config.get("agent_sessions", {}).get("checkpoint_retention_count", DEFAULT_CHECKPOINT_RETENTION))
    else:
        database_path = config.get("database_path", "data/orchestrator.db")
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("database_path must be a nonempty path")
        path = Path(database_path).expanduser()
        store = RunStore(
            path if path.is_absolute() else config_root / path,
            initialize_schema=initialize_schema,
            on_event=on_event,
            checkpoint_max_bytes=config.get("agent_sessions", {}).get("checkpoint_max_bytes", DEFAULT_CHECKPOINT_LIMIT),
            checkpoint_retention_count=config.get("agent_sessions", {}).get("checkpoint_retention_count", DEFAULT_CHECKPOINT_RETENTION),
        )

    if recover:
        from app.storage.recovery import detect_interrupted_runs

        detect_interrupted_runs(store)
        store.recover_interrupted_bug_followups()
    return store
