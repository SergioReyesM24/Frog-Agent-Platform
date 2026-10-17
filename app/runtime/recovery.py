"""Reattach persisted tasks before pollers can discover new work."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from threading import Event

from app.domain import RunIdentity
from app.run_registry import RunRegistry
from app.runtime.agent_runner import AgentExecutionSpec, LocalRunnerContext, resume_persisted_execution
from app.runtime.task_runtime import ObservationPaused, TaskRuntimeBackend
from app.storage.persistence import RunStore
from app.workflows.tasks import TaskReporter

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class RecoveredTaskServices:
    reporter: TaskReporter
    finalize_tracker: Callable[[str], None]
    publish_pull_request: Callable[[str], None] | None = None


class RuntimeRecoveryWorker:
    """Recover only the startup snapshot, never compete with new live launches."""

    def __init__(self, store: RunStore, registry: RunRegistry, config_path: Path,
                 backend_factory: Callable[[Event], TaskRuntimeBackend],
                 services_factory: Callable[[AgentExecutionSpec], AbstractContextManager[RecoveredTaskServices]]) -> None:
        self._store = store
        self._registry = registry
        self._config_path = config_path.resolve()
        self._backend_factory = backend_factory
        self._services_factory = services_factory
        self._stop = Event()
        # Capture synchronously while composing the server, before any poller starts.
        self._pending = store.recoverable_task_runtimes()
        self.running = False

    async def run(self) -> None:
        self.running = True
        try:
            await asyncio.gather(*(self._recover_until_done(row) for row in self._pending))
            while not self._stop.is_set():
                await asyncio.sleep(0.5)
        finally:
            self.running = False

    async def _recover_until_done(self, row: dict) -> None:
        while not self._stop.is_set():
            try:
                await asyncio.to_thread(self.reconcile, row["execution_id"])
                return
            except Exception:
                LOGGER.exception("Could not reconcile runtime for %s; preserving its execution", row["execution_id"])
                for _ in range(10):
                    if self._stop.is_set():
                        return
                    await asyncio.sleep(0.5)

    def reconcile(self, execution_id: str) -> None:
        row = self._store.get_task_execution(execution_id)
        if row is None:
            raise ValueError("Unknown execution during runtime recovery")
        execution = AgentExecutionSpec.model_validate_json(json.dumps(row["spec"]))
        identity = RunIdentity(execution.work_item.source, execution.work_item.connection_id,
                               execution.work_item.external_id)
        backend = self._backend_factory(self._stop)
        with self._services_factory(execution) as services:
            if row["runtime_cleaned_at"] is None:
                if row["status"] not in {"QUEUED", "RUNNING"} and not row["runtime_metadata"]:
                    # Legacy disposable containers had already been removed by their launcher.
                    self._store.mark_runtime_cleaned(execution_id)
                else:
                    metadata = row.get("runtime_metadata") or {}
                    if metadata.get("local_context"):
                        local = LocalRunnerContext.model_validate_json(json.dumps(metadata["local_context"]))
                    else:
                        local = LocalRunnerContext(
                            config_path=self._config_path, config_root=self._config_path.parent,
                            repository_path=self._config_path.parent, workspace_root=self._config_path.parent / "workspaces",
                            ticket_env_source=self._config_path.parent / ".env", default_branch_prefix="agent",
                            credential_source="none", command_timeout=600,
                        )
                    if self._registry.get(identity) is None:
                        self._registry.start(identity)
                    resume_persisted_execution(backend, execution, local, self._store,
                                               registry=self._registry, reporter=services.reporter,
                                               pull_request_publisher=services.publish_pull_request)
            row = self._store.get_task_execution(execution_id)
            assert row is not None
            if row["status"] in {"QUEUED", "RUNNING"}:
                raise ObservationPaused("Runtime is not finalized")
            if row["tracker_finalized_at"] is None:
                current = self._registry.get(identity)
                status = current["status"] if current and current["status"] in {"NEEDS_EVIDENCE", "RED_CONFIRMED"} else row["status"]
                services.finalize_tracker(status)
                self._store.mark_tracker_finalized(identity)

    def stop(self) -> None:
        self._stop.set()
