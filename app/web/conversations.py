"""HTTP messages and durable SSE snapshots; no runner capabilities reach the browser."""

import asyncio
import json

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.agents.conversations import AgentConversations, ConversationUnavailable
from app.native_tasks import NativeTasks
from app.web.native_tasks import require_native_execution_access


class ConversationMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: str = Field(min_length=1, max_length=100_000)


def conversation_router(
    conversations: AgentConversations, native_tasks: NativeTasks | None = None
) -> APIRouter:
    router = APIRouter()

    def authorize_session(session_id: str, request: Request):
        record = conversations.store.get_agent_conversation(session_id)
        if record is None:
            raise HTTPException(status_code=404, detail="Conversation not found")
        for execution in record.get("executions", []):
            require_native_execution_access(request, native_tasks, execution)
        return record

    def listable_session(session_id: str) -> bool:
        record = conversations.store.get_agent_conversation(session_id)
        return record is not None and not any(
            execution.get("source") == "native_api"
            for execution in record.get("executions", [])
        )

    async def parse_message(request: Request) -> ConversationMessage:
        try:
            raw = await request.body()
            payload = json.loads(raw)
            return ConversationMessage.model_validate(payload)
        except (UnicodeDecodeError, ValidationError, ValueError) as error:
            raise HTTPException(status_code=422, detail="Invalid conversation message") from error

    def snapshot(session_id):
        try:
            return conversations.snapshot(session_id)
        except ConversationUnavailable as error:
            raise HTTPException(error.status_code, str(error)) from error

    @router.get("/api/agent-sessions")
    def list_sessions(limit: int = Query(default=50, ge=1, le=100)):
        return [
            session
            for session in conversations.list_sessions(limit)
            if listable_session(session["id"])
        ]

    @router.get("/api/agent-sessions/{session_id}")
    def get_session(session_id: str, request: Request):
        authorize_session(session_id, request)
        return snapshot(session_id)

    @router.post(
        "/api/agent-sessions/{session_id}/messages",
        status_code=202,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {"schema": ConversationMessage.model_json_schema()}
                },
            }
        },
    )
    async def send_message(
        session_id: str, request: Request
    ):
        # Match the dashboard's same-origin mutation convention.
        if request.headers.get("X-Requested-With") != "XMLHttpRequest":
            raise HTTPException(403, "Same-origin application request required")
        origin = request.headers.get("origin")
        if origin and origin.rstrip("/") != str(request.base_url).rstrip("/"):
            raise HTTPException(403, "Cross-origin conversation request rejected")
        record = authorize_session(session_id, request)
        if any(
            execution.get("source") == "native_api"
            for execution in record.get("executions", [])
        ):
            raise HTTPException(
                status_code=403,
                detail="Native task conversations do not accept follow-up messages",
            )
        body = await parse_message(request)
        try:
            return await conversations.submit(session_id, body.message)
        except ConversationUnavailable as error:
            raise HTTPException(error.status_code, str(error)) from error

    @router.get("/api/agent-sessions/{session_id}/events")
    async def events(session_id: str, request: Request):
        authorize_session(session_id, request)
        snapshot(session_id)

        async def stream():
            previous = None
            # EventSource reconnects to the replacement composition. An idle SSE
            # stream must not keep retired clients/stores alive indefinitely.
            while not getattr(request.app.state, "configuration_retiring", False):
                if await request.is_disconnected():
                    break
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
