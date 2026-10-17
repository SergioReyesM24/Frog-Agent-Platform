"""HTTPX client for the Linear GraphQL API."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Self
from urllib.parse import urlsplit

import httpx

from app.runtime.redaction import redactions

LINEAR_API_URL = "https://api.linear.app/graphql"
_ISSUE_QUERY = """
query AgentIssue($id: String!, $cursor: String) {
  issue(id: $id) {
    id identifier title description url
    team { id name key }
    project { id name }
    state { id name type }
    labels { nodes { id name } }
    comments(first: 100, after: $cursor) {
      nodes { id body createdAt user { name } }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""
_CREATE_COMMENT = """
mutation AgentCommentCreate($input: CommentCreateInput!) {
  commentCreate(input: $input) {
    success
    comment { id body }
  }
}
"""
_READY_ISSUES_QUERY = """
query AgentReadyIssues($filter: IssueFilter!, $after: String) {
  issues(first: 100, after: $after, filter: $filter) {
    nodes { id }
    pageInfo { hasNextPage endCursor }
  }
}
"""
_ISSUE_LABELS_QUERY = """
query AgentIssueLabels($id: String!) {
  issue(id: $id) {
    id
    labels { nodes { id name } }
  }
}
"""
_FIND_LABEL_QUERY = """
query AgentFindLabel($name: String!) {
  issueLabels(filter: { name: { eq: $name } }) {
    nodes { id name team { id } }
  }
}
"""
_CREATE_LABEL = """
mutation AgentCreateLabel($input: IssueLabelCreateInput!) {
  issueLabelCreate(input: $input) {
    success
    issueLabel { id name }
  }
}
"""
_UPDATE_ISSUE_LABELS = """
mutation AgentUpdateIssueLabels($id: String!, $input: IssueUpdateInput!) {
  issueUpdate(id: $id, input: $input) {
    success
    issue { id }
  }
}
"""


class LinearApiError(RuntimeError):
    """A sanitized failure returned by or while calling Linear."""


@dataclass(frozen=True)
class LinearComment:
    id: str
    body: str
    author: str = ""
    created_at: str | None = None


@dataclass(frozen=True)
class LinearIssue:
    id: str
    identifier: str
    title: str
    description: str
    url: str
    team_id: str
    team_name: str
    team_key: str
    project_id: str | None
    project_name: str | None
    state_id: str | None
    state_name: str
    state_type: str | None
    labels: tuple[str, ...]
    comments: tuple[LinearComment, ...] = ()


@dataclass
class LinearClient:
    """Explicitly configured Linear connection; never loads credentials itself.

    `connection_id` is a stable workspace alias supplied by configuration.
    Linear's GraphQL endpoint is global, so the endpoint alone cannot scope
    issue identifiers across workspaces.
    """

    token: str = field(repr=False)
    connection_id: str
    auth_scheme: Literal["api_key", "bearer"] = "api_key"
    endpoint: str = LINEAR_API_URL
    timeout_seconds: float = 20
    transport: httpx.BaseTransport | None = field(default=None, repr=False)
    _http: httpx.Client = field(init=False, repr=False)

    def __post_init__(self) -> None:
        parsed = urlsplit(self.endpoint)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or parsed.username
            or parsed.password
        ):
            raise ValueError(
                "Linear endpoint must be an HTTP(S) URL without embedded credentials"
            )
        if not isinstance(self.connection_id, str) or not self.connection_id.strip():
            raise ValueError(
                "Linear connection_id must be an explicit nonempty workspace scope"
            )
        if not self.token:
            raise ValueError("Linear token must not be empty")
        if self.auth_scheme not in {"api_key", "bearer"}:
            raise ValueError("Linear auth_scheme must be api_key or bearer")
        authorization = (
            f"Bearer {self.token}" if self.auth_scheme == "bearer" else self.token
        )
        self._http = httpx.Client(
            timeout=self.timeout_seconds,
            transport=self.transport,
            headers={
                "Authorization": authorization,
                "Content-Type": "application/json",
            },
        )
        redactions.register_secret(self.token, purpose="Linear API credentials")

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def fetch_issue(self, issue_id: str) -> LinearIssue:
        if not isinstance(issue_id, str) or not issue_id.strip():
            raise ValueError("Linear issue ID must be a nonempty string")
        cursor: str | None = None
        issue: dict[str, Any] | None = None
        comments: list[LinearComment] = []
        seen_cursors: set[str] = set()
        while True:
            data = self._graphql(_ISSUE_QUERY, {"id": issue_id, "cursor": cursor})
            current = data.get("issue")
            if not isinstance(current, dict):
                raise LinearApiError("Linear issue was not found or is not accessible")
            if issue is None:
                issue = current
            elif str(current.get("id") or "") != str(issue.get("id") or ""):
                raise LinearApiError(
                    "Linear returned different issues while paging comments"
                )
            connection = current.get("comments") or {}
            nodes = connection.get("nodes") or []
            if not isinstance(nodes, list):
                raise LinearApiError("Linear returned invalid issue comments")
            comments.extend(_parse_comment(row) for row in nodes)
            page = connection.get("pageInfo") or {}
            if page.get("hasNextPage") is not True:
                break
            next_cursor = page.get("endCursor")
            if (
                not isinstance(next_cursor, str)
                or not next_cursor
                or next_cursor in seen_cursors
            ):
                raise LinearApiError("Linear returned invalid comment pagination")
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        assert issue is not None
        return _parse_issue(issue, tuple(comments))

    def ready_issue_ids(
        self, team_id: str, label: str, project_id: str | None = None
    ) -> list[str]:
        if not team_id.strip() or not label.strip():
            raise ValueError("Linear polling requires a team ID and ready label")
        filter_: dict[str, Any] = {
            "team": {"id": {"eq": team_id}},
            "labels": {"name": {"eq": label}},
        }
        if project_id:
            filter_["project"] = {"id": {"eq": project_id}}
        cursor: str | None = None
        seen: set[str] = set()
        issue_ids: list[str] = []
        while True:
            data = self._graphql(
                _READY_ISSUES_QUERY, {"filter": filter_, "after": cursor}
            )
            connection = data.get("issues")
            if not isinstance(connection, dict):
                raise LinearApiError("Linear returned an invalid issue connection")
            nodes = connection.get("nodes")
            page = connection.get("pageInfo") or {}
            if not isinstance(nodes, list) or not isinstance(page, dict):
                raise LinearApiError("Linear returned an invalid issue page")
            for node in nodes:
                issue_id = node.get("id") if isinstance(node, dict) else None
                if not isinstance(issue_id, str) or not issue_id:
                    raise LinearApiError("Linear returned an issue without an ID")
                issue_ids.append(issue_id)
            if page.get("hasNextPage") is not True:
                return issue_ids
            next_cursor = page.get("endCursor")
            if (
                not isinstance(next_cursor, str)
                or not next_cursor
                or next_cursor in seen
            ):
                raise LinearApiError("Linear returned invalid issue pagination")
            seen.add(next_cursor)
            cursor = next_cursor

    def change_issue_label(
        self, issue_id: str, team_id: str, expected: str, replacement: str
    ) -> bool:
        """Atomically replace an issue label, preserving every other label."""
        if not issue_id or not team_id or not expected or not replacement:
            raise ValueError("Linear label transitions require issue, team and labels")
        if expected == replacement:
            raise ValueError("Linear label transition labels must be different")

        issue_data = self._graphql(_ISSUE_LABELS_QUERY, {"id": issue_id})
        issue = issue_data.get("issue")
        if not isinstance(issue, dict):
            raise LinearApiError("Linear issue was not found for label transition")
        labels = (issue.get("labels") or {}).get("nodes") or []
        current = next(
            (
                row
                for row in labels
                if isinstance(row, dict) and row.get("name") == expected
            ),
            None,
        )
        if current is None:
            return False
        current_id = current.get("id")
        if not isinstance(current_id, str) or not current_id:
            raise LinearApiError("Linear issue returned a label without an ID")

        replacement_id = self._label_id(team_id, replacement)
        result = self._graphql(
            _UPDATE_ISSUE_LABELS,
            {
                "id": issue_id,
                "input": {
                    "addedLabelIds": [replacement_id],
                    "removedLabelIds": [current_id],
                },
            },
        ).get("issueUpdate")
        if not isinstance(result, dict) or result.get("success") is not True:
            raise LinearApiError("Linear did not update the issue labels")
        return True

    def _label_id(self, team_id: str, name: str) -> str:
        data = self._graphql(_FIND_LABEL_QUERY, {"name": name})
        connection = data.get("issueLabels") or {}
        rows = connection.get("nodes") or []
        matching = [
            row
            for row in rows
            if isinstance(row, dict) and row.get("name") == name
        ]
        label = next(
            (
                row
                for row in matching
                if isinstance(row.get("team"), dict)
                and row["team"].get("id") == team_id
            ),
            None,
        ) or next((row for row in matching if row.get("team") is None), None)
        if label is not None:
            label_id = label.get("id")
            if isinstance(label_id, str) and label_id:
                return label_id

        created = self._graphql(
            _CREATE_LABEL,
            {"input": {"name": name, "teamId": team_id}},
        ).get("issueLabelCreate")
        if not isinstance(created, dict) or created.get("success") is not True:
            raise LinearApiError(f"Linear did not create the '{name}' issue label")
        issue_label = created.get("issueLabel")
        label_id = issue_label.get("id") if isinstance(issue_label, dict) else None
        if not isinstance(label_id, str) or not label_id:
            raise LinearApiError(
                "Linear created an issue label without returning its ID"
            )
        return label_id

    def ensure_comment(self, issue_id: str, body: str, delivery_key: str) -> None:
        from app.runtime.reporting import delivery_marker

        marker = delivery_marker(delivery_key)
        cursor = None
        seen = set()
        while True:
            data = self._graphql("""query FrogReportComments($id: String!, $cursor: String) {
                issue(id: $id) { comments(first: 100, after: $cursor) {
                    nodes { id body } pageInfo { hasNextPage endCursor }
                } }
            }""", {"id": issue_id, "cursor": cursor})
            comments = data["issue"]["comments"]
            if any(marker in row.get("body", "") for row in comments["nodes"]):
                return
            page = comments["pageInfo"]
            if not page["hasNextPage"]:
                break
            cursor = page["endCursor"]
            if not cursor or cursor in seen:
                raise LinearApiError("Invalid comment pagination during report recovery")
            seen.add(cursor)
        self.create_comment(issue_id, body + "\n" + marker)

    def create_comment(self, issue_id: str, body: str) -> LinearComment:
        if not issue_id or not isinstance(issue_id, str):
            raise ValueError("Linear issue UUID must be a nonempty string")
        if not isinstance(body, str) or not body.strip():
            raise ValueError("Linear comment body must be nonempty")
        data = self._graphql(
            _CREATE_COMMENT,
            {"input": {"issueId": issue_id, "body": body}},
        )
        result = data.get("commentCreate")
        if not isinstance(result, dict) or result.get("success") is not True:
            raise LinearApiError("Linear did not create the issue comment")
        comment = result.get("comment")
        if not isinstance(comment, dict):
            raise LinearApiError("Linear created a comment without returning it")
        return _parse_comment(comment)

    def _graphql(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        try:
            response = self._http.post(
                self.endpoint,
                json={"query": query, "variables": variables},
            )
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as error:
            raise LinearApiError("Linear GraphQL request failed") from error
        if not isinstance(payload, dict):
            raise LinearApiError("Linear returned an invalid GraphQL response")
        errors = payload.get("errors")
        if errors:
            messages = [
                row["message"]
                for row in errors
                if isinstance(row, dict) and isinstance(row.get("message"), str)
            ]
            detail = "; ".join(messages) if messages else "GraphQL operation failed"
            raise LinearApiError(f"Linear GraphQL error: {detail}")
        data = payload.get("data")
        if not isinstance(data, dict):
            raise LinearApiError("Linear returned no GraphQL data")
        return data


def _parse_comment(value: Any) -> LinearComment:
    if not isinstance(value, dict):
        raise LinearApiError("Linear returned an invalid comment")
    comment_id, body = value.get("id"), value.get("body")
    if not isinstance(comment_id, str) or not comment_id:
        raise LinearApiError("Linear returned a comment without an ID")
    if not isinstance(body, str):
        body = ""
    user = value.get("user") or {}
    author = user.get("name") if isinstance(user, dict) else ""
    created = value.get("createdAt")
    return LinearComment(
        id=comment_id,
        body=body,
        author=author if isinstance(author, str) else "",
        created_at=created if isinstance(created, str) else None,
    )


def _parse_issue(
    value: dict[str, Any], comments: tuple[LinearComment, ...]
) -> LinearIssue:
    def required(name: str) -> str:
        result = value.get(name)
        if not isinstance(result, str) or not result.strip():
            raise LinearApiError(f"Linear returned an issue without a valid {name}")
        return result

    team = value.get("team") or {}
    project = value.get("project") or {}
    state = value.get("state") or {}
    labels_connection = value.get("labels") or {}
    label_nodes = labels_connection.get("nodes") or []
    if (
        not isinstance(team, dict)
        or not isinstance(state, dict)
        or not isinstance(label_nodes, list)
    ):
        raise LinearApiError("Linear returned invalid issue metadata")
    if project is not None and not isinstance(project, dict):
        raise LinearApiError("Linear returned invalid project metadata")
    labels = tuple(
        row["name"]
        for row in label_nodes
        if isinstance(row, dict) and isinstance(row.get("name"), str)
    )
    description = value.get("description")
    url = value.get("url")
    return LinearIssue(
        id=required("id"),
        identifier=required("identifier"),
        title=required("title"),
        description=description if isinstance(description, str) else "",
        url=url if isinstance(url, str) else "",
        team_id=_required_nested(team, "id", "team"),
        team_name=_optional_string(team.get("name")) or "",
        team_key=_optional_string(team.get("key")) or "",
        project_id=_optional_string(project.get("id")) if project else None,
        project_name=_optional_string(project.get("name")) if project else None,
        state_id=_optional_string(state.get("id")),
        state_name=_optional_string(state.get("name")) or "unknown",
        state_type=_optional_string(state.get("type")),
        labels=labels,
        comments=comments,
    )


def _required_nested(value: dict[str, Any], field_name: str, owner: str) -> str:
    result = value.get(field_name)
    if not isinstance(result, str) or not result:
        raise LinearApiError(f"Linear returned an issue without a valid {owner} ID")
    return result


def _optional_string(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None
