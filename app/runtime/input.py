"""Execution-scoped bootstrap download for remote task runtimes."""

from __future__ import annotations

import hashlib
import logging
import random
import secrets
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import quote, urlsplit

import httpx

from app.agents.policy import CONVERSATION_AGENT_ROLE
from app.repositories.action_runtime import DockerRepositoryActionRequest
from app.reviews.runtime import DockerReviewRequest
from app.runtime.agent_runner import DockerAgentRunnerRequest
from app.runtime.redaction import redactions
from app.storage.persistence import RunStore

LOGGER = logging.getLogger(__name__)


def validate_control_plane_url(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Runtime control_plane_url must be an HTTP(S) URL without credentials, query or fragment")
    return url.rstrip("/")


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def stage_runtime_input(
    store: RunStore, request: DockerAgentRunnerRequest
) -> tuple[str, str | None]:
    token = secrets.token_urlsafe(32)
    redactions.register_secret(token, purpose="Runtime bootstrap token")
    checkpoint_token = None
    if request.execution.agent_provider.get(CONVERSATION_AGENT_ROLE) == "codex_cli":
        checkpoint_token = secrets.token_urlsafe(32)
        redactions.register_secret(checkpoint_token, purpose="Runtime checkpoint capability")
    checkpoint = None
    if request.execution.continuation is not None:
        checkpoint = store.get_session_checkpoint(request.execution.continuation.checkpoint_execution_id)
        if checkpoint is None:
            raise ValueError("Conversation checkpoint is missing")
    store.save_conversation_runtime_policy(request.execution.execution_id, request.docker.model_dump(mode="json"))
    store.stage_runtime_input(
        request.execution.execution_id,
        {"docker": request.docker.model_dump(mode="json"), "checkpoint": checkpoint},
        token_digest(token),
        (datetime.now(UTC) + timedelta(minutes=15)).isoformat(),
        token_digest(checkpoint_token) if checkpoint_token else None,
    )
    return token, checkpoint_token


def stage_review_runtime_input(store: RunStore, request: DockerReviewRequest) -> str:
    token = secrets.token_urlsafe(32)
    redactions.register_secret(token, purpose="Review runtime bootstrap token")
    store.stage_review_runtime_input(
        request.execution.execution_id,
        {"docker": request.docker.model_dump(mode="json")},
        token_digest(token),
        (datetime.now(UTC) + timedelta(minutes=15)).isoformat(),
    )
    return token


def stage_repository_action_runtime_input(
    store: RunStore, request: DockerRepositoryActionRequest,
) -> str:
    token = secrets.token_urlsafe(32)
    redactions.register_secret(token, purpose="Repository action bootstrap token")
    store.stage_repository_action_runtime_input(
        request.execution.execution_id,
        {"docker": request.docker.model_dump(mode="json")},
        token_digest(token),
        (datetime.now(UTC) + timedelta(minutes=15)).isoformat(),
    )
    return token


def download_runtime_input(control_plane_url: str, execution_id: str, token: str,
                           *, timeout_seconds: float = 300, transport: httpx.BaseTransport | None = None) -> DockerAgentRunnerRequest:
    """Retry a temporarily unavailable control plane; never redirect the bearer token."""
    root = validate_control_plane_url(control_plane_url)
    redactions.register_secret(token, purpose="Runtime bootstrap token")
    deadline = time.monotonic() + timeout_seconds
    with httpx.Client(transport=transport, timeout=10, follow_redirects=False, trust_env=False) as client:
        while True:
            try:
                response = client.get(f"{root}/runtime/executions/{quote(execution_id, safe='')}/spec",
                                      headers={"Authorization": f"Bearer {token}"})
            except httpx.TransportError:
                response = None
            if response is not None and response.status_code == 200:
                request = DockerAgentRunnerRequest.model_validate_json(response.content)
                if request.execution.execution_id != execution_id:
                    raise ValueError("Downloaded runtime input belongs to another execution")
                return request
            if response is not None and response.status_code < 500:
                raise RuntimeError(f"Runtime input download rejected (HTTP {response.status_code})")
            if time.monotonic() >= deadline:
                raise RuntimeError("Control plane unavailable while downloading runtime input")
            time.sleep(min(1, max(0, deadline - time.monotonic())))


def upload_runtime_checkpoint(
    control_plane_url: str,
    execution_id: str,
    token: str,
    revision: int,
    checkpoint: dict,
    *,
    transport: httpx.BaseTransport | None = None,
) -> None:
    """Retry one checkpoint revision until the control plane durably ACKs it."""
    root = validate_control_plane_url(control_plane_url)
    redactions.register_secret(token, purpose="Runtime checkpoint capability")
    endpoint = f"{root}/runtime/executions/{quote(execution_id, safe='')}/checkpoint"
    LOGGER.info(
        "Checkpoint delivery started execution_id=%s session_id=%s revision=%s",
        execution_id,
        checkpoint.get("provider_session_id", "unknown"),
        revision,
    )
    delay = 1.0
    attempts = 0
    with httpx.Client(transport=transport, timeout=10, follow_redirects=False, trust_env=False) as client:
        while True:
            attempts += 1
            try:
                response = client.put(
                    endpoint,
                    headers={"Authorization": f"Bearer {token}"},
                    json={"revision": revision, "checkpoint": checkpoint},
                )
            except httpx.TransportError:
                response = None
            if response is not None and response.status_code in {200, 204}:
                LOGGER.info(
                    "Checkpoint delivery acknowledged execution_id=%s session_id=%s revision=%s",
                    execution_id,
                    checkpoint.get("provider_session_id", "unknown"),
                    revision,
                )
                return
            if response is not None and response.status_code not in {408, 425, 429} and response.status_code < 500:
                LOGGER.error(
                    "Checkpoint delivery rejected execution_id=%s session_id=%s status=%s",
                    execution_id,
                    checkpoint.get("provider_session_id", "unknown"),
                    response.status_code,
                )
                raise RuntimeError(
                    f"Checkpoint delivery rejected (HTTP {response.status_code})"
                ) from None
            status = response.status_code if response is not None else "connection_error"
            LOGGER.warning(
                "Checkpoint delivery retry execution_id=%s session_id=%s status=%s attempt=%s",
                execution_id,
                checkpoint.get("provider_session_id", "unknown"),
                status,
                attempts,
            )
            time.sleep(delay * random.uniform(0.8, 1.2))
            delay = min(delay * 2, 30.0)


def download_review_runtime_input(
    control_plane_url: str,
    execution_id: str,
    token: str,
    *,
    timeout_seconds: float = 300,
    transport: httpx.BaseTransport | None = None,
) -> DockerReviewRequest:
    """Fetch one review contract without redirecting its bootstrap capability."""
    root = validate_control_plane_url(control_plane_url)
    redactions.register_secret(token, purpose="Review runtime bootstrap token")
    deadline = time.monotonic() + timeout_seconds
    with httpx.Client(transport=transport, timeout=10, follow_redirects=False, trust_env=False) as client:
        while True:
            try:
                response = client.get(
                    f"{root}/runtime/reviews/{quote(execution_id, safe='')}/spec",
                    headers={"Authorization": f"Bearer {token}"},
                )
            except httpx.TransportError:
                response = None
            if response is not None and response.status_code == 200:
                request = DockerReviewRequest.model_validate_json(response.content)
                if request.execution.execution_id != execution_id:
                    raise ValueError("Downloaded review input belongs to another execution")
                return request
            if response is not None and response.status_code < 500:
                raise RuntimeError(f"Review runtime input rejected (HTTP {response.status_code})")
            if time.monotonic() >= deadline:
                raise RuntimeError("Control plane unavailable while downloading review input")
            time.sleep(min(1, max(0, deadline - time.monotonic())))


def download_repository_action_runtime_input(
    control_plane_url: str,
    execution_id: str,
    token: str,
    *,
    timeout_seconds: float = 300,
    transport: httpx.BaseTransport | None = None,
) -> DockerRepositoryActionRequest:
    """Fetch a repository action contract without redirecting its bearer token."""
    root = validate_control_plane_url(control_plane_url)
    redactions.register_secret(token, purpose="Repository action bootstrap token")
    deadline = time.monotonic() + timeout_seconds
    with httpx.Client(transport=transport, timeout=10, follow_redirects=False, trust_env=False) as client:
        while True:
            try:
                response = client.get(
                    f"{root}/runtime/repository-actions/{quote(execution_id, safe='')}/spec",
                    headers={"Authorization": f"Bearer {token}"},
                )
            except httpx.TransportError:
                response = None
            if response is not None and response.status_code == 200:
                request = DockerRepositoryActionRequest.model_validate_json(response.content)
                if request.execution.execution_id != execution_id:
                    raise ValueError("Downloaded repository action belongs to another execution")
                return request
            if response is not None and response.status_code < 500:
                raise RuntimeError(f"Repository action input rejected (HTTP {response.status_code})")
            if time.monotonic() >= deadline:
                raise RuntimeError("Control plane unavailable while downloading repository action input")
            time.sleep(min(1, max(0, deadline - time.monotonic())))
