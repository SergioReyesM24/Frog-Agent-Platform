"""Lifecycle of a complete task runtime, independent of agent CLI execution."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from threading import Event
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

if TYPE_CHECKING:
    from app.runtime.agent_runner import (
        AgentExecutionSpec,
        DockerRunnerContext,
        LocalRunnerContext,
    )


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

    def launch(self, execution: AgentExecutionSpec, local: LocalRunnerContext | DockerRunnerContext) -> RuntimeHandle: ...

    def find(self, execution: AgentExecutionSpec) -> RuntimeHandle | None: ...

    def status(self, runtime_id: str) -> RuntimeStatus: ...

    def observe(self, handle: RuntimeHandle, on_output: Callable[[str, str], None],
                cancel_event: Event | None = None) -> RuntimeStatus: ...

    def cancel(self, runtime_id: str) -> None: ...

    def cleanup(self, runtime_id: str) -> None: ...


def run_standalone_task(runner: TaskRuntimeBackend, execution: AgentExecutionSpec, local: LocalRunnerContext, *, registry=None, event_handler=None) -> bool:
    """Supervise a pre-staged remote task without owning its durable lifecycle."""
    from app.domain import RunIdentity
    from app.runtime.agent_runner import _RegistryEventChannel
    from app.runtime.process_runner import RunCancelled

    handle = runner.launch(execution, local)
    identity = RunIdentity(execution.work_item.source, execution.work_item.connection_id,
                           execution.work_item.external_id)
    channel = _RegistryEventChannel(handle.metadata["event_token"], registry, identity,
                                    execution.execution_id, expose_workspace=False, event_handler=event_handler)
    try:
        current = runner.observe(handle, channel.on_output,
                               registry.cancellation_event(identity) if registry else None)
    except RunCancelled:
        if registry is not None:
            registry.finish(identity, "CANCELLED", "Cancelled by user")
        runner.cleanup(handle.runtime_id)
        return False
    channel.finish()
    if channel.persistence_error:
        from app.repositories.git.workspace import GitError
        raise GitError("persistence", channel.persistence_error)
    runner.cleanup(handle.runtime_id)
    return current.state == "SUCCEEDED"
