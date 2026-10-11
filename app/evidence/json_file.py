"""Read bounded evidence records from a configured JSON file."""

from __future__ import annotations

import json
from typing import Any

from app.evidence.configuration import JsonFileSourceConfig
from app.evidence.models import EvidenceBundle, EvidenceStatus, LogRecord
from app.evidence.query import EvidenceQuery


class JsonFileEvidenceProvider:
    def __init__(self, source: JsonFileSourceConfig) -> None:
        self._source = source

    async def collect(self, query: EvidenceQuery) -> EvidenceBundle:
        identifiers = {name: list(values) for name, values in query.identifiers.items()}
        if not identifiers:
            return self._bundle(EvidenceStatus.NO_IDENTIFIER, identifiers)
        try:
            payload = json.loads(self._source.path.read_text(encoding="utf-8"))
            rows = payload if isinstance(payload, list) else payload["records"]
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise ValueError
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError, ValueError):
            return self._bundle(
                EvidenceStatus.QUERY_ERROR,
                identifiers,
                error="The configured JSON evidence file is unavailable or invalid.",
            )

        matches = [row for row in rows if self._matches(row, query)]
        records = [_record(row) for row in matches[: min(self._source.max_records, query.max_records)]]
        return self._bundle(
            EvidenceStatus.EVIDENCE_FOUND if records else EvidenceStatus.NO_EVIDENCE_FOUND,
            identifiers,
            records,
        )

    def _matches(self, row: dict[str, Any], query: EvidenceQuery) -> bool:
        for identifier, values in query.identifiers.items():
            field_name = self._source.identifier_mapping.get(identifier)
            if field_name and row.get(field_name) in values:
                return True
        return False

    def _bundle(
        self,
        status: EvidenceStatus,
        identifiers: dict[str, list[str]],
        records: list[LogRecord] | None = None,
        error: str | None = None,
    ) -> EvidenceBundle:
        return EvidenceBundle(
            status=status,
            source=self._source.type,
            identifiers=identifiers,
            records=records or [],
            error=error,
        )


def _record(row: dict[str, Any]) -> LogRecord:
    return LogRecord(
        timestamp=_string(row.get("timestamp")),
        level=_string(row.get("level")),
        service=_string(row.get("service")),
        logger=_string(row.get("logger")),
        message=_string(row.get("message")),
        session_id=_string(row.get("session_id")),
        trace_id=_string(row.get("trace_id")),
        span_id=_string(row.get("span_id")),
    )


def _string(value: Any) -> str | None:
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return None
