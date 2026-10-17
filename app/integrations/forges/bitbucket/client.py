"""Bitbucket Server API access for assigned pull request reviews."""

import base64
import math
import os
import re
import tempfile
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx


class BitbucketError(RuntimeError):
    """A Bitbucket API request failed or returned an invalid response."""

    def __init__(self, message: str, status_code: int | None = None):
        self.status_code = status_code
        super().__init__(message)


@dataclass(frozen=True)
class BitbucketCredentials:
    username: str
    token: str = field(repr=False)

    @classmethod
    def load(
        cls,
        env_file: Path | None = None,
        *,
        environment: Mapping[str, str] | None = None,
    ) -> "BitbucketCredentials":
        """Read credentials from an explicitly supplied file and environment.

        The environment wins when both sources contain the same key. No
        provider-installation directory is searched implicitly.
        """
        values: dict[str, str] = {}
        if env_file is not None and env_file.is_file():
            for raw_line in env_file.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                if line.startswith("export "):
                    line = line[7:].lstrip()
                name, value = line.split("=", 1)
                if name.strip() in {
                    "BITBUCKET_API_TOKEN",
                    "BITBUCKET_TOKEN",
                    "BITBUCKET_USERNAME",
                    "BITBUCKET_EMAIL",
                }:
                    values[name.strip()] = value.strip().strip("'\"")
        source = os.environ if environment is None else environment
        values.update(
            {
                name: source[name]
                for name in (
                    "BITBUCKET_API_TOKEN",
                    "BITBUCKET_TOKEN",
                    "BITBUCKET_USERNAME",
                    "BITBUCKET_EMAIL",
                )
                if source.get(name)
            }
        )
        username = values.get("BITBUCKET_USERNAME") or values.get("BITBUCKET_EMAIL")
        token = values.get("BITBUCKET_API_TOKEN") or values.get("BITBUCKET_TOKEN")
        if not username or not token:
            raise ValueError(
                "Set BITBUCKET_USERNAME (or BITBUCKET_EMAIL) and "
                "BITBUCKET_API_TOKEN (or BITBUCKET_TOKEN) "
                "in the environment or an explicitly configured env file"
            )
        return cls(username, token)


@dataclass(frozen=True)
class PullRequestRef:
    project_key: str
    repository_slug: str
    pull_request_id: int
    url: str

    @property
    def external_id(self) -> str:
        return f"{self.project_key}:{self.repository_slug}#{self.pull_request_id}"


@dataclass(frozen=True)
class BitbucketRepository:
    project_key: str
    slug: str
    clone_url: str
    default_branch: str


@dataclass(frozen=True)
class PullRequestContext:
    ref: PullRequestRef
    details: dict[str, Any]
    activities: list[dict[str, Any]]
    commits: list[dict[str, Any]]
    changes: list[dict[str, Any]]

    @property
    def comments(self) -> list[dict[str, Any]]:
        return [
            comment for comment in self.thread_comments if not comment.get("parent")
        ]

    @property
    def thread_comments(self) -> list[dict[str, Any]]:
        result = []

        def append_thread(
            comment: dict[str, Any],
            activity_id: int,
            cursor: tuple[int, int],
            parent_id: int | None = None,
        ) -> None:
            comment_id = comment.get("id")
            if isinstance(comment_id, bool) or not isinstance(comment_id, (int, str)):
                return
            try:
                comment_id = int(comment_id)
            except ValueError:
                return

            comment_cursor = cursor
            created_at = comment.get("createdDate")
            if (
                parent_id is not None
                and not isinstance(created_at, bool)
                and isinstance(created_at, (int, str))
            ):
                try:
                    comment_cursor = (int(created_at), comment_id)
                except ValueError:
                    pass

            normalized = {
                **comment,
                "id": comment_id,
                "activity_id": activity_id,
                "activity_cursor": comment_cursor,
            }
            if parent_id is not None and not isinstance(normalized.get("parent"), dict):
                normalized["parent"] = {"id": parent_id}
            result.append(normalized)

            children = comment.get("comments")
            if isinstance(children, list):
                for child in children:
                    if isinstance(child, dict):
                        append_thread(child, activity_id, comment_cursor, comment_id)

        for activity in self.activities:
            comment = activity.get("comment")
            if isinstance(comment, dict):
                position = activity_position(activity)
                if position is None:
                    continue
                append_thread(comment, position[1], position)
        return sorted(result, key=lambda comment: comment["activity_cursor"])

    @property
    def latest_activity_cursor(self) -> tuple[int, int]:
        positions = [
            position
            for activity in self.activities
            if (position := activity_position(activity)) is not None
        ]
        return max(positions, default=(0, 0))


def activity_position(activity: dict[str, Any]) -> tuple[int, int] | None:
    """Order activities by creation time, using their IDs only to break ties."""
    activity_id = activity.get("id")
    created_at = activity.get("createdDate")
    comment = activity.get("comment")
    if created_at is None and isinstance(comment, dict):
        created_at = comment.get("createdDate")
    if (
        isinstance(activity_id, bool)
        or not isinstance(activity_id, (int, str))
        or isinstance(created_at, bool)
        or not isinstance(created_at, (int, str))
    ):
        return None
    try:
        return int(created_at), int(activity_id)
    except (TypeError, ValueError):
        return None


class BitbucketClient:
    def __init__(
        self,
        base_url: str,
        credentials: BitbucketCredentials,
        timeout_seconds: float = 30,
    ):
        parsed = urllib.parse.urlparse(base_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or parsed.username
            or parsed.password
        ):
            raise ValueError("bitbucket.base_url must be an HTTP(S) URL")
        self.base_url = base_url.rstrip("/")
        self.credentials = credentials
        self.timeout_seconds = timeout_seconds
        raw = f"{credentials.username}:{credentials.token}".encode()
        self._authorization = "Basic " + base64.b64encode(raw).decode("ascii")

    def _request(self, path: str) -> dict[str, Any]:
        try:
            with httpx.Client(timeout=self.timeout_seconds) as client:
                response = client.get(
                    self.base_url + path,
                    headers={
                        "Accept": "application/json",
                        "Authorization": self._authorization,
                    },
                )
            return self._response_data(response, "API")
        except httpx.RequestError as error:
            detail = str(error).replace(self.credentials.token, "[redacted]")
            raise BitbucketError(f"Bitbucket API request failed: {detail}") from error

    async def _arequest(self, client: httpx.AsyncClient, path: str) -> dict[str, Any]:
        try:
            response = await client.get(
                self.base_url + path,
                headers={
                    "Accept": "application/json",
                    "Authorization": self._authorization,
                },
            )
            return self._response_data(response, "API")
        except httpx.RequestError as error:
            detail = str(error).replace(self.credentials.token, "[redacted]")
            raise BitbucketError(f"Bitbucket API request failed: {detail}") from error

    def _response_data(
        self, response: httpx.Response, operation: str
    ) -> dict[str, Any]:
        if response.is_error:
            detail = response.text[:500].replace(self.credentials.token, "[redacted]")
            raise BitbucketError(
                f"Bitbucket {operation} returned HTTP {response.status_code}: {detail}",
                response.status_code,
            )
        if not response.content:
            return {}
        try:
            result = response.json()
        except (UnicodeError, ValueError) as error:
            raise BitbucketError("Bitbucket returned invalid JSON") from error
        if not isinstance(result, dict):
            raise BitbucketError("Bitbucket returned an unexpected response")
        return result

    def _paged(self, path: str) -> list[dict[str, Any]]:
        values: list[dict[str, Any]] = []
        start = 0
        while True:
            separator = "&" if "?" in path else "?"
            page = self._request(f"{path}{separator}limit=100&start={start}")
            page_values, next_start = self._page_values(page, start)
            values.extend(page_values)
            if next_start is None:
                return values
            start = next_start

    async def _apaged(
        self, client: httpx.AsyncClient, path: str
    ) -> list[dict[str, Any]]:
        values: list[dict[str, Any]] = []
        start = 0
        while True:
            separator = "&" if "?" in path else "?"
            page = await self._arequest(
                client, f"{path}{separator}limit=100&start={start}"
            )
            page_values, next_start = self._page_values(page, start)
            values.extend(page_values)
            if next_start is None:
                return values
            start = next_start

    def _page_values(
        self, page: dict[str, Any], start: int
    ) -> tuple[list[dict[str, Any]], int | None]:
        values = page.get("values")
        if not isinstance(values, list):
            raise BitbucketError("Bitbucket returned an invalid paged response")
        if page.get("isLastPage", True):
            next_start = None
        else:
            next_start = page.get("nextPageStart")
            if not isinstance(next_start, int) or next_start <= start:
                raise BitbucketError("Bitbucket pagination did not advance")
        return [value for value in values if isinstance(value, dict)], next_start

    async def current_user_slug_async(self) -> str:
        slug = urllib.parse.quote(self.credentials.username, safe="")
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            try:
                user = await self._arequest(client, f"/rest/api/1.0/users/{slug}")
            except BitbucketError:
                return self.credentials.username.casefold()
        value = user.get("slug")
        return (
            value.casefold()
            if isinstance(value, str)
            else self.credentials.username.casefold()
        )

    async def assigned_open_pull_requests_async(self) -> list[PullRequestRef]:
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            records = await self._apaged(
                client,
                "/rest/api/1.0/dashboard/pull-requests?role=REVIEWER&state=OPEN",
            )
        return self._pull_request_refs(records)

    def repository(self, project_key: str, repository_slug: str) -> BitbucketRepository:
        project = urllib.parse.quote(project_key, safe="")
        slug = urllib.parse.quote(repository_slug, safe="")
        path = f"/rest/api/1.0/projects/{project}/repos/{slug}"
        details = self._request(path)
        project_details = details.get("project") or {}
        if (
            project_details.get("key") != project_key
            or details.get("slug") != repository_slug
        ):
            raise BitbucketError("Bitbucket returned a different repository")
        branch = self._request(path + "/branches/default")
        branch_name = branch.get("displayId") or branch.get("id")
        if isinstance(branch_name, str) and branch_name.startswith("refs/heads/"):
            branch_name = branch_name[len("refs/heads/") :]
        if not isinstance(branch_name, str) or not branch_name:
            raise BitbucketError("Bitbucket repository has no default branch")
        return BitbucketRepository(
            project_key,
            repository_slug,
            repository_clone_url(details),
            branch_name,
        )

    def branches_for_issue(
        self, project_key: str, repository_slug: str, issue_key: str
    ) -> list[str]:
        project = urllib.parse.quote(project_key, safe="")
        slug = urllib.parse.quote(repository_slug, safe="")
        query = urllib.parse.urlencode({"filterText": issue_key})
        records = self._paged(
            f"/rest/api/1.0/projects/{project}/repos/{slug}/branches?{query}"
        )
        branches = []
        for record in records:
            name = record.get("displayId") or record.get("id")
            if isinstance(name, str) and name.startswith("refs/heads/"):
                name = name[len("refs/heads/") :]
            if isinstance(name, str) and name:
                branches.append(name)
        return branches

    def _pull_request_refs(self, records: list[dict[str, Any]]) -> list[PullRequestRef]:
        refs: list[PullRequestRef] = []
        seen: set[str] = set()
        for record in records:
            ref = self._pull_request_ref(record)
            if ref.external_id not in seen:
                refs.append(ref)
                seen.add(ref.external_id)
        return refs

    def pull_request_ref(self, external_id: str) -> PullRequestRef:
        try:
            repository, pr_id = external_id.rsplit("#", 1)
            project_key, repository_slug = repository.split(":", 1)
            number = int(pr_id)
        except (ValueError, TypeError) as error:
            raise ValueError(
                f"Invalid Bitbucket pull request ID: {external_id}"
            ) from error
        if not project_key or not repository_slug or number <= 0:
            raise ValueError(f"Invalid Bitbucket pull request ID: {external_id}")
        quoted_project = urllib.parse.quote(project_key, safe="")
        quoted_repo = urllib.parse.quote(repository_slug, safe="")
        return PullRequestRef(
            project_key,
            repository_slug,
            number,
            f"{self.base_url}/projects/{quoted_project}/repos/{quoted_repo}/pull-requests/{number}",
        )

    def pull_request_context(self, ref: PullRequestRef) -> PullRequestContext:
        root = self._pr_path(ref)
        details = self._request(root)
        activities = self._paged(root + "/activities")
        commits = self._paged(root + "/commits")
        changes = self._paged(root + "/changes")
        return PullRequestContext(ref, details, activities, commits, changes)

    async def pull_request_activity_async(
        self, ref: PullRequestRef
    ) -> PullRequestContext:
        root = self._pr_path(ref)
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            details = await self._arequest(client, root)
            activities = await self._apaged(client, root + "/activities")
            pending = [
                activity["comment"]
                for activity in activities
                if isinstance(activity.get("comment"), dict)
            ]
            while pending:
                comment = pending.pop()
                pending.extend(
                    child
                    for child in comment.get("comments", [])
                    if isinstance(child, dict)
                )
                # Activity snapshots can omit the resolution date even though
                # the individual comment endpoint returns it. Retry detection
                # must use that date, never the unchanged creation timestamp.
                if (
                    is_generated_comment(comment)
                    and comment.get("threadResolved") is True
                    and comment.get("threadResolvedDate") is None
                    and isinstance(comment.get("id"), int)
                ):
                    current = await self._arequest(
                        client, f"{root}/comments/{comment['id']}"
                    )
                    comment.update(current)
        return PullRequestContext(ref, details, activities, [], [])

    def comments(self, ref: PullRequestRef) -> list[dict[str, Any]]:
        activities = self._paged(self._pr_path(ref) + "/activities")
        result = []
        for activity in activities:
            comment = activity.get("comment")
            if isinstance(comment, dict):
                result.append(comment)
        return result

    def add_comment(
        self,
        ref: PullRequestRef,
        text: str,
        *,
        comment_id: int | None = None,
        version: int | None = None,
        anchor: dict[str, Any] | None = None,
        parent_comment_id: int | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"text": text}
        if version is not None:
            payload["version"] = version
        if anchor is not None:
            payload["anchor"] = anchor
        if parent_comment_id is not None:
            payload["parent"] = {"id": parent_comment_id}
        root = self._pr_path(ref) + "/comments"
        path = root if comment_id is None else f"{root}/{comment_id}"
        return self._request_with_body(
            path, "POST" if comment_id is None else "PUT", payload
        )

    def _request_with_body(
        self, path: str, method: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        try:
            with httpx.Client(timeout=self.timeout_seconds) as client:
                response = client.request(
                    method,
                    self.base_url + path,
                    headers={
                        "Accept": "application/json",
                        "Content-Type": "application/json",
                        "Authorization": self._authorization,
                    },
                    json=payload,
                )
            return self._response_data(response, "comment request")
        except httpx.RequestError as error:
            detail = str(error).replace(self.credentials.token, "[redacted]")
            raise BitbucketError(
                f"Bitbucket comment request failed: {detail}"
            ) from error

    def _pull_request_ref(self, record: dict[str, Any]) -> PullRequestRef:
        destination = record.get("toRef") or {}
        repository = destination.get("repository") or {}
        project = repository.get("project") or {}
        project_key = project.get("key")
        repository_slug = repository.get("slug")
        pr_id = record.get("id")
        if (
            not isinstance(project_key, str)
            or not project_key
            or not isinstance(repository_slug, str)
            or not repository_slug
            or isinstance(pr_id, bool)
            or not isinstance(pr_id, int)
        ):
            raise BitbucketError("Assigned pull request is missing repository identity")
        quoted_project = urllib.parse.quote(project_key, safe="")
        quoted_repo = urllib.parse.quote(repository_slug, safe="")
        return PullRequestRef(
            project_key,
            repository_slug,
            pr_id,
            f"{self.base_url}/projects/{quoted_project}/repos/{quoted_repo}/pull-requests/{pr_id}",
        )

    def ensure_pull_request(self, repository: str, base_branch: str, head_branch: str,
                            title: str, body: str, draft: bool):
        from app.reviews.contracts import PullRequestIdentity
        from app.reviews.publication import PublishedPullRequest

        project, slug = repository.split("/", 1)
        path = f"/rest/api/1.0/projects/{urllib.parse.quote(project, safe='')}/repos/{urllib.parse.quote(slug, safe='')}/pull-requests"

        def find():
            matches = [row for row in self._paged(path + "?state=OPEN")
                       if row.get("fromRef", {}).get("id") == "refs/heads/" + head_branch
                       and row.get("toRef", {}).get("id") == "refs/heads/" + base_branch
                       and row.get("fromRef", {}).get("repository", {}).get("slug", slug) == slug
                       and row.get("fromRef", {}).get("repository", {}).get("project", {}).get("key", project).casefold() == project.casefold()]
            if len(matches) > 1:
                raise BitbucketError("More than one pull request matches this branch pair")
            return matches[0] if matches else None

        pull = find()
        if pull is None:
            if draft:
                version = self._request("/rest/api/1.0/application-properties").get("version", "")
                parts = re.match(r"(\d+)\.(\d+)", version)
                if parts is None or tuple(map(int, parts.groups())) < (8, 19):
                    raise BitbucketError("Draft PR publication requires a verified Bitbucket API version (8.19+)")
            repository_ref = {"slug": slug, "project": {"key": project}}
            try:
                pull = self._request_with_body(path, "POST", {
                    "title": title, "description": body, "draft": draft,
                    "fromRef": {"id": "refs/heads/" + head_branch, "repository": repository_ref},
                    "toRef": {"id": "refs/heads/" + base_branch, "repository": repository_ref},
                })
            except (BitbucketError, httpx.HTTPError):
                pull = find()
                if pull is None:
                    raise
            else:
                if draft and pull.get("draft") is not True:
                    raise BitbucketError("Bitbucket did not preserve draft publication policy")
        if not draft and pull.get("draft") is True:
            number, version = pull.get("id"), pull.get("version")
            if type(number) is not int or type(version) is not int:
                raise BitbucketError("Bitbucket draft pull request has no versioned identity")
            pull = self._request_with_body(f"{path}/{number}", "PUT", {"version": version, "draft": False})
            if pull.get("id") != number or pull.get("draft") is not False:
                raise BitbucketError("Bitbucket did not confirm the pull request is ready for review")
        number = pull.get("id")
        links = pull.get("links", {}).get("self", [])
        url = links[0].get("href") if links else None
        if type(number) is not int or not isinstance(url, str) or not url.startswith(("https://", "http://")):
            raise BitbucketError("Bitbucket returned invalid pull request identity")
        return PublishedPullRequest(PullRequestIdentity("bitbucket_pr", self.base_url, repository, str(number)), url, bool(pull.get("draft")))

    def _pr_path(self, ref: PullRequestRef) -> str:
        project = urllib.parse.quote(ref.project_key, safe="")
        repository = urllib.parse.quote(ref.repository_slug, safe="")
        return (
            f"/rest/api/1.0/projects/{project}/repos/{repository}"
            f"/pull-requests/{ref.pull_request_id}"
        )


def load_bitbucket_config(settings: Any) -> tuple[str, float, Path]:
    if not isinstance(settings, dict):
        raise TypeError("bitbucket must be an object in config.json")
    base_url = settings.get("base_url")
    if base_url is None:
        base_url = os.environ.get("BITBUCKET_URL")
    interval = settings.get("poll_interval_seconds", 60)
    cache_root = settings.get("cache_root")
    if not isinstance(base_url, str) or not base_url.strip():
        raise ValueError(
            "bitbucket.base_url or BITBUCKET_URL must be a nonempty HTTP(S) URL"
        )
    parsed = urllib.parse.urlparse(base_url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.username
        or parsed.password
    ):
        raise ValueError("bitbucket.base_url must be an HTTP(S) URL")
    if (
        isinstance(interval, bool)
        or not isinstance(interval, (int, float))
        or not math.isfinite(interval)
        or interval <= 0
    ):
        raise ValueError("bitbucket.poll_interval_seconds must be positive")
    if cache_root is None:
        root = Path(tempfile.gettempdir()) / "agent-orchestrator-bitbucket"
    elif isinstance(cache_root, str) and cache_root.strip():
        root = Path(cache_root).expanduser()
    else:
        raise ValueError("bitbucket.cache_root must be a nonempty path")
    return base_url.rstrip("/"), float(interval), root


def repository_clone_url(repository: dict[str, Any]) -> str:
    links = ((repository.get("links") or {}).get("clone")) or []
    for scheme in ("https://", "http://"):
        for link in links:
            href = link.get("href")
            if isinstance(href, str) and href.startswith(scheme):
                return _without_url_credentials(href)
    raise BitbucketError("Repository has no HTTP Git clone URL")


def _without_url_credentials(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    hostname = parsed.hostname or ""
    if ":" in hostname and not hostname.startswith("["):
        hostname = f"[{hostname}]"
    if parsed.port:
        hostname = f"{hostname}:{parsed.port}"
    return urllib.parse.urlunsplit(
        (parsed.scheme, hostname, parsed.path, parsed.query, parsed.fragment)
    )


def comment_text(comment: dict[str, Any]) -> str:
    content = comment.get("content") or {}
    text = comment.get("text") or content.get("raw") or content.get("text")
    return text if isinstance(text, str) else ""


def comment_author(comment: dict[str, Any]) -> dict[str, Any]:
    author = comment.get("author")
    return author if isinstance(author, dict) else {}


def is_generated_comment(comment: dict[str, Any]) -> bool:
    text = comment_text(comment)
    return "<!-- agent-review:v1:" in text or "<!-- codex-review:v1:" in text


_REREVIEW_MARKER_PREFIX = "<!-- agent-review:v1:rereview-"


def rereview_request_position(comment: dict[str, Any]) -> tuple[int, int] | None:
    """Identify resolved review requests independently of activity creation time."""
    if (
        not comment_text(comment).startswith(_REREVIEW_MARKER_PREFIX)
        or comment.get("threadResolved") is not True
        or comment.get("parent")
    ):
        return None
    resolved_at = comment.get("threadResolvedDate")
    comment_id = comment.get("id")
    if (
        isinstance(resolved_at, bool)
        or not isinstance(resolved_at, int)
        or resolved_at <= 0
        or isinstance(comment_id, bool)
        or not isinstance(comment_id, int)
    ):
        return None
    return resolved_at, comment_id


def fix_request_marker(comment: dict[str, Any]) -> str | None:
    """Only explicit fix offers can request a correction; other resolved threads cannot."""
    match = re.match(
        r"^<!-- agent-review:v1:([0-9a-f]{16}) -->\n"
        r"<!-- agent-review:v1:fix:\1 -->",
        comment_text(comment),
    )
    if match is None or comment.get("threadResolved") is not True:
        return None
    return match.group(1)
