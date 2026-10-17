"""Translate task outcomes into Jira comments and completion reports."""

from collections.abc import Mapping
from typing import Any

from app.domain import WorkItem
from app.integrations.trackers.jira.client import JiraClient
from app.integrations.trackers.task_report_formatting import (
    format_bug_completion,
    format_bug_stage,
    format_completion,
    format_failure,
    format_investigation,
    format_missing_evidence,
)


class JiraTaskReporter:
    def __init__(self, client: JiraClient, *, delivery_key: str | None = None) -> None:
        self._client = client
        self._delivery_key = delivery_key

    def for_delivery(self, key: str) -> "JiraTaskReporter":
        return JiraTaskReporter(self._client, delivery_key=key)

    def comment(self, item: WorkItem, body: str) -> None:
        if self._delivery_key is None:
            self._client.comment_on_issue(item.external_id, body)
        else:
            self._client.ensure_comment(item.external_id, body, self._delivery_key)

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

    def bug_stage(
        self, item: WorkItem, status: str, phase: str, details: str
    ) -> None:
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
