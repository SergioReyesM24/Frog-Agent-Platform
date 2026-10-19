"""Execute the provider-neutral pull-request review use case."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path

from app.agents.backend import AgentBackend
from app.agents.policy import (
    AgentAccess,
    AgentPolicy,
    SessionPersistence,
    SubmissionContract,
    SubmissionMode,
)
from app.agents.prompts import render_prompt_template
from app.agents.submission import ReviewSubmission
from app.domain import AgentRequest, WorkItem, WorkKind
from app.paths import PROJECT_ROOT
from app.repositories.git.workspace import GitError, GitWorkspace, WorktreeSnapshot
from app.reviews.contracts import ReviewSnapshot
from app.reviews.runtime import ReviewWorkerResult
from app.runtime.process_runner import ProcessRunner
from app.storage.persistence import RunStore
from app.workflows.engine import (
    AgentExecutionContext,
    AgentStepDisposition,
    PreparedAgentStep,
    WorkflowEngine,
    WorkflowExecutionResult,
)
from app.workflows.models import AgentStep, Workflow

_PROMPT_PATH = (
    PROJECT_ROOT / "prompts" / "flows" / "pr_review.md"
)


@dataclass(frozen=True)
class ReviewExecution:
    item: WorkItem
    workflow_result: WorkflowExecutionResult | None
    submission: ReviewSubmission | None
    error: str | None = None
    publication_diff: str | None = None

    def __post_init__(self) -> None:
        if (self.submission is None) == (self.error is None):
            raise ValueError("Review execution must contain a submission or an error")
        if self.workflow_result is not None and self.workflow_result.status != "SUCCESS" and self.submission is not None:
            raise ValueError("A failed review workflow cannot contain a submission")
        if self.workflow_result is not None and self.workflow_result.status == "SUCCESS" and self.error is not None:
            raise ValueError("A rejected review cannot retain a successful workflow")


class ReviewExecutionService:
    """Select local or isolated execution while keeping forge behavior outside."""

    def __init__(
        self,
        remote_execute: Callable[
            [
                str,
                ReviewSnapshot,
                Workflow,
                threading.Event | None,
                Callable[[dict], None] | None,
            ],
            ReviewWorkerResult,
        ] | None = None,
    ) -> None:
        self._remote_execute = remote_execute

    @property
    def is_remote(self) -> bool:
        return self._remote_execute is not None

    async def execute(
        self,
        snapshot: ReviewSnapshot,
        workspace: Path | None,
        workflow: Workflow,
        runner: ProcessRunner,
        agents: Mapping[str, AgentBackend],
        store: RunStore,
        *,
        repository_url: str,
        on_change: Callable[[dict], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> ReviewExecution:
        if self._remote_execute is None:
            if workspace is None:
                raise ValueError("Local review requires a workspace")
            return await execute_pr_review(
                snapshot,
                workspace,
                workflow,
                runner,
                agents,
                store,
                on_change=on_change,
                cancel_event=cancel_event,
            )
        item = review_work_item(snapshot, Path("/workspace/review"))
        result = await asyncio.to_thread(
            self._remote_execute,
            repository_url,
            snapshot,
            workflow,
            cancel_event,
            on_change,
        )
        if result.execution_id == "":
            raise RuntimeError("Review worker returned no execution identity")
        if (result.base_sha, result.head_sha) != (snapshot.base_sha, snapshot.head_sha):
            raise RuntimeError("Review worker returned a result for a different PR revision")
        if result.status != "SUCCESS" or result.submission is None:
            return ReviewExecution(
                item,
                None,
                None,
                result.error or "Remote review failed without an error message",
            )
        return ReviewExecution(item, None, result.submission, publication_diff=result.publication_diff)


async def execute_pr_review(
    snapshot: ReviewSnapshot,
    workspace: Path,
    workflow: Workflow,
    runner: ProcessRunner,
    agents: Mapping[str, AgentBackend],
    store: RunStore,
    *,
    on_change: Callable[[dict], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> ReviewExecution:
    """Run one validated, read-only reviewer workflow for any PR source."""
    _validate_review_workflow(workflow)
    item = review_work_item(snapshot, workspace)
    before_review = _workspace_snapshot(workspace, cancel_event)
    if before_review.head[1] != snapshot.head_sha:
        raise RuntimeError("Review worktree does not match the pull request snapshot")
    if before_review.changed_files:
        raise RuntimeError("Review worktree must be clean before analysis")
    engine = WorkflowEngine(
        runner,
        agents,
        store,
        {},
        on_change=on_change,
        cancel_event=cancel_event,
        agent_planner=review_agent_planner,
    )
    result = await engine.execute(item, workflow)
    after_review = _workspace_snapshot(workspace, cancel_event)
    if after_review != before_review:
        error = "Reviewer modified the worktree; review was not published"
        if result.status == "SUCCESS":
            result = _fail_successful_review(store, result, workflow.steps[0].id, error)
        return ReviewExecution(
            item,
            result,
            None,
            error,
        )
    if result.status != "SUCCESS":
        failed = result.failed_step or "review"
        return ReviewExecution(
            item,
            result,
            None,
            f"Review workflow failed at {failed}: {result.error or 'agent failed'}",
        )
    agent_result = result.agent_results.get(workflow.steps[0].id)
    if agent_result is None or not agent_result.success:
        error = "Review workflow did not return a successful review"
        return ReviewExecution(
            item,
            _fail_successful_review(store, result, workflow.steps[0].id, error),
            None,
            error,
        )
    submitted = agent_result.parsed_output
    if not isinstance(submitted, dict) or submitted.get("kind") != "review":
        error = "Review workflow did not return a submitted review"
        return ReviewExecution(
            item,
            _fail_successful_review(store, result, workflow.steps[0].id, error),
            None,
            error,
        )
    try:
        submission = ReviewSubmission.model_validate(submitted.get("payload"))
    except (TypeError, ValueError):
        error = "Reviewer returned an invalid review"
        return ReviewExecution(
            item,
            _fail_successful_review(store, result, workflow.steps[0].id, error),
            None,
            error,
        )
    return ReviewExecution(item=item, workflow_result=result, submission=submission)


def review_work_item(snapshot: ReviewSnapshot, workspace: Path) -> WorkItem:
    """Normalize review identity and snapshot context into the shared work item."""
    context = {
        "url": snapshot.url,
        "repository": snapshot.identity.repository_id,
        "pull_request_id": snapshot.identity.pull_request_id,
        "mode": snapshot.intent.value,
        "base_sha": snapshot.base_sha,
        "head_sha": snapshot.head_sha,
        "diff_command": f"git diff {snapshot.base_sha}...{snapshot.head_sha}",
        "changed_files": list(snapshot.changed_files),
        "commits": [
            {"id": row.id, "message": row.message, "author": row.author}
            for row in snapshot.commits
        ],
        "comments": [_comment_context(row) for row in snapshot.comments],
        "new_comments": [_comment_context(row) for row in snapshot.new_comments],
        "new_comment_ids": [row.id for row in snapshot.new_comments],
    }
    external_id = (
        f"{snapshot.identity.repository_id}#{snapshot.identity.pull_request_id}"
    )
    return WorkItem(
        source=snapshot.identity.source,
        connection_id=snapshot.identity.connection_id,
        external_id=external_id,
        type="code_review",
        kind=WorkKind.CODE_REVIEW,
        state=snapshot.state,
        title=snapshot.title or external_id,
        description=snapshot.description,
        repository=snapshot.identity.repository_id,
        branch=snapshot.head_sha,
        base_branch=None,
        workspace=workspace,
        source_revision=snapshot.head_sha,
        source_metadata={
            "review_context": context,
            "execution": {
                "workflow_family": "pr-review",
                "execution_kind": "code_review",
            },
        },
    )


def review_agent_planner(
    item: WorkItem, step: AgentStep, context: AgentExecutionContext
) -> PreparedAgentStep:
    if item.kind is not WorkKind.CODE_REVIEW or step.agent != "reviewer":
        raise ValueError("PR review workflow must use the reviewer role")
    review_context = item.source_metadata.get("review_context")
    if not isinstance(review_context, dict):
        raise TypeError("Review work item is missing normalized review context")
    policy = AgentPolicy(
        access=AgentAccess.READ_ONLY,
        session=SessionPersistence.TRANSIENT,
        submission=SubmissionContract(SubmissionMode.REVIEW, required=True),
        # RunStore already keeps execution output; logs inside the checkout
        # would make a read-only review appear to modify its repository.
        log_stem=None,
    )
    request = AgentRequest(
        work_item=item,
        role=step.agent,
        prompt=render_prompt_template(
            _PROMPT_PATH,
            {
                "review_context_json": json.dumps(
                    review_context, ensure_ascii=False, indent=2
                ),
                "title": item.title,
                "description": item.description,
            },
        ),
        cwd=context.cwd,
        policy=policy,
        on_output=context.on_output,
        cancel_event=context.cancel_event,
    )
    return PreparedAgentStep(request, process_result=_accept_result)


def _validate_review_workflow(workflow: Workflow) -> None:
    if len(workflow.steps) != 1 or not isinstance(workflow.steps[0], AgentStep):
        raise ValueError("A pull request review workflow must contain one agent step")
    if workflow.steps[0].agent != "reviewer":
        raise ValueError("A pull request review workflow must use the reviewer role")


def _comment_context(comment) -> dict[str, str | None]:
    return {
        "id": comment.id,
        "author": comment.author,
        "text": comment.body,
        "created_at": comment.created_at,
        "parent": comment.parent_id,
        "location": comment.location,
        "revision": comment.revision,
    }


def _accept_result(_result) -> AgentStepDisposition:
    return AgentStepDisposition()


def _fail_successful_review(
    store: RunStore,
    result: WorkflowExecutionResult,
    step_id: str,
    error: str,
) -> WorkflowExecutionResult:
    """Keep persisted lifecycle state aligned when post-run review checks fail."""
    if result.status != "SUCCESS":
        return result
    store.fail_successful_workflow(result.run_id)
    return replace(result, status="FAILED", failed_step=step_id, error=error)


def _workspace_snapshot(
    workspace: Path, cancel_event: threading.Event | None
) -> WorktreeSnapshot:
    try:
        snapshotter = GitWorkspace(
            workspace,
            "HEAD",
            workspace.parent,
            cancel_event=cancel_event,
        )
        return snapshotter.snapshot(workspace)
    except GitError as error:
        raise RuntimeError("Could not capture review worktree state") from error
