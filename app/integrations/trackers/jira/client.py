"""Jira API operations used by the issue workflow and poller."""

import math
import os
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

import httpx

from app.integrations.trackers.lifecycle import (
    CANCELLED_LABEL,
    DEFAULT_READY_LABEL,
    DONE_LABEL,
    FAILED_LABEL,
    PROCESSING_LABEL,
)

NEEDS_EVIDENCE_LABEL = "agent-needs-evidence"
RED_CONFIRMED_LABEL = "agent-red-confirmed"
JIRA_AUTOMATION_COMMENT_MARKER = "<!-- agent-jira:v1 -->"
_LEGACY_COMMENT_MARKER = "<!-- codex-jira:v1 -->"
_COMMENT_PAGE_SIZE = 100
_STATUS_LABELS = frozenset(
    {
        PROCESSING_LABEL,
        DONE_LABEL,
        FAILED_LABEL,
        CANCELLED_LABEL,
        NEEDS_EVIDENCE_LABEL,
        RED_CONFIRMED_LABEL,
        "codex-processing",
        "codex-done",
        "codex-failed",
        "codex-cancelled",
        "codex-needs-evidence",
        "codex-red-confirmed",
    }
)


@dataclass(frozen=True)
class JiraIssue:
    key: str
    summary: str
    description: str
    issue_type: str
    components: tuple[str, ...]
    comments: tuple[str, ...] = ()


@dataclass(frozen=True)
class JiraClient:
    """Make Jira requests with credentials kept inside the client."""

    base_url: str
    token: str = field(repr=False)
    timeout_seconds: float = 15

    def __post_init__(self) -> None:
        parsed = urlsplit(self.base_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or self.base_url != self.base_url.strip()
        ):
            raise ValueError("JIRA_URL must be an HTTP(S) URL")
        if not self.token:
            raise ValueError("JIRA_TOKEN must not be empty")

    @property
    def connection_id(self) -> str:
        """Return a stable, credential-free identity for this Jira endpoint."""
        return jira_connection_id(self.base_url)

    @classmethod
    def from_environment(cls) -> "JiraClient":
        base_url = os.environ.get("JIRA_URL")
        token = os.environ.get("JIRA_TOKEN")
        if not base_url or not token:
            raise ValueError("Set JIRA_URL and JIRA_TOKEN in the environment")
        return cls(base_url, token)

    def _request(
        self, path: str, method: str = "GET", payload: dict[str, Any] | None = None
    ) -> Any:
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json",
        }
        if payload is not None:
            headers["Content-Type"] = "application/json; charset=utf-8"
        try:
            with httpx.Client(timeout=self.timeout_seconds) as client:
                response = client.request(
                    method,
                    f"{self.base_url.rstrip('/')}/rest/api/2/{path}",
                    headers=headers,
                    json=payload,
                )
                response.raise_for_status()
                return response.json() if response.content else None
        except httpx.HTTPError as error:
            raise RuntimeError(f"Jira API request failed: {error}") from error

    async def _arequest(
        self,
        client: httpx.AsyncClient,
        path: str,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
    ) -> Any:
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json",
        }
        if payload is not None:
            headers["Content-Type"] = "application/json; charset=utf-8"
        try:
            response = await client.request(
                method,
                f"{self.base_url.rstrip('/')}/rest/api/2/{path}",
                headers=headers,
                json=payload,
            )
            response.raise_for_status()
            return response.json() if response.content else None
        except httpx.HTTPError as error:
            raise RuntimeError(f"Jira API request failed: {error}") from error

    def fetch_issue(self, issue_key: str) -> JiraIssue:
        issue = self._request(
            f"issue/{quote(issue_key, safe='')}?fields=summary,description,issuetype,components"
        )
        if issue["key"] != issue_key:
            raise ValueError("Jira returned an unexpected issue")
        summary = issue["fields"]["summary"]
        description = issue["fields"].get("description") or ""
        issue_type = issue["fields"].get("issuetype") or {}
        components = issue["fields"].get("components") or []
        if not isinstance(issue_type, dict):
            raise TypeError("Jira returned an invalid issue type")
        if not isinstance(components, list):
            raise TypeError("Jira returned invalid components")
        type_name = issue_type.get("name", "issue")
        if (
            not isinstance(summary, str)
            or not summary.strip()
            or not isinstance(description, str)
            or not isinstance(type_name, str)
            or not type_name.strip()
        ):
            raise ValueError(
                "Jira returned an invalid summary, description or issue type"
            )
        component_names = []
        for component in components:
            if not isinstance(component, dict):
                raise TypeError("Jira returned an invalid component")
            name = component.get("name")
            if not isinstance(name, str) or not name.strip():
                raise TypeError("Jira returned a component without a valid name")
            component_names.append(name)
        comments = self._fetch_issue_comments(issue_key)
        return JiraIssue(
            issue_key,
            summary,
            description,
            type_name,
            tuple(component_names),
            comments,
        )

    def _fetch_issue_comments(self, issue_key: str) -> tuple[str, ...]:
        comments: list[str] = []
        start_at = 0
        path = f"issue/{quote(issue_key, safe='')}/comment"
        while True:
            page = self._request(
                f"{path}?startAt={start_at}&maxResults={_COMMENT_PAGE_SIZE}"
                "&orderBy=created"
            )
            if not isinstance(page, dict):
                raise TypeError("Jira returned invalid issue comments")
            values = page.get("comments")
            if not isinstance(values, list):
                raise TypeError("Jira returned invalid issue comments")
            for value in values:
                if not isinstance(value, dict) or not isinstance(
                    value.get("body"), str
                ):
                    raise TypeError("Jira returned an invalid issue comment")
                body = value["body"]
                if not body.startswith(
                    (JIRA_AUTOMATION_COMMENT_MARKER, _LEGACY_COMMENT_MARKER)
                ):
                    comments.append(body)

            total = page.get("total")
            if isinstance(total, int) and not isinstance(total, bool):
                if start_at + len(values) >= total:
                    return tuple(comments)
            elif len(values) < _COMMENT_PAGE_SIZE:
                return tuple(comments)
            if not values:
                return tuple(comments)
            start_at += len(values)

    def ensure_comment(self, issue_key: str, body: str, delivery_key: str) -> None:
        from app.runtime.reporting import delivery_marker

        marker = delivery_marker(delivery_key)
        start = 0
        while True:
            page = self._request(f"issue/{quote(issue_key, safe='')}/comment?startAt={start}&maxResults=100")
            comments = page.get("comments", [])
            if any(marker in str(comment.get("body", "")) for comment in comments):
                return
            start += len(comments)
            if not comments or start >= page.get("total", start):
                break
        self.comment_on_issue(issue_key, body + "\n" + marker)

    def comment_on_issue(self, issue_key: str, comment: str) -> None:
        body = (
            comment
            if comment.startswith(
                (JIRA_AUTOMATION_COMMENT_MARKER, _LEGACY_COMMENT_MARKER)
            )
            else f"{JIRA_AUTOMATION_COMMENT_MARKER}\n{comment}"
        )
        self._request(
            f"issue/{quote(issue_key, safe='')}/comment", "POST", {"body": body}
        )

    async def ready_issues_async(
        self, jql: str, ready_label: str = DEFAULT_READY_LABEL
    ) -> list[str]:
        found: list[str] = []
        start_at = 0
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            while True:
                query = urlencode(
                    {
                        "jql": f'({jql}) AND labels = "{ready_label}"',
                        "fields": "labels",
                        "startAt": start_at,
                        "maxResults": 50,
                    }
                )
                page = await self._arequest(client, f"search?{query}")
                issues = page["issues"]
                found.extend(issue["key"] for issue in issues)
                start_at += len(issues)
                if not issues or start_at >= page["total"]:
                    return found

    async def change_issue_label_async(
        self, issue_key: str, expected: str, new_label: str
    ) -> bool:
        path = f"issue/{quote(issue_key, safe='')}"
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            labels = (await self._arequest(client, f"{path}?fields=labels"))["fields"][
                "labels"
            ]
            if expected not in labels or any(
                label in labels for label in _STATUS_LABELS if label != expected
            ):
                return False
            await self._arequest(
                client,
                path,
                "PUT",
                {"update": {"labels": [{"remove": expected}, {"add": new_label}]}},
            )
            return True


def validate_poll_config(config: dict[str, Any]) -> tuple[float, str, str]:
    jira = config.get("jira")
    if jira is None:
        raise ValueError("Set jira.jql and jira.poll_interval_seconds in config.json")
    if not isinstance(jira, dict):
        raise TypeError("jira must be an object in config.json")
    interval = jira.get("poll_interval_seconds", 30)
    jql = jira.get("jql")
    mode = jira.get("jql_mode", "custom")
    if mode not in {"custom", "projects"}:
        raise ValueError("jira.jql_mode must be custom or projects")
    if mode == "projects":
        from app.integrations.trackers.jira.projects import project_jql

        projects = config.get("jira_projects")
        if not isinstance(projects, dict):
            raise TypeError("jira_projects must be a mapping")
        jql = project_jql(projects)
    ready_label = jira.get("ready_label", DEFAULT_READY_LABEL)
    if (
        isinstance(interval, bool)
        or not isinstance(interval, (int, float))
        or not math.isfinite(interval)
        or interval <= 0
    ):
        raise ValueError("jira.poll_interval_seconds must be positive")
    if not isinstance(jql, str) or not jql.strip():
        raise ValueError("jira.jql must scope the Jira search")
    if not isinstance(ready_label, str):
        raise TypeError("jira.ready_label must be a label")
    if (
        not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", ready_label)
        or ready_label in _STATUS_LABELS
    ):
        raise ValueError(
            "jira.ready_label must be a valid label distinct from status labels"
        )
    return float(interval), jql, ready_label


def jira_connection_id(base_url: str) -> str:
    """Canonicalize a validated Jira base URL into its connection scope."""
    parsed = urlsplit(base_url.strip())
    scheme = parsed.scheme.lower()
    hostname = parsed.hostname
    if hostname is None:
        raise ValueError("JIRA_URL must be an HTTP(S) URL")
    try:
        host = hostname.encode("idna").decode("ascii").lower()
        port = parsed.port
    except (UnicodeError, ValueError) as error:
        raise ValueError("JIRA_URL must be an HTTP(S) URL") from error
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    if port is not None and port != (443 if scheme == "https" else 80):
        host = f"{host}:{port}"
    path = parsed.path.rstrip("/")
    return f"{scheme}://{host}{path}"
