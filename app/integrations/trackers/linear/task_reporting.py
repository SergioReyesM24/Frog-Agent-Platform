"""Publish shared task outcomes as Linear issue comments."""

from collections.abc import Mapping
from typing import Any

from app.domain import WorkItem
from app.integrations.trackers.linear.client import LinearClient
from app.integrations.trackers.task_report_formatting import (
    format_bug_completion,
    format_bug_stage,
    format_completion,
    format_failure,
    format_investigation,
    format_missing_evidence,
)


class LinearTaskReporter:
    """TaskReporter-compatible outcome adapter for Linear issues."""

    def __init__(self, client: LinearClient, *, delivery_key: str | None = None) -> None:
        self._client = client
        self._delivery_key = delivery_key

    def for_delivery(self, key: str) -> "LinearTaskReporter":
        return LinearTaskReporter(self._client, delivery_key=key)

    def comment(self, item: WorkItem, body: str) -> None:
        issue_id = (item.source_metadata.get("linear") or {}).get("issue_id")
        if not isinstance(issue_id, str) or not issue_id:
            raise ValueError("Work item is missing its Linear issue UUID")
        if self._delivery_key is None:
            self._client.create_comment(issue_id, body)
        else:
            self._client.ensure_comment(issue_id, body, self._delivery_key)

    def failed(
        self,
        item: WorkItem,
        phase: str,
        code: str,
        details: str,
        *,
        run_id: int | None = None,
    ) -> None:
        self.comment(item, format_failure(item, phase, code, details, run_id=run_id))

    def bug_stage(self, item: WorkItem, status: str, phase: str, details: str) -> None:
        self.comment(item, format_bug_stage(status, phase, details))

    def investigation(self, item: WorkItem, decision: str, details: str) -> None:
        self.comment(item, format_investigation(decision, details))

    def needs_evidence(self, item: WorkItem, missing: tuple[str, ...]) -> None:
        self.comment(item, format_missing_evidence(missing))

    def completed(self, item: WorkItem, report: str, commit: str) -> None:
        self.comment(item, format_completion(report, commit))

    def bug_completed(
        self,
        item: WorkItem,
        investigation: Mapping[str, Any],
        review_summary: str,
        commit: str,
    ) -> None:
        self.comment(item, format_bug_completion(investigation, review_summary, commit))
