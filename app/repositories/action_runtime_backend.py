"""Runtime lifecycle shared by Docker and Kubernetes repository-action runners."""

from __future__ import annotations

from collections.abc import Callable
from threading import Event
from typing import Protocol

from app.repositories.action_runtime import (
    DockerRepositoryActionRequest,
    RepositoryActionExecutionSpec,
)
from app.runtime.task_runtime import RuntimeHandle, RuntimeStatus


class RepositoryActionRuntimeBackend(Protocol):
    runtime_backend: str

    def launch(
        self,
        request: DockerRepositoryActionRequest,
        issue_bootstrap_token: Callable[[], str],
    ) -> RuntimeHandle: ...

    def find(self, spec: RepositoryActionExecutionSpec) -> RuntimeHandle | None: ...

    def status(self, runtime_id: str) -> RuntimeStatus: ...

    def observe(
        self,
        handle: RuntimeHandle,
        on_output: Callable[[str, str], None],
        cancel_event: Event | None = None,
    ) -> RuntimeStatus: ...

    def cancel(self, runtime_id: str) -> None: ...

    def cleanup(self, runtime_id: str) -> None: ...
