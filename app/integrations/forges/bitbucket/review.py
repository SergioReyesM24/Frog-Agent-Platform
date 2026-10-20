"""Run isolated, read-only reviews and publish their PR comments."""

import asyncio
import json
import logging
import re
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

from app.agents.backend import AgentBackend, configured_agents
from app.agents.submission import ReviewSubmission
from app.configuration import load_configuration
from app.integrations.forges.bitbucket.client import (
    BitbucketClient,
    PullRequestContext,
)
from app.integrations.forges.bitbucket.forge import (
    BitbucketReviewPublisher as ReviewPublisher,
)
from app.integrations.forges.bitbucket.forge import (
    BitbucketReviewSource,
)
from app.integrations.forges.bitbucket.workspace import (
    BitbucketWorkspace,
    BitbucketWorkspaceError,
)
from app.reviews.contracts import (
    PullRequestIdentity,
    ReviewIntent,
    require_same_review_revision,
)
from app.reviews.execution import ReviewExecutionService, review_work_item
from app.run_registry import RunRegistry
from app.runtime.environment import repository_command_environment
from app.runtime.process_runner import (
    ProcessCancelled,
    ProcessRequest,
    ProcessRunner,
    RunCancelled,
)
from app.runtime.redaction import redact_output
from app.storage.persistence import RunStore
from app.workflows.models import WorkflowLoader
from app.workflows.router import WorkflowRouter

LOGGER = logging.getLogger(__name__)


class BitbucketReviewProcessor:
    def __init__(
        self,
        client: BitbucketClient,
        workspace: BitbucketWorkspace,
        config_path: Path,
        store: RunStore,
        registry: RunRegistry,
        available_backends: dict[str, AgentBackend],
        cancellation: threading.Event | None = None,
        review_execution: ReviewExecutionService | None = None,
    ):
        self.client = client
        self.workspace = workspace
        self.config_path = config_path.resolve()
        self.config = load_configuration(self.config_path)
        self.store = store
        self.registry = registry
        self.cancellation = cancellation
        self.review_execution = review_execution or ReviewExecutionService()
        settings = self.config.get("agents", {})
        if not isinstance(settings, dict):
            raise TypeError("agents must be an object")
        reviewer = settings.get("reviewer", {"backend": "codex_cli"})
        if not isinstance(reviewer, dict):
            raise TypeError("agents.reviewer must be an object")
        self.agents = (
            {} if self.review_execution.is_remote
            else configured_agents({"reviewer": reviewer}, available_backends)
        )

    async def __call__(
        self,
        context: PullRequestContext,
        initial: bool,
        new_comments: list[dict[str, Any]],
    ) -> None:
        await asyncio.to_thread(self._run, context, initial, new_comments)

    def _run(
        self,
        context: PullRequestContext,
        initial: bool,
        new_comments: list[dict[str, Any]],
    ) -> None:
        ref = context.ref
        source = "bitbucket_pr"
        key = ref.external_id
        workspace_path: Path | None = None
        result = None
        self.registry.start(key, source=source, connection_id=self.client.base_url)
        run_cancel_event = self.registry.cancellation_event(
            key, source=source, connection_id=self.client.base_url
        )
        try:
            self._check_cancelled(run_cancel_event)
            context = self.client.pull_request_context(ref)
            self._check_cancelled(run_cancel_event)
            self.registry.update(
                key,
                "PREPARING_WORKTREE",
                source=source,
                connection_id=self.client.base_url,
            )
            if not self.review_execution.is_remote:
                workspace_path, _mirror = self.workspace.prepare(context)
            self._check_cancelled(run_cancel_event)
            self.registry.update(
                key,
                "RUNNING_REVIEW",
                source=source,
                connection_id=self.client.base_url,
                workspace=str(workspace_path) if workspace_path is not None else None,
                repository=self.workspace.review_repository_url(context),
            )
            identity = PullRequestIdentity(
                source=source,
                connection_id=self.client.base_url,
                repository_id=f"{ref.project_key}:{ref.repository_slug}",
                pull_request_id=str(ref.pull_request_id),
            )
            intent = (
                ReviewIntent.INITIAL
                if initial
                else ReviewIntent.COMMENT_RESPONSE
                if new_comments
                else ReviewIntent.REREVIEW
            )
            snapshot = BitbucketReviewSource(self.client).fetch_snapshot(
                identity,
                intent=intent,
                new_comment_ids=tuple(
                    str(comment.get("id")) for comment in new_comments
                ),
            )
            require_same_review_revision(
                _latest_commit(context.details.get("toRef") or {}),
                _latest_commit(context.details.get("fromRef") or {}),
                snapshot,
            )
            execution = self._execute_workflow(
                snapshot,
                workspace_path,
                run_cancel_event,
                repository_url=self.workspace.review_repository_url(context),
            )
            result = execution.workflow_result
            item = execution.item
            if execution.error is not None:
                raise RuntimeError(execution.error)
            if execution.submission is None:
                raise RuntimeError("Review workflow did not return a submitted review")
            review = execution.submission.model_dump(mode="json", exclude_unset=True)
            self._check_cancelled(run_cancel_event)
            if self.review_execution.is_remote:
                if execution.publication_diff is None:
                    raise RuntimeError("Remote review did not return a verified publication diff")
                publication_diff = execution.publication_diff
            else:
                if workspace_path is None:
                    raise RuntimeError("Local review requires a workspace")
                diff_result = asyncio.run(
                    ProcessRunner(cancel_event=self.cancellation).run(
                        ProcessRequest(
                            "git",
                            [
                                "-c",
                                "core.quotepath=false",
                                "diff",
                                "--no-ext-diff",
                                "--no-color",
                                "--unified=0",
                                f"{item.source_metadata['review_context']['base_sha']}...{item.source_revision}",
                                "--",
                            ],
                            workspace_path,
                            timeout_seconds=30,
                            env=repository_command_environment(),
                            cancel_event=run_cancel_event,
                        )
                    )
                )
                if diff_result.timed_out or diff_result.exit_code != 0:
                    raise RuntimeError("Could not verify review diff locations")
                publication_diff = diff_result.stdout
            require_same_review_revision(
                _latest_commit(context.details.get("toRef") or {}),
                _latest_commit(context.details.get("fromRef") or {}),
                snapshot,
            )
            snapshot = replace(snapshot, diff=publication_diff)
            self._check_cancelled(run_cancel_event)
            self.registry.update(
                key,
                "PUBLISHING_REVIEW",
                source=source,
                connection_id=self.client.base_url,
            )
            ReviewPublisher(self.client).publish_snapshot(snapshot, review)
            work_item = self.store.find_by_external_id(
                source, key, connection_id=self.client.base_url
            )
            if work_item is not None:
                self.store.record_event(
                    work_item["id"],
                    "review_published",
                    {
                        "head_sha": item.source_revision,
                        "initial": initial,
                        "comment_ids": [comment.get("id") for comment in new_comments],
                    },
                )
            self.registry.event(
                key,
                "Review comment published",
                source=source,
                connection_id=self.client.base_url,
            )
            self.registry.finish(
                key, "SUCCESS", source=source, connection_id=self.client.base_url
            )
        except RunCancelled:
            run_snapshot = self.registry.get(
                key, source=source, connection_id=self.client.base_url
            )
            if run_snapshot is not None and run_snapshot["status"] == "RUNNING":
                self.registry.update(
                    key,
                    "CANCELLED",
                    source=source,
                    connection_id=self.client.base_url,
                    current_agent=None,
                )
                self.registry.event(
                    key,
                    "Execution cancelled",
                    source=source,
                    connection_id=self.client.base_url,
                )
                self.registry.finish(
                    key,
                    "CANCELLED",
                    "Cancelled by user",
                    source=source,
                    connection_id=self.client.base_url,
                )
        except Exception as error:
            safe_error = redact_output(str(error), context.ref.url).replace(
                self.client.credentials.token, "[redacted]"
            )
            LOGGER.exception("Bitbucket review failed for %s", key)
            try:
                if result is not None:
                    run_snapshot = self.store.get_run(result.run_id)
                    if run_snapshot is not None:
                        self.store.record_event(
                            run_snapshot["work_item_id"],
                            "lifecycle_failed",
                            {
                                "run_id": result.run_id,
                                "code": "BITBUCKET_REVIEW_FAILED",
                            },
                        )
                run_snapshot = self.registry.get(
                    key, source=source, connection_id=self.client.base_url
                )
                if run_snapshot is not None and run_snapshot["status"] == "RUNNING":
                    self.registry.update(
                        key,
                        "FAILED",
                        source=source,
                        connection_id=self.client.base_url,
                        current_agent=None,
                    )
                    self.registry.finish(
                        key,
                        "FAILED",
                        safe_error,
                        source=source,
                        connection_id=self.client.base_url,
                    )
            except (KeyError, ValueError):
                pass
            raise
        finally:
            try:
                if not self.review_execution.is_remote:
                    self.workspace.remove(ref)
            except (OSError, BitbucketWorkspaceError) as error:
                LOGGER.warning("Could not remove PR worktree %s: %s", key, error)

    def _execute_workflow(
        self,
        snapshot,
        workspace: Path | None,
        cancel_event: threading.Event | None,
        *,
        repository_url: str,
    ):
        config_root = self.config_path.parent
        item = review_work_item(snapshot, workspace or Path("/workspace/review"))
        workflow_path = (
            WorkflowRouter(config_root, self.config.get("routing"))
            .for_item(item)
            .workflow_path
        )
        workflow = WorkflowLoader.load(workflow_path)
        runner = ProcessRunner(cancel_event=self.cancellation)
        return asyncio.run(
            self.review_execution.execute(
                snapshot,
                workspace,
                workflow,
                runner,
                self.agents,
                self.store,
                repository_url=repository_url,
                on_change=lambda change: self.registry.workflow_event(
                    item.external_id,
                    change,
                    source=item.source,
                    connection_id=item.connection_id,
                ),
                cancel_event=cancel_event,
            )
        )

    def _check_cancelled(self, run_cancel_event: threading.Event | None) -> None:
        if run_cancel_event is not None and run_cancel_event.is_set():
            raise RunCancelled("Pull request review cancelled")
        if self.cancellation is not None and self.cancellation.is_set():
            raise ProcessCancelled("Server stopped during Bitbucket review")


def _parse_review(output: str) -> dict[str, Any]:
    text = output.strip()
    if text.startswith("```") and text.endswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE)
    try:
        result = json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError("Reviewer must return a JSON object") from error
    return _validate_review(result)


def _validate_review(value: Any) -> dict[str, Any]:
    try:
        review = ReviewSubmission.model_validate(value)
    except ValueError as error:
        raise ValueError("Reviewer returned an invalid review") from error
    return review.model_dump(mode="json", exclude_unset=True)


def _latest_commit(side: dict[str, Any]) -> str:
    value = side.get("latestCommit")
    if not isinstance(value, str) or not value:
        raise ValueError("Pull request metadata is missing a commit hash")
    return value
