"""Query Elasticsearch for records matching a work item's identifiers."""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

import httpx

from app.evidence.configuration import ElasticSourceConfig
from app.evidence.models import EvidenceBundle, EvidenceStatus, LogRecord
from app.evidence.query import EvidenceQuery


class ElasticEvidenceProvider:
    """Fetch a bounded set of matching log records from Elasticsearch."""

    def __init__(
        self,
        source: ElasticSourceConfig,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        # An injected client lets callers own connection pooling and makes the
        # HTTP boundary straightforward to exercise with MockTransport.
        self._client = client
        self._source = source

    async def collect(self, query: EvidenceQuery) -> EvidenceBundle:
        source = self._source.for_environment(query.environment)
        identifiers = {
            identifier_type: list(values)
            for identifier_type, values in query.identifiers.items()
        }
        if source is None:
            return self._bundle(
                self._source,
                EvidenceStatus.NO_SOURCE_CONFIGURED,
                identifiers,
            )
        copied_identifiers = {
            identifier_type: list(values)
            for identifier_type, values in identifiers.items()
            if values
        }
        if not copied_identifiers:
            return self._bundle(
                source,
                EvidenceStatus.NO_IDENTIFIER,
                copied_identifiers,
            )

        identifier_terms = [
            {"term": {field_name: value}}
            for identifier_type, values in copied_identifiers.items()
            if (field_name := source.identifier_mapping.get(identifier_type))
            for value in values
        ]
        if not identifier_terms:
            return self._bundle(
                source,
                EvidenceStatus.QUERY_ERROR,
                copied_identifiers,
                error=(
                    "No configured identifier field matches the extracted identifiers."
                ),
            )

        auth: tuple[str, str] | None = None
        headers: dict[str, str] | None = None
        if source.auth_scheme == "basic":
            username = os.environ.get(source.username_env or "ELASTIC_USERNAME")
            password = os.environ.get(source.password_env or "ELASTIC_PASSWORD")
            if not username or not password:
                return self._bundle(
                    source,
                    EvidenceStatus.AUTH_ERROR,
                    copied_identifiers,
                    error="Elastic Basic credentials are not configured.",
                )
            auth = (username, password)
        else:
            token = os.environ.get(source.token_env or "")
            if not token:
                return self._bundle(
                    source,
                    EvidenceStatus.AUTH_ERROR,
                    copied_identifiers,
                    error="Elastic authentication token is not configured.",
                )
            auth_scheme = "ApiKey" if source.auth_scheme == "api_key" else "Bearer"
            headers = {"Authorization": f"{auth_scheme} {token}"}

        client = self._client
        if client is None:
            async with httpx.AsyncClient(verify=source.verify_tls) as owned_client:
                return await self._query(
                    owned_client,
                    source,
                    copied_identifiers,
                    identifier_terms,
                    auth,
                    headers,
                    query.max_records,
                )
        return await self._query(
            client,
            source,
            copied_identifiers,
            identifier_terms,
            auth,
            headers,
            query.max_records,
        )

    async def _query(
        self,
        client: httpx.AsyncClient,
        source: ElasticSourceConfig,
        identifiers: dict[str, list[str]],
        identifier_terms: list[dict[str, Any]],
        auth: tuple[str, str] | None,
        headers: dict[str, str] | None,
        requested_limit: int,
    ) -> EvidenceBundle:
        max_records = min(source.max_records, requested_limit)
        filters: list[dict[str, Any]] = [
            {"term": {field_name: expected}}
            for field_name, expected in source.static_filters.items()
        ]
        if source.lookback_hours > 0:
            filters.append(
                {
                    "range": {
                        source.timestamp_field: {
                            "gte": f"now-{_format_number(source.lookback_hours)}h"
                        }
                    }
                }
            )

        source_fields = {
            source.timestamp_field,
            "log.level",
            "level",
            "service.name",
            "log.logger",
            "logger",
            "message",
            *(
                field_name.removesuffix(".keyword")
                for field_name in source.identifier_mapping.values()
            ),
        }
        if "service" in source.static_filters:
            source_fields.add("service")
        body = {
            "_source": {"includes": sorted(source_fields)},
            "size": max_records,
            "sort": [{source.timestamp_field: {"order": "desc"}}],
            "query": {
                "bool": {
                    "filter": filters,
                    "should": identifier_terms,
                    "minimum_should_match": 1,
                }
            },
        }

        try:
            if auth is None:
                response = await client.post(
                    _search_url(source),
                    json=body,
                    headers=headers,
                    timeout=source.timeout_seconds,
                    follow_redirects=False,
                )
            else:
                response = await client.post(
                    _search_url(source),
                    json=body,
                    auth=auth,
                    headers=headers,
                    timeout=source.timeout_seconds,
                    follow_redirects=False,
                )
        except (httpx.TimeoutException, httpx.TransportError):
            return self._bundle(
                source,
                EvidenceStatus.SOURCE_UNAVAILABLE,
                identifiers,
                error="Elastic is unavailable.",
            )

        if response.status_code in (401, 403):
            return self._bundle(
                source,
                EvidenceStatus.AUTH_ERROR,
                identifiers,
                error="Elastic rejected the configured credentials.",
            )
        if response.status_code == 429 or response.status_code >= 500:
            return self._bundle(
                source,
                EvidenceStatus.SOURCE_UNAVAILABLE,
                identifiers,
                error="Elastic is unavailable.",
            )
        if not response.is_success:
            return self._bundle(
                source,
                EvidenceStatus.QUERY_ERROR,
                identifiers,
                error="Elastic rejected the evidence query.",
            )

        try:
            payload = response.json()
            hits = payload["hits"]["hits"]
            if not isinstance(hits, list):
                raise TypeError
            records = [_log_record(hit, source) for hit in hits[:max_records]]
        except (KeyError, TypeError, ValueError, UnicodeDecodeError):
            return self._bundle(
                source,
                EvidenceStatus.QUERY_ERROR,
                identifiers,
                error="Elastic returned an invalid evidence response.",
            )

        if not records:
            return self._bundle(
                source,
                EvidenceStatus.NO_EVIDENCE_FOUND,
                identifiers,
                records,
            )
        return self._bundle(
            source,
            EvidenceStatus.EVIDENCE_FOUND,
            identifiers,
            records,
        )

    @staticmethod
    def _bundle(
        source: ElasticSourceConfig,
        status: EvidenceStatus,
        identifiers: dict[str, list[str]],
        records: list[LogRecord] | None = None,
        error: str | None = None,
    ) -> EvidenceBundle:
        return EvidenceBundle(
            status=status,
            source=source.type,
            identifiers=identifiers,
            records=records or [],
            human_url=source.human_url,
            error=error,
        )


def _search_url(source: ElasticSourceConfig) -> str:
    parts = urlsplit(source.url)
    # Index names are one URL path segment; quoting prevents a configured
    # slash, query marker, or fragment marker from changing the request target.
    index = quote(source.index, safe=",*-_")
    path = f"{parts.path.rstrip('/')}/{index}/_search"
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def _format_number(value: float) -> str:
    numeric_value = float(value)
    return str(int(numeric_value)) if numeric_value.is_integer() else str(numeric_value)


def _log_record(hit: Any, source: ElasticSourceConfig) -> LogRecord:
    if not isinstance(hit, dict):
        raise TypeError
    document = hit.get("_source")
    if not isinstance(document, dict):
        raise TypeError

    mapped_ids = {
        # Elasticsearch keyword multi-fields are indexed separately and do not
        # appear in _source, which stores the base field instead.
        name: _string_value(_field_value(document, field_name.removesuffix(".keyword")))
        for name, field_name in source.identifier_mapping.items()
        if name in {"session_id", "trace_id", "span_id"}
    }
    return LogRecord(
        timestamp=_string_value(_field_value(document, source.timestamp_field)),
        level=_first_string(document, "log.level", "level"),
        service=_first_string(document, "service.name", "service"),
        logger=_first_string(document, "log.logger", "logger"),
        message=_first_string(document, "message"),
        session_id=mapped_ids.get("session_id"),
        trace_id=mapped_ids.get("trace_id"),
        span_id=mapped_ids.get("span_id"),
    )


def _first_string(document: Mapping[str, Any], *paths: str) -> str | None:
    for path in paths:
        value = _string_value(_field_value(document, path))
        if value is not None:
            return value
    return None


def _field_value(document: Mapping[str, Any], path: str) -> Any:
    if path in document:
        return document[path]
    value: Any = document
    for part in path.split("."):
        if not isinstance(value, Mapping) or part not in value:
            return None
        value = value[part]
    return value


def _string_value(value: Any) -> str | None:
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return None
