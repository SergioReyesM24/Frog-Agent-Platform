"""GitHub REST adapter for provider-neutral pull request reviews."""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Self
from urllib.parse import quote, urljoin, urlsplit

import httpx

from app.reviews.contracts import (
    CodeReviewPublisher,
    PullRequestIdentity,
    ReviewAnchor,
    ReviewComment,
    ReviewCommit,
    ReviewIntent,
    ReviewSnapshot,
    generated_marker,
    review_comment_state,
)
from app.runtime.redaction import redactions

_API_VERSION = "2022-11-28"
_LINK_NEXT = re.compile(r'<([^>]+)>;\s*rel="next"')


class GitHubApiError(RuntimeError):
    def __init__(self, status_code: int, method: str, path: str):
        super().__init__(f"GitHub API {method} {path} failed with HTTP {status_code}")
        self.status_code = status_code


class GitHubReviewProvider:
    """Fetch immutable review snapshots and publish idempotent PR comments.

    Supply credentials explicitly. `base_url` can target GitHub Enterprise's
    REST API root; no environment or local config file is read here.
    """

    def __init__(
        self,
        owner: str,
        repository: str,
        token: str,
        *,
        base_url: str = "https://api.github.com",
        connection_id: str | None = None,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 20,
    ) -> None:
        if not all(
            isinstance(value, str) and value.strip()
            for value in (owner, repository, token)
        ):
            raise ValueError("GitHub owner, repository, and token are required")
        if not base_url.startswith(("https://", "http://")):
            raise ValueError("GitHub API base_url must be HTTP(S)")
        self.owner = owner
        self.repository = repository
        self.connection_id = connection_id or base_url.rstrip("/")
        if not self.connection_id:
            raise ValueError("GitHub connection_id must be nonempty")
        self._base_url = base_url.rstrip("/")
        self._client = httpx.Client(
            base_url=self._base_url,
            transport=transport,
            timeout=timeout,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {token}",
                "X-GitHub-Api-Version": _API_VERSION,
            },
        )
        redactions.register_secret(token, purpose="GitHub API credentials")

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def fetch_snapshot(
        self,
        identity: PullRequestIdentity,
        *,
        intent: ReviewIntent = ReviewIntent.INITIAL,
        new_comment_ids: Iterable[str] = (),
    ) -> ReviewSnapshot:
        self._assert_identity(identity)
        number = _pull_number(identity.pull_request_id)
        path = self._repo_path + f"/pulls/{number}"
        pull = self._json("GET", path)
        commits = self._list(path + "/commits")
        files = self._list(path + "/files")
        issue_comments = self._list(self._repo_path + f"/issues/{number}/comments")
        diff_comments = self._list(path + "/comments")
        diff = self._request("GET", path, accept="application/vnd.github.diff").text

        # The diff and file/comment lists are separate HTTP reads. Ensure they
        # still describe the revision captured at the start of this snapshot.
        fresh_pull = self._json("GET", path)
        if str(fresh_pull.get("state") or "").lower() != str(
            pull.get("state") or ""
        ).lower() or _revision(fresh_pull) != _revision(pull):
            raise RuntimeError(
                "Pull request revision changed while fetching review snapshot; retry"
            )

        comments = tuple(
            [self._issue_comment(row) for row in issue_comments]
            + [self._review_comment(row) for row in diff_comments]
        )
        fresh_comments = tuple(
            [
                self._issue_comment(row)
                for row in self._list(self._repo_path + f"/issues/{number}/comments")
            ]
            + [self._review_comment(row) for row in self._list(path + "/comments")]
        )
        if review_comment_state(comments) != review_comment_state(fresh_comments):
            raise RuntimeError(
                "Pull request comments changed while fetching review snapshot; retry"
            )
        new_ids = {str(value) for value in new_comment_ids}
        new_comments = tuple(comment for comment in comments if comment.id in new_ids)
        if new_ids - {comment.id for comment in comments}:
            raise ValueError("A new comment ID was not present in the GitHub snapshot")
        latest_comment = max(
            (
                comment.id
                for comment in comments
                if comment.id.isdecimal() and generated_marker(comment.body) is None
            ),
            key=int,
            default="0",
        )
        return ReviewSnapshot(
            identity=identity,
            url=str(pull.get("html_url") or ""),
            title=str(pull.get("title") or ""),
            description=str(pull.get("body") or ""),
            state=str(pull.get("state") or "unknown"),
            base_sha=str((pull.get("base") or {}).get("sha") or ""),
            head_sha=str((pull.get("head") or {}).get("sha") or ""),
            commits=tuple(
                ReviewCommit(
                    id=str(row.get("sha") or ""),
                    message=str(row.get("commit", {}).get("message") or ""),
                    author=str(
                        (row.get("author") or {}).get("login")
                        or row.get("commit", {}).get("author", {}).get("name")
                        or ""
                    ),
                )
                for row in commits
            ),
            changed_files=tuple(
                sorted(
                    str(row["filename"])
                    for row in files
                    if isinstance(row.get("filename"), str)
                )
            ),
            diff=diff,
            intent=intent,
            comments=comments,
            new_comments=new_comments,
            rereview_occurrence=latest_comment,
        )

    def ensure_pull_request(self, repository: str, base_branch: str, head_branch: str,
                            title: str, body: str, draft: bool):
        from urllib.parse import urlencode

        from app.reviews.publication import PublishedPullRequest

        if repository != f"{self.owner}/{self.repository}":
            raise ValueError("Pull request target does not match the configured GitHub repository")
        query = urlencode({"state": "open", "head": f"{self.owner}:{head_branch}", "base": base_branch})

        def find():
            matches = [row for row in self._list(self._repo_path + "/pulls?" + query)
                       if row.get("head", {}).get("ref") == head_branch
                       and row.get("base", {}).get("ref") == base_branch
                       and row.get("head", {}).get("repo", {}).get("full_name", repository).casefold() == repository.casefold()]
            if len(matches) > 1:
                raise RuntimeError("More than one pull request matches this branch pair")
            return matches[0] if matches else None

        pull = find()
        if pull is None:
            try:
                pull = self._json("POST", self._repo_path + "/pulls", json={
                    "title": title, "body": body, "base": base_branch, "head": head_branch, "draft": draft,
                })
            except (GitHubApiError, httpx.HTTPError):
                pull = find()
                if pull is None:
                    raise
            else:
                if draft and pull.get("draft") is not True:
                    raise RuntimeError("GitHub did not preserve draft publication policy")
        if not draft and pull.get("draft") is True:
            self._mark_pull_request_ready(pull)
            pull = {**pull, "draft": False}
        number, url = pull.get("number"), pull.get("html_url")
        if type(number) is not int or not isinstance(url, str) or not url.startswith(("https://", "http://")):
            raise RuntimeError("GitHub returned invalid pull request identity")
        return PublishedPullRequest(PullRequestIdentity("github_pr", self.connection_id, repository, str(number)), url, bool(pull.get("draft")))

    def _mark_pull_request_ready(self, pull: dict) -> None:
        node_id = pull.get("node_id")
        if not isinstance(node_id, str) or not node_id:
            raise RuntimeError("GitHub draft pull request has no GraphQL identity")
        # Enterprise exposes REST at /api/v3 and GraphQL at /api/graphql.
        graphql_root = self._base_url.removesuffix("/v3") if self._base_url.endswith("/api/v3") else self._base_url
        response = self._client.post(graphql_root + "/graphql", json={
            "query": """mutation FrogMarkReady($id: ID!) {
                markPullRequestReadyForReview(input: {pullRequestId: $id}) {
                    pullRequest { id isDraft }
                }
            }""",
            "variables": {"id": node_id},
        })
        if response.is_error:
            raise GitHubApiError(response.status_code, "POST", "/graphql")
        payload = response.json()
        if not isinstance(payload, dict) or payload.get("errors"):
            raise RuntimeError("GitHub could not confirm pull request promotion")
        updated = ((payload.get("data") or {}).get("markPullRequestReadyForReview") or {}).get("pullRequest")
        if not isinstance(updated, dict) or updated.get("id") != node_id or updated.get("isDraft") is not False:
            raise RuntimeError("GitHub did not confirm the pull request is ready for review")

    def current_user_login(self) -> str:
        login = self._json("GET", "/user").get("login")
        if not isinstance(login, str) or not login:
            raise RuntimeError("GitHub did not return the authenticated user's login")
        return login

    def reviewable_open_pull_requests(self) -> list[str]:
        login = self.current_user_login().casefold()
        pulls = self._list(self._repo_path + "/pulls?state=open")
        reviewable = []
        for row in pulls:
            number = row.get("number")
            if not isinstance(number, int):
                continue
            author = row.get("user")
            authored_by_user = (
                isinstance(author, dict)
                and isinstance(author.get("login"), str)
                and author["login"].casefold() == login
            )
            reviewers = row.get("requested_reviewers")
            review_requested = isinstance(reviewers, list) and any(
                isinstance(reviewer, dict)
                and isinstance(reviewer.get("login"), str)
                and reviewer["login"].casefold() == login
                for reviewer in reviewers
            )
            if authored_by_user or review_requested:
                reviewable.append(str(number))
        return sorted(reviewable, key=int)

    def publish_snapshot(self, snapshot: ReviewSnapshot, review: dict) -> None:
        CodeReviewPublisher().publish(snapshot, review, self)

    def pull_request_revisions(self, number: str) -> tuple[str, str]:
        pull = self._json("GET", self._repo_path + f"/pulls/{_pull_number(number)}")
        if str(pull.get("state") or "").lower() != "open":
            raise RuntimeError("GitHub pull request is not open")
        base_sha, head_sha = _revision(pull)
        if not base_sha or not head_sha:
            raise RuntimeError("GitHub pull request is missing a base or head revision")
        return base_sha, head_sha

    def validate_snapshot(self, snapshot: ReviewSnapshot) -> None:
        self._assert_identity(snapshot.identity)
        pull = self._json(
            "GET",
            self._repo_path
            + f"/pulls/{_pull_number(snapshot.identity.pull_request_id)}",
        )
        if pull.get("state") != "open":
            raise RuntimeError(
                "Pull request closed during review; review was not published"
            )
        base_sha = str((pull.get("base") or {}).get("sha") or "")
        head_sha = str((pull.get("head") or {}).get("sha") or "")
        if (base_sha, head_sha) != (snapshot.base_sha, snapshot.head_sha):
            raise RuntimeError(
                "Pull request revision changed during review; retry with a fresh snapshot"
            )
        comments = tuple(
            [
                self._issue_comment(row)
                for row in self._list(
                    self._repo_path
                    + f"/issues/{_pull_number(snapshot.identity.pull_request_id)}/comments"
                )
            ]
            + [
                self._review_comment(row)
                for row in self._list(
                    self._repo_path
                    + f"/pulls/{_pull_number(snapshot.identity.pull_request_id)}/comments"
                )
            ]
        )
        if review_comment_state(snapshot.comments) != review_comment_state(comments):
            raise RuntimeError(
                "Pull request comments changed during review; retry with a fresh snapshot"
            )

    def correction_prompt(self, _snapshot: ReviewSnapshot) -> str:
        return "**Automatic corrections are available when a repository workflow is configured.**"

    def rereview_prompt(self, _snapshot: ReviewSnapshot) -> str:
        return "**To request another review, use the review action configured for this repository.**"

    def upsert_comment(
        self,
        snapshot: ReviewSnapshot,
        marker: str,
        body: str,
        *,
        anchor: ReviewAnchor | None = None,
        reply_to: str | None = None,
    ) -> ReviewComment:
        existing = next(
            (
                comment
                for comment in snapshot.comments
                if generated_marker(comment.body) == marker
            ),
            None,
        )
        if existing is not None:
            location = existing.location
            path = (
                self._repo_path
                + ("/pulls/comments/" if location == "diff" else "/issues/comments/")
                + str(_pull_number(existing.id))
            )
            response = self._request("PATCH", path, json={"body": body})
        elif reply_to is not None:
            parent = next(
                (comment for comment in snapshot.comments if comment.id == reply_to),
                None,
            )
            if (
                parent is not None
                and parent.location == "diff"
                and parent.parent_id is None
            ):
                path = (
                    self._repo_path
                    + f"/pulls/{_pull_number(snapshot.identity.pull_request_id)}"
                    + f"/comments/{_pull_number(reply_to)}/replies"
                )
                response = self._request("POST", path, json={"body": body})
                location = "diff"
            else:
                response = self._request(
                    "POST",
                    self._repo_path
                    + f"/issues/{_pull_number(snapshot.identity.pull_request_id)}/comments",
                    json={"body": body},
                )
                location = "timeline"
        elif anchor is not None:
            response = self._request(
                "POST",
                self._repo_path
                + f"/pulls/{_pull_number(snapshot.identity.pull_request_id)}/comments",
                json={
                    "body": body,
                    "commit_id": snapshot.head_sha,
                    "path": anchor.path,
                    "line": anchor.line,
                    "side": "RIGHT",
                },
            )
            location = "diff"
        else:
            response = self._request(
                "POST",
                self._repo_path
                + f"/issues/{_pull_number(snapshot.identity.pull_request_id)}/comments",
                json={"body": body},
            )
            location = "timeline"
        value = response.json()
        return self._comment(value, location=location)

    @property
    def _repo_path(self) -> str:
        owner = quote(self.owner, safe="")
        repo = quote(self.repository, safe="")
        return f"/repos/{owner}/{repo}"

    def _assert_identity(self, identity: PullRequestIdentity) -> None:
        if identity.source != "github_pr":
            raise ValueError("GitHub provider requires source='github_pr'")
        if identity.connection_id != self.connection_id:
            raise ValueError("Pull request belongs to a different GitHub connection")
        if identity.repository_id != f"{self.owner}/{self.repository}":
            raise ValueError("Pull request belongs to a different GitHub repository")
        _pull_number(identity.pull_request_id)

    def _request(
        self, method: str, path: str, *, accept: str | None = None, **kwargs
    ) -> httpx.Response:
        if path.startswith(("https://", "http://")):
            requested = urlsplit(path)
            configured = urlsplit(self._base_url)
            if (requested.scheme, requested.netloc) != (
                configured.scheme,
                configured.netloc,
            ) or not requested.path.startswith(configured.path.rstrip("/") + "/"):
                raise RuntimeError("GitHub pagination left the configured API origin")
        headers = {"Accept": accept} if accept else None
        request_path = path
        if not path.startswith(("https://", "http://")):
            request_path = path.lstrip("/")
        response = self._client.request(method, request_path, headers=headers, **kwargs)
        if response.is_error:
            raise GitHubApiError(response.status_code, method, path)
        return response

    def _json(self, method: str, path: str, **kwargs) -> dict:
        value = self._request(method, path, **kwargs).json()
        if not isinstance(value, dict):
            raise TypeError(f"GitHub API {method} {path} returned an invalid object")
        return value

    def _list(self, path: str) -> list[dict]:
        next_url = self._absolute(path)
        params = {"per_page": 100}
        result = []
        while next_url:
            response = self._request("GET", next_url, params=params)
            page = response.json()
            if not isinstance(page, list) or any(
                not isinstance(row, dict) for row in page
            ):
                raise RuntimeError(f"GitHub API GET {path} returned an invalid list")
            result.extend(page)
            match = _LINK_NEXT.search(response.headers.get("Link", ""))
            next_url = match.group(1) if match else ""
            params = {}
        return result

    def _absolute(self, path: str) -> str:
        return urljoin(self._base_url + "/", path.lstrip("/"))

    @staticmethod
    def _issue_comment(row: dict) -> ReviewComment:
        return GitHubReviewProvider._comment(row, location="timeline")

    @staticmethod
    def _review_comment(row: dict) -> ReviewComment:
        return GitHubReviewProvider._comment(row, location="diff")

    @staticmethod
    def _comment(row: dict, *, location: str) -> ReviewComment:
        comment_id = row.get("id")
        if isinstance(comment_id, bool) or not isinstance(comment_id, (int, str)):
            raise TypeError("GitHub returned a comment without an ID")
        parent_id = row.get("in_reply_to_id")
        user = row.get("user") or {}
        return ReviewComment(
            id=str(comment_id),
            body=str(row.get("body") or ""),
            author=str(user.get("login") or ""),
            parent_id=str(parent_id) if parent_id is not None else None,
            created_at=str(row.get("created_at") or "") or None,
            location=location,
            revision=str(row.get("updated_at") or "") or None,
        )


def _pull_number(value: str) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError) as error:
        raise ValueError("GitHub pull request ID must be a positive number") from error
    if str(number) != value or number < 1:
        raise ValueError("GitHub pull request ID must be a positive number")
    return number


def _revision(pull: dict) -> tuple[str, str]:
    return (
        str((pull.get("base") or {}).get("sha") or ""),
        str((pull.get("head") or {}).get("sha") or ""),
    )
