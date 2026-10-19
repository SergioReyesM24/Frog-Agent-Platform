"""Create read-only review worktrees from shared Bitbucket repository mirrors."""

import re
import shutil
import threading
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from app.integrations.forges.bitbucket.client import (
    BitbucketCredentials,
    PullRequestContext,
    PullRequestRef,
)
from app.integrations.forges.bitbucket.git_auth import git_auth_environment
from app.repositories.git.auth import GitCredentials
from app.repositories.git.execution import (
    GitCommandCancelled,
    GitCommandResult,
    GitCommandRunner,
    GitCommandTimeout,
)
from app.repositories.namespace import connection_root
from app.runtime.redaction import redact_output


class BitbucketWorkspaceError(RuntimeError):
    pass


def jira_fix_commit_policy(context: PullRequestContext, comment_id: int) -> str:
    """Preserve the existing Jira-key requirement for Bitbucket PR fixes."""
    source = context.details.get("fromRef") or {}
    matches = {
        value.upper()
        for value in re.findall(
            r"(?<![A-Za-z0-9])([A-Za-z][A-Za-z0-9_]+-[0-9]+)(?![0-9])",
            BitbucketWorkspace._branch_name(source) or "",
        )
    }
    if len(matches) != 1:
        raise BitbucketWorkspaceError(
            "La rama de origen de la PR debe contener exactamente una clave Jira"
        )
    issue_key = next(iter(matches))
    return (
        f"{issue_key}: fix: apply PR #{context.ref.pull_request_id} "
        f"finding {comment_id}"
    )


class BitbucketWorkspace:
    def __init__(
        self,
        cache_root: Path,
        credentials: BitbucketCredentials,
        *,
        connection_id: str,
        fix_commit_policy: Callable[
            [PullRequestContext, int], str
        ] = jira_fix_commit_policy,
        cancel_event: threading.Event | None = None,
    ):
        if not connection_id:
            raise ValueError("connection_id must not be empty")
        self.base_cache_root = cache_root.expanduser().resolve()
        self.connection_id = connection_id
        self.cache_root = connection_root(
            self.base_cache_root, "bitbucket_pr", connection_id
        )
        self.credentials = credentials
        self.fix_commit_policy = fix_commit_policy
        self.cancel_event = cancel_event
        self._command_runner = GitCommandRunner()

    def prepare(self, context: PullRequestContext) -> tuple[Path, Path]:
        ref = context.ref
        details = context.details
        source = details.get("fromRef") or {}
        destination = details.get("toRef") or {}
        head_sha = self._commit_hash(source, "source")
        base_sha = self._commit_hash(destination, "destination")
        destination_repo = destination.get("repository") or {}
        source_repo = source.get("repository") or destination_repo
        clone_url = self._clone_url(destination_repo)
        source_url = self._clone_url(source_repo)
        pull_request = self._safe_segment(str(ref.pull_request_id))
        mirror = self._mirror_path(ref)
        workspace = (
            self.cache_root
            / "worktrees"
            / self._safe_segment(ref.project_key)
            / self._safe_segment(ref.repository_slug)
            / pull_request
        )

        with self._git_auth_environment() as environment:
            self._ensure_mirror(mirror, clone_url, environment)
            self.remove(ref)
            self._fetch_revision(
                mirror,
                clone_url,
                self._branch_name(destination),
                base_sha,
                f"refs/codex/pull-requests/{pull_request}/base",
                environment,
            )
            self._fetch_revision(
                mirror,
                source_url,
                self._branch_name(source),
                head_sha,
                f"refs/codex/pull-requests/{pull_request}/head",
                environment,
            )
            workspace.parent.mkdir(parents=True, exist_ok=True)
            self._git(
                mirror,
                environment,
                "worktree",
                "add",
                "--detach",
                str(workspace),
                head_sha,
            )
        return workspace, mirror

    def review_repository_url(self, context: PullRequestContext) -> str:
        """Return the credential-free remote used to clone a review in its worker."""
        destination = context.details.get("toRef") or {}
        repository = destination.get("repository") or {}
        return self._clone_url(repository)

    def remove(self, ref: PullRequestRef) -> None:
        pull_request = self._safe_segment(str(ref.pull_request_id))
        mirror = self._mirror_path(ref)
        workspace = (
            self.cache_root
            / "worktrees"
            / self._safe_segment(ref.project_key)
            / self._safe_segment(ref.repository_slug)
            / pull_request
        )
        resolved = workspace.resolve() if workspace.exists() else workspace
        if resolved != self.cache_root and self.cache_root not in resolved.parents:
            raise BitbucketWorkspaceError(
                "Refusing to remove worktree outside cache_root"
            )
        with self._git_auth_environment() as environment:
            if mirror.exists():
                if workspace.exists():
                    with suppress(BitbucketWorkspaceError):
                        self._git(
                            mirror,
                            environment,
                            "worktree",
                            "remove",
                            "--force",
                            str(workspace),
                        )
                with suppress(BitbucketWorkspaceError):
                    self._git(mirror, environment, "worktree", "prune")
                ref_root = f"refs/codex/pull-requests/{pull_request}"
                for side in ("base", "head"):
                    with suppress(BitbucketWorkspaceError):
                        self._git(
                            mirror,
                            environment,
                            "update-ref",
                            "-d",
                            f"{ref_root}/{side}",
                        )
            if workspace.exists():
                shutil.rmtree(workspace)

    def changed_files(self, workspace: Path, expected_head: str) -> list[str]:
        with self._git_auth_environment() as environment:
            if self._git(workspace, environment, "rev-parse", "HEAD") != expected_head:
                raise BitbucketWorkspaceError(
                    "The agent created a commit or changed HEAD"
                )
            tracked = self._git(
                workspace, environment, "diff", "--name-only", "HEAD"
            ).splitlines()
            untracked = self._git(
                workspace, environment, "ls-files", "--others", "--exclude-standard"
            ).splitlines()
        return sorted(
            set(
                tracked
                + [
                    path
                    for path in untracked
                    if not path.endswith(
                        (
                            "-codex-stdout.log",
                            "-codex-proof.log",
                            "-claude-stdout.log",
                            "-claude-proof.log",
                        )
                    )
                ]
            )
        )

    def commit_fix(
        self,
        workspace: Path,
        context: PullRequestContext,
        comment_id: int,
        files: list[str],
    ) -> str:
        protected = {".env", ".venv", ".git"}
        if not files:
            raise BitbucketWorkspaceError("No changes remain after validation")
        if any(
            any(
                part in protected or part.startswith(".env.")
                for part in Path(path).parts
            )
            for path in files
        ):
            raise BitbucketWorkspaceError(
                "Correction changed protected environment files"
            )
        message = self.fix_commit_policy(context, comment_id)
        with self._git_auth_environment() as environment:
            # The agent may stage unrelated files; commit only validated paths.
            self._git(workspace, environment, "reset", "--mixed", "HEAD")
            self._git(workspace, environment, "add", "--", *files)
            self._git(workspace, environment, "diff", "--cached", "--check")
            self._git(
                workspace,
                environment,
                "commit",
                "-m",
                message,
            )
            sha = self._git(workspace, environment, "rev-parse", "HEAD")
            # Keep a committed correction available across a push failure/restart.
            self._git(
                workspace,
                environment,
                "update-ref",
                f"refs/agent-fixes/{context.ref.pull_request_id}/{comment_id}",
                sha,
            )
            return sha

    def prepare_fix_commit(
        self, context: PullRequestContext, sha: str, comment_id: int
    ) -> str:
        """Repair an unpublished legacy fix commit before its push retry."""
        source = context.details.get("fromRef") or {}
        branch = self._branch_name(source)
        if not branch:
            raise BitbucketWorkspaceError("PR source branch is missing")
        source_url = self._clone_url(source.get("repository") or {})
        expected_parent = self._commit_hash(source, "source")
        message = self.fix_commit_policy(context, comment_id)
        self._adopt_legacy_mirror_for_commit(context, sha)
        mirror = self._mirror_path(context.ref)

        with self._git_auth_environment() as environment:
            current_message = self._git(
                mirror, environment, "show", "-s", "--format=%s", sha
            )
            ticket_prefix = f"{message.split(':', 1)[0]}:"
            if current_message.startswith(ticket_prefix):
                return sha

            parents = self._git(
                mirror, environment, "rev-list", "--parents", "-n", "1", sha
            ).split()
            if len(parents) != 2 or parents[1] != expected_parent:
                raise BitbucketWorkspaceError(
                    "Prepared correction is not based on the current PR branch"
                )

            remote_head = self._git(
                mirror, environment, "ls-remote", source_url, f"refs/heads/{branch}"
            ).split()
            if remote_head and remote_head[0] == sha:
                return sha
            if not remote_head or remote_head[0] != expected_parent:
                raise BitbucketWorkspaceError(
                    "PR source branch changed before the commit message could be repaired"
                )

            tree = self._git(mirror, environment, "rev-parse", f"{sha}^{{tree}}")
            replacement = self._git(
                mirror,
                environment,
                "commit-tree",
                tree,
                "-p",
                expected_parent,
                "-m",
                message,
            )
            self._git(
                mirror,
                environment,
                "update-ref",
                f"refs/agent-fixes/{context.ref.pull_request_id}/{comment_id}",
                replacement,
            )
            return replacement

    def push_fix(self, context: PullRequestContext, sha: str) -> None:
        source = context.details.get("fromRef") or {}
        branch = self._branch_name(source)
        if not branch:
            raise BitbucketWorkspaceError("PR source branch is missing")
        source_url = self._clone_url(source.get("repository") or {})
        mirror = self._mirror_path(context.ref)
        with self._git_auth_environment() as environment:
            self._git(mirror, environment, "check-ref-format", f"refs/heads/{branch}")
            remote_head = self._git(
                mirror, environment, "ls-remote", source_url, f"refs/heads/{branch}"
            ).split()
            if not remote_head:
                raise BitbucketWorkspaceError("PR source branch no longer exists")
            if remote_head[0] == sha:
                return
            if remote_head[0] != source["latestCommit"]:
                raise BitbucketWorkspaceError(
                    "PR source branch changed before publication; retry after refreshing"
                )
            self._git(
                mirror,
                environment,
                "push",
                source_url,
                f"{sha}:refs/heads/{branch}",
                timeout=300,
            )

    def _ensure_mirror(
        self, mirror: Path, clone_url: str, environment: dict[str, str]
    ) -> None:
        mirror.parent.mkdir(parents=True, exist_ok=True)
        if mirror.exists():
            self._git(mirror, environment, "remote", "set-url", "origin", clone_url)
            # Keep local correction refs while pruning remote branches.
            self._git(
                mirror,
                environment,
                "fetch",
                "--prune",
                "origin",
                "+refs/heads/*:refs/heads/*",
                "+refs/tags/*:refs/tags/*",
                timeout=300,
            )
        else:
            self._git(
                mirror.parent,
                environment,
                "clone",
                "--mirror",
                "--filter=blob:none",
                clone_url,
                str(mirror),
                timeout=600,
            )

    def _fetch_revision(
        self,
        mirror: Path,
        remote_url: str,
        branch: str | None,
        revision: str,
        target_ref: str,
        environment: dict[str, str],
    ) -> None:
        fetch_error = None
        if branch:
            refspec = f"+refs/heads/{branch}:{target_ref}"
            try:
                self._git(
                    mirror, environment, "fetch", remote_url, refspec, timeout=300
                )
            except BitbucketWorkspaceError as error:
                fetch_error = error
        if not branch or fetch_error is not None:
            self._git(mirror, environment, "fetch", remote_url, revision, timeout=300)
        try:
            resolved = self._git(
                mirror,
                environment,
                "rev-parse",
                "--verify",
                f"{revision}^{{commit}}",
            )
        except BitbucketWorkspaceError:
            if not branch or fetch_error is not None:
                raise
            self._git(mirror, environment, "fetch", remote_url, revision, timeout=300)
            resolved = self._git(
                mirror,
                environment,
                "rev-parse",
                "--verify",
                f"{revision}^{{commit}}",
            )
        if resolved != revision:
            raise BitbucketWorkspaceError("Bitbucket returned an unexpected commit")

    def _git(
        self,
        cwd: Path,
        environment: dict[str, str],
        *arguments: str,
        timeout: int = 180,
    ) -> str:
        try:
            result = self._command_runner.run(
                cwd,
                environment,
                *arguments,
                timeout=timeout,
                cancel_event=self.cancel_event,
            )
            if result.returncode:
                raise BitbucketWorkspaceError(
                    f"Git operation failed ({' '.join(arguments[:2])}): "
                    f"{redact_output(result.stderr).strip()}"
                )
        except (OSError, GitCommandTimeout, GitCommandCancelled) as error:
            output = redact_output(str(error))
            raise BitbucketWorkspaceError(
                f"Git operation failed ({' '.join(arguments[:2])}): {output.strip()}"
            ) from error
        return result.stdout.strip()

    def _git_auth_environment(self):
        credentials = GitCredentials(self.credentials.username, self.credentials.token)
        return git_auth_environment(credentials)

    @staticmethod
    def _commit_hash(side: dict, label: str) -> str:
        revision = side.get("latestCommit")
        if not isinstance(revision, str) or not re.fullmatch(
            r"[0-9a-fA-F]{40,64}", revision
        ):
            raise BitbucketWorkspaceError(f"Pull request is missing its {label} commit")
        return revision.lower()

    @staticmethod
    def _branch_name(side: dict) -> str | None:
        value = side.get("displayId") or side.get("id")
        if isinstance(value, str) and value.startswith("refs/heads/"):
            value = value[len("refs/heads/") :]
        return value if isinstance(value, str) and value else None

    def _mirror_path(self, ref: PullRequestRef) -> Path:
        return (
            self.cache_root
            / "cache"
            / self._safe_segment(ref.project_key)
            / f"{self._safe_segment(ref.repository_slug)}.git"
        )

    def _legacy_mirror_path(self, ref: PullRequestRef) -> Path:
        return (
            self.base_cache_root
            / "cache"
            / self._safe_segment(ref.project_key)
            / f"{self._safe_segment(ref.repository_slug)}.git"
        )

    def _adopt_legacy_mirror_for_commit(
        self, context: PullRequestContext, sha: str
    ) -> None:
        """Copy a validated legacy mirror only when it owns a durable commit.

        The legacy mirror is left untouched. This narrow adoption preserves the
        committed-but-not-pushed retry path while newly-created work is scoped.
        """
        mirror = self._mirror_path(context.ref)
        legacy = self._legacy_mirror_path(context.ref)
        if mirror.exists() or not legacy.is_dir() or legacy.is_symlink():
            return
        destination = (context.details.get("toRef") or {}).get("repository") or {}
        expected_origin = self._clone_url(destination)
        with self._git_auth_environment() as environment:
            bare = self._git_probe(
                legacy,
                environment,
                "rev-parse",
                "--is-bare-repository",
            )
            origin = self._git_probe(legacy, environment, "remote", "get-url", "origin")
            commit = self._git_probe(
                legacy,
                environment,
                "cat-file",
                "-e",
                f"{sha}^{{commit}}",
            )
            if (
                bare.returncode
                or bare.stdout.strip() != "true"
                or origin.returncode
                or origin.stdout.strip() != expected_origin
                or commit.returncode
            ):
                return
            mirror.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copytree(legacy, mirror, symlinks=True)
            except FileExistsError:
                return
            except OSError as error:
                raise BitbucketWorkspaceError(
                    "Could not preserve the prepared commit from the legacy mirror"
                ) from error

    def _git_probe(
        self, cwd: Path, environment: dict[str, str], *arguments: str
    ) -> GitCommandResult:
        try:
            return self._command_runner.run(
                cwd,
                environment,
                *arguments,
                timeout=180,
                cancel_event=self.cancel_event,
            )
        except (OSError, GitCommandTimeout, GitCommandCancelled) as error:
            raise BitbucketWorkspaceError(
                f"Git operation failed ({' '.join(arguments[:2])}): "
                f"{redact_output(str(error)).strip()}"
            ) from error

    @staticmethod
    def _clone_url(repository: dict) -> str:
        clone_links = ((repository.get("links") or {}).get("clone")) or []
        for link in clone_links:
            href = link.get("href")
            if isinstance(href, str) and href.startswith("https://"):
                return BitbucketWorkspace._without_url_credentials(href)
        for link in clone_links:
            href = link.get("href")
            if isinstance(href, str) and href.startswith("http://"):
                return BitbucketWorkspace._without_url_credentials(href)
        raise BitbucketWorkspaceError("Pull request has no HTTP Git clone URL")

    @staticmethod
    def _without_url_credentials(url: str) -> str:
        parsed = urlsplit(url)
        hostname = parsed.hostname or ""
        if ":" in hostname and not hostname.startswith("["):
            hostname = f"[{hostname}]"
        if parsed.port:
            hostname = f"{hostname}:{parsed.port}"
        return urlunsplit(
            (parsed.scheme, hostname, parsed.path, parsed.query, parsed.fragment)
        )

    @staticmethod
    def _safe_segment(value: str) -> str:
        cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("._")
        if not cleaned:
            raise BitbucketWorkspaceError("Invalid Bitbucket workspace path segment")
        return cleaned
