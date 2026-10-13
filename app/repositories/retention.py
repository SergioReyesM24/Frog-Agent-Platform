"""Retain worktrees for a short, resumable editing window."""

import logging
import re
import threading
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.agents.resume import (
    ResumeAttachment,
    ResumeBackendRegistry,
    ResumeError,
    TerminalLauncher,
    create_terminal_launcher,
    process_exists,
    valid_session_id,
)
from app.domain import RunIdentity
from app.repositories.git.workspace import GitError, GitWorkspace
from app.storage.persistence import RunStore

LOGGER = logging.getLogger(__name__)
_TASK_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


class WorkspaceRetentionError(RuntimeError):
    def __init__(
        self,
        message: str,
        status_code: int = 409,
        *,
        code: str | None = None,
        changed_files: list[str] | None = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.changed_files = changed_files or []


class WorkspaceRetentionPolicy:
    def __init__(self, completed_days: int = 3, failed_days: int = 7):
        for name, value in (
            ("completed_days", completed_days),
            ("failed_days", failed_days),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(
                    f"workspace_retention.{name} must be a positive integer"
                )
        self.completed_days = completed_days
        self.failed_days = failed_days

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> "WorkspaceRetentionPolicy":
        settings = config.get("workspace_retention", {})
        if not isinstance(settings, dict):
            raise TypeError("workspace_retention must be an object")
        return cls(
            completed_days=settings.get("completed_days", 3),
            failed_days=settings.get("failed_days", 7),
        )


class WorkspaceRetention:
    """Own worktree expiry, manual retention, and local CLI continuation."""

    def __init__(
        self,
        store: RunStore,
        policy: WorkspaceRetentionPolicy,
        *,
        source: str,
        connection_id: str = "default",
        resume_context_factory: Callable[
            [str, str, dict[str, Any]], ResumeAttachment | None
        ]
        | None = None,
        terminal_launcher: TerminalLauncher | None = None,
        resume_backends: ResumeBackendRegistry | None = None,
        resume_environment_factory: Callable[[str], Mapping[str, str]] | None = None,
        process_is_active: Callable[[int], bool] = process_exists,
    ):
        self._store = store
        self._policy = policy
        if not isinstance(source, str) or not source.strip():
            raise ValueError("workspace retention source must be a nonempty string")
        if not isinstance(connection_id, str) or not connection_id.strip():
            raise ValueError("workspace retention connection_id must be nonempty")
        self.source = source
        self.connection_id = connection_id
        self._resume_context_factory = resume_context_factory
        self._terminal_launcher = terminal_launcher or create_terminal_launcher()
        self._resume_backends = resume_backends or ResumeBackendRegistry()
        self._resume_environment_factory = resume_environment_factory
        self._process_is_active = process_is_active
        self._lock = threading.RLock()

    def bind_registered_workspace(
        self,
        git: GitWorkspace,
        task_id: str,
        branch: str | None,
        *,
        require_existing: bool = False,
    ) -> tuple[GitWorkspace, str | None]:
        """Reuse a prior clone/worktree for this identity when its remote matches.

        This keeps interrupted local commits and Git's worktree registrations
        visible after connection-scoped paths are introduced. A registration is
        never adopted solely because its task ID or directory name matches.
        """
        self._validate_task_id(task_id, 400)
        identity = RunIdentity(self.source, self.connection_id, task_id)
        records = self._store.workspaces_for_run(identity)
        if not records:
            if require_existing:
                raise WorkspaceRetentionError(
                    "The workspace retained for this follow-up is unavailable", 409
                )
            return git, branch

        matches = [
            record for record in records if self._repository_matches(git, record)
        ]
        if len(matches) != 1 or len(matches) != len(records):
            raise WorkspaceRetentionError(
                "A prior workspace for this run cannot be matched unambiguously to the configured repository",
                409,
            )
        record = matches[0]
        if record["base_branch"] != git.base_branch:
            raise WorkspaceRetentionError(
                "The configured base branch differs from the prior workspace for this run",
                409,
            )
        root = Path(record["workspace_root"])
        workspace = Path(record["workspace"])
        repository = Path(record["repository_path"])
        if (
            not workspace.is_absolute()
            or workspace.is_symlink()
            or workspace.resolve() != (root / task_id).resolve()
            or not root.is_absolute()
            or root.is_symlink()
            or root.resolve() != root
            or not repository.is_absolute()
            or repository.is_symlink()
            or repository.resolve() != repository
        ):
            raise WorkspaceRetentionError(
                "The registered workspace path is not valid for this run", 409
            )
        resumed_git = GitWorkspace(
            repository,
            git.base_branch,
            root,
            git.url,
            git.git_credentials,
            commit_message_policy=git.commit_message_policy,
            cancel_event=git.cancel_event,
            command_timeout=git.command_timeout,
            default_branch_prefix=git.default_branch_prefix,
            ticket_env_source=git.ticket_env_source,
        )
        return resumed_git, record["branch"]

    @staticmethod
    def _repository_matches(git: GitWorkspace, record: Mapping[str, Any]) -> bool:
        repository = Path(record["repository_path"])
        configured_remote = git.url
        if configured_remote is None:
            return git.repository_root(repository) == git.repo.resolve()
        local_source = Path(configured_remote).expanduser()
        if (
            local_source.exists()
            and local_source.is_dir()
            and repository.resolve() == local_source.resolve()
        ):
            return git.repository_root(repository) == local_source.resolve()
        return git.repository_matches_remote(repository, configured_remote)

    def register(self, git: GitWorkspace, task_id: str, branch: str) -> None:
        self._validate_task_id(task_id, 400)
        workspace = git.workspace_root / task_id
        with self._lock:
            if self._clear_or_find_active_session(str(workspace.resolve())):
                raise WorkspaceRetentionError(
                    "Close the retained agent terminal before starting another workflow"
                )
        self._store.register_workspace(
            source=self.source,
            connection_id=self.connection_id,
            external_id=task_id,
            workspace=workspace,
            repository_path=git.repo,
            workspace_root=git.workspace_root,
            base_branch=git.base_branch,
            branch=branch,
        )

    def retain(self, task_id: str, outcome: str) -> bool:
        days = (
            self._policy.completed_days
            if outcome == "completed"
            else self._policy.failed_days
        )
        return self._store.retain_workspace(
            self.source, task_id, outcome, days, connection_id=self.connection_id
        )

    def snapshot(self, task_id: str) -> dict[str, Any] | None:
        retained = self._store.get_retained_workspace(
            self.source, task_id, connection_id=self.connection_id
        )
        if retained is None:
            return None
        try:
            return self._workspace_snapshot(retained)
        except WorkspaceRetentionError:
            LOGGER.warning("Retained workspace is unavailable for %s", task_id)
            return None

    def list_snapshots(self) -> list[dict[str, Any]]:
        snapshots = []
        for retained in self._store.list_retained_workspaces(
            connection_id=self.connection_id
        ):
            if (
                retained["source"] != self.source
                or retained["connection_id"] != self.connection_id
            ):
                continue
            try:
                snapshot = self._workspace_snapshot(retained)
            except WorkspaceRetentionError:
                LOGGER.warning(
                    "Retained workspace is unavailable for %s", retained["external_id"]
                )
                continue
            item = self._store.find_by_external_id(
                retained["source"],
                retained["external_id"],
                connection_id=retained["connection_id"],
            )
            snapshot.update(
                source=retained["source"],
                external_id=retained["external_id"],
                repository=(
                    item["repository"]
                    if item is not None
                    else Path(retained["repository_path"]).name
                ),
                branch=retained["branch"],
            )
            snapshots.append(snapshot)
        return snapshots

    def _workspace_snapshot(self, retained: dict[str, Any]) -> dict[str, Any]:
        task_id = retained["external_id"]
        self._validate_workspace(retained)
        sessions = self._store.latest_agent_sessions(
            retained["source"],
            task_id,
            retained["workspace"],
            connection_id=retained["connection_id"],
        )
        session_status: dict[str, dict[str, Any]] = {}
        any_active = self._clear_or_find_active_session(retained["workspace"])
        for session in sessions:
            pid = session["active_pid"]
            session_id = session.get("session_id")
            active = self._process_is_active(pid) if pid is not None else False
            if pid is not None and not active:
                self._store.set_agent_session_pid(session["agent_run_id"], None)
            can_open = False
            if isinstance(session_id, str) and self._resume_backends.can_resume(
                session["backend"], session_id
            ):
                try:
                    command = self._resume_backends.command(
                        session["backend"], session_id
                    )
                except ResumeError:
                    pass
                else:
                    can_open = self._terminal_launcher.can_launch(command)
            session_status[session["backend"]] = {
                "available": can_open,
                "active": active,
                "display_name": self._resume_backends.display_name(session["backend"]),
            }
        expiration = self._expiration(retained)
        remaining = max(0, int((expiration - self._now()).total_seconds()))
        return {
            "last_used_at": retained["last_used_at"],
            "cleanup_at": expiration.isoformat(),
            "seconds_remaining": remaining,
            "outcome": retained["outcome"],
            "pinned": retained["pinned"],
            "active": any_active,
            "sessions": session_status,
        }

    def set_pinned(self, task_id: str, pinned: bool) -> None:
        with self._lock:
            retained = self._require_retained(task_id)
            if not self._store.set_workspace_pinned(
                self.source,
                task_id,
                pinned,
                retained["workspace"],
                connection_id=self.connection_id,
            ):
                raise WorkspaceRetentionError("Workspace not found", 404)

    def open_session(self, task_id: str, backend: str) -> None:
        with self._lock:
            retained = self._require_retained(task_id)
            workspace = self._validate_workspace(retained)
            sessions = self._store.latest_agent_sessions(
                self.source,
                task_id,
                retained["workspace"],
                connection_id=retained["connection_id"],
            )
            session = next(
                (item for item in sessions if item["backend"] == backend), None
            )
            if session is None or not valid_session_id(session.get("session_id")):
                raise WorkspaceRetentionError(
                    f"No resumable {self._resume_backends.display_name(backend)} session is saved",
                    404,
                )
            if self._clear_or_find_active_session(str(workspace)):
                raise WorkspaceRetentionError(
                    "Close the existing agent terminal before opening another session"
                )
            attachment = None
            try:
                if not valid_session_id(session.get("session_id")):
                    raise WorkspaceRetentionError("Saved session ID is invalid", 409)
                command = self._resume_backends.command(backend, session["session_id"])
                if self._resume_context_factory is not None:
                    attachment = self._resume_context_factory(task_id, backend, session)
                if attachment is not None:
                    command = type(command)(
                        command.executable,
                        (*command.arguments, *attachment.arguments),
                        command.display_name,
                    )
                process = self._terminal_launcher.launch(
                    command,
                    cwd=workspace,
                    environment=(
                        self._resume_environment_factory(backend)
                        if self._resume_environment_factory is not None
                        else {}
                    ),
                )
            except (OSError, ResumeError) as error:
                if attachment is not None and attachment.cleanup is not None:
                    attachment.cleanup()
                raise WorkspaceRetentionError(
                    str(error), getattr(error, "status_code", 503)
                ) from error
            try:
                self._store.set_agent_session_pid(session["agent_run_id"], process.pid)
                self._store.touch_workspace(retained["workspace"])
            except Exception:
                process.terminate()
                if attachment is not None and attachment.cleanup is not None:
                    attachment.cleanup()
                raise
            if attachment is not None and attachment.cleanup is not None:
                _cleanup_after_exit(process, attachment.cleanup)

    def delete_now(self, task_id: str, *, discard_changes: bool = False) -> None:
        with self._lock:
            retained = self._require_retained(task_id)
            if self._clear_or_find_active_session(retained["workspace"]):
                raise WorkspaceRetentionError(
                    "Close the agent terminal before deleting this workspace"
                )
            git = self._git_workspace(retained)
            workspace = Path(retained["workspace"])
            try:
                if workspace.exists():
                    changed_files = git.uncommitted_files(workspace)
                    if changed_files and not discard_changes:
                        raise WorkspaceRetentionError(
                            "Workspace has uncommitted changes",
                            code="UNCOMMITTED_CHANGES",
                            changed_files=changed_files,
                        )
                    git.remove_worktree(
                        workspace,
                        task_id,
                        retained["branch"],
                        force=discard_changes,
                    )
                else:
                    git.prune_worktrees()
            except WorkspaceRetentionError:
                raise
            except (GitError, OSError) as error:
                raise WorkspaceRetentionError(str(error)) from error
            self._store.delete_workspace_retention(retained["workspace"])

    def cleanup_expired(self) -> int:
        removed = 0
        now = self._now()
        with self._lock:
            for retained in self._store.list_retained_workspaces(
                connection_id=self.connection_id
            ):
                if (
                    retained["source"] != self.source
                    or retained["connection_id"] != self.connection_id
                ):
                    continue
                if retained["pinned"] or self._expiration(retained) > now:
                    continue
                task_id = retained["external_id"]
                if self._clear_or_find_active_session(retained["workspace"]):
                    continue
                try:
                    git = self._git_workspace(retained)
                    workspace = Path(retained["workspace"])
                    if workspace.exists():
                        if git.has_uncommitted_changes(workspace):
                            continue
                        git.remove_worktree(workspace, task_id, retained["branch"])
                    else:
                        git.prune_worktrees()
                    self._store.delete_workspace_retention(retained["workspace"])
                    removed += 1
                except (GitError, OSError, WorkspaceRetentionError):
                    LOGGER.exception(
                        "Could not clean retained workspace for %s", task_id
                    )
        return removed

    def _require_retained(self, task_id: str) -> dict[str, Any]:
        self._validate_task_id(task_id, 404)
        retained = self._store.get_retained_workspace(
            self.source, task_id, connection_id=self.connection_id
        )
        if retained is None:
            raise WorkspaceRetentionError("Retained workspace not found", 404)
        self._validate_workspace(retained)
        return retained

    def _validate_workspace(self, retained: dict[str, Any]) -> Path:
        task_id = retained["external_id"]
        self._validate_task_id(task_id, 409)
        workspace = Path(retained["workspace"])
        root = Path(retained["workspace_root"])
        if workspace.is_symlink() or workspace.resolve() != (root / task_id).resolve():
            raise WorkspaceRetentionError("Unexpected retained workspace path", 409)
        if not Path(retained["repository_path"]).is_dir():
            raise WorkspaceRetentionError("Repository clone is missing", 409)
        return workspace

    def _git_workspace(self, retained: dict[str, Any]) -> GitWorkspace:
        self._validate_workspace(retained)
        return GitWorkspace(
            Path(retained["repository_path"]),
            retained["base_branch"],
            Path(retained["workspace_root"]),
        )

    def _clear_or_find_active_session(self, workspace: str) -> bool:
        active = False
        for session in self._store.active_agent_sessions(
            workspace, connection_id=self.connection_id
        ):
            pid = session["active_pid"]
            if self._process_is_active(pid):
                active = True
            else:
                self._store.set_agent_session_pid(session["agent_run_id"], None)
        return active

    @staticmethod
    def _validate_task_id(task_id: str, status_code: int) -> None:
        if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
            raise WorkspaceRetentionError("Invalid task identity", status_code)

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    @staticmethod
    def _expiration(retained: dict[str, Any]) -> datetime:
        last_used = datetime.fromisoformat(retained["last_used_at"])
        return last_used + timedelta(days=retained["retention_days"])


def _cleanup_after_exit(process, cleanup: Callable[[], None]) -> None:
    def wait_and_cleanup() -> None:
        try:
            process.wait()
        finally:
            cleanup()

    threading.Thread(target=wait_and_cleanup, daemon=True).start()
