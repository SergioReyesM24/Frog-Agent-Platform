"""Mark workflows left running by a previous process as interrupted."""

import logging
from typing import Protocol


class RecoveryStore(Protocol):
    def incomplete_runs(self) -> list[dict]: ...

    def finish_workflow(self, run_id: int, status: str) -> None: ...

    def get_run(self, run_id: int) -> dict | None: ...

    def get_task_execution(self, execution_id: str) -> dict | None: ...

    def interrupt_incomplete_task_executions(self) -> int: ...

LOGGER = logging.getLogger(__name__)


def detect_interrupted_runs(
    store: RecoveryStore, logger: logging.Logger | None = None
) -> list[dict]:
    """Close persisted running workflows and return their historical snapshots."""
    active_logger = logger if logger is not None else LOGGER
    interrupted = []
    for run in store.incomplete_runs():
        execution = store.get_task_execution(run["execution_id"]) if run.get("execution_id") else None
        if execution is not None and execution.get("runtime_backend") in {"docker", "kubernetes"}:
            continue
        store.finish_workflow(run["id"], "INTERRUPTED")
        active_logger.info(
            "Interrupted workflow run id=%s work_item_id=%s source=%s external_id=%s current_step=%s",
            run["id"],
            run["work_item_id"],
            run["source"],
            run["external_id"],
            run["current_step"],
        )
        snapshot = store.get_run(run["id"])
        assert snapshot is not None
        interrupted.append(snapshot)
    interrupted_executions = store.interrupt_incomplete_task_executions()
    if interrupted_executions:
        active_logger.info(
            "Interrupted incomplete task executions count=%s",
            interrupted_executions,
        )
        # A workflow snapshot taken above still contained its parent execution's
        # RUNNING state. Refresh it after both lifecycle levels are closed.
        interrupted = [
            store.get_run(run["id"]) or run
            for run in interrupted
        ]
    return interrupted
