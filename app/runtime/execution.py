"""Runtime boundary for launching one agent CLI invocation.

`ExecutionSpec` is an in-memory launch request for the current local workflow. It
is not the durable, portable specification for a complete ticket execution: its
workspace path, output callback, and cancellation event are process-local.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from types import MappingProxyType
from typing import Protocol

from app.runtime.process_runner import ProcessRequest, ProcessRunner


@dataclass(frozen=True)
class ExecutionSpec:
    """Describe one CLI launch without exposing ProcessRunner to agent adapters."""

    executable: str
    args: tuple[str, ...]
    cwd: Path
    timeout_seconds: float | None = None
    env: Mapping[str, str] | None = None
    stdin: str | None = None
    on_output: Callable[[str, str], None] | None = None
    cancel_event: Event | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "args", tuple(self.args))
        if self.env is not None:
            object.__setattr__(self, "env", MappingProxyType(dict(self.env)))


@dataclass(frozen=True)
class ExecutionResult:
    exit_code: int | None
    stdout: str
    stderr: str
    duration_seconds: float
    timed_out: bool = False


class ExecutionBackend(Protocol):
    """Run an agent CLI invocation and return its collected output."""

    async def run(self, execution: ExecutionSpec) -> ExecutionResult: ...


class LocalExecutionBackend:
    """Adapt the existing subprocess runner to the agent execution contract."""

    def __init__(self, runner: ProcessRunner) -> None:
        self._runner = runner

    async def run(self, execution: ExecutionSpec) -> ExecutionResult:
        result = await self._runner.run(
            ProcessRequest(
                executable=execution.executable,
                args=list(execution.args),
                cwd=execution.cwd,
                timeout_seconds=execution.timeout_seconds,
                env=dict(execution.env) if execution.env is not None else None,
                stdin=execution.stdin,
                on_output=execution.on_output,
                cancel_event=execution.cancel_event,
            )
        )
        return ExecutionResult(
            exit_code=result.exit_code,
            stdout=result.stdout,
            stderr=result.stderr,
            duration_seconds=result.duration_seconds,
            timed_out=result.timed_out,
        )
