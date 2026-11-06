"""Prepare and publish isolated Git worktrees for opaque task identities."""

import hashlib
import os
import re
import shutil
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from app.repositories.git.auth import GitCredentialSource, git_auth_environment
from app.repositories.git.execution import (
    GitCommandCancelled,
    GitCommandResult,
    GitCommandRunner,
    GitCommandTimeout,
)
from app.runtime.environment import repository_command_environment
from app.runtime.redaction import redact_output

_GENERATED_RUNTIME_DIRS = {
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "node_modules",
}


class GitError(RuntimeError):
    def __init__(self, phase: str, detail: str, *, returncode: int | None = None):
        self.phase = phase
        self.returncode = returncode
        super().__init__(detail)


class GitBranchNotFound(GitError):
    def __init__(self, branch: str):
        self.branch = branch
        super().__init__("repository", f"Remote branch {branch} does not exist")


@dataclass(frozen=True)
class WorktreeSnapshot:
    head: tuple[str, str]
    changed_files: tuple[str, ...]
    diff: str
    content_hashes: tuple[tuple[str, str], ...]


class GitWorkspace:
    def __init__(
        self,
        repo: Path,
        base_branch: str,
        workspace_root: Path,
        url: str | None = None,
        git_credentials: GitCredentialSource | None = None,
        *,
        commit_message_policy: Callable[[str, str], str] | None = None,
        cancel_event: threading.Event | None = None,
        command_timeout: float = 180,
        default_branch_prefix: str = "agent",
        ticket_env_source: Path | None = None,
    ):
        self.repo = repo.resolve()
        self.base_branch = base_branch
        self.workspace_root = workspace_root.resolve()
        self.url = url
        self.git_credentials = git_credentials
        self.commit_message_policy = commit_message_policy
        self.cancel_event = cancel_event
        self.command_timeout = command_timeout
        if (
            not isinstance(default_branch_prefix, str)
            or not default_branch_prefix.strip()
            or default_branch_prefix.startswith("-")
            or default_branch_prefix.endswith("/")
        ):
            raise ValueError("default_branch_prefix must be a branch path prefix")
        self.default_branch_prefix = default_branch_prefix
        if ticket_env_source is None:
            self.ticket_env_source = self.repo / ".env.agent"
        else:
            source = ticket_env_source.expanduser()
            self.ticket_env_source = (
                source if source.is_absolute() else Path.cwd() / source
            )
        self._command_runner = GitCommandRunner()

    def with_base_branch(self, base_branch: str) -> "GitWorkspace":
        """Return an equivalent workspace configured to branch from another ref."""
        return GitWorkspace(
            self.repo,
            base_branch,
            self.workspace_root,
            self.url,
            self.git_credentials,
            commit_message_policy=self.commit_message_policy,
            cancel_event=self.cancel_event,
            command_timeout=self.command_timeout,
            default_branch_prefix=self.default_branch_prefix,
            ticket_env_source=self.ticket_env_source,
        )

    def default_branch(self, task_id: str) -> str:
        """Return the configured generated branch for an opaque task ID."""
        return f"{self.default_branch_prefix}/{task_id}"

    def list_remote_branches(self) -> list[dict[str, str]]:
        """Discover advertised heads through Git with the repository's credentials."""
        cwd = self.repo if self.repo.is_dir() else Path.cwd()
        result = self._git(cwd, "branches", "ls-remote", "--heads", self.url or "origin", timeout=30)
        branches = {}
        for line in result.stdout.splitlines():
            fields = line.split()
            if len(fields) != 2 or not fields[1].startswith("refs/heads/"):
                continue
            sha, ref = fields
            if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha):
                branches[ref.removeprefix("refs/heads/")] = sha
        return [{"name": name, "sha": branches[name]} for name in sorted(branches)]

    def resolve_commit_sha(self, branch: str) -> str:
        """Resolve a branch once, using the configured remote when available."""
        valid_branch = self._git(
            self.repo.parent if self.repo.parent.is_dir() else Path.cwd(),
            "repository",
            "check-ref-format",
            "--branch",
            branch,
            check=False,
        )
        if valid_branch.returncode:
            raise GitError("repository", "Configured base branch is invalid")
        if self.url:
            try:
                result = self._git(
                    self.repo.parent if self.repo.parent.is_dir() else Path.cwd(),
                    "repository",
                    "ls-remote",
                    "--exit-code",
                    self.url,
                    f"refs/heads/{branch}",
                )
            except GitError as error:
                # ls-remote reserves exit 2 for a successful query with no matching ref.
                if error.returncode == 2:
                    raise GitBranchNotFound(branch) from error
                raise
            for line in result.stdout.splitlines():
                fields = line.split()
                if len(fields) == 2 and fields[1] == f"refs/heads/{branch}":
                    sha = fields[0].lower()
                    if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha):
                        return sha
            raise GitError("repository", f"Remote branch {branch} has no commit")
        if not self.repo.is_dir():
            raise GitError(
                "repository", "Repository is unavailable to resolve a base commit"
            )
        for ref in (f"refs/remotes/origin/{branch}", f"refs/heads/{branch}"):
            result = self._git(
                self.repo,
                "repository",
                "rev-parse",
                "--verify",
                f"{ref}^{{commit}}",
                check=False,
            )
            sha = result.stdout.strip().lower()
            if result.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha):
                return sha
        raise GitError("repository", f"Branch {branch} does not resolve to a commit")

    def resolve_remote_branch_sha(self, branch: str) -> str | None:
        """Resolve an optional remote branch head without consulting local branches."""
        cwd = self.repo if self.repo.is_dir() else (
            self.repo.parent if self.repo.parent.is_dir() else Path.cwd()
        )
        valid_branch = self._git(
            cwd,
            "repository",
            "check-ref-format",
            "--branch",
            branch,
            check=False,
        )
        if valid_branch.returncode:
            raise GitError("repository", "Configured branch name is invalid")
        remote = self.url or "origin"
        result = self._git(
            cwd,
            "repository",
            "ls-remote",
            "--heads",
            remote,
            f"refs/heads/{branch}",
            check=False,
        )
        if result.returncode:
            output = "\n".join(
                part for part in (result.stdout.strip(), result.stderr.strip()) if part
            )
            raise GitError(
                "repository",
                redact_output(
                    f"Cannot resolve remote branch {branch}: {output}", self.url
                ),
            )
        matches = []
        for line in result.stdout.splitlines():
            fields = line.split()
            if len(fields) == 2 and fields[1] == f"refs/heads/{branch}":
                sha = fields[0].lower()
                if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha):
                    raise GitError("repository", f"Remote branch {branch} has an invalid commit")
                matches.append(sha)
        if len(matches) > 1:
            raise GitError("repository", f"Remote branch {branch} has an ambiguous head")
        return matches[0] if matches else None

    def repository_matches_remote(
        self, repository_path: Path, expected_remote: str
    ) -> bool:
        """Validate a recorded clone and its origin using this Git boundary."""
        repository = self.repository_root(repository_path)
        if repository is None:
            return False
        origin = self._git(
            repository,
            "repository",
            "remote",
            "get-url",
            "origin",
            check=False,
        )
        return origin.returncode == 0 and origin.stdout.strip() == expected_remote

    def repository_root(self, repository_path: Path) -> Path | None:
        """Return a validated Git root, or None for an invalid/symlink path."""
        repository = repository_path.resolve()
        if repository_path.is_symlink() or not repository.is_dir():
            return None
        root = self._git(
            repository,
            "repository",
            "rev-parse",
            "--show-toplevel",
            check=False,
        )
        if root.returncode or Path(root.stdout.strip()).resolve() != repository:
            return None
        return repository

    def _git(
        self, cwd: Path, phase: str, *arguments: str, check: bool = True,
        timeout: float | None = None,
    ) -> GitCommandResult:
        try:
            if self.git_credentials is None:
                environment = repository_command_environment()
                result = self._command_runner.run(
                    cwd,
                    environment,
                    *arguments,
                    timeout=self.command_timeout if timeout is None else timeout,
                    cancel_event=self.cancel_event,
                )
            else:
                with git_auth_environment(self.git_credentials) as environment:
                    result = self._command_runner.run(
                        cwd,
                        environment,
                        *arguments,
                        timeout=self.command_timeout if timeout is None else timeout,
                        cancel_event=self.cancel_event,
                    )
        except GitCommandTimeout as error:
            raise GitError(phase, f"git {' '.join(arguments)} timed out") from error
        except GitCommandCancelled as error:
            raise GitError(phase, f"git {' '.join(arguments)} cancelled") from error
        except OSError as error:
            raise GitError(
                phase,
                redact_output(
                    f"Cannot run git {' '.join(arguments)}: {error}", self.url
                ),
            ) from None
        if check and result.returncode:
            output = "\n".join(
                part for part in (result.stdout.strip(), result.stderr.strip()) if part
            )
            raise GitError(
                phase,
                redact_output(
                    f"git {' '.join(arguments)} failed (exit {result.returncode}): "
                    f"{output}",
                    self.url,
                ),
                returncode=result.returncode,
            )
        return result

    def prepare(
        self,
        task_id: str,
        progress: Callable[[str], None] | None = None,
        *,
        branch_name: str | None = None,
        start_commit_sha: str | None = None,
        expected_remote_head_sha: str | None = None,
        remote_head_observed: bool = False,
        publish_branch_before_work: bool = True,
    ) -> tuple[Path, str]:
        """Prepare a task worktree from a pinned start commit.

        Progress callbacks report repository, clone, fetch, branch, and worktree setup.
        Git failures include their phase in GitError.phase.
        """
        if progress is not None:
            progress("repository")
        self._validate_task_id(task_id, "repository")
        if self.workspace_root == self.repo or self.workspace_root.is_relative_to(
            self.repo
        ):
            raise GitError(
                "repository", "workspace_root must be outside the repository"
            )
        if self.repo.exists():
            if not self.repo.is_dir():
                raise GitError("repository", f"Not a Git repository root: {self.repo}")
            root = self._git(
                self.repo, "repository", "rev-parse", "--show-toplevel", check=False
            )
            if root.returncode or Path(root.stdout.strip()).resolve() != self.repo:
                raise GitError("repository", f"Not a Git repository root: {self.repo}")
            if self.url:
                origin = self._git(
                    self.repo, "repository", "remote", "get-url", "origin"
                )
                if origin.stdout.strip() != self.url:
                    raise GitError(
                        "repository",
                        f"origin does not match configured URL for {self.repo}",
                    )
        else:
            if progress is not None:
                progress("clone")
            if not self.url:
                raise GitError("clone", f"Repository does not exist: {self.repo}")
            try:
                self.repo.parent.mkdir(parents=True, exist_ok=True)
            except OSError as error:
                raise GitError("clone", str(error)) from error
            self._git(self.repo.parent, "clone", "clone", self.url, str(self.repo))

        if progress is not None:
            progress("fetch")
        self._git(self.repo, "fetch", "fetch", "--prune", "origin")
        base = self._git(
            self.repo,
            "fetch",
            "show-ref",
            "--verify",
            "--quiet",
            f"refs/remotes/origin/{self.base_branch}",
            check=False,
        )
        if base.returncode:
            self._git(
                self.repo,
                "fetch",
                "fetch",
                "origin",
                f"+refs/heads/{self.base_branch}:refs/remotes/origin/{self.base_branch}",
            )
        if progress is not None:
            progress("branch")
        branch = branch_name or self.default_branch(task_id)
        valid_branch = self._git(
            self.repo,
            "branch",
            "check-ref-format",
            "--branch",
            branch,
            check=False,
        )
        if valid_branch.returncode:
            raise GitError("branch", "Configured branch name is invalid")
        workspace = self.workspace_root / task_id
        existing = self._git(
            self.repo,
            "branch",
            "show-ref",
            "--verify",
            "--quiet",
            f"refs/heads/{branch}",
            check=False,
        )
        if existing.returncode not in (0, 1):
            raise GitError(
                "branch", f"Cannot check branch {branch} (exit {existing.returncode})"
            )
        remote_branch = self._git(
            self.repo,
            "branch",
            "show-ref",
            "--verify",
            "--quiet",
            f"refs/remotes/origin/{branch}",
            check=False,
        )
        if remote_branch.returncode not in (0, 1):
            raise GitError("branch", f"Cannot check remote branch {branch}")
        if remote_head_observed:
            observed_head = None
            if remote_branch.returncode == 0:
                observed_head = self._git(
                    self.repo,
                    "branch",
                    "rev-parse",
                    "--verify",
                    f"refs/remotes/origin/{branch}^{{commit}}",
                ).stdout.strip().lower()
            if observed_head != expected_remote_head_sha:
                raise self._remote_branch_moved(
                    branch, expected_remote_head_sha, observed_head
                )
        start_point = start_commit_sha or f"refs/remotes/origin/{self.base_branch}"
        if start_commit_sha is not None:
            if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", start_commit_sha):
                raise GitError("branch", "Pinned start commit SHA is invalid")
            commit = self._git(
                self.repo,
                "branch",
                "rev-parse",
                "--verify",
                f"{start_commit_sha}^{{commit}}",
                check=False,
            )
            if commit.returncode:
                self._git(self.repo, "fetch", "fetch", "origin", start_commit_sha)
                commit = self._git(
                    self.repo,
                    "branch",
                    "rev-parse",
                    "--verify",
                    f"{start_commit_sha}^{{commit}}",
                    check=False,
                )
            if commit.returncode or commit.stdout.strip().lower() != start_commit_sha:
                raise GitError("branch", "Pinned start commit is unavailable")
        elif existing.returncode == 1 and remote_branch.returncode == 0:
            start_point = f"refs/remotes/origin/{branch}"
        # Keep an observed-absent branch absent until the guarded task push;
        # publishing it here would look like a concurrent move to that push.
        publish_branch = (
            publish_branch_before_work
            and branch_name is not None
            and remote_branch.returncode == 1
        )
        if progress is not None:
            progress("worktree")
        if workspace.is_symlink():
            raise GitError("worktree", f"Workspace is a symbolic link: {workspace}")
        if workspace.exists():
            registered = self._git(
                self.repo, "worktree", "worktree", "list", "--porcelain"
            )
            for record in registered.stdout.strip().split("\n\n"):
                fields = dict(
                    line.split(" ", 1) for line in record.splitlines() if " " in line
                )
                if (
                    fields.get("worktree")
                    and Path(fields["worktree"]).resolve() == workspace
                ):
                    if (
                        fields.get("branch") != f"refs/heads/{branch}"
                        or existing.returncode
                    ):
                        raise GitError(
                            "worktree", f"Workspace does not use {branch}: {workspace}"
                        )
                    self._prepare_ticket_env(workspace)
                    if publish_branch:
                        self.push(workspace, task_id, branch)
                    return workspace, branch
            raise GitError(
                "worktree",
                f"Workspace is not registered for this repository: {workspace}",
            )

        try:
            self.workspace_root.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise GitError("worktree", str(error)) from error
        if existing.returncode == 0:
            if start_commit_sha is not None and remote_head_observed:
                local_head = self._git(
                    self.repo,
                    "branch",
                    "rev-parse",
                    "--verify",
                    f"refs/heads/{branch}^{{commit}}",
                ).stdout.strip().lower()
                if local_head != start_commit_sha:
                    raise GitError(
                        "branch",
                        f"Local branch {branch} differs from the pinned start commit",
                    )
            self._git(self.repo, "worktree", "worktree", "add", str(workspace), branch)
        else:
            self._git(
                self.repo,
                "worktree",
                "worktree",
                "add",
                "-b",
                branch,
                str(workspace),
                start_point,
            )
        self._prepare_ticket_env(workspace)
        if publish_branch:
            self.push(workspace, task_id, branch)
        return workspace, branch

    def _prepare_ticket_env(self, workspace: Path) -> None:
        source = self.ticket_env_source
        target = workspace / ".env"
        tracked = self._git(
            workspace,
            "worktree",
            "ls-files",
            "--error-unmatch",
            "--",
            ".env",
            check=False,
        )
        if tracked.returncode not in (0, 1):
            raise GitError("worktree", "Cannot check whether .env is tracked")
        if tracked.returncode == 0:
            raise GitError(
                "worktree", "Repository .env is tracked by Git; it must stay local"
            )
        if source.exists():
            if source.is_symlink() or not source.is_file():
                raise GitError(
                    "worktree", f"Repository .env.agent is not a file: {source}"
                )
            if target.is_symlink():
                raise GitError("worktree", "Ticket .env cannot be a symbolic link")
            if target.exists():
                if not target.is_file():
                    raise GitError("worktree", "Ticket .env destination is not a file")
                try:
                    if os.path.samefile(source, target):
                        raise GitError(
                            "worktree", "Ticket .env must be separate from its source"
                        )
                except OSError as error:
                    raise GitError(
                        "worktree", f"Cannot check ticket .env: {error}"
                    ) from error
            ignored = self._git(
                workspace,
                "worktree",
                "check-ignore",
                "--quiet",
                "--",
                ".env",
                check=False,
            )
            if ignored.returncode != 0:
                raise GitError(
                    "worktree", "Add .env to the repository .gitignore before using it"
                )
            try:
                shutil.copy2(source, target)
            except OSError as error:
                raise GitError(
                    "worktree", f"Cannot copy repository .env: {error}"
                ) from error
        elif tracked.returncode == 1 and target.exists():
            if target.is_symlink() or not target.is_file():
                raise GitError("worktree", "Ticket .env is not a regular file")
            ignored = self._git(
                workspace,
                "worktree",
                "check-ignore",
                "--quiet",
                "--",
                ".env",
                check=False,
            )
            if ignored.returncode == 0:
                try:
                    target.unlink()
                except OSError as error:
                    raise GitError(
                        "worktree", f"Cannot remove stale ticket .env: {error}"
                    ) from error
            elif ignored.returncode == 1:
                raise GitError(
                    "worktree",
                    "Ticket .env exists without a local .env.agent source and is not ignored",
                )
            else:
                raise GitError(
                    "worktree", "Cannot check whether ticket .env is ignored"
                )

    def inspect(self, workspace: Path) -> tuple[list[str], str]:
        changed_files = self.uncommitted_files(workspace)
        names = self._git(
            workspace,
            "inspection",
            "diff",
            "--name-only",
            "-z",
            "HEAD",
            "--no-ext-diff",
        )
        changed_files = list(
            dict.fromkeys([*changed_files, *filter(None, names.stdout.split("\0"))])
        )
        diff = self._git(workspace, "inspection", "diff", "HEAD", "--no-ext-diff")
        return changed_files, diff.stdout

    def uncommitted_files(self, workspace: Path) -> list[str]:
        """List tracked and untracked files with Git status changes."""
        status = self._git(
            workspace,
            "inspection",
            "status",
            "--porcelain=v1",
            "-z",
            "--untracked-files=all",
        )
        entries = status.stdout.split("\0")
        changed_files = []
        index = 0
        while index < len(entries) and entries[index]:
            entry = entries[index]
            changed_files.append(entry[3:])
            index += 2 if "R" in entry[:2] or "C" in entry[:2] else 1
        return changed_files

    def head_state(self, workspace: Path) -> tuple[str, str]:
        """Identify the checked-out branch and commit without changing the worktree."""
        branch_result = self._git(
            workspace,
            "inspection",
            "symbolic-ref",
            "--quiet",
            "--short",
            "HEAD",
            check=False,
        )
        if branch_result.returncode == 1:
            branch = "HEAD"
        elif branch_result.returncode == 0:
            branch = branch_result.stdout.strip()
        else:
            raise GitError("inspection", "Cannot identify checked-out branch")
        revision = self._git(
            workspace, "inspection", "rev-parse", "HEAD"
        ).stdout.strip()
        return branch, revision

    def snapshot(self, workspace: Path) -> WorktreeSnapshot:
        """Capture Git state and changed file contents for read-only agent gates."""
        changed_files, diff = self.inspect(workspace)
        root = workspace.resolve()
        content_hashes = []
        for name in changed_files:
            relative = PurePosixPath(name.replace("\\", "/"))
            if relative.is_absolute() or ".." in relative.parts:
                raise GitError("inspection", "Git reported a path outside the worktree")
            path = root.joinpath(*relative.parts)
            current = root
            fingerprint = "missing"
            for part in relative.parts:
                current = current / part
                if current.is_symlink():
                    target = os.readlink(current)
                    fingerprint = (
                        "symlink:"
                        + hashlib.sha256(
                            target.encode("utf-8", errors="surrogatepass")
                        ).hexdigest()
                    )
                    break
            else:
                if path.is_file():
                    try:
                        fingerprint = hashlib.sha256(path.read_bytes()).hexdigest()
                    except OSError as error:
                        raise GitError("inspection", str(error)) from error
                elif path.exists():
                    fingerprint = "non-file"
            content_hashes.append((name, fingerprint))
        return WorktreeSnapshot(
            head=self.head_state(workspace),
            changed_files=tuple(changed_files),
            diff=diff,
            content_hashes=tuple(content_hashes),
        )

    def has_task_commits(self, workspace: Path) -> bool:
        ahead = self._git(
            workspace,
            "inspection",
            "rev-list",
            "--count",
            f"refs/remotes/origin/{self.base_branch}..HEAD",
        )
        return int(ahead.stdout.strip()) > 0

    def has_ticket_commits(self, workspace: Path) -> bool:
        """Compatibility alias for callers migrating to task identity terminology."""
        return self.has_task_commits(workspace)

    def _branch_for_task(
        self,
        workspace: Path,
        task_id: str,
        phase: str,
        branch_name: str | None = None,
    ) -> str:
        self._validate_task_id(task_id, phase)
        branch = branch_name or self.default_branch(task_id)
        current = self._git(
            workspace, phase, "symbolic-ref", "--quiet", "--short", "HEAD"
        ).stdout.strip()
        if current != branch:
            raise GitError(phase, f"Workspace does not use {branch}: {workspace}")
        return branch

    def commit(
        self,
        workspace: Path,
        task_id: str,
        summary: str,
        branch_name: str | None = None,
    ) -> str:
        self._branch_for_task(workspace, task_id, "commit", branch_name)
        self._git(workspace, "commit", "add", "-A")
        self._unstage_new_runtime_artifacts(workspace)
        staged = self._git(
            workspace, "commit", "diff", "--cached", "--quiet", check=False
        )
        if staged.returncode == 1:
            title = " ".join(summary.split())
            message = (
                self.commit_message_policy(task_id, title)
                if self.commit_message_policy is not None
                else f"[{task_id}] {title}"
            )
            self._git(workspace, "commit", "commit", "-m", message)
        elif staged.returncode != 0:
            raise GitError(
                "commit", f"Cannot inspect staged changes (exit {staged.returncode})"
            )
        return self._git(workspace, "commit", "rev-parse", "HEAD").stdout.strip()

    def _unstage_new_runtime_artifacts(self, workspace: Path) -> None:
        """Keep generated runtime directories out without hiding tracked files."""
        staged = self._git(
            workspace,
            "commit",
            "diff",
            "--cached",
            "--name-only",
            "-z",
        ).stdout
        for path in filter(None, staged.split("\0")):
            components = set(path.replace("\\", "/").split("/"))
            if not (_GENERATED_RUNTIME_DIRS & components):
                continue
            tracked = self._git(
                workspace,
                "commit",
                "cat-file",
                "-e",
                f"HEAD:{path}",
                check=False,
            )
            if tracked.returncode == 0:
                continue
            self._git(workspace, "commit", "reset", "--quiet", "--", path)

    def push(
        self, workspace: Path, task_id: str, branch_name: str | None = None
    ) -> str:
        branch = self._branch_for_task(workspace, task_id, "push", branch_name)
        pushed = self._git(workspace, "push", "push", "-u", "origin", branch)
        return redact_output((pushed.stdout + pushed.stderr).strip(), self.url)

    def push_from_expected_remote_head(
        self,
        workspace: Path,
        task_id: str,
        branch_name: str,
        expected_remote_head_sha: str | None,
    ) -> str:
        """Push normally only while the observed remote branch head is unchanged."""
        observed = self.resolve_remote_branch_sha(branch_name)
        if observed != expected_remote_head_sha:
            raise self._remote_branch_moved(
                branch_name, expected_remote_head_sha, observed
            )
        try:
            return self.push(workspace, task_id, branch_name)
        except GitError as error:
            if error.phase != "push":
                raise
            observed_after = self.resolve_remote_branch_sha(branch_name)
            if observed_after != expected_remote_head_sha:
                raise self._remote_branch_moved(
                    branch_name, expected_remote_head_sha, observed_after
                ) from error
            raise

    @staticmethod
    def _remote_branch_moved(
        branch: str, expected: str | None, observed: str | None
    ) -> GitError:
        expected_value = expected or "absent"
        observed_value = observed or "absent"
        return GitError(
            "remote_branch_moved",
            "REMOTE_BRANCH_MOVED: remote branch "
            f"{branch} expected {expected_value} but points to {observed_value}",
        )

    def remove_worktree(
        self,
        workspace: Path,
        task_id: str,
        branch_name: str | None = None,
        *,
        force: bool = False,
    ) -> None:
        """Remove a ticket worktree while keeping its branch."""
        self._validate_task_id(task_id, "worktree")
        expected = self.workspace_root / task_id
        if workspace.resolve() != expected.resolve() or workspace.is_symlink():
            raise GitError(
                "worktree", f"Unexpected workspace for {task_id}: {workspace}"
            )
        self._branch_for_task(workspace, task_id, "worktree", branch_name)
        arguments = ["worktree", "remove"]
        if force:
            arguments.append("--force")
        arguments.append(str(workspace))
        self._git(self.repo, "worktree", *arguments)

    def has_uncommitted_changes(self, workspace: Path) -> bool:
        """Include untracked files when checking whether a worktree is dirty."""
        return bool(self.uncommitted_files(workspace))

    def prune_worktrees(self) -> None:
        """Remove stale Git worktree registrations after a directory was lost."""
        self._git(self.repo, "worktree", "worktree", "prune")

    def publish(self, workspace: Path, task_id: str, summary: str) -> tuple[str, str]:
        sha = self.commit(workspace, task_id, summary)
        try:
            output = self.push(workspace, task_id)
        except GitError as error:
            raise GitError("push", f"{error}; commit retained: {sha}") from error
        return sha, output

    @staticmethod
    def _validate_task_id(task_id: str, phase: str) -> None:
        if not isinstance(task_id, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", task_id
        ):
            raise GitError(phase, "Invalid task identity")
