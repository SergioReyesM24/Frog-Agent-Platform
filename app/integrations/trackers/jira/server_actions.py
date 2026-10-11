"""Jira-owned display and resume-submission API capabilities."""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

from fastapi import APIRouter, Header, HTTPException

from app.agents.submission import BugFollowUpFinding, IssueCommentSubmission


def _safe_issue_url(base_url: str | None, issue_key: str) -> str | None:
    if not isinstance(base_url, str) or not base_url.strip() or not issue_key:
        return None
    try:
        parsed = urlsplit(base_url.strip())
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
        ):
            return None
    except ValueError:
        return None
    path = f"{parsed.path.rstrip('/')}/browse/{quote(issue_key, safe='')}"
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


class JiraRunPresenter:
    def __init__(self, base_url: str | None = None) -> None:
        self._base_url = (
            base_url if base_url is not None else os.environ.get("JIRA_URL")
        )

    def present(self, run: Mapping[str, Any]) -> Mapping[str, Any]:
        key = run.get("external_id", run.get("issue_key"))
        url = _safe_issue_url(self._base_url, key) if isinstance(key, str) else None
        return (
            {
                "jira_issue_url": url,
                "external_url": url,
                "external_link_label": "Ver ticket en Jira",
            }
            if url
            else {}
        )

    def present_stored_run(
        self, snapshot: Mapping[str, Any], run: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        """Keep Jira's historical bug-gate timeline in this provider adapter."""
        history_gate = snapshot.get("gate_status") in {
            "REVIEWER_MODIFIED_FILES",
            "NEEDS_CHANGES",
            "REVIEW_FAILED",
            "REVIEW_APPROVED",
            "COMMIT_SUCCESS",
            "PUSH_SUCCESS",
            "BUG_COMPLETED",
        }
        if not history_gate:
            pass
        events = []
        for event in snapshot.get("events", []):
            payload = event.get("payload")
            status = payload.get("status") if isinstance(payload, dict) else None
            belongs_to_run = isinstance(payload, dict) and payload.get(
                "run_id"
            ) == snapshot.get("id")
            if (
                event.get("type") == "bug_stage"
                and isinstance(status, str)
                and (belongs_to_run or history_gate)
            ):
                events.append(
                    {"timestamp": event["created_at"], "message": f"Bug gate: {status}"}
                )
        return {"events": events} if events else {}


class JiraResumeRouter:
    """Builds Jira MCP endpoints around a scoped retention capability."""

    def __init__(self, retention: Any) -> None:
        self._retention = retention

    def router(self) -> APIRouter:
        router = APIRouter()

        @router.post("/api/resume-mcp/jira-comment")
        def publish_comment(
            submission: IssueCommentSubmission,
            authorization: str | None = Header(default=None),
        ) -> dict[str, str]:
            capability = _bearer_token(authorization, "Invalid Jira MCP capability")
            try:
                self._retention.publish_jira_comment(capability, submission.body)
            except RuntimeError as error:
                _raise_provider_error(error, "Could not publish the Jira comment")
            return {"status": "PUBLISHED"}

        @router.post("/api/resume-mcp/bug-follow-up", status_code=202)
        def submit_bug_followup(
            finding: BugFollowUpFinding,
            authorization: str | None = Header(default=None),
        ) -> dict[str, Any]:
            capability = _bearer_token(authorization, "Invalid Jira capability")
            try:
                queued = self._retention.submit_bug_followup(
                    capability, finding.model_dump(mode="json")
                )
            except (RuntimeError, ValueError, LookupError) as error:
                _raise_provider_error(error, "Could not queue the Jira follow-up")
            return {
                "followup_id": queued["id"],
                "issue_key": queued["issue_key"],
                "status": queued["status"],
            }

        return router


def _bearer_token(header: str | None, message: str) -> str:
    scheme, separator, token = (header or "").partition(" ")
    if not separator or scheme.lower() != "bearer" or not token:
        raise HTTPException(status_code=401, detail=message)
    return token


def _raise_provider_error(error: Exception, fallback: str) -> None:
    status_code = getattr(error, "status_code", None)
    if isinstance(status_code, int):
        raise HTTPException(status_code=status_code, detail=str(error)) from error
    if isinstance(error, RuntimeError):
        raise HTTPException(status_code=502, detail=fallback) from error
    raise error
