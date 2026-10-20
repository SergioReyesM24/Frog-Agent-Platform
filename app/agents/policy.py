"""Resolved agent execution policy, independent of the work-item provider."""

from dataclasses import dataclass
from enum import Enum
from pathlib import Path

# Task conversations continue the implementer's session; other workflow roles
# keep their existing invocation/session policies.
CONVERSATION_AGENT_ROLE = "implementer"


class AgentAccess(str, Enum):
    READ_ONLY = "read_only"
    WORKSPACE_WRITE = "workspace_write"


class SessionPersistence(str, Enum):
    TRANSIENT = "transient"
    RESUMABLE = "resumable"


class SubmissionMode(str, Enum):
    REVIEW = "review"
    BUG_REVIEW = "bug_review"
    ISSUE_COMMENT = "issue_comment"
    INVESTIGATION = "investigation"
    PR_FIX = "pr_fix"


@dataclass(frozen=True)
class SubmissionContract:
    mode: SubmissionMode
    required: bool


@dataclass(frozen=True)
class AgentPolicy:
    """All provider decisions needed to run and record one agent invocation."""

    access: AgentAccess = AgentAccess.WORKSPACE_WRITE
    session: SessionPersistence = SessionPersistence.TRANSIENT
    submission: SubmissionContract | None = None
    log_stem: Path | None = None
    allow_repository_checks: bool = False

