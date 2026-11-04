"""Portable contracts for one manual repository analysis or correction."""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from app.evaluations.models import EvaluationInput

RepositoryActionType = Literal[
    "code-review",
    "bug-search",
    "dead-code",
    "stale-experiments",
    "flaky-tests",
    "ci-optimization",
    "corrections",
    "change-evaluation",
] | Annotated[str, StringConstraints(pattern=r"^custom-[0-9a-f]{32}$")]

REPOSITORY_ACTION_OUTPUT_LIMIT = 16_000


class RepositoryActionOutput(BaseModel):
    """Bounded agent output, separate from the worker's final report."""

    model_config = ConfigDict(extra="forbid", strict=True)

    step_id: Literal["analyze", "correct"]
    stream: Literal["stdout", "stderr"]
    text: str = Field(max_length=REPOSITORY_ACTION_OUTPUT_LIMIT)


class RepositoryActionExecutionSpec(BaseModel):
    """Durable, provider-neutral description of a single repository action."""

    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal[1] = 1
    execution_id: str = Field(min_length=1)
    action_id: str = Field(min_length=1)
    attempt: int = Field(ge=1)
    repository: str = Field(min_length=1)
    repository_url: str = Field(min_length=1)
    action: RepositoryActionType
    prompt: str = Field(min_length=1, max_length=50000)
    agent: str = Field(min_length=1)
    timeout_minutes: int = Field(ge=1, le=120)
    base_branch: str = Field(min_length=1)
    base_sha: str | None = Field(default=None, pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    parent_report: str | None = None
    test_command: list[str] = Field(min_length=1)
    repository_test_settings: dict[str, Any] = Field(default_factory=dict)
    agent_provider: str = Field(min_length=1)
    evaluation: EvaluationInput | None = None

    @model_validator(mode="after")
    def validate_action_shape(self) -> RepositoryActionExecutionSpec:
        if (self.action == "change-evaluation") != (self.evaluation is not None):
            raise ValueError("Evaluation actions require frozen evaluation inputs")
        if self.evaluation is not None and self.evaluation.environment.ci is not None:
            raise ValueError("Resolve the CI deployment before admitting a worker")
        if self.evaluation is not None and self.evaluation.head_sha != self.base_sha:
            raise ValueError("Evaluation revision must match the pinned repository revision")
        if self.action == "corrections":
            if not self.base_sha or not self.parent_report:
                raise ValueError("Repository corrections require a pinned report and base SHA")
        elif self.parent_report is not None:
            raise ValueError("Repository analyses cannot include a parent report")
        if any(not item.strip() for item in self.test_command):
            raise ValueError("Repository test command arguments must be nonempty")
        return self


class DockerRepositoryActionContext(BaseModel):
    """Filtered worker configuration and names of injected secrets."""

    model_config = ConfigDict(extra="forbid", strict=True)

    control_plane_url: str
    configuration: dict[str, Any]
    credential_environment: list[str]
    git_username_environment: str | None = None
    git_password_environment: str | None = None
    git_push_username_environment: str | None = None
    git_push_password_environment: str | None = None
    repository_path: Literal["/workspace/repository"] = "/workspace/repository"
    workspace_root: Literal["/workspace/worktrees"] = "/workspace/worktrees"


class DockerRepositoryActionRequest(BaseModel):
    """One-shot bootstrap envelope consumed by Docker and Kubernetes workers."""

    model_config = ConfigDict(extra="forbid", strict=True)

    execution: RepositoryActionExecutionSpec
    docker: DockerRepositoryActionContext


class RemoteRepositoryActionSettings(BaseModel):
    """Portable worker settings shared by the Docker and Kubernetes adapters."""

    model_config = ConfigDict(extra="forbid", strict=True)

    image: str = "frog-agent-runner:latest"
    control_plane_url: str = "http://host.docker.internal:8000"
    timeout_seconds: float = Field(default=7200.0, gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def validate_runtime_settings(self) -> RemoteRepositoryActionSettings:
        from app.runtime.input import validate_control_plane_url

        validate_control_plane_url(self.control_plane_url)
        if not self.image.strip():
            raise ValueError("Repository action runner image must be nonempty")
        return self


class DockerRepositoryActionSettings(RemoteRepositoryActionSettings):
    executable: str = Field(default="docker", min_length=1, pattern=r"\S")


def validate_repository_action_environment_name(name: str) -> None:
    if not isinstance(name, str) or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) is None:
        raise ValueError("Repository action runtime environment names must be valid identifiers")


class RepositoryActionWorkerResult(BaseModel):
    """Validated worker result imported before its runtime is cleaned up."""

    model_config = ConfigDict(extra="forbid", strict=True)

    execution_id: str = Field(min_length=1)
    action_id: str = Field(min_length=1)
    attempt: int = Field(ge=1)
    status: Literal["SUCCESS", "FAILED"]
    base_sha: str | None = Field(default=None, pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    report: str | None = None
    branch: str | None = None
    commit_sha: str | None = Field(default=None, pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    branch_pushed: bool = False
    error: str | None = None

    @model_validator(mode="after")
    def validate_status(self) -> RepositoryActionWorkerResult:
        if self.status == "SUCCESS" and self.error is not None:
            raise ValueError("Successful repository actions cannot contain an error")
        if self.status == "FAILED" and not self.error:
            raise ValueError("Failed repository actions require an error")
        if self.status == "SUCCESS" and self.report is None:
            raise ValueError("Successful repository actions require a report or summary")
        if self.status == "SUCCESS" and self.base_sha is None:
            raise ValueError("Successful repository actions require a pinned base SHA")
        if self.branch_pushed and (not self.branch or not self.commit_sha):
            raise ValueError("A pushed repository branch requires its branch and commit SHA")
        if self.branch_pushed and self.status != "SUCCESS":
            raise ValueError("Failed repository actions cannot report a pushed branch")
        return self
