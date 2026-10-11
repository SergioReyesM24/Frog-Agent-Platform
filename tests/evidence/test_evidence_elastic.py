"""HTTP boundary tests for the Elasticsearch evidence provider."""

import asyncio
import base64
import json

import httpx
import pytest

from app.evidence.configuration import ElasticSourceConfig
from app.evidence.elastic import ElasticEvidenceProvider
from app.evidence.models import EvidenceStatus
from app.evidence.query import EvidenceQuery

TOKEN_ENV = "ELASTIC_EVIDENCE_TEST_TOKEN"
TOKEN = "test-secret-token"


def _source(**changes: object) -> ElasticSourceConfig:
    values: dict[str, object] = {
        "type": "elasticsearch",
        "url": "https://elastic.example/base/",
        "index": "logs-*",
        "token_env": TOKEN_ENV,
        "identifier_mapping": {
            "session_id": "session.id.keyword",
            "trace_id": "trace.id.keyword",
        },
        "static_filters": {"service.name.keyword": "payments", "enabled": True},
        "timestamp_field": "@timestamp",
        "lookback_hours": 24,
        "max_records": 25,
        "human_url": "https://elastic.example/app/discover",
        "timeout_seconds": 1.5,
    }
    values.update(changes)
    return ElasticSourceConfig(**values)  # type: ignore[arg-type]


def _provider(
    handler: httpx.MockTransport,
    source: ElasticSourceConfig | None = None,
) -> tuple[ElasticEvidenceProvider, httpx.AsyncClient]:
    client = httpx.AsyncClient(transport=handler)
    return ElasticEvidenceProvider(source or _source(), client), client


def _query(identifiers: dict[str, list[str]], environment: str = "pro") -> EvidenceQuery:
    return EvidenceQuery(
        {name: tuple(values) for name, values in identifiers.items()},
        {},
        environment,
        100,
    )


def test_collect_builds_bounded_query_and_maps_records(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(TOKEN_ENV, TOKEN)
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "hits": {
                    "hits": [
                        {
                            "_source": {
                                "@timestamp": "2026-09-26T10:15:00Z",
                                "log": {"level": "ERROR", "logger": "checkout"},
                                "service": {"name": "payments"},
                                "message": "payment failed",
                                "session": {"id": "session-7"},
                                "trace": {"id": "trace-9"},
                            }
                        }
                    ]
                }
            },
        )

    async def run() -> None:
        provider, client = _provider(httpx.MockTransport(respond))
        try:
            bundle = await provider.collect(
                _query({"session_id": ["session-7", "session-8"], "trace_id": ["trace-9"]})
            )
        finally:
            await client.aclose()

        assert bundle.status is EvidenceStatus.EVIDENCE_FOUND
        assert bundle.source == "elasticsearch"
        assert bundle.human_url == "https://elastic.example/app/discover"
        assert len(bundle.records) == 1
        record = bundle.records[0]
        assert record.timestamp == "2026-09-26T10:15:00Z"
        assert record.level == "ERROR"
        assert record.service == "payments"
        assert record.logger == "checkout"
        assert record.message == "payment failed"
        assert record.session_id == "session-7"
        assert record.trace_id == "trace-9"

        request = requests[0]
        assert request.method == "POST"
        assert str(request.url) == "https://elastic.example/base/logs-*/_search"
        assert request.url.query == b""
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        assert request.extensions["timeout"]["read"] == 1.5
        body = json.loads(request.content)
        assert body["_source"] == {
            "includes": [
                "@timestamp",
                "level",
                "log.level",
                "log.logger",
                "logger",
                "message",
                "service.name",
                "session.id",
                "trace.id",
            ]
        }
        assert body["size"] == 25
        assert body["sort"] == [{"@timestamp": {"order": "desc"}}]
        query = body["query"]["bool"]
        assert query["filter"] == [
            {"term": {"service.name.keyword": "payments"}},
            {"term": {"enabled": True}},
            {"range": {"@timestamp": {"gte": "now-24h"}}},
        ]
        assert query["should"] == [
            {"term": {"session.id.keyword": "session-7"}},
            {"term": {"session.id.keyword": "session-8"}},
            {"term": {"trace.id.keyword": "trace-9"}},
        ]
        assert query["minimum_should_match"] == 1

    asyncio.run(run())


@pytest.mark.parametrize(
    ("status_code", "expected"),
    [
        (401, EvidenceStatus.AUTH_ERROR),
        (403, EvidenceStatus.AUTH_ERROR),
        (429, EvidenceStatus.SOURCE_UNAVAILABLE),
        (503, EvidenceStatus.SOURCE_UNAVAILABLE),
        (400, EvidenceStatus.QUERY_ERROR),
    ],
)
def test_http_failures_are_mapped_without_response_details(
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
    expected: EvidenceStatus,
) -> None:
    monkeypatch.setenv(TOKEN_ENV, TOKEN)

    async def run() -> None:
        provider, client = _provider(
            httpx.MockTransport(
                lambda request: httpx.Response(
                    status_code,
                    text=f"backend echoed {TOKEN}",
                    request=request,
                )
            ),
        )
        try:
            bundle = await provider.collect(_query({"session_id": ["session-7"]}))
        finally:
            await client.aclose()
        assert bundle.status is expected
        assert bundle.error is not None
        assert TOKEN not in bundle.error
        assert "backend echoed" not in bundle.error

    asyncio.run(run())


def test_invalid_json_and_empty_hits_have_distinct_statuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(TOKEN_ENV, TOKEN)

    async def collect(response: httpx.Response) -> EvidenceStatus:
        provider, client = _provider(httpx.MockTransport(lambda request: response))
        try:
            bundle = await provider.collect(_query({"session_id": ["session-7"]}))
        finally:
            await client.aclose()
        return bundle.status

    async def run() -> None:
        invalid = httpx.Response(200, content=b"not-json")
        empty = httpx.Response(200, json={"hits": {"hits": []}})
        assert await collect(invalid) is EvidenceStatus.QUERY_ERROR
        assert await collect(empty) is EvidenceStatus.NO_EVIDENCE_FOUND

    asyncio.run(run())


def test_transport_failure_and_missing_token_do_not_expose_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(TOKEN_ENV, TOKEN)

    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"failed with {TOKEN}", request=request)

    async def run() -> None:
        provider, client = _provider(httpx.MockTransport(fail))
        try:
            unavailable = await provider.collect(_query({"session_id": ["session-7"]}))
        finally:
            await client.aclose()

        monkeypatch.delenv(TOKEN_ENV)
        missing_token = await ElasticEvidenceProvider(_source()).collect(
            _query({"session_id": ["session-7"]})
        )

        assert unavailable.status is EvidenceStatus.SOURCE_UNAVAILABLE
        assert unavailable.error is not None and TOKEN not in unavailable.error
        assert missing_token.status is EvidenceStatus.AUTH_ERROR
        assert missing_token.error is not None and TOKEN not in missing_token.error

    asyncio.run(run())


def test_no_identifiers_skips_http_request(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(TOKEN_ENV, TOKEN)
    calls: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200)

    async def run() -> None:
        provider, client = _provider(httpx.MockTransport(respond))
        try:
            bundle = await provider.collect(_query({}))
        finally:
            await client.aclose()
        assert bundle.status is EvidenceStatus.NO_IDENTIFIER
        assert calls == []

    asyncio.run(run())


def test_basic_auth_uses_elastic_username_and_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ELASTIC_USERNAME", "elastic-reader")
    monkeypatch.setenv("ELASTIC_PASSWORD", "reader-password")
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"hits": {"hits": []}})

    async def run() -> None:
        provider, client = _provider(httpx.MockTransport(respond), _source(auth_scheme="basic", token_env=None))
        try:
            bundle = await provider.collect(
                _query({"session_id": ["session-7"]}),
            )
        finally:
            await client.aclose()

        assert bundle.status is EvidenceStatus.NO_EVIDENCE_FOUND
        assert requests[0].headers["Authorization"].startswith("Basic ")

    asyncio.run(run())


def test_basic_auth_uses_selected_environment_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ELASTIC_PRE_USERNAME", "pre-reader")
    monkeypatch.setenv("ELASTIC_PRE_PASSWORD", "pre-password")
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"hits": {"hits": []}})

    async def run() -> None:
        source = _source(
            auth_scheme="basic",
            token_env=None,
            username_env="ELASTIC_PRE_USERNAME",
            password_env="ELASTIC_PRE_PASSWORD",
        )
        provider, client = _provider(httpx.MockTransport(respond), source)
        try:
            bundle = await provider.collect(
                _query({"session_id": ["session-7"]}),
            )
        finally:
            await client.aclose()

        assert bundle.status is EvidenceStatus.NO_EVIDENCE_FOUND
        encoded_credentials = requests[0].headers["Authorization"].split(" ", 1)[1]
        credentials = base64.b64decode(encoded_credentials).decode()
        assert credentials == "pre-reader:pre-password"

    asyncio.run(run())
