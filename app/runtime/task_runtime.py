"""Lifecycle of a complete task runtime, independent of agent CLI execution."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from threading import Event
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

if TYPE_CHECKING:
    from app.runtime.agent_runner import AgentExecutionSpec, LocalRunnerContext


class ObservationPaused(Exception):
    """Supervision stopped; the durable execution and runtime remain recoverable."""


@dataclass(frozen=True)
class RuntimeHandle:
    backend: str
    runtime_id: str
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RuntimeStatus:
    state: Literal["CREATED", "RUNNING", "SUCCEEDED", "FAILED", "MISSING"]
    exit_code: int | None = None
    error: str | None = None


@runtime_checkable
class TaskRuntimeBackend(Protocol):
    runtime_backend: str

    def launch(self, execution: AgentExecutionSpec, local: LocalRunnerContext) -> RuntimeHandle: ...

    def find(self, execution: AgentExecutionSpec) -> RuntimeHandle | None: ...

    def status(self, runtime_id: str) -> RuntimeStatus: ...

    def observe(self, handle: RuntimeHandle, on_output: Callable[[str, str], None],
                cancel_event: Event | None = None) -> RuntimeStatus: ...

    def cancel(self, runtime_id: str) -> None: ...

    def cleanup(self, runtime_id: str) -> None: ...
