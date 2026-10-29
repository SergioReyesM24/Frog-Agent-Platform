"""Durable repository-action state, templates, and worker bootstrap inputs."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy import (
    JSON,
    Column,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
    delete,
    insert,
    select,
    update,
)
from sqlalchemy.engine import URL
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import NullPool

from app.runtime.redaction import redact_output

_metadata = MetaData()
_actions = Table(
    "repository_actions",
    _metadata,
    Column("id", String, primary_key=True),
    Column("repository", String, nullable=False, index=True),
    Column("action_type", String, nullable=False),
    Column("status", String, nullable=False, index=True),
    Column("parent_action_id", ForeignKey("repository_actions.id"), index=True),
    Column("attempt", Integer, nullable=False, default=1),
    Column("created_at", String, nullable=False),
    Column("started_at", String),
    Column("finished_at", String),
    Column("error", String),
    Column("payload", JSON, nullable=False),
)
_templates = Table(
    "repository_action_templates",
    _metadata,
    Column("scope", String, primary_key=True),
    Column("repository", String, primary_key=True),
    Column("action_type", String, primary_key=True),
    Column("template", JSON, nullable=False),
)


class RepositoryActionStore:
    """Persistence for action/report semantics, separate from workflow history."""

    def __init__(self, database: Path | str | URL, *, initialize_schema: bool = True) -> None:
        if isinstance(database, URL) or isinstance(database, str) and "://" in database:
            database_url = database
        else:
            path = Path(database)
            path.parent.mkdir(parents=True, exist_ok=True)
            database_url = URL.create("sqlite", database=str(path))
        self._engine = create_engine(database_url, poolclass=NullPool)
        if initialize_schema:
            _metadata.create_all(self._engine)

    def close(self) -> None:
        self._engine.dispose()

    def create_action(self, action: dict[str, Any]) -> dict[str, Any]:
        row = self._row(action)
        try:
            with self._engine.begin() as connection:
                connection.execute(insert(_actions).values(**row))
        except IntegrityError:
            existing = self.get_action(action["id"])
            if existing is None:
                raise
            return existing
        return action

    def save_action(self, action: dict[str, Any]) -> dict[str, Any]:
        row = self._row(action)
        with self._engine.begin() as connection:
            updated = connection.execute(update(_actions).where(
                _actions.c.id == action["id"]
            ).values(**{key: value for key, value in row.items() if key != "id"}))
            if updated.rowcount == 0:
                connection.execute(insert(_actions).values(**row))
        return action

    def get_action(self, action_id: str) -> dict[str, Any] | None:
        with self._engine.connect() as connection:
            row = connection.execute(select(_actions).where(_actions.c.id == action_id)).mappings().first()
        return self._decode(row) if row else None

    def list_actions(self, repository: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        statement = select(_actions).order_by(_actions.c.created_at.desc()).limit(limit)
        if repository is not None:
            statement = statement.where(_actions.c.repository == repository)
        with self._engine.connect() as connection:
            rows = connection.execute(statement).mappings().all()
        return [self._decode(row) for row in rows]

    def active_action(self, repository: str, action_type: str, branch: str) -> dict[str, Any] | None:
        with self._engine.connect() as connection:
            row = connection.execute(select(_actions).where(
                _actions.c.repository == repository,
                _actions.c.action_type == action_type,
                _actions.c.payload["base_branch"].as_string() == branch,
                _actions.c.status.in_(("QUEUED", "RUNNING")),
            ).order_by(_actions.c.created_at.desc()).limit(1)).mappings().first()
        return self._decode(row) if row else None

    def children(self, parent_action_id: str) -> list[dict[str, Any]]:
        with self._engine.connect() as connection:
            rows = connection.execute(select(_actions).where(
                _actions.c.parent_action_id == parent_action_id
            ).order_by(_actions.c.created_at)).mappings().all()
        return [self._decode(row) for row in rows]

    def save_template(self, action_type: str, template: dict[str, Any] | None,
                      repository: str | None = None) -> None:
        scope = "repository" if repository is not None else "common"
        repository_key = repository or ""
        with self._engine.begin() as connection:
            where = (_templates.c.scope == scope,
                     _templates.c.repository == repository_key,
                     _templates.c.action_type == action_type)
            if template is None:
                connection.execute(delete(_templates).where(*where))
            else:
                updated = connection.execute(update(_templates).where(*where).values(template=template))
                if updated.rowcount == 0:
                    connection.execute(insert(_templates).values(scope=scope,
                        repository=repository_key, action_type=action_type, template=template))

    def templates(self) -> dict[str, Any]:
        with self._engine.connect() as connection:
            rows = connection.execute(select(_templates)).mappings().all()
        result: dict[str, Any] = {"templates": {}, "repositories": {}}
        for row in rows:
            if row["scope"] == "common":
                result["templates"][row["action_type"]] = dict(row["template"])
            else:
                result["repositories"].setdefault(row["repository"], {})[
                    row["action_type"]
                ] = dict(row["template"])
        return result

    def delete_analysis_type(self, action_type: str) -> None:
        """Remove a definition and its overrides, retaining every execution snapshot."""
        with self._engine.begin() as connection:
            connection.execute(delete(_templates).where(_templates.c.action_type == action_type))

    @staticmethod
    def _row(action: dict[str, Any]) -> dict[str, Any]:
        payload = dict(action)
        return {
            "id": action["id"], "repository": action["repository"],
            "action_type": action["action"], "status": action["status"],
            "parent_action_id": action.get("parent_job_id"),
            "attempt": int(action.get("attempt", 1)),
            "created_at": action["created_at"],
            "started_at": action.get("started_at"),
            "finished_at": action.get("finished_at"),
            "error": redact_output(action["error"])[:4000] if action.get("error") else None,
            "payload": payload,
        }

    @staticmethod
    def _decode(row: Any) -> dict[str, Any]:
        action = dict(row["payload"])
        for key in ("id", "repository", "status", "parent_action_id", "attempt",
                    "created_at", "started_at", "finished_at", "error"):
            value = row[key]
            if key == "parent_action_id":
                key = "parent_job_id"
            if value is not None or key in {"id", "repository", "status", "attempt", "created_at"}:
                action[key] = value
        return action
