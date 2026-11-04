"""Application-specific assembly for the installed Jira/Bitbucket providers."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

from app.integrations.forges.bitbucket.server_actions import BitbucketRunPresenter
from app.integrations.trackers.jira.server_actions import (
    JiraResumeRouter,
    JiraRunPresenter,
)
from app.run_registry import RunRegistry
from app.storage.persistence import RunStore
from app.web.contracts import (
    RunPresenter,
    ServerActionError,
    WorkerStatus,
    WorkspaceActions,
)
from app.web.server import create_app


class JiraWorkspaceActions:
    """Projects the generic retention capability into the legacy Jira UI shape."""

    def __init__(self, retention: Any) -> None:
        self._retention = retention

    def list_snapshots(self) -> list[dict[str, Any]]:
        return [
            {**row, "issue_key": row.get("issue_key", row.get("external_id"))}
            for row in self._retention.list_snapshots()
        ]

    def snapshot(self, external_id: str) -> dict[str, Any]:
        return self._retention.snapshot(external_id)

    def set_pinned(self, external_id: str, pinned: bool) -> None:
        self._call(lambda: self._retention.set_pinned(external_id, pinned))

    def delete_now(self, external_id: str, *, discard_changes: bool = False) -> None:
        self._call(
            lambda: self._retention.delete_now(
                external_id, discard_changes=discard_changes
            )
        )

    def open_session(self, external_id: str, backend: str) -> None:
        self._call(lambda: self._retention.open_session(external_id, backend))

    async def cleanup_expired(self) -> None:
        await asyncio.to_thread(self._retention.cleanup_expired)

    @staticmethod
    def _call(operation) -> None:
        try:
            operation()
        except Exception as error:
            status = getattr(error, "status_code", None)
            if isinstance(status, int):
                detail: Any = str(error)
                code = getattr(error, "code", None)
                changed_files = getattr(error, "changed_files", None)
                if code is not None:
                    detail = {
                        "code": code,
                        "message": str(error),
                        "changed_files": changed_files,
                    }
                raise ServerActionError(status, detail) from error
            raise


class JiraStatus:
    def __init__(self, poller: Any) -> None:
        self._poller = poller

    def snapshot(self) -> Mapping[str, Any]:
        poller = self._poller
        return {
            "last_poll": poller.last_poll,
            "last_ready_issues": poller.last_ready_issues,
            "current_issue": poller.current_issue,
        }


class BitbucketStatus:
    def __init__(self, poller: Any) -> None:
        self._poller = poller

    def snapshot(self) -> Mapping[str, Any]:
        poller = self._poller
        return {
            "bitbucket_running": poller.running,
            "last_bitbucket_poll": poller.last_poll,
            "tracked_pull_requests": poller.tracked_pull_requests,
            "current_pull_request": poller.current_pull_request,
        }


class LinearStatus:
    def __init__(self, poller: Any) -> None:
        self._poller = poller

    def snapshot(self) -> Mapping[str, Any]:
        poller = self._poller
        return {
            "linear_running": poller.running,
            "last_linear_poll": poller.last_poll,
            "ready_linear_issues": poller.last_ready_issues,
            "current_linear_issue": poller.current_issue,
        }


class GitHubStatus:
    def __init__(self, poller: Any) -> None:
        self._poller = poller

    def snapshot(self) -> Mapping[str, Any]:
        poller = self._poller
        return {
            "github_running": poller.running,
            "last_github_poll": poller.last_poll,
            "tracked_github_pull_requests": poller.tracked_pull_requests,
            "current_github_pull_request": poller.current_pull_request,
        }


def create_composed_app(
    jira_poller: Any | None,
    registry: RunRegistry | None = None,
    store: RunStore | None = None,
    *,
    bitbucket_poller: Any | None = None,
    linear_poller: Any | None = None,
    github_poller: Any | None = None,
    bug_followup_worker: Any | None = None,
    workspace_retention: Any | None = None,
    setup_path=None,
    repository_actions=None,
    change_evaluations=None,
    repository_catalog=None,
    runtime_recovery_worker=None,
    review_recovery_worker=None,
    conversations=None,
    native_tasks=None,
    task_runtime_backend=None,
):
    """Build the current product composition while keeping server core generic."""
    workers = tuple(
        worker
        for worker in (
            runtime_recovery_worker,
            review_recovery_worker,
            jira_poller,
            bitbucket_poller,
            linear_poller,
            github_poller,
            bug_followup_worker,
            native_tasks,
        )
        if worker is not None
    )
    presenters: dict[tuple[str, str], RunPresenter] = {}
    status: dict[str, WorkerStatus] = {}
    jira_connection_id = getattr(workspace_retention, "connection_id", "default")
    if jira_poller is not None:
        jira_url = (
            jira_connection_id
            if jira_connection_id.startswith(("http://", "https://"))
            else None
        )
        presenters[("jira", jira_connection_id)] = JiraRunPresenter(jira_url)
        status["jira"] = JiraStatus(jira_poller)
    if bitbucket_poller is not None:
        connection_id = getattr(bitbucket_poller.client, "base_url", "default")
        presenters[("bitbucket_pr", connection_id)] = BitbucketRunPresenter(
            bitbucket_poller.client
        )
        status["bitbucket"] = BitbucketStatus(bitbucket_poller)
    else:
        presenters[("bitbucket_pr", "default")] = BitbucketRunPresenter()
    if linear_poller is not None:
        status["linear"] = LinearStatus(linear_poller)
    if github_poller is not None:
        status["github"] = GitHubStatus(github_poller)
    retention: dict[tuple[str, str], WorkspaceActions] = {}
    routers = []
    if workspace_retention is not None:
        jira_ops = JiraWorkspaceActions(workspace_retention)
        retention[("jira", workspace_retention.connection_id)] = jira_ops
        routers.append(JiraResumeRouter(workspace_retention).router())
    default_scope = (
        ("jira", jira_connection_id)
        if jira_poller is not None
        else ("bitbucket_pr", getattr(bitbucket_poller.client, "base_url", "default"))
        if bitbucket_poller is not None
        else ("linear", linear_poller.connection_id)
        if linear_poller is not None
        else ("github_pr", github_poller.connection_id)
        if github_poller is not None
        else ("native_api", native_tasks.scope)
        if native_tasks is not None
        else ("default", "default")
    )
    return create_app(
        registry,
        store,
        workers=workers,
        presenters=presenters,
        workspace_actions=retention,
        status_providers=status,
        routers=routers,
        default_scope=default_scope,
        setup_path=setup_path,
        repository_actions=repository_actions,
        change_evaluations=change_evaluations,
        repository_catalog=repository_catalog,
        conversations=conversations,
        native_tasks=native_tasks,
        task_runtime_backend=task_runtime_backend,
    )
