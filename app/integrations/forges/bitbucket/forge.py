"""Bitbucket's provider-specific adapter for the neutral review publisher."""

from __future__ import annotations

from typing import Any

from app.integrations.forges.bitbucket.client import (
    BitbucketClient,
    BitbucketError,
    PullRequestContext,
    PullRequestRef,
    comment_author,
    comment_text,
    rereview_request_position,
)
from app.reviews.contracts import (
    CodeReviewPublisher,
    PullRequestIdentity,
    ReviewAnchor,
    ReviewComment,
    ReviewCommit,
    ReviewIntent,
    ReviewSnapshot,
    generated_marker,
    require_same_review_revision,
    review_comment_state,
)


class BitbucketReviewPublisher:
    def __init__(
        self,
        client: BitbucketClient,
        *,
        added_lines: dict[str, frozenset[int]] | None = None,
        diff: str | None = None,
    ):
        self._client = client
        self._added_lines = added_lines or {}
        self._diff = diff
        self._policy = CodeReviewPublisher()

    def publish_snapshot(
        self, snapshot: ReviewSnapshot, review: dict[str, Any]
    ) -> None:
        """Publish a neutral snapshot after the source has revalidated it."""
        ref = self._client.pull_request_ref(
            f"{snapshot.identity.repository_id}#{snapshot.identity.pull_request_id}"
        )
        comments = [
            {
                "id": _numeric_id(comment.id),
                "version": _numeric_id(comment.revision),
                "text": comment.body,
                "author": {"displayName": comment.author},
                "parent": {"id": _numeric_id(comment.parent_id)}
                if comment.parent_id is not None
                else None,
                "createdDate": comment.created_at,
            }
            for comment in snapshot.comments
        ]
        self._policy.publish(
            snapshot,
            review,
            _BitbucketPublisherPort(self._client, ref, comments, snapshot),
        )

    def publish(
        self,
        context: PullRequestContext,
        review: dict[str, Any],
        initial: bool,
        new_comments: list[dict[str, Any]],
    ) -> None:
        comments = self._client.comments(context.ref)
        latest_request = max(
            (
                position
                for comment in comments
                if (position := rereview_request_position(comment)) is not None
            ),
            default=(0, 0),
        )
        snapshot = _review_snapshot(
            context,
            ReviewIntent.INITIAL
            if initial
            else (
                ReviewIntent.COMMENT_RESPONSE if new_comments else ReviewIntent.REREVIEW
            ),
            new_comments,
            comments,
            self._diff or _diff_for_added_lines(self._added_lines),
            f"{latest_request[0]}-{latest_request[1]}",
            getattr(self._client, "base_url", "https://bitbucket.invalid"),
        )
        self._policy.publish(
            snapshot,
            review,
            _BitbucketPublisherPort(self._client, context, comments, snapshot),
        )


class _BitbucketPublisherPort:
    def __init__(
        self,
        client: BitbucketClient,
        context_or_ref: PullRequestContext | PullRequestRef,
        comments: list[dict[str, Any]],
        snapshot: ReviewSnapshot,
    ):
        self._client = client
        self._ref = (
            context_or_ref.ref
            if isinstance(context_or_ref, PullRequestContext)
            else context_or_ref
        )
        self._existing = _generated_comments(comments)
        self._snapshot = snapshot

    def validate_snapshot(self, snapshot: ReviewSnapshot) -> None:
        if snapshot.identity != self._snapshot.identity:
            raise RuntimeError("Review snapshot identity changed before publication")
        if snapshot.identity.connection_id != getattr(self._client, "base_url", None):
            raise RuntimeError(
                "Review snapshot belongs to a different Bitbucket connection"
            )
        fresh_context = self._client.pull_request_context(self._ref)
        fresh_comments = self._client.comments(self._ref)
        fresh_snapshot = _review_snapshot(
            fresh_context,
            snapshot.intent,
            [],
            fresh_comments,
            "",
            snapshot.rereview_occurrence,
            snapshot.identity.connection_id,
        )
        require_same_review_revision(
            snapshot.base_sha, snapshot.head_sha, fresh_snapshot
        )
        if review_comment_state(snapshot.comments) != review_comment_state(
            fresh_snapshot.comments
        ):
            raise RuntimeError(
                "Pull request comments changed during review; retry with a fresh snapshot"
            )

    def correction_prompt(self, _snapshot: ReviewSnapshot) -> str:
        return (
            "**Para aplicar esta mejora automáticamente, pulsa «Resolver» "
            "en este comentario.**"
        )

    def rereview_prompt(self, _snapshot: ReviewSnapshot) -> str:
        return (
            "**¿Quieres que revisemos esta PR de nuevo? Pulsa «Resolver» en este comentario.**\n\n"
            "Al pulsar **Resolver**, solicitas una nueva revisión automática "
            "de la PR. Nuestro orquestador detectará la solicitud en su "
            "siguiente consulta a Bitbucket. Al terminar, publicará otro "
            "comentario como este para poder solicitar otra revisión."
        )

    def upsert_comment(
        self,
        _snapshot: ReviewSnapshot,
        marker: str,
        body: str,
        *,
        anchor: ReviewAnchor | None = None,
        reply_to: str | None = None,
    ) -> ReviewComment:
        previous = self._existing.get(marker)
        provider_anchor = None
        if anchor is not None:
            components = anchor.path.split("/")
            provider_anchor = {
                "diffType": "COMMIT",
                "fromHash": self._snapshot.base_sha,
                "toHash": self._snapshot.head_sha,
                "path": {
                    "components": components,
                    "name": components[-1],
                    "parent": "/".join(components[:-1]),
                    "extension": components[-1].rsplit(".", 1)[-1]
                    if "." in components[-1]
                    else "",
                },
                "line": anchor.line,
                "lineType": "ADDED",
                "fileType": "TO",
            }
        if previous is not None:
            updated = self._client.add_comment(
                self._ref,
                body,
                comment_id=previous["id"],
                version=previous.get("version"),
                anchor=provider_anchor,
            )
            result = _review_comment(updated)
            self._existing[marker] = {
                "id": updated.get("id"),
                "version": updated.get("version"),
            }
            return result

        parent_comment_id = None
        if reply_to is not None:
            try:
                parent_comment_id = int(reply_to)
            except (TypeError, ValueError) as error:
                raise ValueError(
                    "Bitbucket comment identities must be numeric"
                ) from error
        try:
            created = self._client.add_comment(
                self._ref,
                body,
                anchor=provider_anchor,
                parent_comment_id=parent_comment_id,
            )
        except BitbucketError as error:
            if parent_comment_id is None or error.status_code not in {400, 422}:
                raise
            created = self._client.add_comment(self._ref, body)
        result = _review_comment(created)
        if isinstance(created.get("id"), int):
            self._existing[marker] = {
                "id": created["id"],
                "version": created.get("version"),
            }
        return result


class BitbucketReviewSource:
    """Read Bitbucket's PR API into the provider-neutral review snapshot."""

    def __init__(self, client: BitbucketClient):
        self._client = client

    def fetch_snapshot(
        self,
        identity: PullRequestIdentity,
        *,
        intent: ReviewIntent = ReviewIntent.INITIAL,
        new_comment_ids=(),
    ) -> ReviewSnapshot:
        if identity.source != "bitbucket_pr":
            raise ValueError("Bitbucket review source requires a bitbucket_pr identity")
        connection_id = getattr(self._client, "base_url", None)
        if connection_id is not None and identity.connection_id != connection_id:
            raise ValueError("Pull request belongs to a different Bitbucket connection")
        ref = self._client.pull_request_ref(
            f"{identity.repository_id}#{identity.pull_request_id}"
        )
        context = self._client.pull_request_context(ref)
        comments = self._client.comments(ref)
        flattened = _flatten_comments(comments)
        new_ids = {str(value) for value in new_comment_ids}
        new_comments = [
            comment for comment in flattened if str(comment.get("id")) in new_ids
        ]
        found_ids = {str(comment.get("id")) for comment in new_comments}
        if new_ids - found_ids:
            raise ValueError(
                "A new comment ID was not present in the Bitbucket snapshot"
            )
        latest_request = max(
            (
                position
                for comment in flattened
                if (position := rereview_request_position(comment)) is not None
            ),
            default=(0, 0),
        )
        return _review_snapshot(
            context,
            intent,
            new_comments,
            comments,
            "",
            f"{latest_request[0]}-{latest_request[1]}",
            identity.connection_id,
        )


def _review_snapshot(
    context: PullRequestContext,
    intent: ReviewIntent,
    new_comments: list[dict[str, Any]],
    existing_comments: list[dict[str, Any]],
    diff: str,
    rereview_occurrence: str,
    connection_id: str,
) -> ReviewSnapshot:
    ref = context.ref
    details = context.details
    source_ref = details.get("fromRef") or {}
    target_ref = details.get("toRef") or {}
    return ReviewSnapshot(
        identity=PullRequestIdentity(
            source="bitbucket_pr",
            connection_id=connection_id,
            repository_id=f"{ref.project_key}:{ref.repository_slug}",
            pull_request_id=str(ref.pull_request_id),
        ),
        url=ref.url,
        title=str(details.get("title") or ref.external_id),
        description=str(details.get("description") or ""),
        state=str(details.get("state") or "OPEN").lower(),
        base_sha=_safe_latest_commit(target_ref),
        head_sha=_latest_commit(source_ref),
        commits=tuple(
            ReviewCommit(
                id=str(commit.get("id") or ""),
                message=str(commit.get("message") or ""),
                author=_author_label(commit.get("author") or {}),
            )
            for commit in context.commits
        ),
        changed_files=tuple(_changed_files(context.changes)),
        diff=diff,
        intent=intent,
        comments=tuple(
            _review_comment(comment) for comment in _flatten_comments(existing_comments)
        ),
        new_comments=tuple(_review_comment(comment) for comment in new_comments),
        rereview_occurrence=rereview_occurrence,
    )


def _review_comment(comment: dict[str, Any]) -> ReviewComment:
    comment_id = comment.get("id")
    if isinstance(comment_id, bool) or not isinstance(comment_id, (str, int)):
        raise TypeError("Bitbucket comments must have string or integer IDs")
    parent = comment.get("parent") or {}
    parent_id = parent.get("id") if isinstance(parent, dict) else None
    author = comment_author(comment)
    return ReviewComment(
        id=str(comment_id),
        body=comment_text(comment),
        author=_author_label(author),
        parent_id=str(parent_id) if parent_id is not None else None,
        created_at=str(comment.get("createdDate") or "") or None,
        revision=(
            str(comment.get("version"))
            if isinstance(comment.get("version"), (str, int))
            and not isinstance(comment.get("version"), bool)
            else None
        ),
    )


def _generated_comments(comments: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    generated = {}
    for comment in _flatten_comments(comments):
        marker = generated_marker(comment_text(comment))
        if marker and isinstance(comment.get("id"), int):
            generated[marker] = {
                "id": comment["id"],
                "version": comment.get("version"),
            }
    return generated


def _flatten_comments(comments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    flattened = []
    pending = list(comments)
    while pending:
        comment = pending.pop()
        flattened.append(comment)
        children = comment.get("comments")
        if isinstance(children, list):
            pending.extend(child for child in children if isinstance(child, dict))
    return flattened


def _safe_latest_commit(side: dict[str, Any]) -> str:
    try:
        return _latest_commit(side)
    except ValueError:
        return ""


def _diff_for_added_lines(added_lines: dict[str, frozenset[int]]) -> str:
    sections: list[str] = []
    for path, lines in added_lines.items():
        for line in sorted(lines):
            sections.extend(
                (
                    f"diff --git a/{path} b/{path}",
                    f"--- a/{path}",
                    f"+++ b/{path}",
                    f"@@ -0,0 +{line},1 @@",
                    "+added line",
                )
            )
    return "\n".join(sections)


def _changed_files(changes: list[dict[str, Any]]) -> list[str]:
    paths = []
    for change in changes:
        path = change.get("path") or change.get("srcPath") or {}
        value = path.get("toString") or path.get("displayId") or path.get("path")
        if isinstance(value, str):
            paths.append(value)
    return sorted(set(paths))


def _latest_commit(side: dict[str, Any]) -> str:
    value = side.get("latestCommit")
    if not isinstance(value, str) or not value:
        raise ValueError("Pull request metadata is missing a commit hash")
    return value


def _author_label(author: dict[str, Any]) -> str:
    for name in ("displayName", "name", "slug", "emailAddress"):
        value = author.get(name)
        if isinstance(value, str) and value:
            return value
    return "Unknown author"


def _numeric_id(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
