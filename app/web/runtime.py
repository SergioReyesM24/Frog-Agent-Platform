"""Authenticated bootstrap capability for a single execution."""

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import JSONResponse

from app.runtime.input import token_digest
from app.storage.persistence import RunStore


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
