"""Observe the controlled local demo; never deploy or delete customer resources."""

import argparse
import json
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.storage.persistence import RunStore


class DemoEnvironmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    repository: str = Field(min_length=1, max_length=200)
    expected_sha: str
    endpoint: str
    cleanup_owner: str = Field(min_length=1, max_length=200)
    timeout_seconds: int = Field(default=30, ge=1, le=3600)
    ttl_seconds: int = Field(default=300, ge=1, le=86400)

    @field_validator("expected_sha")
    @classmethod
    def immutable_sha(cls, value: str) -> str:
        if not re.fullmatch(r"[0-9a-f]{40}", value):
            raise ValueError("expected_sha must be a full lowercase Git SHA-1, never a branch/tag")
        return value

    @field_validator("endpoint")
    @classmethod
    def permitted_endpoint(cls, value: str) -> str:
        parsed = urlsplit(value)
        if (
            parsed.scheme != "http" or parsed.hostname != "127.0.0.1"
            or parsed.port is None or not 1 <= parsed.port <= 65535
            or parsed.username is not None or parsed.password is not None
            or parsed.path != "/deployment" or parsed.query or parsed.fragment
            or value != f"http://127.0.0.1:{parsed.port}/deployment"
        ):
            raise ValueError("demo endpoint must be http://127.0.0.1:<port>/deployment")
        return value


class DemoEnvironmentObserver:
    """One concrete integration, using the control plane's durable store.

    Rechecking READY is intentional: a URL may serve a different revision later.
    Deadlines are absolute and checked again after every bounded HTTP request.
    """

    def __init__(self, store: RunStore, *, clock: Callable[[], float] = time.time):
        self.store = store
        self.clock = clock

    def ensure(self, observation_id: str, request: DemoEnvironmentRequest) -> dict[str, Any]:
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", observation_id):
            raise ValueError("observation id must contain 1–100 letters, digits, '_' or '-'")
        now = self.clock()
        return self.store.ensure_environment_observation(
            observation_id, request.model_dump(), {
                "status": "PREPARING", "created_at": now, "checked_at": None,
                "deadline_at": now + request.timeout_seconds,
                "expires_at": now + request.ttl_seconds,
                "deployed_sha": None, "reason": None,
            },
        )

    def check(self, observation_id: str) -> dict[str, Any]:
        row = self.store.get_environment_observation(observation_id)
        if row is None:
            raise ValueError("unknown observation id")
        request = DemoEnvironmentRequest.model_validate(row["request"])
        snapshot = dict(row["snapshot"])
        status = snapshot["status"]
        if status in {"FAILED", "TIMED_OUT", "EXPIRED"}:
            return row
        now = self.clock()
        reason = None
        deployed_sha = None
        # Expiry takes precedence over readiness, even for a previously READY URL.
        if now >= snapshot["expires_at"]:
            status, reason = "EXPIRED", "TTL_EXPIRED"
        elif status == "PREPARING" and now >= snapshot["deadline_at"]:
            status, reason = "TIMED_OUT", "READINESS_TIMEOUT"
        else:
            remaining = snapshot["expires_at"] - now
            if status == "PREPARING":
                remaining = min(remaining, snapshot["deadline_at"] - now)
            status, reason, deployed_sha = self._probe(request, min(2.0, remaining))
            now = self.clock()
            if now >= snapshot["expires_at"]:
                status, reason = "EXPIRED", "TTL_EXPIRED"
            elif row["snapshot"]["status"] == "PREPARING" and now >= snapshot["deadline_at"]:
                status, reason = "TIMED_OUT", "READINESS_TIMEOUT"
            elif row["snapshot"]["status"] == "READY" and status == "PREPARING":
                # Lost availability cannot continue accrediting a READY environment.
                status, reason = "FAILED", "AVAILABILITY_LOST"
        snapshot.update(status=status, reason=reason, deployed_sha=deployed_sha, checked_at=now)
        self.store.advance_environment_observation(observation_id, row["version"], snapshot)
        # A concurrent observer may have invalidated this result. Return durable truth.
        result = self.store.get_environment_observation(observation_id)
        assert result is not None
        return result

    @staticmethod
    def _probe(request: DemoEnvironmentRequest, timeout: float) -> tuple[str, str | None, str | None]:
        try:
            payload = read_demo_json(request.endpoint, timeout)
        except httpx.HTTPStatusError as error:
            if error.response.status_code in {502, 503, 504}:
                return "PREPARING", "HTTP_UNAVAILABLE", None
            return "FAILED", "UNVERIFIABLE_REVISION", None
        except httpx.HTTPError:
            return "PREPARING", "HTTP_UNAVAILABLE", None
        except (ValueError, UnicodeError):
            return "FAILED", "UNVERIFIABLE_REVISION", None
        if not isinstance(payload, dict):
            return "FAILED", "UNVERIFIABLE_REVISION", None
        sha = payload.get("commit_sha")
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
            return "FAILED", "UNVERIFIABLE_REVISION", None
        if sha != request.expected_sha:
            return "FAILED", "SHA_MISMATCH", sha
        if type(payload.get("ready")) is not bool:
            return "FAILED", "UNVERIFIABLE_READINESS", sha
        return ("READY", None, sha) if payload["ready"] else ("PREPARING", "NOT_READY", sha)


def read_demo_json(endpoint: str, timeout: float) -> Any:
    """Bounded reads for this demo only; callers validate its semantic response."""
    deadline = time.monotonic() + timeout
    with (
        httpx.Client(trust_env=False, follow_redirects=False, timeout=timeout) as client,
        client.stream("GET", endpoint, headers={"Accept-Encoding": "identity"}) as response,
    ):
        response.raise_for_status()
        if response.status_code != 200 or response.headers.get("content-encoding", "identity") != "identity":
            raise ValueError("unverifiable demo response")
        body = bytearray()
        for chunk in response.iter_raw(chunk_size=1):
            if time.monotonic() >= deadline:
                raise httpx.ReadTimeout("demo response exceeded its deadline")
            body.extend(chunk)
            if len(body) > 4096:
                raise ValueError("demo response exceeds evidence limit")
        return json.loads(body)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--id", required=True, help="stable observation attempt id; reuse after restart")
    parser.add_argument("--request", type=Path, help="admit once from JSON; omit to resume/check")
    parser.add_argument("--wait", action="store_true", help="poll until ready or terminal")
    args = parser.parse_args()
    store = RunStore(args.database)
    try:
        observer = DemoEnvironmentObserver(store)
        if args.request:
            observer.ensure(args.id, DemoEnvironmentRequest.model_validate_json(args.request.read_text("utf-8")))
        while True:
            result = observer.check(args.id)
            if not args.wait or result["snapshot"]["status"] != "PREPARING":
                print(json.dumps(result, indent=2))
                return 0 if result["snapshot"]["status"] == "READY" else 1
            time.sleep(0.25)
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
