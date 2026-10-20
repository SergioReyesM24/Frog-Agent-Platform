"""HTTP messages and durable SSE snapshots; no runner capabilities reach the browser."""

import asyncio
import json

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from app.agents.conversations import AgentConversations, ConversationUnavailable


class ConversationMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: str = Field(min_length=1, max_length=100_000)


def conversation_router(conversations: AgentConversations) -> APIRouter:
    router = APIRouter()

    def snapshot(session_id):
        try:
            return conversations.snapshot(session_id)
        except ConversationUnavailable as error:
            raise HTTPException(error.status_code, str(error)) from error

    @router.get("/api/agent-sessions")
    def list_sessions(limit: int = Query(default=50, ge=1, le=100)):
        return conversations.list_sessions(limit)

    @router.get("/api/agent-sessions/{session_id}")
    def get_session(session_id: str):
        return snapshot(session_id)

    @router.post("/api/agent-sessions/{session_id}/messages", status_code=202)
    async def send_message(
        session_id: str, body: ConversationMessage, request: Request
    ):
        # Match the dashboard's same-origin mutation convention.
        if request.headers.get("X-Requested-With") != "XMLHttpRequest":
            raise HTTPException(403, "Same-origin application request required")
        origin = request.headers.get("origin")
        if origin and origin.rstrip("/") != str(request.base_url).rstrip("/"):
            raise HTTPException(403, "Cross-origin conversation request rejected")
        try:
            return await conversations.submit(session_id, body.message)
        except ConversationUnavailable as error:
            raise HTTPException(error.status_code, str(error)) from error

    @router.get("/api/agent-sessions/{session_id}/events")
    async def events(session_id: str, request: Request):
        snapshot(session_id)

        async def stream():
            previous = None
            while not await request.is_disconnected():
                revision = await asyncio.to_thread(
                    conversations.store.conversation_revision, session_id
                )
                if revision != previous:
                    # Read revision first: a concurrent commit is picked up next tick.
                    current = json.dumps(
                        await asyncio.to_thread(snapshot, session_id),
                        ensure_ascii=False,
                    )
                    yield f"event: conversation\ndata: {current}\n\n"
                    previous = revision
                else:
                    yield ": heartbeat\n\n"
                await asyncio.sleep(1)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    return router
