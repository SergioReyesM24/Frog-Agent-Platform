"""Connection-scoped local Git storage for provider-backed work items."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from app.domain import RunIdentity
from app.repositories.git.workspace import GitWorkspace


def connection_namespace(source: str, connection_id: str) -> str:
    """Return a filesystem- and branch-safe namespace for a provider connection."""
    if not source or not connection_id:
        raise ValueError("source and connection_id must be nonempty")
    encoded = json.dumps(
        [source, connection_id], ensure_ascii=True, separators=(",", ":")
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:24]


def connection_root(root: Path, source: str, connection_id: str) -> Path:
    return (
        root.expanduser().resolve()
        / ".connections"
        / connection_namespace(source, connection_id)
    )


def scope_git_workspace(
    git: GitWorkspace,
    identity: RunIdentity,
    *,
    default_branch_family: str = "agent",
) -> GitWorkspace:
    """Clone a repository per provider connection and isolate its worktree root.

    Git branches are repository-scoped by Git itself, so isolating only the
    worktree directory would still let two provider connections contend for the
    same local branch ref. The original repository remains untouched and is the
    clone source when no explicit upstream URL was configured.
    """
    root = connection_root(git.workspace_root, identity.source, identity.connection_id)
    repository_key = hashlib.sha256(
        str(git.repo.resolve()).encode("utf-8")
    ).hexdigest()[:16]
    repository = root / "repos" / repository_key
    return GitWorkspace(
        repository,
        git.base_branch,
        root / "worktrees",
        git.url or str(git.repo),
        git.git_credentials,
        commit_message_policy=git.commit_message_policy,
        cancel_event=git.cancel_event,
        command_timeout=git.command_timeout,
        default_branch_prefix=scoped_default_branch_prefix(
            identity, default_branch_family
        ),
        ticket_env_source=git.ticket_env_source,
    )


def scoped_default_branch_prefix(identity: RunIdentity, family: str) -> str:
    """Return the GitWorkspace prefix used for a generated connection branch."""
    if not family or "/" in family:
        raise ValueError("default branch family must be one branch segment")
    namespace = connection_namespace(identity.source, identity.connection_id)
    return f"{family}/{namespace}"
