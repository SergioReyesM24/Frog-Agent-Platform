"""Portable contracts for isolated pull request review workers."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.agents.submission import ReviewSubmission
from app.reviews.contracts import (
    PullRequestIdentity,
    ReviewComment,
    ReviewCommit,
    ReviewIntent,
    ReviewSnapshot,
)
from app.workflows.models import Workflow


class ReviewSnapshotInput(BaseModel):
    """Strict JSON representation of the provider-neutral review snapshot."""

    model_config = ConfigDict(extra="forbid", strict=True)

    source: Literal["github_pr", "bitbucket_pr"]
    connection_id: str = Field(min_length=1)
    repository_id: str = Field(min_length=1)
    pull_request_id: str = Field(min_length=1)
    url: str
    title: str
    description: str
    state: str
    base_sha: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    head_sha: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    commits: list[dict[str, str]]
    changed_files: list[str]
    diff: str
    intent: ReviewIntent
    comments: list[dict[str, Any]] = Field(default_factory=list)
    new_comments: list[dict[str, Any]] = Field(default_factory=list)
    rereview_occurrence: str = "initial"

    @classmethod
    def from_snapshot(cls, snapshot: ReviewSnapshot) -> ReviewSnapshotInput:
        if snapshot.identity.source not in {"github_pr", "bitbucket_pr"}:
            raise ValueError("Remote review runtime supports GitHub and Bitbucket PRs")
        return cls(
            source=cast(Literal["github_pr", "bitbucket_pr"], snapshot.identity.source),
            connection_id=snapshot.identity.connection_id,
            repository_id=snapshot.identity.repository_id,
            pull_request_id=snapshot.identity.pull_request_id,
            url=snapshot.url,
            title=snapshot.title,
            description=snapshot.description,
            state=snapshot.state,
            base_sha=snapshot.base_sha,
            head_sha=snapshot.head_sha,
            commits=[vars(row) for row in snapshot.commits],
            changed_files=list(snapshot.changed_files),
            diff=snapshot.diff,
            intent=snapshot.intent,
            comments=[vars(row) for row in snapshot.comments],
            new_comments=[vars(row) for row in snapshot.new_comments],
            rereview_occurrence=snapshot.rereview_occurrence,
        )

    def to_snapshot(self) -> ReviewSnapshot:
        return ReviewSnapshot(
            identity=PullRequestIdentity(
                source=self.source,
                connection_id=self.connection_id,
                repository_id=self.repository_id,
                pull_request_id=self.pull_request_id,
            ),
            url=self.url,
            title=self.title,
            description=self.description,
            state=self.state,
            base_sha=self.base_sha,
            head_sha=self.head_sha,
            commits=tuple(ReviewCommit(**row) for row in self.commits),
            changed_files=tuple(self.changed_files),
            diff=self.diff,
            intent=self.intent,
            comments=tuple(ReviewComment(**row) for row in self.comments),
            new_comments=tuple(ReviewComment(**row) for row in self.new_comments),
            rereview_occurrence=self.rereview_occurrence,
        )


def workflow_version(workflow: Workflow) -> str:
    payload = workflow.model_dump(mode="json", by_alias=True, exclude_none=False)
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class ReviewExecutionSpec(BaseModel):
    """Durable, provider-neutral description of one review attempt."""

    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal[1] = 1
    execution_id: str = Field(min_length=1)
    attempt: int = Field(ge=1)
    repository_url: str = Field(min_length=1)
    snapshot: ReviewSnapshotInput
    workflow_id: str = Field(min_length=1)
    workflow_version: str = Field(pattern=r"^[0-9a-f]{64}$")
    workflow: Workflow
    reviewer_provider: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_identity(self) -> ReviewExecutionSpec:
        if self.workflow_id != self.workflow.name:
            raise ValueError("Workflow ID does not match the embedded workflow")
        if self.workflow_version != workflow_version(self.workflow):
            raise ValueError("Workflow version does not match the embedded workflow")
        return self


class DockerReviewContext(BaseModel):
    """Filtered worker settings and environment variable names, never values."""

    model_config = ConfigDict(extra="forbid", strict=True)

    control_plane_url: str
    configuration: dict[str, Any]
    credential_environment: list[str]
    git_username_environment: str | None = None
    git_password_environment: str | None = None
    repository_path: Literal["/workspace/repository"] = "/workspace/repository"
    workspace_path: Literal["/workspace/review"] = "/workspace/review"


class DockerReviewRequest(BaseModel):
    """One-shot HTTP bootstrap envelope for a remote review worker."""

    model_config = ConfigDict(extra="forbid", strict=True)

    execution: ReviewExecutionSpec
    docker: DockerReviewContext


class ReviewWorkerResult(BaseModel):
    """Validated result returned by a local or remote review worker."""

    model_config = ConfigDict(extra="forbid", strict=True)

    execution_id: str = Field(min_length=1)
    status: Literal["SUCCESS", "FAILED"]
    submission: ReviewSubmission | None = None
    base_sha: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    head_sha: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    error: str | None = None
    publication_diff: str | None = None

    @model_validator(mode="after")
    def validate_status(self) -> ReviewWorkerResult:
        if self.status == "SUCCESS" and (self.submission is None or self.error is not None):
            raise ValueError("Successful review results require a submission only")
        if self.status == "FAILED" and (self.submission is not None or self.error is None):
            raise ValueError("Failed review results require an error only")
        return self
