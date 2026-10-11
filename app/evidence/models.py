"""Data returned by the evidence collection boundary."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum


class EvidenceStatus(StrEnum):
    EVIDENCE_FOUND = "evidence_found"
    NO_IDENTIFIER = "no_identifier"
    NO_SOURCE_CONFIGURED = "no_source_configured"
    NO_EVIDENCE_FOUND = "no_evidence_found"
    SOURCE_UNAVAILABLE = "source_unavailable"
    AUTH_ERROR = "auth_error"
    QUERY_ERROR = "query_error"


@dataclass
class LogRecord:
    timestamp: str | None = None
    level: str | None = None
    service: str | None = None
    logger: str | None = None
    message: str | None = None
    session_id: str | None = None
    trace_id: str | None = None
    span_id: str | None = None


@dataclass
class EvidenceBundle:
    status: EvidenceStatus
    source: str | None
    identifiers: dict[str, list[str]]
    records: list[LogRecord]
    human_url: str | None = None
    error: str | None = field(default=None, repr=False)
    retrieved_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
