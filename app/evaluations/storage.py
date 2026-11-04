"""Immutable admissions and replaceable projections, with optimistic concurrency."""

from sqlalchemy import JSON, Column, Integer, MetaData, String, Table, create_engine, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import NullPool

_metadata = MetaData()
_evaluations = Table(
    "change_evaluations", _metadata,
    Column("id", String, primary_key=True),
    Column("repository", String, nullable=False, index=True),
    Column("created_at", String, nullable=False),
    Column("version", Integer, nullable=False),
    Column("status", String, nullable=False, index=True),
    Column("request_hash", String, nullable=False),
    Column("snapshot", JSON, nullable=False),
    Column("progress", JSON, nullable=False),
)


_deployments = Table(
    "change_evaluation_deployments", _metadata,
    Column("id", String, primary_key=True),
    Column("repository", String, nullable=False, index=True),
    Column("environment", String, nullable=False),
    Column("pull_request", Integer, nullable=False),
    Column("head_sha", String, nullable=False),
    Column("url", String, nullable=False),
    Column("created_at", String, nullable=False),
    Column("expires_at", String, nullable=False),
    Column("deployed_at", String, nullable=False),
    Column("status", String, nullable=False),
    Column("payload", JSON, nullable=False),
)


class EvaluationStore:
    def __init__(self, database_url):
        self._engine = create_engine(database_url, poolclass=NullPool)
        _metadata.create_all(self._engine)

    def close(self):
        self._engine.dispose()

    def get(self, evaluation_id):
        with self._engine.connect() as connection:
            row = connection.execute(select(_evaluations).where(_evaluations.c.id == evaluation_id)).mappings().first()
        return dict(row) if row else None

    def create(self, row):
        try:
            with self._engine.begin() as connection:
                connection.execute(insert(_evaluations).values(**row))
        except IntegrityError:
            existing = self.get(row["id"])
            if existing is None:
                raise
            return existing
        return row

    def get_deployment(self, identifier):
        with self._engine.connect() as connection:
            row = connection.execute(select(_deployments).where(_deployments.c.id == identifier)).mappings().first()
            return dict(row) if row else None

    def record_deployment(self, row):
        try:
            with self._engine.begin() as connection:
                current = connection.execute(select(_deployments).where(
                    _deployments.c.repository == row["repository"],
                    _deployments.c.environment == row["environment"],
                    _deployments.c.url == row["url"], _deployments.c.status == "ACTIVE",
                ).order_by(_deployments.c.deployed_at.desc()).limit(1)).mappings().first()
                if current and current["id"] != row["id"] and current["deployed_at"] == row["deployed_at"]:
                    raise ValueError("Dos despliegues distintos no pueden compartir el mismo instante y URL")
                if current and current["deployed_at"] > row["deployed_at"]:
                    row = {**row, "status": "SUPERSEDED"}
                connection.execute(insert(_deployments).values(**row))
                # Invalidate an older revision even when a different PR reuses its URL.
                connection.execute(update(_deployments).where(
                    _deployments.c.repository == row["repository"],
                    _deployments.c.environment == row["environment"],
                    _deployments.c.url == row["url"], _deployments.c.id != row["id"],
                    _deployments.c.status == "ACTIVE", _deployments.c.deployed_at < row["deployed_at"],
                ).values(status="SUPERSEDED"))
        except IntegrityError:
            existing = self.get_deployment(row["id"])
            if existing is None:
                raise
            if existing["payload"] != row["payload"]:
                raise ValueError("El identificador de despliegue ya tiene otro contenido")
            return existing
        return row

    def deployment_for(self, repository, environment, number, sha, now):
        with self._engine.connect() as connection:
            row = connection.execute(select(_deployments).where(
                _deployments.c.repository == repository, _deployments.c.environment == environment,
                _deployments.c.pull_request == number, _deployments.c.head_sha == sha,
                _deployments.c.status == "ACTIVE", _deployments.c.expires_at > now,
            ).order_by(_deployments.c.created_at.desc(), _deployments.c.id).limit(1)).mappings().first()
            return dict(row) if row else None

    def list(self, repository=None, *, active=False):
        statement = select(_evaluations).order_by(_evaluations.c.created_at.desc()).limit(500)
        if repository:
            statement = statement.where(_evaluations.c.repository == repository)
        if active:
            statement = statement.where(_evaluations.c.status.in_(["WAITING_FOR_DEPLOYMENT", "WAITING_FOR_ENVIRONMENT", "QUEUED", "RUNNING"]))
        with self._engine.connect() as connection:
            return [dict(row) for row in connection.execute(statement).mappings()]

    def advance(self, row, progress):
        with self._engine.begin() as connection:
            result = connection.execute(update(_evaluations).where(
                _evaluations.c.id == row["id"], _evaluations.c.version == row["version"],
            ).values(version=row["version"] + 1, status=progress["status"], progress=progress))
        return result.rowcount == 1
