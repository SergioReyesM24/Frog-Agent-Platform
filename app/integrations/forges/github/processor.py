"""Execute and publish provider-neutral reviews for GitHub pull requests."""

from __future__ import annotations

import asyncio
import logging
import threading
from pathlib import Path

from app.agents.backend import AgentBackend, configured_agents
from app.configuration import load_configuration
from app.integrations.forges.github.review import GitHubReviewProvider
from app.integrations.forges.github.workspace import GitHubWorkspace
from app.reviews.contracts import ReviewSnapshot
from app.reviews.execution import ReviewExecutionService, review_work_item
from app.run_registry import RunRegistry
from app.runtime.process_runner import ProcessRunner
from app.runtime.redaction import redact_output
from app.storage.persistence import RunStore
from app.workflows.models import WorkflowLoader
from app.workflows.router import WorkflowRouter

LOGGER = logging.getLogger(__name__)


class GitHubReviewProcessor:
    def __init__(
        self,
        provider: GitHubReviewProvider,
        workspace: GitHubWorkspace,
        config_path: Path,
        store: RunStore,
        registry: RunRegistry,
        available_backends: dict[str, AgentBackend],
        cancellation: threading.Event | None = None,
        review_execution: ReviewExecutionService | None = None,
    ) -> None:
        self.provider = provider
        self.workspace = workspace
        self.config_path = config_path.resolve()
        self.config = load_configuration(self.config_path)
        self.store = store
        self.registry = registry
        self.cancellation = cancellation
        self.review_execution = review_execution or ReviewExecutionService()
        agents = self.config.get("agents", {})
        if not isinstance(agents, dict):
            raise TypeError("agents must be an object")
        reviewer = agents.get("reviewer", {"backend": "codex_cli"})
        if not isinstance(reviewer, dict):
            raise TypeError("agents.reviewer must be an object")
        self.agents = (
            {} if self.review_execution.is_remote
            else configured_agents({"reviewer": reviewer}, available_backends)
        )

    async def __call__(self, snapshot: ReviewSnapshot) -> None:
        await asyncio.to_thread(self._run, snapshot)

    def _run(self, snapshot: ReviewSnapshot) -> None:
        identity = snapshot.identity
        key = f"{identity.repository_id}#{identity.pull_request_id}"
        workspace_path: Path | None = None
        self.registry.start(
            key, source=identity.source, connection_id=identity.connection_id
        )
        run_cancel_event = self.registry.cancellation_event(
            key, source=identity.source, connection_id=identity.connection_id
        )
        try:
            self._check_cancelled(run_cancel_event)
            self.registry.update(
                key,
                "PREPARING_WORKTREE",
                source=identity.source,
                connection_id=identity.connection_id,
                repository=identity.repository_id,
            )
            if not self.review_execution.is_remote:
                workspace_path = self.workspace.prepare(
                    identity.pull_request_id, snapshot.base_sha, snapshot.head_sha
                )
            self._check_cancelled(run_cancel_event)
            self.registry.update(
                key,
                "RUNNING_REVIEW",
                source=identity.source,
                connection_id=identity.connection_id,
                workspace=str(workspace_path) if workspace_path is not None else None,
            )
            item = review_work_item(snapshot, workspace_path or Path("/workspace/review"))
            workflow_route = WorkflowRouter(
                self.config_path.parent, self.config.get("routing")
            ).for_item(item)
            workflow = WorkflowLoader.load(workflow_route.workflow_path)
            execution = asyncio.run(
                self.review_execution.execute(
                    snapshot,
                    workspace_path,
                    workflow,
                    ProcessRunner(cancel_event=self.cancellation),
                    self.agents,
                    self.store,
                    repository_url=self.workspace.clone_url,
                    on_change=lambda change: self.registry.workflow_event(
                        key,
                        change,
                        source=identity.source,
                        connection_id=identity.connection_id,
                    ),
                    cancel_event=run_cancel_event,
                )
            )
            if execution.error is not None or execution.submission is None:
                raise RuntimeError(execution.error or "Review was not submitted")
            self._check_cancelled(run_cancel_event)
            self.registry.update(
                key,
                "PUBLISHING_REVIEW",
                source=identity.source,
                connection_id=identity.connection_id,
            )
            self.provider.publish_snapshot(
                snapshot,
                execution.submission.model_dump(mode="json", exclude_unset=True),
            )
            self.registry.event(
                key,
                "Review comment published",
                source=identity.source,
                connection_id=identity.connection_id,
            )
            self.registry.finish(
                key,
                "SUCCESS",
                source=identity.source,
                connection_id=identity.connection_id,
            )
        except Exception as error:
            LOGGER.exception("GitHub review failed for %s", key)
            status = self.registry.get(
                key, source=identity.source, connection_id=identity.connection_id
            )
            if status is not None and status["status"] == "RUNNING":
                self.registry.update(
                    key,
                    "FAILED",
                    source=identity.source,
                    connection_id=identity.connection_id,
                )
                self.registry.finish(
                    key,
                    "FAILED",
                    redact_output(str(error), snapshot.url),
                    source=identity.source,
                    connection_id=identity.connection_id,
                )
            raise
        finally:
            if not self.review_execution.is_remote:
                self.workspace.remove(identity.pull_request_id)

    def _check_cancelled(self, run_cancel_event: threading.Event | None) -> None:
        if run_cancel_event is not None and run_cancel_event.is_set():
            raise RuntimeError("GitHub pull request review cancelled")
        if self.cancellation is not None and self.cancellation.is_set():
            raise RuntimeError("Server stopped during GitHub review")
