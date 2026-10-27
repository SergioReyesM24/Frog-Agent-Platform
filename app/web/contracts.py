"""Provider-neutral capabilities used to compose the local API server."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol


class LifecycleWorker(Protocol):
    """A background worker the server starts and stops with its lifespan."""

    running: bool

    async def run(self) -> None: ...

    def drain(self) -> None:
        """Stop admitting work and let run() finish without cancelling active work."""
        ...

    def stop(self) -> None: ...


class RunPresenter(Protocol):
    """Adds source-specific display data without changing run identity."""

    def present(self, run: Mapping[str, Any]) -> Mapping[str, Any]: ...


class WorkspaceActions(Protocol):
    """Semantic retained-workspace operations for one source/connection scope."""

    def list_snapshots(self) -> list[dict[str, Any]]: ...

    def snapshot(self, external_id: str) -> dict[str, Any]: ...

    def set_pinned(self, external_id: str, pinned: bool) -> None: ...

    def delete_now(self, external_id: str, *, discard_changes: bool = False) -> None: ...

    def open_session(self, external_id: str, backend: str) -> None: ...

    async def cleanup_expired(self) -> None: ...


class WorkerStatus(Protocol):
    """Provider-owned status fields exposed by the legacy status endpoint."""

    def snapshot(self) -> Mapping[str, Any]: ...


class ServerActionError(Exception):
    """Expected API failure raised by an injected semantic action."""

    def __init__(self, status_code: int, detail: Any):
        super().__init__(str(detail))
        self.status_code = status_code
        self.detail = detail
