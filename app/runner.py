"""Worker entry point for executing a complete task outside the server."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import tempfile
import threading
import time
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from app.agents.claude_code import ClaudeCodeSettings
from app.agents.configuration import (
    AgentPlanner,
    configured_agent_planner,
    create_configured_agents,
)
from app.agents.policy import CONVERSATION_AGENT_ROLE
from app.configuration import load_configuration
from app.domain import RunIdentity, WorkItem
from app.integrations.trackers.jira.agent_planning import jira_agent_planner
from app.integrations.trackers.jira.client import JiraClient
from app.integrations.trackers.jira.task_reporting import JiraTaskReporter
from app.repositories.git.auth import (
    GitCredentials,
    configured_git_credentials,
    git_author_environment,
)
from app.repositories.git.workspace import GitError, GitWorkspace
from app.run_registry import RunRegistry
from app.runtime.agent_runner import (
    AgentExecutionSpec,
    DockerAgentRunnerRequest,
    DockerRunnerContext,
    LocalAgentRunnerRequest,
    LocalRunnerContext,
    LocalWorkspaceProvider,
    RunnerRunRegistry,
    pin_agent_providers,
    require_shared_database,
)
from app.runtime.events import RunnerEventEmitter
from app.runtime.process_runner import RunCancelled
from app.runtime.redaction import redact_output
from app.runtime.reporting import EventTaskReporter
from app.storage.persistence import RunStore, open_run_store
from app.testing.configuration import create_repository_test_profile
from app.workflows.engine import generic_agent_plan
from app.workflows.tasks import (
    TaskExecutionContext,
    TaskExecutionPlan,
    TaskWorkspaceRetention,
    execute_task,
)

LOGGER = logging.getLogger(__name__)


def _sanitize_history_paths(value, paths):
    replacements = sorted(
        {str(Path(path)) for path in paths if path is not None},
        key=len,
        reverse=True,
    )
    if isinstance(value, str):
        result = value
        for path in replacements:
            result = result.replace(path, "<runner-path>")
            result = result.replace(path.replace("\\", "/"), "<runner-path>")
        return result
    if isinstance(value, list):
        return [_sanitize_history_paths(item, paths) for item in value]
    if isinstance(value, dict):
        return {
            key: _sanitize_history_paths(item, paths) for key, item in value.items()
        }
    return value


def _structured_error(error: Exception) -> dict:
    cause: BaseException = error
    seen = set()
    while cause.__cause__ is not None and id(cause) not in seen:
        seen.add(id(cause))
        cause = cause.__cause__
    response = getattr(cause, "response", None)
    status_code = getattr(cause, "status_code", None)
    if status_code is None and response is not None:
        status_code = getattr(response, "status_code", None)
    return {
        "provider": getattr(error, "provider", None)
        or getattr(cause, "provider", None),
        "operation": getattr(error, "operation", None)
        or getattr(cause, "operation", None),
        "error_type": type(cause).__name__,
        "http_status": status_code if isinstance(status_code, int) else None,
        "message": redact_output(str(cause))[-4000:],
    }


class _EphemeralWorkspaceRetention:
    """Satisfy task lifecycle hooks without persisting container paths."""

    def __init__(self, source: str, connection_id: str) -> None:
        self.source = source
        self.connection_id = connection_id

    def register(self, git: GitWorkspace, task_id: str, branch: str) -> None:
        return None

    def retain(self, task_id: str, outcome: str) -> bool:
        return True


def _write_ticket_environment(names: list[str], environment: dict[str, str]) -> None:
    if not names:
        return
    rows = []
    for name in names:
        value = environment.get(name)
        if (
            not name.isidentifier()
            or not value
            or "\n" in value
            or "\r" in value
        ):
            raise ValueError("Configured Docker ticket environment is missing or invalid")
        rows.append(f"{name}={value}")
    path = Path("/workspace/.env.agent")
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    path.chmod(0o600)


def _prepare_cli_home_directories() -> None:
    paths = [os.environ.get("CODEX_HOME"), str(Path.home() / ".claude")]
    for value in paths:
        if value:
            Path(value).mkdir(mode=0o700, parents=True, exist_ok=True)


def _checkpoint_conversation(history, execution, limit, input_checkpoint=None):
    from app.agents.checkpoints import ProviderCheckpoint
    from app.agents.codex_sessions import capture_codex_session

    role = execution.continuation.agent_role if execution.continuation else CONVERSATION_AGENT_ROLE
    candidates = [agent for run in history["runs"] for agent in run["agent_runs"]
                  if agent.get("backend") == "codex_cli" and agent.get("session_id") and agent.get("role") == role]
    session_id = candidates[-1]["session_id"] if candidates else (
        execution.continuation.provider_session_id if execution.continuation else None)
    if session_id is None:
        return
    try:
        checkpoint = capture_codex_session(session_id, limit)
    except FileNotFoundError:
        if execution.continuation is None or input_checkpoint is None:
            raise
        # Failure before restore/agent launch leaves the supplied state unchanged.
        # Never substitute it for a present but invalid or oversized rollout.
        checkpoint = ProviderCheckpoint.model_validate(input_checkpoint)
    return checkpoint.model_dump(mode="json")


class _WorkerCancellation:
    def __init__(self, event: threading.Event) -> None:
        self.event = event

    def check(self) -> None:
        if self.event.is_set():
            raise RunCancelled("Work item cancelled")


class _CancellationFileWatcher:
    def __init__(
        self, path: Path, registry: RunRegistry, identity: RunIdentity
    ) -> None:
        self._path = path
        self._registry = registry
        self._identity = identity
        self._owner_pid: int | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._watch,
            name="agent-runner-cancellation-file",
            daemon=True,
        )

    def start(self, owner_pid: int | None = None) -> None:
        self._owner_pid = owner_pid
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=1)

    def _watch(self) -> None:
        # Keep a Windows process handle open so a recycled PID cannot become
        # the owner. POSIX reparenting identifies loss of the original parent.
        handle = None
        kernel = None
        if self._owner_pid is not None and os.name == "nt":
            import ctypes
            from ctypes import wintypes

            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel.OpenProcess.restype = wintypes.HANDLE
            kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            handle = kernel.OpenProcess(0x00100000, False, self._owner_pid)
        try:
            while not self._stop.wait(0.05):
                owner_lost = self._owner_pid is not None and (
                    (not handle or kernel.WaitForSingleObject(handle, 0) != 258)
                    if kernel is not None else os.getppid() != self._owner_pid
                )
                if self._path.is_file() or owner_lost:
                    event = self._registry.cancellation_event(self._identity)
                    if event is not None:
                        event.set()
                    return
        finally:
            if handle and kernel is not None:
                kernel.CloseHandle(handle)


def _run_isolated_task(
    execution: AgentExecutionSpec,
    local: LocalRunnerContext | DockerRunnerContext,
    registry: RunRegistry,
    store: RunStore,
    git: GitWorkspace,
    item: WorkItem,
    plan: TaskExecutionPlan,
    config: Mapping[str, Any],
    emitter: RunnerEventEmitter,
    checkpoint: dict[str, Any] | None = None,
) -> bool:
    """Execute an isolated task using snapshots and semantic reporting only."""
    if execution.followup_workspace is not None:
        raise ValueError("Docker runner cannot bind a retained follow-up workspace")
    cancellation = registry.cancellation_event(
        RunIdentity(item.source, item.connection_id, item.external_id)
    )
    if cancellation is None:
        raise ValueError("Container task must have an active run")
    planner: AgentPlanner
    if item.source == "jira":
        from app.integrations.trackers.jira.orchestrator import (
            _jira_agent_failure,
            _jira_agents_factory,
        )

        planner = jira_agent_planner
        failure_classifier = _jira_agent_failure

        def agents_factory(runner, configuration):
            return _jira_agents_factory(runner, configuration, externally_sandboxed=isinstance(local, DockerRunnerContext))
    elif item.source == "linear":
        from app.integrations.trackers.linear.composition import (
            _agent_failure,
            _linear_bug_agent_plan,
        )

        planner = _linear_bug_agent_plan if item.kind.value == "bug" else generic_agent_plan
        failure_classifier = _agent_failure

        def agents_factory(runner, configuration):
            return create_configured_agents(runner, configuration, {}, externally_sandboxed=isinstance(local, DockerRunnerContext))
    else:
        planner = generic_agent_plan
        failure_classifier = lambda backend: ("agent", "AGENT_FAILED")

        def agents_factory(runner, configuration):
            return create_configured_agents(runner, configuration, {}, externally_sandboxed=isinstance(local, DockerRunnerContext))

    planner = configured_agent_planner(planner, config)
    if execution.continuation is not None:
        from app.agents.checkpoints import ProviderCheckpoint
        from app.agents.codex_sessions import restore_codex_session
        from app.agents.policy import SessionPersistence

        continuation = execution.continuation
        if checkpoint is None:
            raise ValueError("Continuation has no provider checkpoint")
        saved = ProviderCheckpoint.model_validate(checkpoint)
        if saved.provider_session_id != continuation.provider_session_id:
            raise ValueError("Continuation checkpoint identity mismatch")
        original_planner = planner
        restored = False

        def planner(work_item, step, agent_context):
            nonlocal restored
            prepared = original_planner(work_item, step, agent_context)
            if step.agent != continuation.agent_role:
                return prepared
            # execute_task has already cloned and checked out the pinned commit.
            if not restored:
                if git.head_state(work_item.workspace)[1] != execution.start_commit_sha:
                    raise ValueError("Continuation Git commit differs from the expected commit")
                restore_codex_session(saved, store.checkpoint_max_bytes,
                                      expected_session_id=continuation.provider_session_id)
                restored = True
            return replace(prepared, request=replace(prepared.request,
                prompt=continuation.message, resume_session_id=continuation.provider_session_id,
                policy=replace(prepared.request.policy, session=SessionPersistence.RESUMABLE)))

    context = TaskExecutionContext(
        configuration=pin_agent_providers(config, execution),
        config_root=Path(local.config_root),
        store=store,
        retention=_EphemeralWorkspaceRetention(item.source, item.connection_id),
        reporter=EventTaskReporter(emitter),
        agent_planner=planner,
        agents_factory=agents_factory,
        agent_failure_classifier=failure_classifier,
        test_profile_factory=create_repository_test_profile,
        runtime_environment=os.environ.copy(),
        registry=registry,
        execution_id=execution.execution_id,
        base_commit_sha=execution.base_commit_sha,
        start_commit_sha=execution.start_commit_sha,
        expected_remote_head_sha=execution.expected_remote_head_sha,
        remote_head_observed=execution.remote_head_observed,
        publish_branch_before_work=False,
        protected_regression_tests=tuple(execution.protected_regression_tests),
        cancellation=_WorkerCancellation(cancellation),
    )
    return execute_task(item, plan, git, context)


def _run_linear(
    execution: AgentExecutionSpec,
    local: LocalRunnerContext,
    registry,
    store,
    control_store,
    git,
    item,
    plan,
    config,
):
    from app.agents.configuration import create_resume_configuration
    from app.integrations.trackers.linear.client import LinearClient
    from app.integrations.trackers.linear.composition import (
        _agent_failure,
        _linear_bug_agent_plan,
    )
    from app.integrations.trackers.linear.task_reporting import LinearTaskReporter
    from app.repositories.retention import WorkspaceRetention, WorkspaceRetentionPolicy
    from app.runtime.redaction import redactions

    settings = config.get("linear")
    if not isinstance(settings, dict):
        raise TypeError("linear must be an object")
    token_env = settings.get("token_env")
    connection_id = settings.get("connection_id")
    endpoint = settings.get("endpoint", "https://api.linear.app/graphql")
    auth_scheme = settings.get("auth_scheme", "api_key")
    if not isinstance(token_env, str) or not token_env.strip():
        raise ValueError("linear.token_env must be a nonempty string")
    if not isinstance(connection_id, str) or connection_id != item.connection_id:
        raise ValueError("Linear connection does not match the serialized work item")
    if not isinstance(endpoint, str) or not endpoint.strip():
        raise ValueError("linear.endpoint must be a nonempty URL")
    if auth_scheme not in {"api_key", "bearer"}:
        raise ValueError("linear.auth_scheme must be api_key or bearer")
    redactions.register_authentication_environment(
        os.environ, names=(token_env,), purpose="Linear API authentication"
    )
    token = os.environ.get(token_env)
    if not token:
        raise ValueError(
            f"The configured Linear credential environment variable {token_env!r} is empty"
        )
    environment = os.environ.copy()
    resume_backends, resume_environment = create_resume_configuration(environment, claude_code_settings=ClaudeCodeSettings.from_configuration(config.get("claude_code")))
    retention = WorkspaceRetention(
        control_store or store,
        WorkspaceRetentionPolicy.from_config(config),
        source="linear",
        connection_id=connection_id,
        resume_backends=resume_backends,
        resume_environment_factory=resume_environment,
    )
    git, branch = LocalWorkspaceProvider().acquire(git, retention, item, execution)
    item.workspace = git.workspace_root / item.external_id
    if branch is not None:
        item.branch = branch
    plan = replace(plan, branch_name=branch or plan.branch_name)
    agent_configuration = pin_agent_providers(config, execution)
    planner = configured_agent_planner(
        _linear_bug_agent_plan if item.kind.value == "bug" else generic_agent_plan,
        config,
    )
    with LinearClient(
        token,
        connection_id=connection_id,
        auth_scheme=auth_scheme,
        endpoint=endpoint,
    ) as client:
        context = TaskExecutionContext(
            configuration=config,
            config_root=local.config_root,
            store=store,
            retention=retention,
            reporter=LinearTaskReporter(client),
            agent_planner=planner,
            agents_factory=lambda runner, configuration: create_configured_agents(
                runner,
                agent_configuration,
                {},
                externally_sandboxed=False,
            ),
            agent_failure_classifier=_agent_failure,
            test_profile_factory=create_repository_test_profile,
            runtime_environment=environment,
            reporting_failure_code="LINEAR_FAILED",
            registry=registry,
            execution_id=execution.execution_id,
            base_commit_sha=execution.base_commit_sha,
            start_commit_sha=execution.start_commit_sha,
            expected_remote_head_sha=execution.expected_remote_head_sha,
            remote_head_observed=execution.remote_head_observed,
            protected_regression_tests=tuple(
                execution.protected_regression_tests
            ),
            cancellation=_WorkerCancellation(
                registry.cancellation_event(
                    item.external_id,
                    source=item.source,
                    connection_id=item.connection_id,
                )
            ),
        )
        return execute_task(item, plan, git, context)


def _run_jira(
    execution: AgentExecutionSpec,
    local: LocalRunnerContext,
    registry,
    store,
    control_store,
    git,
    item,
    plan,
    config,
):
    from app.integrations.trackers.jira.orchestrator import (
        _jira_agent_failure,
        _jira_agents_factory,
        _jira_workspace_retention,
    )

    client = JiraClient.from_environment()
    if client.connection_id != item.connection_id:
        raise ValueError("Jira connection does not match the serialized work item")
    from app.runtime.redaction import redactions

    redactions.register_secret(client.token, purpose="Jira API authentication")
    retention = _jira_workspace_retention(
        control_store or store,
        config,
        client,
        orchestrator_url=local.control_plane_url or "http://127.0.0.1:8000",
    )
    git, branch = LocalWorkspaceProvider().acquire(git, retention, item, execution)
    item.workspace = git.workspace_root / item.external_id
    if branch is not None:
        item.branch = branch
    plan = replace(plan, branch_name=branch or plan.branch_name)
    agent_configuration = pin_agent_providers(config, execution)
    context = TaskExecutionContext(
        configuration=config,
        config_root=local.config_root,
        store=store,
        retention=retention,
        reporter=JiraTaskReporter(client),
        agent_planner=configured_agent_planner(jira_agent_planner, config),
        agents_factory=lambda runner, _configuration: _jira_agents_factory(
            runner,
            agent_configuration,
            externally_sandboxed=False,
        ),
        agent_failure_classifier=_jira_agent_failure,
        test_profile_factory=create_repository_test_profile,
        runtime_environment=os.environ.copy(),
        reporting_failure_code="JIRA_FAILED",
        registry=registry,
        execution_id=execution.execution_id,
        base_commit_sha=execution.base_commit_sha,
        start_commit_sha=execution.start_commit_sha,
        expected_remote_head_sha=execution.expected_remote_head_sha,
        remote_head_observed=execution.remote_head_observed,
        protected_regression_tests=tuple(execution.protected_regression_tests),
        cancellation=_WorkerCancellation(
            registry.cancellation_event(
                item.external_id,
                source=item.source,
                connection_id=item.connection_id,
            )
        ),
    )
    return execute_task(item, plan, git, context)


def execute_input(
    execution: AgentExecutionSpec,
    local: LocalRunnerContext | DockerRunnerContext,
    emitter: RunnerEventEmitter,
    cancel_file: Path,
    checkpoint: dict[str, Any] | None = None,
    *,
    control_plane_url: str | None = None,
    checkpoint_token: str | None = None,
    execution_timeout_seconds: float | None = None,
    owner_pid: int | None = None,
) -> bool:
    config = (
        local.configuration
        if isinstance(local, DockerRunnerContext)
        else load_configuration(local.config_path)
    )
    config_root = Path(local.config_root)
    require_shared_database(config)
    plan = execution.to_task_plan()
    environment = os.environ.copy()
    if isinstance(local, DockerRunnerContext):
        os.environ.update(
            git_author_environment(local.git_author_name, local.git_author_email)
        )
        missing = [
            name
            for name in local.credential_environment
            if not environment.get(name)
        ]
        if missing:
            raise ValueError(
                "Docker worker did not receive configured credentials: "
                + ", ".join(missing)
            )
        _write_ticket_environment(local.ticket_environment, environment)
    if local.credential_source == "repository_config":
        repositories = config.get("repositories")
        if not isinstance(repositories, dict):
            raise ValueError("repositories must be configured for Git authentication")
        settings = repositories.get(execution.repository)
        if not isinstance(settings, dict):
            raise ValueError(
                f"Unknown repository in AgentRunner input: {execution.repository}"
            )
        credentials = configured_git_credentials(
            settings.get("credentials"), environment
        )
        if credentials is None:
            raise ValueError("Configured Git credentials are missing in AgentRunner")
    elif local.credential_source == "bitbucket_environment":
        from app.integrations.forges.bitbucket.client import BitbucketCredentials

        bitbucket = BitbucketCredentials.load(environment=environment)
        credentials = GitCredentials(bitbucket.username, bitbucket.token)
    else:
        credentials = None
    identity = RunIdentity(
        execution.work_item.source,
        execution.work_item.connection_id,
        execution.work_item.external_id,
    )
    registry = RunnerRunRegistry(emitter)
    registry.start(identity)
    cancellation_event = registry.cancellation_event(identity)
    assert cancellation_event is not None
    watcher = _CancellationFileWatcher(cancel_file, registry, identity)
    watcher.start(owner_pid)
    timed_out = threading.Event()
    timeout_finalizing = threading.Event()
    timeout_timer: threading.Timer | None = None
    timeout_started_at: float | None = None
    timeout_budget_seconds = execution_timeout_seconds

    def expire_execution() -> None:
        timed_out.set()
        cancellation_event.set()

    def start_execution_timeout(seconds: float) -> None:
        nonlocal timeout_timer, timeout_started_at, timeout_budget_seconds
        timeout_budget_seconds = max(0.0, seconds)
        timeout_started_at = time.monotonic()
        timeout_timer = threading.Timer(timeout_budget_seconds, expire_execution)
        timeout_timer.daemon = True
        timeout_timer.start()

    def pause_execution_timeout() -> float | None:
        nonlocal timeout_timer, timeout_started_at
        if timeout_timer is None or timeout_started_at is None or timeout_budget_seconds is None:
            return None
        remaining = max(
            0.0,
            timeout_budget_seconds - (time.monotonic() - timeout_started_at),
        )
        timeout_timer.cancel()
        timeout_timer = None
        timeout_started_at = None
        return remaining

    def resume_execution_timeout(remaining: float | None) -> None:
        if remaining is None or timeout_finalizing.is_set() or timed_out.is_set():
            return
        if remaining <= 0:
            expire_execution()
        else:
            start_execution_timeout(remaining)

    if execution_timeout_seconds is not None:
        start_execution_timeout(execution_timeout_seconds)
    repository_path = (
        Path(local.repository_path)
    )
    workspace_root = (
        Path(local.workspace_root)
    )
    repository_source = (
        execution.repository_url if isinstance(local, DockerRunnerContext) else local.repository_source
    )
    command_timeout = local.command_timeout
    default_branch_prefix = local.default_branch_prefix
    ticket_env_source = (
        Path("/workspace/.env.agent") if isinstance(local, DockerRunnerContext) else local.ticket_env_source
    )
    control_store = (
        None
        if isinstance(local, DockerRunnerContext)
        else open_run_store(config, config_root, recover=False, initialize_schema=False)
    )
    local_state_directory = (
        None
        if isinstance(local, DockerRunnerContext)
        else tempfile.TemporaryDirectory(prefix="frog-runner-state-")
    )

    checkpoint_revision = 0
    last_checkpoint_fingerprint = None

    def persist_checkpoint(value: dict[str, Any]) -> None:
        nonlocal checkpoint_revision, last_checkpoint_fingerprint
        fingerprint = (
            value.get("provider_session_id"), value.get("provider_version"),
            value.get("format"), value.get("size"), value.get("compressed_size"),
            value.get("sha256"),
        )
        if fingerprint == last_checkpoint_fingerprint:
            return
        if isinstance(local, DockerRunnerContext):
            if not checkpoint_token or not control_plane_url:
                raise RuntimeError("Runtime checkpoint capability is unavailable")
            from app.runtime.input import upload_runtime_checkpoint

            checkpoint_revision += 1
            remaining_timeout = pause_execution_timeout()
            try:
                registry.event(
                    identity,
                    f"Checkpoint delivery started session_id={value.get('provider_session_id')} revision={checkpoint_revision}",
                )
                upload_runtime_checkpoint(
                    control_plane_url,
                    execution.execution_id,
                    checkpoint_token,
                    checkpoint_revision,
                    value,
                )
                registry.event(
                    identity,
                    f"Checkpoint delivery acknowledged session_id={value.get('provider_session_id')} revision={checkpoint_revision}",
                )
            finally:
                resume_execution_timeout(remaining_timeout)
        else:
            if control_store is None:
                raise RuntimeError("Local conversation store is unavailable")
            control_store.save_session_checkpoint(execution.execution_id, value)
        last_checkpoint_fingerprint = fingerprint

    def publish_change(event_id: int) -> None:
        history = store.export_runner_change(execution.execution_id, event_id)
        if not history["runs"]:
            return
        role = execution.continuation.agent_role if execution.continuation else CONVERSATION_AGENT_ROLE
        checkpoint_value = None
        if any(event["type"] == "agent_finished" for event in history["events"]) and any(
            agent.get("role") == role and agent.get("backend") == "codex_cli"
            for run in history["runs"] for agent in run["agent_runs"]
        ):
            checkpoint_value = _checkpoint_conversation(
                history, execution, store.checkpoint_max_bytes, checkpoint
            )
        if isinstance(local, LocalRunnerContext):
            history = _sanitize_history_paths(history, (
                local.config_path, local.config_root, local.repository_path,
                local.workspace_root, local.ticket_env_source,
            ))
        emitter.emit_history(history)
        if checkpoint_value is not None:
            persist_checkpoint(checkpoint_value)

    if isinstance(local, DockerRunnerContext):
        store = open_run_store(config, config_root, recover=False, initialize_schema=True, on_event=publish_change)
    else:
        assert local_state_directory is not None
        store = RunStore(Path(local_state_directory.name) / "orchestrator.db", on_event=publish_change)
    if store.get_task_execution(execution.execution_id) is None:
        store.create_task_execution(
            execution.execution_id,
            identity,
            execution.attempt,
            execution.base_commit_sha,
            execution.model_dump(mode="json"),
        )
        store.update_task_execution(execution.execution_id, "RUNNING")
        store.update_task_execution_runtime(
            execution.execution_id, "docker" if isinstance(local, DockerRunnerContext) else "local"
        )
    git = GitWorkspace(
        repository_path,
        execution.base_branch,
        workspace_root,
        repository_source or execution.repository_url,
        credentials,
        cancel_event=cancellation_event,
        command_timeout=command_timeout,
        default_branch_prefix=default_branch_prefix,
        ticket_env_source=ticket_env_source,
    )
    item = execution.work_item.to_work_item(
        workspace_root / execution.work_item.external_id,
        repository=execution.repository,
        base_branch=execution.base_branch,
        branch=execution.branch_name or git.default_branch(execution.work_item.external_id),
    )
    try:
        if isinstance(local, DockerRunnerContext) or item.source == "native_api":
            succeeded = _run_isolated_task(
                execution, local, registry, store, git, item, plan, config, emitter, checkpoint
            )
        elif item.source == "jira":
            succeeded = _run_jira(
                execution, local, registry, store, control_store, git, item, plan, config
            )
        else:
            succeeded = _run_linear(
                execution, local, registry, store, control_store, git, item, plan, config
            )
        return succeeded
    except (RunCancelled, GitError) as error:
        if isinstance(error, GitError) and not cancellation_event.is_set():
            raise
        retention: TaskWorkspaceRetention | None = None
        try:
            if item.source == "native_api":
                retention = _EphemeralWorkspaceRetention(item.source, item.connection_id)
            elif item.source == "linear":
                from app.repositories.retention import (
                    WorkspaceRetention,
                    WorkspaceRetentionPolicy,
                )

                retention = (
                    _EphemeralWorkspaceRetention("linear", item.connection_id)
                    if isinstance(local, DockerRunnerContext)
                    else WorkspaceRetention(
                        control_store or store,
                        WorkspaceRetentionPolicy.from_config(config),
                        source="linear",
                        connection_id=item.connection_id,
                    )
                )
            else:
                from app.integrations.trackers.jira.client import JiraClient
                from app.integrations.trackers.jira.orchestrator import (
                    _jira_workspace_retention,
                )

                if isinstance(local, DockerRunnerContext):
                    retention = _EphemeralWorkspaceRetention(
                        "jira", item.connection_id
                    )
                else:
                    retention = _jira_workspace_retention(
                        control_store or store,
                        config,
                        JiraClient.from_environment(),
                        orchestrator_url=local.control_plane_url
                        or "http://127.0.0.1:8000",
                    )
            if retention is not None:
                retention.retain(item.external_id, "failed")
        except Exception as error:
            from app.runtime.redaction import redact_output

            LOGGER.warning(
                "Could not retain cancelled workspace: %s",
                redact_output(str(error)),
            )
        if timed_out.is_set():
            emitter.emit("runner_error", {
                "phase": "execution_timeout",
                "message": "Agent execution timed out",
            })
            if registry.get(identity) is not None:
                registry.finish(identity, "FAILED", "Agent execution timed out")
        elif registry.get(identity) is not None:
            registry.event(identity, "Execution cancelled")
            registry.finish(identity, "CANCELLED", "Cancelled by user")
        return False
    finally:
        timeout_finalizing.set()
        if timeout_timer is not None:
            timeout_timer.cancel()
            timeout_timer = None
        try:
            history = store.export_execution_history(execution.execution_id)
            checkpoint_value = _checkpoint_conversation(
                history, execution, store.checkpoint_max_bytes, checkpoint
            )
            if checkpoint_value is not None:
                persist_checkpoint(checkpoint_value)
            if isinstance(local, LocalRunnerContext):
                history = _sanitize_history_paths(
                    history,
                    (
                        local.config_path,
                        local.config_root,
                        local.repository_path,
                        local.workspace_root,
                        local.ticket_env_source,
                    ),
                )
            emitter.emit_history(history)
        except Exception as error:
            LOGGER.error(
                "Could not finalize runner history execution_id=%s error_type=%s",
                execution.execution_id,
                type(error).__name__,
            )
            raise
        watcher.close()
        store.close()
        if control_store is not None:
            control_store.close()
        if local_state_directory is not None:
            local_state_directory.cleanup()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event-token", required=True)
    parser.add_argument("--cancel-file", required=True, type=Path)
    parser.add_argument("--input-environment")
    parser.add_argument("--execution-id")
    parser.add_argument("--control-plane-url")
    parser.add_argument("--execution-timeout-seconds", type=float)
    parser.add_argument("--owner-pid", type=int)
    args = parser.parse_args(argv)
    emitter = None
    request: DockerAgentRunnerRequest | LocalAgentRunnerRequest
    try:
        checkpoint_token = None
        if args.execution_id:
            from app.runtime.input import download_runtime_input
            from app.runtime.redaction import redactions

            if not args.control_plane_url or args.input_environment:
                raise ValueError("Remote runtime bootstrap requires only execution ID and control-plane URL")
            token = os.environ.pop("FROG_RUNTIME_TOKEN")
            request = download_runtime_input(args.control_plane_url, args.execution_id, token)
            checkpoint_token = os.environ.pop("FROG_CHECKPOINT_TOKEN", None)
            if checkpoint_token:
                redactions.register_secret(
                    checkpoint_token, purpose="Runtime checkpoint capability"
                )
        else:
            raw = os.environ.pop(args.input_environment) if args.input_environment else sys.stdin.read()
            payload = json.loads(raw)
            request = (
                DockerAgentRunnerRequest.model_validate_json(raw)
                if isinstance(payload, dict) and "docker" in payload
                else LocalAgentRunnerRequest.model_validate_json(raw)
            )
        emitter = RunnerEventEmitter(args.event_token, request.execution.execution_id)
        if isinstance(request, DockerAgentRunnerRequest):
            _prepare_cli_home_directories()
        success = execute_input(
            request.execution,
            request.docker if isinstance(request, DockerAgentRunnerRequest) else request.local,
            emitter,
            args.cancel_file,
            request.checkpoint if isinstance(request, DockerAgentRunnerRequest) else None,
            control_plane_url=args.control_plane_url,
            checkpoint_token=checkpoint_token,
            execution_timeout_seconds=args.execution_timeout_seconds,
            owner_pid=args.owner_pid,
        )
        return 0 if success else 1
    except Exception as error:
        phase = getattr(error, "phase", "workflow")
        details = _structured_error(error)
        message = redact_output(str(error))
        if emitter is not None:
            payload = {
                "phase": phase,
                **details,
                "message": message[-4000:] or details["message"],
            }
            emitter.emit("runner_error", payload)
        print(f"AgentRunner failed: {message}", file=sys.stderr, flush=True)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
