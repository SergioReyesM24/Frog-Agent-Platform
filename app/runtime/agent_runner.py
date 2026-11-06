"""Run one complete, serializable task workflow outside the control process."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import sys
import tempfile
import threading
from collections.abc import Callable, Mapping
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Final, Literal, Protocol
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from app.domain import RunIdentity, WorkItem, WorkKind
from app.evidence.models import EvidenceBundle, EvidenceStatus, LogRecord
from app.repositories.git.workspace import GitWorkspace
from app.repositories.retention import WorkspaceRetention, WorkspaceRetentionError
from app.run_registry import RunRegistry
from app.runtime.async_bridge import run_coroutine_sync
from app.runtime.events import EVENT_MARKER, RunnerEvent, RunnerEventEmitter
from app.runtime.process_runner import ProcessRequest, ProcessRunner, RunCancelled
from app.runtime.redaction import redact_output
from app.runtime.task_runtime import (
    ObservationPaused,
    RuntimeHandle,
    RuntimeStatus,
    TaskRuntimeBackend,
)
from app.storage.persistence import RunStore, TaskExecutionAttemptConflict
from app.workflows.models import Workflow
from app.workflows.tasks import TaskExecutionPlan, TaskReporter

LOGGER = logging.getLogger(__name__)

DEFAULT_AGENT_RUNNER_IMAGE: Final = "frog-agent-runner:latest"


def validate_agent_runner_image(value: Any) -> str:
    """Validate an image reference before passing it as a Docker argument."""
    if not isinstance(value, str) or not value:
        raise ValueError("Agent runner image must be a nonempty string")
    if value.startswith("-") or any(
        character.isspace() or ord(character) < 32 or 127 <= ord(character) <= 159
        for character in value
    ):
        raise ValueError("Agent runner image must not contain whitespace or control characters and must not start with '-'")
    return value


def _configured_runner_image(
    configuration: Mapping[str, Any], repository: str
) -> str | None:
    settings = configuration.get("agent_runner", {})
    if not isinstance(settings, Mapping):
        raise TypeError("agent_runner must be an object")
    if settings.get("backend", "local") not in {"docker", "kubernetes"}:
        return None

    repositories = configuration.get("repositories", {})
    if not isinstance(repositories, Mapping):
        raise TypeError("repositories must be an object")
    repository_settings = repositories.get(repository, {})
    if not isinstance(repository_settings, Mapping):
        raise TypeError(f"repositories.{repository} must be an object")
    if "runner_image" in repository_settings:
        image = repository_settings["runner_image"]
    else:
        image = settings.get("image", DEFAULT_AGENT_RUNNER_IMAGE)
    return validate_agent_runner_image(image)


class EvidenceRecordInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    timestamp: str | None = None
    level: str | None = None
    service: str | None = None
    logger: str | None = None
    message: str | None = None
    session_id: str | None = None
    trace_id: str | None = None
    span_id: str | None = None


class EvidenceInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    status: EvidenceStatus
    source: str | None = None
    identifiers: dict[str, list[str]]
    records: list[EvidenceRecordInput]
    human_url: str | None = None
    error: str | None = None
    retrieved_at: str

    @classmethod
    def from_bundle(cls, bundle: EvidenceBundle | None) -> EvidenceInput | None:
        if bundle is None:
            return None
        return cls(
            status=bundle.status,
            source=bundle.source,
            identifiers=bundle.identifiers,
            records=[EvidenceRecordInput.model_validate(vars(row)) for row in bundle.records],
            human_url=bundle.human_url,
            error=bundle.error,
            retrieved_at=bundle.retrieved_at,
        )

    def to_bundle(self) -> EvidenceBundle:
        return EvidenceBundle(
            status=self.status,
            source=self.source,
            identifiers=self.identifiers,
            records=[LogRecord(**record.model_dump()) for record in self.records],
            human_url=self.human_url,
            error=self.error,
            retrieved_at=self.retrieved_at,
        )


class WorkItemInput(BaseModel):
    """JSON representation of the domain data the worker needs."""

    model_config = ConfigDict(extra="forbid", strict=True)

    source: Literal["jira", "linear", "native_api"]
    external_id: str
    type: str
    state: str
    title: str
    description: str
    kind: WorkKind
    connection_id: str
    source_revision: str | None = None
    source_metadata: dict[str, Any] = Field(default_factory=dict)
    evidence: EvidenceInput | None = None
    comments: list[str] = Field(default_factory=list)

    @classmethod
    def from_work_item(cls, item: WorkItem) -> WorkItemInput:
        if item.source == "jira":
            source_literal: Literal["jira", "linear", "native_api"] = "jira"
        elif item.source == "linear":
            source_literal = "linear"
        elif item.source == "native_api":
            source_literal = "native_api"
        else:
            raise ValueError(f"AgentRunner does not support source {item.source!r}")
        return cls(
            source=source_literal,
            external_id=item.external_id,
            type=item.type,
            state=item.state,
            title=item.title,
            description=item.description,
            kind=item.kind,
            connection_id=item.connection_id,
            source_revision=item.source_revision,
            source_metadata={
                key: value
                for key, value in item.source_metadata.items()
                if key not in {"bug_followup", "bug_followup_id"}
            },
            evidence=EvidenceInput.from_bundle(item.evidence),
            comments=list(item.comments),
        )

    def to_work_item(
        self,
        workspace: Path,
        *,
        repository: str,
        base_branch: str,
        branch: str,
    ) -> WorkItem:
        return WorkItem(
            source=self.source,
            external_id=self.external_id,
            type=self.type,
            state=self.state,
            title=self.title,
            description=self.description,
            repository=repository,
            branch=branch,
            workspace=workspace,
            kind=self.kind,
            connection_id=self.connection_id,
            base_branch=base_branch,
            source_revision=self.source_revision,
            source_metadata=self.source_metadata,
            evidence=self.evidence.to_bundle() if self.evidence is not None else None,
            comments=tuple(self.comments),
        )


class FollowupWorkspaceIdentity(BaseModel):
    """Portable identity checks for a workspace retained by the local runtime."""

    model_config = ConfigDict(extra="forbid", strict=True)

    base_branch: str
    branch: str
    repository: str


def _workflow_version(workflow: Workflow) -> str:
    payload = workflow.model_dump(mode="json", by_alias=True, exclude_none=False)
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class LocalRunnerContext(BaseModel):
    """Filesystem and runtime configuration available only to LocalAgentRunner."""

    model_config = ConfigDict(extra="forbid", strict=True)

    config_path: Path
    config_root: Path
    repository_path: Path
    workspace_root: Path
    ticket_env_source: Path
    repository_source: str | None = None
    default_branch_prefix: str
    command_timeout: float
    credential_source: Literal["none", "repository_config", "bitbucket_environment"]
    control_plane_url: str | None = None

    @classmethod
    def from_task(
        cls,
        git: GitWorkspace,
        repository_name: str,
        configuration: Mapping[str, Any],
        source: str,
        config_path: Path,
        config_root: Path,
        control_plane_url: str | None = None,
    ) -> LocalRunnerContext:
        repositories = configuration.get("repositories", {})
        repository_settings = (
            repositories.get(repository_name)
            if isinstance(repositories, Mapping)
            else None
        )
        configured_credentials = (
            isinstance(repository_settings, Mapping)
            and repository_settings.get("credentials") is not None
        )
        credential_source: Literal[
            "none", "repository_config", "bitbucket_environment"
        ]
        if git.git_credentials is None:
            credential_source = "none"
        elif configured_credentials:
            credential_source = "repository_config"
        elif source == "jira":
            credential_source = "bitbucket_environment"
        else:
            raise ValueError(
                "Git credentials for this repository cannot be reconstructed in the runner"
            )
        return cls(
            config_path=config_path.resolve(),
            config_root=config_root.resolve(),
            repository_path=git.repo,
            workspace_root=git.workspace_root,
            ticket_env_source=git.ticket_env_source,
            repository_source=git.url,
            default_branch_prefix=git.default_branch_prefix,
            command_timeout=git.command_timeout,
            credential_source=credential_source,
            control_plane_url=control_plane_url,
        )


class ConversationContinuation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    session_id: str = Field(min_length=1)
    provider_session_id: str = Field(min_length=1)
    checkpoint_execution_id: str = Field(min_length=1)
    previous_execution_id: str = Field(min_length=1)
    agent_role: str = Field(min_length=1)
    message: str = Field(min_length=1, max_length=100_000)


AGENT_EXECUTION_SPEC_SCHEMA_VERSION: Final = 2


class UnsupportedAgentExecutionSpecVersion(ValueError):
    """A persisted task spec uses a schema this worker cannot execute."""


def require_supported_agent_execution_spec_version(value: Any) -> None:
    if not isinstance(value, Mapping):
        return
    version = value.get("schema_version")
    if version != AGENT_EXECUTION_SPEC_SCHEMA_VERSION:
        raise UnsupportedAgentExecutionSpecVersion(
            f"Unsupported AgentExecutionSpec schema_version={version!r}; "
            f"expected {AGENT_EXECUTION_SPEC_SCHEMA_VERSION}"
        )


class AgentExecutionSpec(BaseModel):
    """Portable, durable description of one complete task execution."""

    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal[2]
    execution_id: str = Field(min_length=1)
    attempt: int = Field(ge=1)
    repository: str = Field(min_length=1)
    repository_url: str | None
    base_branch: str = Field(min_length=1)
    base_commit_sha: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    start_commit_sha: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    expected_remote_head_sha: str | None = Field(
        pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$"
    )
    remote_head_observed: bool
    work_item: WorkItemInput
    workflow_id: str = Field(min_length=1)
    workflow_version: str = Field(pattern=r"^[0-9a-f]{64}$")
    workflow: Workflow
    test_command: list[str]
    agent_provider: dict[str, str] = Field(default_factory=dict)
    branch_name: str | None = None
    followup_finding: dict[str, Any] | None = None
    followup_id: int | None = None
    followup_workspace: FollowupWorkspaceIdentity | None = None
    protected_regression_tests: list[dict[str, str]] = Field(default_factory=list)
    continuation: ConversationContinuation | None = None
    runner_image: str | None = None

    @field_validator("runner_image")
    @classmethod
    def validate_runner_image(cls, value: str | None) -> str | None:
        return validate_agent_runner_image(value) if value is not None else None

    @model_validator(mode="before")
    @classmethod
    def reject_unsupported_schema_version(cls, value: Any) -> Any:
        require_supported_agent_execution_spec_version(value)
        return value

    @model_validator(mode="after")
    def validate_snapshot_identity(self) -> AgentExecutionSpec:
        if self.workflow_id != self.workflow.name:
            raise ValueError("Workflow ID does not match the embedded workflow")
        if self.workflow_version != _workflow_version(self.workflow):
            raise ValueError("Workflow version does not match the embedded workflow")
        if self.remote_head_observed:
            expected_start = self.expected_remote_head_sha or self.base_commit_sha
            if self.start_commit_sha != expected_start:
                raise ValueError(
                    "Start commit does not match the persisted remote branch snapshot"
                )
        elif self.expected_remote_head_sha is not None:
            raise ValueError("An unobserved remote branch cannot have an expected head")
        if self.continuation is not None:
            if self.followup_workspace is not None or self.followup_finding is not None or not self.branch_name:
                raise ValueError("Conversation continuation requires a branch and cannot bind a legacy follow-up")
            if self.agent_provider.get(self.continuation.agent_role) != "codex_cli":
                raise ValueError("Cold conversation continuation currently requires Codex")
        if (
            self.repository_url is not None
            and _portable_repository_url(self.repository_url) != self.repository_url
        ):
            raise ValueError("Repository URL must identify a portable Git remote")
        return self

    @classmethod
    def from_task(
        cls,
        item: WorkItem,
        plan: TaskExecutionPlan,
        git: GitWorkspace,
        configuration: Mapping[str, Any],
        *,
        base_commit_sha: str,
        start_commit_sha: str,
        expected_remote_head_sha: str | None,
        remote_head_observed: bool,
        execution_id: str,
        attempt: int,
        branch_name: str | None = None,
        protected_regression_tests: list[dict[str, str]] | None = None,
        followup_workspace: FollowupWorkspaceIdentity | None = None,
    ) -> AgentExecutionSpec:
        repository_url = _portable_repository_url(git.url)
        providers = _agent_providers(plan.workflow, configuration, item.kind)
        workflow_version = _workflow_version(plan.workflow)
        runner_image = _configured_runner_image(configuration, item.repository)
        return cls(
            schema_version=AGENT_EXECUTION_SPEC_SCHEMA_VERSION,
            execution_id=execution_id,
            attempt=attempt,
            repository=item.repository,
            repository_url=repository_url,
            base_branch=git.base_branch,
            base_commit_sha=base_commit_sha,
            start_commit_sha=start_commit_sha,
            expected_remote_head_sha=expected_remote_head_sha,
            remote_head_observed=remote_head_observed,
            work_item=WorkItemInput.from_work_item(item),
            workflow_id=plan.workflow.name,
            workflow_version=workflow_version,
            workflow=plan.workflow,
            test_command=list(plan.test_command),
            agent_provider=providers,
            branch_name=branch_name if branch_name is not None else plan.branch_name,
            followup_finding=(
                dict(plan.followup_finding)
                if plan.followup_finding is not None
                else None
            ),
            followup_id=plan.followup_id,
            followup_workspace=followup_workspace,
            protected_regression_tests=protected_regression_tests or [],
            runner_image=runner_image,
        )

    def to_task_plan(self) -> TaskExecutionPlan:
        from app.workflows.plans import bug_execution_plan

        return TaskExecutionPlan(
            workflow_route=None,
            workflow=self.workflow,
            test_command=tuple(self.test_command),
            branch_name=self.branch_name,
            bug_execution=bug_execution_plan(self.work_item.kind, self.workflow),
            followup_finding=self.followup_finding,
            followup_id=self.followup_id,
        )


class LocalAgentRunnerRequest(BaseModel):
    """Process-local envelope; its context is never stored as execution data."""

    model_config = ConfigDict(extra="forbid", strict=True)

    execution: AgentExecutionSpec
    local: LocalRunnerContext


class DockerRunnerContext(BaseModel):
    """Container-side paths and sanitized runtime configuration for one task."""

    model_config = ConfigDict(extra="forbid", strict=True)

    control_plane_url: str | None = None
    configuration: dict[str, Any]
    credential_environment: list[str]
    runtime_environment: list[str] = Field(default_factory=list)
    ticket_environment: list[str] = Field(default_factory=list)
    git_author_name: str
    git_author_email: str
    config_root: Literal["/opt/frog-agent"] = "/opt/frog-agent"
    repository_path: Literal["/workspace/repository"] = "/workspace/repository"
    workspace_root: Literal["/workspace/worktrees"] = "/workspace/worktrees"
    default_branch_prefix: str = "agent"
    command_timeout: float = 180
    credential_source: Literal["none", "repository_config", "bitbucket_environment"]


class DockerAgentRunnerRequest(BaseModel):
    """Worker envelope that contains no host paths or credential values."""

    model_config = ConfigDict(extra="forbid", strict=True)

    execution: AgentExecutionSpec
    docker: DockerRunnerContext
    checkpoint: dict[str, Any] | None = None


class AgentRunner(Protocol):
    """Execute a portable task spec using one backend's runtime context."""

    runtime_backend: str
    runtime_id: str | None

    def run(
        self,
        execution: AgentExecutionSpec,
        local: LocalRunnerContext,
        *,
        registry: RunRegistry | None = None,
        event_handler: Any | None = None,
    ) -> bool: ...


class LocalWorkspaceProvider:
    """Bind a persisted local checkout without exposing its path to the spec."""

    def acquire(
        self,
        git: GitWorkspace,
        retention: WorkspaceRetention,
        item: WorkItem,
        execution: AgentExecutionSpec,
    ) -> tuple[GitWorkspace, str | None]:
        followup = execution.followup_workspace
        try:
            git, branch = retention.bind_registered_workspace(
                git,
                item.external_id,
                execution.branch_name,
                require_existing=followup is not None,
            )
        except WorkspaceRetentionError as error:
            from app.repositories.git.workspace import GitError

            raise GitError("repository", str(error)) from error
        if followup is not None and (
            followup.repository != execution.repository
            or followup.base_branch != execution.base_branch
            or branch != followup.branch
        ):
            from app.repositories.git.workspace import GitError

            raise GitError(
                "repository",
                "The issue no longer resolves to the workspace used by its completed review",
            )
        return git, branch


class _RegistryEventChannel:
    """Commit events in order before advancing the cursor or updating live views."""

    def __init__(
        self,
        token: str,
        registry: RunRegistry | None,
        identity: RunIdentity,
        execution_id: str,
        *,
        expose_workspace: bool = True,
        event_handler: Any | None = None,
    ) -> None:
        self._prefix = f"{EVENT_MARKER}{token}:"
        self._registry = registry
        self._identity = identity
        self._execution_id = execution_id
        self._expose_workspace = expose_workspace
        self._event_handler = event_handler
        self._buffer = ""
        self._pending: dict[int, RunnerEvent] = {}
        self.error: dict[str, Any] | None = None
        self.last_sequence = 0
        self.persistence_error: str | None = None

    def on_output(self, stream: str, text: str) -> None:
        if stream != "stdout":
            return
        self._buffer += text
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            self._consume(line)
        if len(self._buffer) > 1_000_000:
            LOGGER.warning("Discarding oversized AgentRunner output line")
            self._buffer = ""

    def finish(self) -> None:
        if self._buffer:
            self._consume(self._buffer)
            self._buffer = ""
        # Retry a transient final write even when no more stdout will arrive.
        for _ in range(3):
            if not self._pending:
                break
            self._drain()

    def _consume(self, line: str) -> None:
        marker = line.find(self._prefix)
        if marker < 0:
            if line.strip():
                LOGGER.info("AgentRunner: %s", redact_output(line))
            return
        if marker:
            LOGGER.info("AgentRunner: %s", redact_output(line[:marker]))
        try:
            event = RunnerEvent.model_validate_json(line[marker + len(self._prefix):])
        except (TypeError, ValueError):
            LOGGER.warning("Ignoring invalid AgentRunner event")
            return
        if event.execution_id != self._execution_id:
            LOGGER.warning("Ignoring AgentRunner event for another execution")
            return
        if event.type == "registry" and event.payload.get("identity") != {
            "source": self._identity.source,
            "connection_id": self._identity.connection_id,
            "external_id": self._identity.external_id,
        }:
            LOGGER.warning("Ignoring AgentRunner event for a different work item")
            return
        if event.sequence <= self.last_sequence:
            return
        previous = self._pending.get(event.sequence)
        if previous is not None and previous != event:
            self.persistence_error = "Runner event sequence was reused with new data"
            return
        self._pending[event.sequence] = event
        self._drain()

    def _drain(self) -> None:
        while self._pending:
            sequence = min(self._pending)
            event = self._pending[sequence]
            if sequence != self.last_sequence + 1:
                self.persistence_error = "Runner event sequence has a gap"
                return
            try:
                if self._event_handler is not None:
                    projected = self._event_handler(event.model_dump(mode="json"))
                    if isinstance(projected, Mapping):
                        event = RunnerEvent.model_validate(projected)
            except Exception as error:
                self.persistence_error = redact_output(str(error))[-1000:]
                LOGGER.exception("Could not persist AgentRunner event")
                return
            self.last_sequence = sequence
            del self._pending[sequence]
            self._apply_live_event(event)
        self.persistence_error = None

    def _apply_live_event(self, event: RunnerEvent) -> None:
        data = event.payload
        if event.type == "runner_error":
            self.error = dict(data)
            return
        if event.type != "registry" or self._registry is None:
            return
        try:
            operation = data.get("operation")
            if operation == "update":
                fields = dict(data.get("fields", {}))
                if not self._expose_workspace:
                    fields.pop("workspace", None)
                self._registry.update(self._identity, data["phase"], **fields)
            elif operation == "event":
                self._registry.event(self._identity, data["message"])
            elif operation == "workflow_event":
                self._registry.workflow_event(self._identity, data["change"])
            elif operation == "finish":
                self._registry.finish(self._identity, data["status"], data.get("error"))
        except (KeyError, TypeError, ValueError):
            LOGGER.exception("Could not apply AgentRunner event to server registry")


class LocalAgentRunner:
    """Launch the shared Python runner process and relay its safe status events."""

    runtime_backend = "local"
    runtime_id: str | None = None

    def __init__(
        self,
        process_runner: ProcessRunner | None = None,
        *,
        python_executable: str | None = None,
        shutdown_event: threading.Event | None = None,
    ) -> None:
        self._process_runner = process_runner or ProcessRunner()
        self._python_executable = python_executable or sys.executable
        self._shutdown_event = shutdown_event

    def run(
        self,
        execution: AgentExecutionSpec,
        local: LocalRunnerContext,
        *,
        registry: RunRegistry | None = None,
        event_handler: Any | None = None,
    ) -> bool:
        item = execution.work_item
        identity = RunIdentity(item.source, item.connection_id, item.external_id)
        token = secrets.token_urlsafe(24)
        channel = _RegistryEventChannel(
            token,
            registry,
            identity,
            execution.execution_id,
            event_handler=event_handler,
        )
        cancel_event = (
            registry.cancellation_event(identity) if registry is not None else None
        )
        stop_events = tuple(
            event
            for event in (cancel_event, self._shutdown_event)
            if event is not None
        )
        with tempfile.TemporaryDirectory(prefix="frog-agent-runner-") as directory:
            cancel_file = Path(directory) / "cancel"
            stop_watcher = threading.Event()

            def watch_cancellation() -> None:
                if not stop_events:
                    return
                while not stop_watcher.wait(0.05):
                    if any(event.is_set() for event in stop_events):
                        cancel_file.touch(exist_ok=True)
                        return

            watcher = threading.Thread(
                target=watch_cancellation,
                name="agent-runner-cancellation",
                daemon=True,
            )
            watcher.start()
            try:
                result = run_coroutine_sync(
                    self._process_runner.run(
                        ProcessRequest(
                            executable=self._python_executable,
                            args=[
                                "-m",
                                "app.runner",
                                "--event-token",
                                token,
                                "--cancel-file",
                                str(cancel_file),
                                "--owner-pid",
                                str(os.getpid()),
                            ],
                            cwd=Path(__file__).resolve().parents[2],
                            stdin=LocalAgentRunnerRequest(
                                execution=execution, local=local
                            ).model_dump_json(),
                            on_output=channel.on_output,
                        )
                    )
                )
            finally:
                stop_watcher.set()
                watcher.join(timeout=1)
                channel.finish()

        if channel.persistence_error is not None:
            from app.repositories.git.workspace import GitError

            raise GitError("persistence", channel.persistence_error)
        if channel.error is not None:
            phase = channel.error.get("phase")
            message = channel.error.get("message")
            if isinstance(phase, str) and isinstance(message, str):
                from app.repositories.git.workspace import GitError

                raise GitError(phase, message)
        if result.exit_code == 0:
            return True
        if result.exit_code == 1:
            return False
        details = result.stderr.strip() or "AgentRunner process failed"
        from app.repositories.git.workspace import GitError

        raise GitError("workflow", details[-4000:])


class RunnerRunRegistry(RunRegistry):
    """Child-process registry that mirrors only lifecycle metadata to its parent."""

    def __init__(self, emitter: RunnerEventEmitter) -> None:
        super().__init__()
        self._emitter = emitter

    def _emit(self, payload: Mapping[str, Any]) -> None:
        self._emitter.emit("registry", payload)

    def update(
        self,
        issue_key: str | RunIdentity,
        phase: str,
        *,
        source: str = "default",
        connection_id: str = "default",
        **fields: Any,
    ) -> None:
        super().update(
            issue_key, phase, source=source, connection_id=connection_id, **fields
        )
        identity = _as_identity(issue_key, source, connection_id)
        safe_fields = {key: value for key, value in fields.items() if key != "workspace"}
        self._emit(
            {
                "operation": "update",
                "identity": _identity_payload(identity),
                "phase": phase,
                "fields": safe_fields,
            }
        )

    def event(
        self,
        issue_key: str | RunIdentity,
        message: str,
        *,
        source: str = "default",
        connection_id: str = "default",
    ) -> None:
        super().event(issue_key, message, source=source, connection_id=connection_id)
        identity = _as_identity(issue_key, source, connection_id)
        self._emit(
            {
                "operation": "event",
                "identity": _identity_payload(identity),
                "message": message,
            }
        )

    def workflow_event(
        self,
        issue_key: str | RunIdentity,
        change: dict[str, Any],
        *,
        source: str = "default",
        connection_id: str = "default",
    ) -> None:
        super().workflow_event(
            issue_key, change, source=source, connection_id=connection_id
        )
        identity = _as_identity(issue_key, source, connection_id)
        self._emit(
            {
                "operation": "workflow_event",
                "identity": _identity_payload(identity),
                "change": change,
            }
        )

    def finish(
        self,
        issue_key: str | RunIdentity,
        status: str,
        error: str | None = None,
        *,
        source: str = "default",
        connection_id: str = "default",
    ) -> None:
        super().finish(
            issue_key, status, error, source=source, connection_id=connection_id
        )
        identity = _as_identity(issue_key, source, connection_id)
        self._emit(
            {
                "operation": "finish",
                "identity": _identity_payload(identity),
                "status": status,
                "error": error,
            }
        )


def _as_identity(
    issue_key: str | RunIdentity, source: str, connection_id: str
) -> RunIdentity:
    if isinstance(issue_key, RunIdentity):
        return issue_key
    return RunIdentity(source, connection_id, issue_key)


def _identity_payload(identity: RunIdentity) -> dict[str, str]:
    return {
        "source": identity.source,
        "connection_id": identity.connection_id,
        "external_id": identity.external_id,
    }


def _portable_repository_url(url: str | None) -> str | None:
    if url is None:
        return None
    from urllib.parse import urlsplit

    remote = urlsplit(url)
    if (
        remote.scheme == "file"
        or PurePosixPath(url).is_absolute()
        or PureWindowsPath(url).is_absolute()
        or (
            len(remote.scheme) == 1 and len(url) > 2 and url[1] == ":"
        )
    ):
        return None
    if remote.query or remote.fragment:
        raise ValueError(
            "Git remote URLs with query or fragment data cannot be sent to AgentRunner"
        )
    if remote.scheme:
        if remote.scheme not in {"https", "http", "ssh", "git"}:
            return None
        public_ssh_user = remote.scheme == "ssh" and remote.username == "git"
        if remote.password is not None or (
            remote.username is not None and not public_ssh_user
        ):
            raise ValueError(
                "Git remote URLs embedded with credentials cannot be sent to AgentRunner"
            )
        if remote.hostname is None:
            return None
        return url
    if re.fullmatch(r"(?:git@)?[A-Za-z0-9.-]+:.+", url):
        return url
    return None


def _agent_providers(
    workflow: Workflow,
    configuration: Mapping[str, Any],
    kind: WorkKind,
) -> dict[str, str]:
    from app.workflows.models import AgentStep

    roles = {step.agent for step in workflow.steps if isinstance(step, AgentStep)}
    if kind is WorkKind.BUG:
        roles.add("reviewer")
    settings = configuration.get("agents", {})
    if not isinstance(settings, Mapping):
        raise TypeError("agents must be an object")
    providers: dict[str, str] = {}
    for role in sorted(roles):
        agent_settings = settings.get(role, {})
        if not isinstance(agent_settings, Mapping):
            raise TypeError(f"agents.{role} must be an object")
        provider = agent_settings.get("backend", "codex_cli")
        if not isinstance(provider, str) or not provider.strip():
            raise TypeError(f"agents.{role}.backend must be a nonempty string")
        providers[role] = provider
    return providers


def pin_agent_providers(
    configuration: Mapping[str, Any], execution: AgentExecutionSpec
) -> dict[str, Any]:
    """Preserve local policies while using provider names pinned in the spec."""
    result = dict(configuration)
    configured = configuration.get("agents", {})
    if not isinstance(configured, Mapping):
        raise TypeError("agents must be an object")
    agents = {
        role: dict(settings)
        for role, settings in configured.items()
        if isinstance(role, str) and isinstance(settings, Mapping)
    }
    for role, provider in execution.agent_provider.items():
        agents.setdefault(role, {})["backend"] = provider
    result["agents"] = agents
    return result


def prepare_agent_execution(
    item: WorkItem,
    plan: TaskExecutionPlan,
    git: GitWorkspace,
    configuration: Mapping[str, Any],
    *,
    config_path: Path,
    config_root: Path,
    store: RunStore,
    control_plane_url: str | None = None,
    followup_workspace: FollowupWorkspaceIdentity | None = None,
) -> tuple[AgentExecutionSpec, LocalRunnerContext]:
    """Pin and split task data from host-local inputs before dispatch."""
    require_shared_database(configuration)
    base_commit_sha = git.resolve_commit_sha(git.base_branch)
    runner_settings = configuration.get("agent_runner", {})
    backend = (
        runner_settings.get("backend", "local")
        if isinstance(runner_settings, Mapping)
        else "local"
    )
    remote_runtime = backend in {"docker", "kubernetes"}
    isolated_workspace = remote_runtime or item.source == "native_api"
    branch_name = plan.branch_name or git.default_branch(item.external_id)
    remote_head_observed = isolated_workspace and followup_workspace is None
    expected_remote_head_sha = (
        git.resolve_remote_branch_sha(branch_name)
        if remote_head_observed
        else None
    )
    start_commit_sha = expected_remote_head_sha or base_commit_sha
    identity = RunIdentity(item.source, item.connection_id, item.external_id)
    execution = AgentExecutionSpec.from_task(
        item,
        plan,
        git,
        configuration,
        base_commit_sha=base_commit_sha,
        start_commit_sha=start_commit_sha,
        expected_remote_head_sha=expected_remote_head_sha,
        remote_head_observed=remote_head_observed,
        execution_id=str(uuid4()),
        attempt=store.next_task_execution_attempt(identity),
        branch_name=branch_name if isolated_workspace and followup_workspace is None else None,
        protected_regression_tests=store.protected_regression_tests(
            item.source,
            item.external_id,
            connection_id=item.connection_id,
        ),
        followup_workspace=followup_workspace,
    )
    local = LocalRunnerContext.from_task(
        git,
        item.repository,
        configuration,
        item.source,
        config_path,
        config_root,
        control_plane_url,
    )
    return execution, local


def run_persisted_execution(
    runner: AgentRunner,
    execution: AgentExecutionSpec,
    local: LocalRunnerContext,
    store: RunStore,
    *,
    registry: RunRegistry | None = None,
    failure_reporter: Callable[[str], None] | None = None,
    reporter: TaskReporter | None = None,
    pull_request_publisher: Callable[[str], None] | None = None,
) -> bool:
    """Persist the portable contract and lifecycle around a backend launch."""
    validate = getattr(runner, "validate", None)
    if callable(validate):
        validate(execution, local)
    item = execution.work_item
    host_item = item.to_work_item(
        Path() if isinstance(runner, TaskRuntimeBackend) else local.workspace_root / item.external_id,
        repository=execution.repository,
        base_branch=execution.base_branch,
        branch=execution.branch_name
        or f"{local.default_branch_prefix}/{item.external_id}",
    )
    work_item_db_id = store.save_work_item(host_item)
    identity = RunIdentity(item.source, item.connection_id, item.external_id)
    while True:
        try:
            store.create_task_execution(
                execution.execution_id,
                identity,
                execution.attempt,
                execution.base_commit_sha,
                execution.model_dump(mode="json"),
                work_item_db_id=work_item_db_id,
            )
            break
        except TaskExecutionAttemptConflict:
            execution = execution.model_copy(
                update={"attempt": store.next_task_execution_attempt(identity)}
            )
    backend = getattr(runner, "runtime_backend", "local")
    store.update_task_execution_runtime(execution.execution_id, backend)
    session_id = store.ensure_agent_conversation(execution.execution_id)
    LOGGER.info("Task conversation session_id=%s execution_id=%s runtime_backend=%s",
                session_id, execution.execution_id, backend)
    if not isinstance(runner, TaskRuntimeBackend):
        store.update_task_execution(execution.execution_id, "RUNNING")
    return _supervise_execution(runner, execution, local, store, registry=registry,
                                reporter=reporter, failure_reporter=failure_reporter,
                                pull_request_publisher=pull_request_publisher)


def run_admitted_execution(
    runner: AgentRunner,
    execution: AgentExecutionSpec,
    context: LocalRunnerContext | DockerRunnerContext,
    store: RunStore,
    *,
    registry: RunRegistry | None = None,
    pull_request_publisher: Callable[[str], None] | None = None,
) -> bool:
    """Launch and supervise a durable native execution that is already admitted."""
    if execution.work_item.source != "native_api":
        raise ValueError("Admitted execution must belong to a native task")
    backend = getattr(runner, "runtime_backend", "local")
    if backend not in {"local", "docker", "kubernetes"}:
        raise ValueError("Unsupported native task runtime")

    row = store.get_task_execution(execution.execution_id)
    if row is None:
        raise ValueError("Cannot launch an unknown admitted execution")
    identity = RunIdentity(
        execution.work_item.source,
        execution.work_item.connection_id,
        execution.work_item.external_id,
    )
    if (
        row["source"] != identity.source
        or row["connection_id"] != identity.connection_id
        or row["work_item_id"] != identity.external_id
        or row["attempt"] != execution.attempt
        or row["runtime_backend"] != backend
        or AgentExecutionSpec.model_validate_json(json.dumps(row["spec"])) != execution
    ):
        raise ValueError("Admitted execution does not match its durable queued record")
    if row["status"] == "CANCELLED":
        return False
    if row["status"] != "QUEUED":
        raise ValueError("Admitted execution is not queued")

    validate = getattr(runner, "validate", None)
    if callable(validate):
        validate(execution, context)
    try:
        store.update_task_execution_runtime(execution.execution_id, backend)
    except ValueError:
        row = store.get_task_execution(execution.execution_id)
        if row is not None and row["status"] == "CANCELLED":
            return False
        raise
    queued = store.get_task_execution(execution.execution_id)
    if queued is not None and queued["status"] == "CANCELLED":
        return False
    if queued is None or queued["status"] != "QUEUED" or queued["runtime_backend"] != backend:
        raise ValueError("Native execution is no longer queued for the admitted runtime")
    session_id = store.ensure_agent_conversation(execution.execution_id)
    LOGGER.info(
        "Task conversation session_id=%s execution_id=%s runtime_backend=%s",
        session_id,
        execution.execution_id,
        backend,
    )
    if not isinstance(runner, TaskRuntimeBackend):
        try:
            store.update_task_execution(execution.execution_id, "RUNNING")
        except ValueError:
            row = store.get_task_execution(execution.execution_id)
            if row is not None and row["status"] == "CANCELLED":
                store.finalize_conversation_turn(execution.execution_id)
                return False
            raise
    return _supervise_execution(
        runner,
        execution,
        context,
        store,
        registry=registry,
        pull_request_publisher=pull_request_publisher,
    )


def resume_persisted_execution(runner: TaskRuntimeBackend, execution: AgentExecutionSpec,
                               store: RunStore, *, registry=None,
                               reporter=None, pull_request_publisher=None) -> bool:
    """Adopt an existing runtime; recovery never launches a replacement."""
    row = store.get_task_execution(execution.execution_id)
    if row is None:
        raise ValueError("Cannot resume an unknown execution")
    handle = (RuntimeHandle(runner.runtime_backend, row["runtime_id"], row.get("runtime_metadata") or {})
              if row.get("runtime_id") and row.get("runtime_metadata") else runner.find(execution))
    if handle is None:
        handle = RuntimeHandle(runner.runtime_backend, row.get("runtime_id") or execution.execution_id,
                               {"event_token": "missing"})
    if row["status"] in {"QUEUED", "RUNNING"} and handle.metadata.get("event_token") != "missing":
        store.attach_task_runtime(execution.execution_id, handle.backend, handle.runtime_id, handle.metadata)
    return _supervise_execution(runner, execution, None, store, registry=registry,
                                reporter=reporter, handle=handle, pull_request_publisher=pull_request_publisher)


class _CheckpointDeliveryCancellation(threading.Event):
    """Defer remote teardown while an unacknowledged checkpoint is in flight."""

    def __init__(self, requested: threading.Event) -> None:
        super().__init__()
        self._requested = requested
        self._delivery_active = threading.Event()

    def begin_delivery(self) -> None:
        self._delivery_active.set()

    def acknowledge_delivery(self) -> None:
        self._delivery_active.clear()

    def is_set(self) -> bool:
        return self._requested.is_set() and not self._delivery_active.is_set()


def _supervise_execution(runner, execution, local, store, *, registry=None, reporter=None,
                         failure_reporter=None, handle=None, pull_request_publisher=None) -> bool:
    item = execution.work_item
    identity = RunIdentity(item.source, item.connection_id, item.external_id)
    remote = isinstance(runner, TaskRuntimeBackend)
    # Remote reporting refers to the worker workspace, never to a host checkout.
    workspace_root = Path("/workspace/worktrees") if remote else local.workspace_root
    branch_prefix = "agent" if remote else local.default_branch_prefix
    host_item = item.to_work_item(workspace_root / item.external_id,
                                  repository=execution.repository, base_branch=execution.base_branch,
                                  branch=execution.branch_name or f"{branch_prefix}/{item.external_id}")
    backend = getattr(runner, "runtime_backend", "local")
    current = registry.get(identity) if registry is not None else None
    if registry is not None and (current is None or current["status"] != "RUNNING"):
        registry.start(identity)
        current = registry.get(identity)
    if registry is not None and current is not None:
        registry.update(identity, current["phase"], execution_id=execution.execution_id)
    failure_reported = store.runner_failure_reported(execution.execution_id)
    cancellation_event = registry.cancellation_event(identity) if registry is not None else None
    runtime_cancellation = (
        _CheckpointDeliveryCancellation(cancellation_event)
        if remote and cancellation_event is not None
        else cancellation_event
    )

    def persist_event(value: Mapping[str, Any]) -> Mapping[str, Any] | None:
        nonlocal failure_reported
        payload = value.get("payload")
        if (
            isinstance(runtime_cancellation, _CheckpointDeliveryCancellation)
            and value.get("type") == "registry"
            and isinstance(payload, Mapping)
            and payload.get("operation") == "event"
        ):
            message = payload.get("message")
            if isinstance(message, str) and message.startswith("Checkpoint delivery started "):
                runtime_cancellation.begin_delivery()
            elif isinstance(message, str) and message.startswith("Checkpoint delivery acknowledged "):
                runtime_cancellation.acknowledge_delivery()
        store.apply_runner_event(value)
        if value.get("type") == "task_report":
            from app.runtime.reporting import publish_task_report

            sequence = value["sequence"]
            if execution.continuation is not None:
                store.mark_runner_report_published(execution.execution_id, sequence)
                return None
            if execution.work_item.source == "native_api":
                store.mark_runner_report_published(execution.execution_id, sequence)
                if value["payload"].get("operation") == "failed":
                    failure_reported = True
                return None
            if reporter is None:
                raise ValueError("Runner reporting requires a control-plane TaskReporter")
            if not store.runner_report_published(execution.execution_id, sequence):
                payload = dict(value["payload"])
                if payload.get("run_id") is not None:
                    payload["run_id"] = store.runner_workflow_id(
                        execution.execution_id, payload["run_id"]
                    )
                from app.runtime.reporting import reporter_for_delivery
                delivery = reporter_for_delivery(reporter, f"{execution.execution_id}:{sequence}")
                reported_failure = publish_task_report(delivery, host_item, payload)
                store.mark_runner_report_published(execution.execution_id, sequence)
                failure_reported = failure_reported or reported_failure
            if value["payload"].get("operation") == "failed":
                failure_reported = True
            return None
        if (
            backend == "local"
            and value.get("type") == "registry"
            and isinstance(value.get("payload"), Mapping)
            and value["payload"].get("operation") == "event"
            and isinstance(value["payload"].get("message"), str)
            and value["payload"]["message"].startswith("Failed:")
        ):
            failure_reported = True
        if value.get("type") == "registry" and value["payload"].get("operation") == "workflow_event":
            payload = dict(value["payload"])
            change = dict(payload["change"])
            host_run_id = store.runner_workflow_id(execution.execution_id, change["run_id"])
            if host_run_id is not None:
                change["run_id"] = host_run_id
                payload["change"] = change
                return {**value, "payload": payload}
        return None

    try:
        if isinstance(runner, TaskRuntimeBackend):
            if handle is None:
                handle = runner.launch(execution, local)
                try:
                    store.attach_task_runtime(
                        execution.execution_id,
                        handle.backend,
                        handle.runtime_id,
                        handle.metadata,
                    )
                except ValueError:
                    row = store.get_task_execution(execution.execution_id)
                    if (
                        execution.work_item.source == "native_api"
                        and row is not None
                        and row["status"] == "CANCELLED"
                    ):
                        runner.cancel(handle.runtime_id)
                        store.finalize_conversation_turn(execution.execution_id)
                        runner.cleanup(handle.runtime_id)
                        store.mark_runtime_cleaned(execution.execution_id)
                        if registry is not None:
                            current = registry.get(identity)
                            if current is not None and current["status"] == "RUNNING":
                                registry.finish(identity, "CANCELLED", "Cancelled by user")
                        return False
                    raise
            LOGGER.info("Observing task session_id=%s execution_id=%s runtime_id=%s",
                        store.conversation_for_execution(execution.execution_id), execution.execution_id, handle.runtime_id)
            channel = _RegistryEventChannel(handle.metadata["event_token"], registry, identity,
                                            execution.execution_id, expose_workspace=False, event_handler=persist_event)
            runtime_missing = handle.metadata.get("event_token") == "missing"
            outcome = (RuntimeStatus("MISSING", error="Task runtime was not found") if runtime_missing else
                       runner.observe(handle, channel.on_output,
                                      runtime_cancellation))
            channel.finish()
            if channel.persistence_error:
                raise ObservationPaused(channel.persistence_error)
            succeeded = outcome.state == "SUCCEEDED"
            terminal_error = (channel.error or {}).get("message") or outcome.error
            terminal_status = "INTERRUPTED" if outcome.state == "MISSING" else "SUCCESS" if succeeded else "FAILED"
            row = store.get_task_execution(execution.execution_id)
            if pull_request_publisher is not None:
                pull_request_publisher(execution.execution_id)
            if row["status"] in {"QUEUED", "RUNNING"}:
                store.finish_task_execution(execution.execution_id, terminal_status, terminal_error)
            else:
                terminal_status = row["status"]
                succeeded = terminal_status == "SUCCESS"
            store.finalize_conversation_turn(execution.execution_id)
            if not succeeded and execution.continuation is None and not failure_reported and not store.runner_report_published(execution.execution_id, 0):
                if reporter is not None:
                    from app.runtime.reporting import reporter_for_delivery
                    branch_moved = (
                        (channel.error or {}).get("phase") == "remote_branch_moved"
                    )
                    reporter_for_delivery(reporter, f"{execution.execution_id}:runtime-failure").failed(
                        host_item,
                        "push" if branch_moved else "runtime",
                        "REMOTE_BRANCH_MOVED" if branch_moved else "RUNNER_FAILED",
                        terminal_error or "Task runtime stopped without a successful result",
                    )
                    store.mark_runner_report_published(execution.execution_id, 0)
                elif failure_reporter is not None:
                    failure_reporter(terminal_error or "Task runtime failed")
                    store.mark_runner_report_published(execution.execution_id, 0)
            if registry is not None:
                current = registry.get(identity)
                if current is not None and current["status"] == "RUNNING":
                    registry.finish(identity, terminal_status, terminal_error)
            if not runtime_missing:
                runner.cleanup(handle.runtime_id)
            store.mark_runtime_cleaned(execution.execution_id)
            return succeeded
        try:
            import inspect

            parameters = inspect.signature(runner.run).parameters.values()
            supports_event_handler = any(
                parameter.name == "event_handler"
                or parameter.kind is inspect.Parameter.VAR_KEYWORD
                for parameter in parameters
            )
            runner_options: dict[str, Any] = {"registry": registry}
            if supports_event_handler:
                runner_options["event_handler"] = persist_event
            succeeded = runner.run(execution, local, **runner_options)
        finally:
            store.update_task_execution_runtime(
                execution.execution_id,
                backend,
                getattr(runner, "runtime_id", None),
            )
    except ObservationPaused:
        raise
    except RunCancelled:
        try:
            store.finish_task_execution(execution.execution_id, "CANCELLED")
            store.finalize_conversation_turn(execution.execution_id)
        except ValueError as error:
            if handle is not None:
                raise ObservationPaused(str(error)) from error
            raise
        if handle is not None:
            runner.cleanup(handle.runtime_id)
            store.mark_runtime_cleaned(execution.execution_id)
        if registry is not None and registry.get(identity) is not None:
            registry.finish(identity, "CANCELLED", "Cancelled by user")
        return False
    except Exception as error:
        if isinstance(runner, TaskRuntimeBackend) and handle is not None:
            # Preserve the runtime and durable state when reporting or supervision fails.
            raise ObservationPaused(str(error)) from error
        store.finish_task_execution(
            execution.execution_id, "FAILED", redact_output(str(error))[-4000:]
        )
        store.finalize_conversation_turn(execution.execution_id)
        if not failure_reported and failure_reporter is not None:
            try:
                from app.repositories.git.workspace import GitError

                if (
                    isinstance(error, GitError)
                    and error.phase == "remote_branch_moved"
                    and reporter is not None
                ):
                    from app.runtime.reporting import reporter_for_delivery

                    reporter_for_delivery(
                        reporter, f"{execution.execution_id}:remote-branch-moved"
                    ).failed(
                        host_item,
                        "push",
                        "REMOTE_BRANCH_MOVED",
                        redact_output(str(error))[-1500:],
                    )
                else:
                    failure_reporter(redact_output(str(error))[-1500:])
            except Exception:
                LOGGER.exception("Could not publish runner failure to tracker")
        current = registry.get(identity) if registry is not None else None
        if registry is not None and current is not None and current["status"] == "RUNNING":
            registry.update(identity, current["phase"], current_agent=None)
            registry.finish(identity, "FAILED", redact_output(str(error))[-1500:])
        raise
    snapshot = registry.get(identity) if registry is not None else None
    status = (
        "SUCCESS"
        if succeeded
        else "CANCELLED"
        if snapshot is not None and snapshot.get("status") == "CANCELLED"
        else "FAILED"
    )
    store.finish_task_execution(execution.execution_id, status)
    store.finalize_conversation_turn(execution.execution_id)
    if pull_request_publisher is not None:
        pull_request_publisher(execution.execution_id)
    return succeeded


def create_agent_runner(
    configuration: Mapping[str, Any],
    config_path: Path,
    *,
    shutdown_event: threading.Event | None = None,
    input_store: RunStore | None = None,
    control_plane_url: str | None = None,
) -> AgentRunner:
    """Compose the complete-workflow backend independently of agent CLI execution."""
    settings = configuration.get("agent_runner", {})
    if not isinstance(settings, Mapping):
        raise TypeError("agent_runner must be an object")
    backend = settings.get("backend", "local")
    if not isinstance(backend, str):
        raise TypeError("agent_runner.backend must be a string")
    if backend == "local":
        unknown = settings.keys() - {"backend"}
        if unknown:
            raise ValueError(f"Unknown local agent_runner settings: {sorted(unknown)}")
        return LocalAgentRunner(shutdown_event=shutdown_event)
    if backend == "docker":
        from app.runtime.docker_runner import create_docker_agent_runner

        return create_docker_agent_runner(
            configuration,
            config_path.resolve().parent,
            shutdown_event=shutdown_event,
            input_store=input_store,
            control_plane_url=control_plane_url,
        )
    if backend == "kubernetes":
        from app.runtime.kubernetes_runner import KubernetesAgentRunner
        return KubernetesAgentRunner(configuration, config_path.resolve().parent,
                                     shutdown_event=shutdown_event, input_store=input_store)
    raise ValueError(f"Unsupported agent_runner backend {backend!r}")


def require_shared_database(configuration: Mapping[str, Any]) -> None:
    """Reject SQLite memory URLs that cannot be shared with the worker process."""
    database_url = configuration.get("database_url")
    database_url_env = configuration.get("database_url_env")
    if database_url is None and isinstance(database_url_env, str):
        database_url = os.environ.get(database_url_env)
    if not isinstance(database_url, str) or not database_url.strip():
        return
    try:
        url = make_url(database_url)
    except ArgumentError:
        # Configuration validation will report malformed URLs at normal startup.
        return
    database = (url.database or "").casefold()
    query = {
        str(key).casefold(): str(value).casefold()
        for key, value in url.query.items()
    }
    if url.get_backend_name() == "sqlite" and (
        database in {"", ":memory:"}
        or database.startswith("file::memory:")
        or query.get("mode") == "memory"
    ):
        raise ValueError(
            "AgentRunner requires a database shared across processes; "
            "SQLite in-memory URLs are not supported"
        )
