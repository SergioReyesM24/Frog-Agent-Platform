"""Work items and agent execution values shared across workflow sources."""

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from threading import Event
from typing import Any

from app.agents.policy import AgentPolicy
from app.evidence.models import EvidenceBundle


class WorkKind(str, Enum):
    BUG = "bug"
    CHANGE = "change"
    CODE_REVIEW = "code_review"
    CODE_FIX = "code_fix"


@dataclass(frozen=True)
class RunIdentity:
    source: str
    connection_id: str
    external_id: str

    def __post_init__(self) -> None:
        for name, value in (
            ("source", self.source),
            ("connection_id", self.connection_id),
            ("external_id", self.external_id),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a nonempty string")


@dataclass
class WorkItem:
    source: str
    external_id: str
    type: str
    state: str
    title: str
    description: str
    repository: str
    branch: str
    workspace: Path
    kind: WorkKind = WorkKind.CHANGE
    connection_id: str = "default"
    base_branch: str | None = None
    source_revision: str | None = None
    source_metadata: dict[str, Any] = field(default_factory=dict)
    id: int | None = None
    evidence: EvidenceBundle | None = None
    comments: tuple[str, ...] = ()

@dataclass
class AgentRequest:
    work_item: WorkItem
    role: str
    prompt: str
    cwd: Path
    policy: AgentPolicy
    on_output: Callable[[str, str], None] | None = None
    cancel_event: Event | None = None
    resume_session_id: str | None = None
    on_activity: Callable[[dict[str, Any]], None] | None = None


@dataclass
class AgentResult:
    success: bool
    exit_code: int | None
    stdout: str
    stderr: str
    raw_output: str
    parsed_output: Any | None = None
    error: str | None = None
    session_id: str | None = None

    # None preserves plain-text backends; an empty response never falls back to logs.
    final_response: str | None = None

    @property
    def response_text(self) -> str:
        return self.stdout if self.final_response is None else self.final_response
