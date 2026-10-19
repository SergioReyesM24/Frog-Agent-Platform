"""Remote review lifecycle, independent of task execution and forge publishing."""

from collections.abc import Callable
from threading import Event
from typing import Protocol

from app.reviews.runtime import DockerReviewRequest, ReviewExecutionSpec
from app.runtime.task_runtime import RuntimeHandle, RuntimeStatus


class ReviewRuntimeBackend(Protocol):
    runtime_backend: str

    def launch(self, request: DockerReviewRequest, issue_bootstrap_token: Callable[[], str]) -> RuntimeHandle: ...

    def find(self, spec: ReviewExecutionSpec) -> RuntimeHandle | None: ...

    def status(self, runtime_id: str) -> RuntimeStatus: ...

    def observe(self, handle: RuntimeHandle, on_output: Callable[[str, str], None],
                cancel_event: Event | None = None) -> RuntimeStatus: ...

    def cancel(self, runtime_id: str) -> None: ...

    def cleanup(self, runtime_id: str) -> None: ...
