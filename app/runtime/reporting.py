"""Semantic reporting requests; tracker clients belong to the control plane."""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from app.domain import WorkItem
from app.runtime.events import RunnerEventEmitter

if TYPE_CHECKING:
    from app.workflows.tasks import TaskReporter


def delivery_marker(key: str) -> str:
    return "<!-- frog-report:" + hashlib.sha256(key.encode()).hexdigest() + " -->"


def reporter_for_delivery(reporter: TaskReporter, key: str) -> TaskReporter:
    """Bind a stable delivery identity when the source supports reconciliation."""
    bind = getattr(type(reporter), "for_delivery", None)
    return bind(reporter, key) if callable(bind) else reporter


class _Report(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class CommentReport(_Report):
    operation: Literal["comment"] = "comment"
    body: str


class FailureReport(_Report):
    operation: Literal["failed"] = "failed"
    phase: str
    code: str
    details: str
    run_id: int | None = None


class BugStageReport(_Report):
    operation: Literal["bug_stage"] = "bug_stage"
    status: str
    phase: str
    details: str


class InvestigationReport(_Report):
    operation: Literal["investigation"] = "investigation"
    decision: str
    details: str


class EvidenceReport(_Report):
    operation: Literal["needs_evidence"] = "needs_evidence"
    missing: list[str]


class CompletionReport(_Report):
    operation: Literal["completed"] = "completed"
    report: str
    commit: str


class BugCompletionReport(_Report):
    operation: Literal["bug_completed"] = "bug_completed"
    investigation: dict[str, Any]
    review_summary: str
    commit: str


TaskReport = Annotated[
        CommentReport | FailureReport | BugStageReport | InvestigationReport
        | EvidenceReport | CompletionReport | BugCompletionReport,
        Field(discriminator="operation"),
    ]
task_report: TypeAdapter[TaskReport] = TypeAdapter(TaskReport)


class EventTaskReporter:
    """Emit outcomes without knowing tracker endpoints or credentials."""

    def __init__(self, emitter: RunnerEventEmitter) -> None:
        self._emitter = emitter

    def _emit(self, report: _Report) -> None:
        self._emitter.emit("task_report", report.model_dump(mode="json"))

    def comment(self, item: WorkItem, body: str) -> None:
        self._emit(CommentReport(body=body))

    def failed(self, item: WorkItem, phase: str, code: str, details: str,
               *, run_id: int | None = None) -> None:
        self._emit(FailureReport(phase=phase, code=code, details=details, run_id=run_id))

    def bug_stage(self, item: WorkItem, status: str, phase: str, details: str) -> None:
        self._emit(BugStageReport(status=status, phase=phase, details=details))

    def investigation(self, item: WorkItem, decision: str, details: str) -> None:
        self._emit(InvestigationReport(decision=decision, details=details))

    def needs_evidence(self, item: WorkItem, missing: tuple[str, ...]) -> None:
        self._emit(EvidenceReport(missing=list(missing)))

    def completed(self, item: WorkItem, report: str, commit: str) -> None:
        self._emit(CompletionReport(report=report, commit=commit))

    def bug_completed(self, item: WorkItem, investigation: Mapping[str, Any],
                      review_summary: str, commit: str) -> None:
        self._emit(BugCompletionReport(
            investigation=dict(investigation), review_summary=review_summary, commit=commit
        ))


def publish_task_report(reporter: TaskReporter, item: WorkItem,
                        payload: Mapping[str, Any]) -> bool:
    """Publish a validated request against the host-owned work item identity.

    Return whether a failure was reported, independently of registry messages.
    """
    report = task_report.validate_python(dict(payload))
    if isinstance(report, CommentReport):
        reporter.comment(item, report.body)
    elif isinstance(report, FailureReport):
        reporter.failed(item, report.phase, report.code, report.details, run_id=report.run_id)
    elif isinstance(report, BugStageReport):
        reporter.bug_stage(item, report.status, report.phase, report.details)
    elif isinstance(report, InvestigationReport):
        reporter.investigation(item, report.decision, report.details)
    elif isinstance(report, EvidenceReport):
        reporter.needs_evidence(item, tuple(report.missing))
    elif isinstance(report, CompletionReport):
        reporter.completed(item, report.report, report.commit)
    else:
        reporter.bug_completed(item, report.investigation, report.review_summary, report.commit)
    return isinstance(report, FailureReport)
