"""Prepare disposable, detached worktrees for GitHub pull-request reviews."""

from __future__ import annotations

import re
import shutil
import subprocess
from contextlib import nullcontext
from pathlib import Path
from urllib.parse import urlsplit

from app.repositories.git.auth import GitCredentialSource, git_auth_environment
from app.repositories.namespace import connection_root
from app.runtime.environment import repository_command_environment
from app.runtime.redaction import redact_output


class GitHubWorkspace:
    def __init__(
        self,
        cache_root: Path,
        clone_url: str,
        owner: str,
        repository: str,
        connection_id: str,
        credentials: GitCredentialSource | None = None,
    ) -> None:
        parsed = urlsplit(clone_url)
        if parsed.scheme not in {"https", "ssh"} or not parsed.netloc:
            raise ValueError("GitHub clone_url must be an HTTPS or SSH URL")
        if (
            parsed.username
            or parsed.password
            or not _valid_path_segment(owner)
            or not _valid_path_segment(repository)
        ):
            raise ValueError("Invalid GitHub repository configuration")
        self.cache_root = connection_root(cache_root, "github_pr", connection_id)
        self.clone_url = clone_url
        self.owner = owner
        self.repository = repository
        self.credentials = credentials
        self.mirror = self.cache_root / "mirrors" / owner / f"{repository}.git"
        self.worktree_root = self.cache_root / "worktrees" / owner / repository

    def prepare(self, number: str, base_sha: str, head_sha: str) -> Path:
        if not number.isdecimal() or int(number) < 1:
            raise ValueError("GitHub pull request number must be positive")
        for value in (base_sha, head_sha):
            if len(value) != 40 or any(
                char not in "0123456789abcdef" for char in value
            ):
                raise ValueError("GitHub pull request revisions must be SHA-1 hashes")
        self.cache_root.mkdir(parents=True, exist_ok=True)
        if not self.mirror.exists():
            self.mirror.parent.mkdir(parents=True, exist_ok=True)
            self._git(
                self.mirror.parent,
                "clone",
                "--mirror",
                self.clone_url,
                str(self.mirror),
            )
        else:
            origin = self._git(self.mirror, "remote", "get-url", "origin").strip()
            if origin != self.clone_url:
                raise RuntimeError("GitHub mirror origin does not match configuration")
            self._git(self.mirror, "fetch", "origin", "--prune")
        self._git(
            self.mirror,
            "fetch",
            "origin",
            f"+refs/pull/{number}/head:refs/codex/pull-requests/{number}/head",
        )
        workspace = self.worktree_root / number
        self.remove(number)
        workspace.parent.mkdir(parents=True, exist_ok=True)
        self._git(self.mirror, "worktree", "add", "--detach", str(workspace), head_sha)
        return workspace

    def remove(self, number: str) -> None:
        workspace = self.worktree_root / number
        resolved = workspace.resolve()
        if resolved != self.cache_root and self.cache_root not in resolved.parents:
            raise RuntimeError("Refusing to remove a GitHub worktree outside its cache")
        if self.mirror.exists() and workspace.exists():
            self._git(
                self.mirror,
                "worktree",
                "remove",
                "--force",
                str(workspace),
                check=False,
            )
            self._git(self.mirror, "worktree", "prune", check=False)
        if workspace.exists():
            if workspace.is_symlink():
                raise RuntimeError("Refusing to remove a symbolic-link worktree")
            shutil.rmtree(workspace)

    def _git(self, cwd: Path, *arguments: str, check: bool = True) -> str:
        auth = (
            git_auth_environment(self.credentials)
            if self.credentials is not None
            else nullcontext(repository_command_environment())
        )
        with auth as environment:
            environment = dict(environment)
            environment["GIT_TERMINAL_PROMPT"] = "0"
            result = subprocess.run(
                ["git", *arguments],
                cwd=cwd,
                env=environment,
                capture_output=True,
                text=True,
                timeout=180,
                check=False,
            )
        if check and result.returncode:
            detail = "\n".join(
                value.strip()
                for value in (result.stdout, result.stderr)
                if value.strip()
            )
            raise RuntimeError(
                redact_output(
                    f"GitHub worktree git {' '.join(arguments)} failed: {detail}",
                    self.clone_url,
                )
            )
        return result.stdout


def _valid_path_segment(value: str) -> bool:
    return (
        value not in {".", ".."} and re.fullmatch(r"[A-Za-z0-9_.-]+", value) is not None
    )
