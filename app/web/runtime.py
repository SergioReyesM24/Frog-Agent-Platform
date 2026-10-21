"""Authenticated runtime-only bootstrap and checkpoint endpoints."""

import json
import logging

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError

from app.agents.checkpoints import ProviderCheckpoint
from app.runtime.input import token_digest
from app.storage.persistence import (
    RunStore,
    RuntimeCheckpointConflict,
    RuntimeCheckpointUnauthorized,
)

LOGGER = logging.getLogger(__name__)


async def _checkpoint_request_body(request: Request, limit: int) -> bytes:
    max_body_bytes = ((limit + 2) // 3) * 4 + 16_384
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > max_body_bytes:
                raise HTTPException(413, "Checkpoint upload exceeds the size limit")
        except ValueError:
            raise HTTPException(400, "Invalid checkpoint upload") from None
    chunks = bytearray()
    async for chunk in request.stream():
        chunks.extend(chunk)
        if len(chunks) > max_body_bytes:
            raise HTTPException(413, "Checkpoint upload exceeds the size limit")
    return bytes(chunks)


def runtime_router(store: RunStore) -> APIRouter:
    router = APIRouter()

    @router.get("/runtime/executions/{execution_id}/spec")
    def execution_spec(execution_id: str, authorization: str | None = Header(default=None)):
        scheme, _, token = (authorization or "").partition(" ")
        payload = (store.runtime_input_for_token(execution_id, token_digest(token))
                   if scheme.lower() == "bearer" and token else None)
        if payload is None:
            raise HTTPException(404, "Runtime input unavailable")
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    @router.put("/runtime/executions/{execution_id}/checkpoint", status_code=204)
    async def execution_checkpoint(
        execution_id: str,
        request: Request,
        authorization: str | None = Header(default=None),
    ):
        scheme, _, token = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not token or not store.runtime_checkpoint_authorized(
            execution_id, token_digest(token)
        ):
            raise HTTPException(404, "Runtime checkpoint capability unavailable")
        if "application/json" not in request.headers.get("content-type", "").lower():
            raise HTTPException(415, "Checkpoint upload must be JSON")
        body = await _checkpoint_request_body(request, store.checkpoint_max_bytes)
        try:
            payload = json.loads(body)
            if not isinstance(payload, dict) or set(payload) != {"revision", "checkpoint"}:
                raise ValueError
            revision = payload["revision"]
            if isinstance(revision, bool) or not isinstance(revision, int):
                raise ValueError
            checkpoint = ProviderCheckpoint.model_validate(payload["checkpoint"])
        except (ValueError, TypeError, ValidationError):
            raise HTTPException(422, "Invalid checkpoint upload") from None
        try:
            store.save_runtime_checkpoint(
                execution_id,
                token_digest(token),
                revision,
                checkpoint.model_dump(mode="json"),
            )
        except RuntimeCheckpointUnauthorized:
            raise HTTPException(404, "Runtime checkpoint capability unavailable") from None
        except RuntimeCheckpointConflict:
            raise HTTPException(409, "Checkpoint revision conflicts with durable state") from None
        except ValueError:
            raise HTTPException(422, "Checkpoint failed validation") from None
        except Exception as error:
            LOGGER.error(
                "Checkpoint persistence failed execution_id=%s error_type=%s",
                execution_id,
                type(error).__name__,
            )
            raise HTTPException(503, "Checkpoint persistence unavailable") from None
        return Response(status_code=204)

    @router.get("/runtime/reviews/{execution_id}/spec")
    def review_spec(execution_id: str, authorization: str | None = Header(default=None)):
        scheme, _, token = (authorization or "").partition(" ")
        payload = (
            store.review_runtime_input_for_token(execution_id, token_digest(token))
            if scheme.lower() == "bearer" and token
            else None
        )
        if payload is None:
            raise HTTPException(404, "Review runtime input unavailable")
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    @router.get("/runtime/repository-actions/{execution_id}/spec")
    def repository_action_spec(execution_id: str, authorization: str | None = Header(default=None)):
        scheme, _, token = (authorization or "").partition(" ")
        payload = (
            store.repository_action_runtime_input_for_token(execution_id, token_digest(token))
            if scheme.lower() == "bearer" and token
            else None
        )
        if payload is None:
            raise HTTPException(404, "Repository action input unavailable")
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    return router
