"""Provider-neutral pull request review identity, snapshots, and publishing policy."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from app.agents.submission import ReviewSubmission
from app.reviews.diff_locations import added_lines_from_diff

_MARKER_PREFIX = "agent-review"
_MARKER = re.compile(r"<!-- (?:agent-review|codex-review):v1:([A-Za-z0-9_.:-]+) -->")
_MAX_FINDINGS = 5
_SEVERITY_LABELS = {"HIGH": "Alta", "MEDIUM": "Media", "LOW": "Baja"}


@dataclass(frozen=True)
class PullRequestIdentity:
    """Opaque provider and repository identity for one pull request."""

    source: str
    connection_id: str
    repository_id: str
    pull_request_id: str

    def __post_init__(self) -> None:
        if any(
            not isinstance(value, str) or not value
            for value in (
                self.source,
                self.connection_id,
                self.repository_id,
                self.pull_request_id,
            )
        ):
            raise ValueError("Pull request identity fields must be nonempty strings")


class ReviewIntent(str, Enum):
    INITIAL = "initial"
    COMMENT_RESPONSE = "comment_response"
    REREVIEW = "rereview"


@dataclass(frozen=True)
class ReviewComment:
    id: str
    body: str
    author: str = ""
    parent_id: str | None = None
    created_at: str | None = None
    location: str = "timeline"
    revision: str | None = None


def review_comment_state(comments: Iterable[ReviewComment]) -> frozenset[ReviewComment]:
    """Compare normalized comments independent of provider ordering."""
    return frozenset(comments)


@dataclass(frozen=True)
class ReviewCommit:
    id: str
    message: str = ""
    author: str = ""


@dataclass(frozen=True)
class ReviewSnapshot:
    identity: PullRequestIdentity
    url: str
    title: str
    description: str
    state: str
    base_sha: str
    head_sha: str
    commits: tuple[ReviewCommit, ...]
    changed_files: tuple[str, ...]
    diff: str
    intent: ReviewIntent
    comments: tuple[ReviewComment, ...] = ()
    new_comments: tuple[ReviewComment, ...] = ()
    rereview_occurrence: str = "initial"


def require_same_review_revision(
    expected_base_sha: str, expected_head_sha: str, snapshot: ReviewSnapshot
) -> None:
    """Reject stale or closed PR snapshots before a provider writes comments."""
    if not expected_base_sha or not expected_head_sha:
        raise RuntimeError(
            "Review snapshot is missing a verified base or head revision"
        )
    if snapshot.state.lower() != "open":
        raise RuntimeError(
            "Pull request closed during review; review was not published"
        )
    if (
        not snapshot.base_sha
        or not snapshot.head_sha
        or snapshot.base_sha != expected_base_sha
        or snapshot.head_sha != expected_head_sha
    ):
        raise RuntimeError(
            "Pull request revision changed during review; retry with a fresh snapshot"
        )


@dataclass(frozen=True)
class ReviewAnchor:
    """A neutral file and added-line location; providers choose their wire shape."""

    path: str
    line: int


class ReviewSource(Protocol):
    def fetch_snapshot(
        self,
        identity: PullRequestIdentity,
        *,
        intent: ReviewIntent = ReviewIntent.INITIAL,
        new_comment_ids: Iterable[str] = (),
    ) -> ReviewSnapshot: ...


class ReviewPublisherPort(Protocol):
    def validate_snapshot(self, snapshot: ReviewSnapshot) -> None: ...

    def correction_prompt(self, snapshot: ReviewSnapshot) -> str: ...

    def rereview_prompt(self, snapshot: ReviewSnapshot) -> str: ...

    def upsert_comment(
        self,
        snapshot: ReviewSnapshot,
        marker: str,
        body: str,
        *,
        anchor: ReviewAnchor | None = None,
        reply_to: str | None = None,
    ) -> ReviewComment: ...


class CodeReviewPublisher:
    """Apply shared review filtering, rendering, and idempotency to any PR source."""

    def publish(
        self,
        snapshot: ReviewSnapshot,
        review: ReviewSubmission | dict,
        port: ReviewPublisherPort,
    ) -> None:
        submitted = (
            review
            if isinstance(review, ReviewSubmission)
            else ReviewSubmission.model_validate(review)
        )
        port.validate_snapshot(snapshot)
        expected = {comment.id for comment in snapshot.new_comments}
        responses: dict[str, str] = {}
        for response in submitted.responses:
            comment_id = str(response.comment_id)
            if comment_id not in expected:
                unexpected = (
                    str(int(comment_id)) if comment_id.isdecimal() else repr(comment_id)
                )
                raise ValueError(
                    "Review responses must reference new pull request comments "
                    f"(unexpected IDs: [{unexpected}])"
                )
            responses[comment_id] = response.text
        if (
            snapshot.intent is ReviewIntent.COMMENT_RESPONSE
            and snapshot.new_comments
            and not responses
        ):
            latest = snapshot.new_comments[-1]
            responses[latest.id] = (
                "He revisado los cambios a raíz de tu comentario.\n\n"
                f"{submitted.summary.strip()}"
            )

        findings = _publishable_findings(submitted.findings)
        added_lines = added_lines_from_diff(snapshot.diff)
        if snapshot.intent is ReviewIntent.INITIAL or not snapshot.new_comments:
            port.upsert_comment(
                snapshot,
                "summary",
                _render_summary(submitted.summary, findings, snapshot),
            )
        for finding in findings:
            marker = _finding_id(finding)
            port.upsert_comment(
                snapshot,
                marker,
                _render_finding(finding, marker, port.correction_prompt(snapshot)),
                anchor=_finding_anchor(finding, added_lines),
            )
        for comment_id, response_text in responses.items():
            marker = f"response-{_marker_token(comment_id)}"
            body = f"<!-- {_MARKER_PREFIX}:v1:{marker} -->\n{response_text.strip()}"
            port.upsert_comment(snapshot, marker, body, reply_to=comment_id)

        rereview_marker = f"rereview-{_marker_token(snapshot.rereview_occurrence)}"
        prompt = (
            f"<!-- {_MARKER_PREFIX}:v1:{rereview_marker} -->\n"
            f"{port.rereview_prompt(snapshot)}"
        )
        port.upsert_comment(snapshot, rereview_marker, prompt)


def generated_marker(body: str) -> str | None:
    match = _MARKER.search(body)
    return match.group(1) if match else None


def _publishable_findings(findings) -> list[dict]:
    return [
        finding.model_dump(mode="json", exclude_unset=True)
        for finding in findings
        if finding.severity in {"HIGH", "MEDIUM"} and finding.confidence >= 0.8
    ][:_MAX_FINDINGS]


def _finding_id(finding: dict) -> str:
    identity = {
        key: finding.get(key)
        for key in ("title", "category", "path", "line", "evidence")
    }
    payload = json.dumps(identity, sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _render_summary(
    summary: str, findings: list[dict], snapshot: ReviewSnapshot
) -> str:
    if not findings:
        outcome = "Sin hallazgos relevantes."
    else:
        outcome = "\n".join(
            f"- {finding['title']} — importancia: "
            f"{_SEVERITY_LABELS[finding['severity']].lower()}"
            for finding in findings
        )
    return (
        f"<!-- {_MARKER_PREFIX}:v1:summary -->\n"
        "**Revisión automática de código**\n\n"
        f"Commit revisado: `{snapshot.head_sha}`\n\n"
        f"{summary.strip()}\n\n{outcome}"
    )


def _render_finding(finding: dict, marker: str, correction_prompt: str) -> str:
    path = finding.get("path") or ""
    line = finding.get("line")
    location = f"{path}:{line}" if path and isinstance(line, int) else path or "General"
    evidence = finding.get("evidence") or []
    paragraphs = []
    impact = finding.get("impact") or ""
    if isinstance(impact, str) and impact.strip():
        paragraphs.append(impact.strip())
    evidence_text = " ".join(part.strip() for part in evidence if part.strip())
    if evidence_text and (path or line):
        paragraphs.append(f"La causa está en `{location}`: {evidence_text}")
    elif evidence_text:
        paragraphs.append(evidence_text)
    elif path or line:
        paragraphs.append(f"El cambio relevante está en `{location}`.")
    suggestion = finding.get("suggestion")
    if isinstance(suggestion, str) and suggestion.strip():
        paragraphs.append(f"Se podría corregir así: {suggestion.strip()}")
    sections = [
        (
            f"<!-- {_MARKER_PREFIX}:v1:{marker} -->\n"
            f"<!-- {_MARKER_PREFIX}:v1:fix:{marker} -->\n**{finding['title']}**"
        ),
        *paragraphs,
        f"Importancia: {_SEVERITY_LABELS[finding['severity']]}.",
        correction_prompt,
    ]
    return "\n\n".join(sections)


def _finding_anchor(
    finding: dict, added_lines: dict[str, frozenset[int]]
) -> ReviewAnchor | None:
    path = finding.get("path")
    line = finding.get("line")
    if (
        not isinstance(path, str)
        or isinstance(line, bool)
        or not isinstance(line, int)
        or line not in added_lines.get(path, ())
    ):
        return None
    return ReviewAnchor(path, line)


def _marker_token(value: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9_.:-]+", value):
        return value
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]
