"""Versioned JSON events emitted by an execution runtime."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

EVENT_MARKER = "\x1eFROG_AGENT_RUNNER:"
RunnerEventType = Literal[
    "registry", "execution_history", "execution_history_start",
    "execution_history_chunk", "execution_history_end", "runner_error", "task_report",
    "review_result",
    "review_progress",
    "repository_action_result",
    "repository_action_progress",
    "repository_action_output",
    "evaluation_screenshot",
]


class AgentActivity(BaseModel):
    """Application activity, independent of provider transcripts and stdout lines."""

    model_config = ConfigDict(extra="forbid", strict=True)

    type: Literal["command", "tool", "changes", "search"]
    summary: str = Field(max_length=4000)
    status: str = Field(max_length=64)
    exit_code: int | None = None
    output: str = Field(default="", max_length=4000)


class RunnerEvent(BaseModel):
    """A transport-neutral, ordered event associated with one execution."""

    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal[1] = 1
    execution_id: str = Field(min_length=1)
    sequence: int = Field(ge=1)
    type: RunnerEventType
    payload: dict[str, Any]


class RunnerEventEmitter:
    """Frame versioned events on stdout for the current local supervisor."""

    def __init__(self, token: str, execution_id: str) -> None:
        if not token or not re.fullmatch(r"[A-Za-z0-9_-]+", token):
            raise ValueError("Runner event token is invalid")
        self._token = token
        self._execution_id = execution_id
        self._sequence = 0

    def emit(self, event_type: RunnerEventType, payload: Mapping[str, Any]) -> RunnerEvent:
        self._sequence += 1
        event = RunnerEvent(
            execution_id=self._execution_id,
            sequence=self._sequence,
            type=event_type,
            payload=dict(payload),
        )
        print(
            f"{EVENT_MARKER}{self._token}:"
            + json.dumps(event.model_dump(mode="json"), separators=(",", ":")),
            flush=True,
        )
        return event

    def emit_history(self, payload: Mapping[str, Any]) -> None:
        """Chunk the terminal history so one JSON frame stays comfortably bounded."""
        if "session_checkpoint" in payload:
            raise ValueError("Provider checkpoints must use the runtime upload channel")
        encoded = json.dumps(
            dict(payload), sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )
        chunks = [encoded[index : index + 32_000] for index in range(0, len(encoded), 32_000)]
        self.emit(
            "execution_history_start",
            {
                "chunks": len(chunks),
                "sha256": hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
            },
        )
        for index, chunk in enumerate(chunks):
            self.emit("execution_history_chunk", {"index": index, "data": chunk})
        self.emit("execution_history_end", {"chunks": len(chunks)})
