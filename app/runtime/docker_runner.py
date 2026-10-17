"""Launch complete AgentRunner workflows in disposable Linux containers."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
from collections.abc import Callable, Mapping
from pathlib import Path
from datetime import datetime, timezone
from threading import Event
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field
from app.agents.codex_cli import CodexCliSettings
from app.domain import RunIdentity
from app.run_registry import RunRegistry
from app.runtime.agent_runner import (
    AgentExecutionSpec,
    DockerAgentRunnerRequest,
    DockerRunnerContext,
    LocalRunnerContext,
    _RegistryEventChannel,
)
from app.runtime.async_bridge import run_coroutine_sync
from app.runtime.process_runner import ProcessRequest, ProcessRunner, ProcessCancelled, RunCancelled
from app.runtime.redaction import (
    PACKAGE_ENV_PREFIXES,
    redactions,
)

from app.runtime.task_runtime import ObservationPaused, RuntimeHandle, RuntimeStatus
from app.storage.persistence import RunStore

LOGGER = logging.getLogger(__name__)
_ENVIRONMENT_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class DockerRunnerSettings(BaseModel):
    """Small, explicit configuration for the full-workflow Docker backend."""

    model_config = ConfigDict(extra="forbid", strict=True)

    backend: Literal["docker"] = "docker"
    image: str = "frog-agent-runner:latest"
    executable: str = "docker"
    environment: list[str] = Field(default_factory=list)
    ticket_environment: list[str] = Field(default_factory=list)
    git_author_name: str = "Frog Agent"
    git_author_email: str = "frog-agent@users.noreply.github.com"
    timeout_seconds: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    control_plane_url: str = "http://host.docker.internal:8000"

    @classmethod
    def from_configuration(cls, configuration: Mapping[str, Any]) -> DockerRunnerSettings:
        settings = configuration.get("agent_runner", {})
        if not isinstance(settings, Mapping):
            raise TypeError("agent_runner must be an object")
        return cls.model_validate(dict(settings))

    def validate_environment_names(self) -> None:
        from app.runtime.input import validate_control_plane_url

        validate_control_plane_url(self.control_plane_url)
        _validate_environment_names(self.environment, "agent_runner.environment")
        _validate_environment_names(
            self.ticket_environment, "agent_runner.ticket_environment"
        )
        if not self.image.strip() or not self.executable.strip():
            raise ValueError("Docker runner image and executable must be nonempty")
        if any(
            not value.strip() or "\n" in value or "\r" in value
            for value in (self.git_author_name, self.git_author_email)
        ):
            raise ValueError(
                "Docker Git author name and email must be nonempty single lines"
            )


class DockerAgentRunner:
    """Run a full task in a named, disposable Linux container.

    The worker keeps a disposable SQLite journal in its tmpfs. Workflow history
    is returned over the runner event channel and committed by the control plane.
    Repository clones and worktrees disappear with the container.
    """

    runtime_backend = "docker"

    def __init__(
        self,
        configuration: Mapping[str, Any],
        config_root: Path,
        *,
        settings: DockerRunnerSettings | None = None,
        process_runner: ProcessRunner | None = None,
        shutdown_event=None,
        environment: Mapping[str, str] | None = None,
        input_store: RunStore | None = None,
    ) -> None:
        self._configuration = _json_mapping(configuration)
        self._config_root = config_root.resolve()
        self._settings = settings or DockerRunnerSettings.from_configuration(
            configuration
        )
        self._settings.validate_environment_names()
        self._environment = dict(os.environ if environment is None else environment)
        self._input_store = input_store
        self._process_runner = process_runner or ProcessRunner(
            cancel_event=shutdown_event
        )
        self._shutdown_event = shutdown_event
        self.runtime_id: str | None = None
        self._database_configuration = {"database_path": "/tmp/orchestrator.db"}
        self._database_environment: list[str] = []

    def validate(
        self, execution: AgentExecutionSpec, local: LocalRunnerContext
    ) -> list[str]:
        if execution.repository_url is None:
            raise ValueError(
                "Repository is local-only and cannot be executed by the Docker backend. "
                "Configure a remote clone URL."
            )
        if (
            urlsplit(execution.repository_url).scheme == "ssh"
            or execution.repository_url.startswith("git@")
        ):
            raise ValueError(
                "The Docker runner does not forward SSH agents or keys. Configure an "
                "HTTPS clone URL with runtime-injected Git credentials."
            )
        if execution.followup_workspace is not None:
            raise ValueError(
                "The Docker backend cannot use a workspace retained by a previous run; "
                "run this follow-up with the local backend."
            )
        if self._shutdown_event is not None and self._shutdown_event.is_set():
            raise RuntimeError("AgentRunner is shutting down")
        credentials = _required_credentials(
            execution,
            local,
            self._configuration,
            self._environment,
            database_environment=self._database_environment,
        )
        protected = {"DATABASE_URL", "JIRA_URL", "JIRA_TOKEN", "LINEAR_API_KEY"}
        linear = self._configuration.get("linear")
        if isinstance(linear, Mapping) and isinstance(linear.get("token_env"), str):
            protected.add(linear["token_env"])
        database_env = self._configuration.get("database_url_env")
        if isinstance(database_env, str):
            protected.add(database_env)
        forwarded = set(credentials + self._settings.environment + self._settings.ticket_environment)
        if forwarded & protected:
            raise ValueError("Docker runner cannot receive control-plane credentials: "
                             + ", ".join(sorted(forwarded & protected)))
        for name in self._settings.ticket_environment:
            value = self._environment.get(name)
            if not value or "\n" in value or "\r" in value:
                raise ValueError(
                    f"Docker ticket environment variable {name!r} is empty or invalid"
                )
        redactions.register_authentication_environment(
            self._environment,
            names=tuple(
                dict.fromkeys(
                    credentials
                    + self._settings.environment
                    + self._settings.ticket_environment
                )
            ),
            purpose="Docker AgentRunner runtime credentials",
        )
        return credentials

    def _command(self, args, *, env=None, on_output=None, cancel_event=None, timeout=None):
        try:
            return run_coroutine_sync(self._process_runner.run(ProcessRequest(
                executable=self._settings.executable, args=args, cwd=self._config_root,
                env=env, on_output=on_output, cancel_event=cancel_event, timeout_seconds=timeout,
            )))
        except RunCancelled:
            raise
        except ProcessCancelled as error:
            raise ObservationPaused("Server stopped observing Docker") from error

    def launch(self, execution: AgentExecutionSpec, local: LocalRunnerContext) -> RuntimeHandle:
        credential_names = self.validate(execution, local)
        if self._input_store is None:
            raise ValueError("Docker runtime requires a persisted input store")
        existing = self.find(execution)
        if existing is not None:
            return existing
        token = secrets.token_urlsafe(24)
        configuration = _worker_configuration(self._configuration, execution.repository, self._database_configuration)
        if isinstance(configuration.get("agents"), dict):
            configuration["agents"] = {
                role: settings for role, settings in configuration["agents"].items()
                if role in execution.agent_provider
            }
        context = DockerRunnerContext(
            control_plane_url=self._settings.control_plane_url,
            configuration=configuration,
            credential_environment=credential_names,
            runtime_environment=self._settings.environment,
            ticket_environment=self._settings.ticket_environment,
            git_author_name=self._settings.git_author_name,
            git_author_email=self._settings.git_author_email,
            default_branch_prefix=local.default_branch_prefix,
            credential_source=local.credential_source,
            command_timeout=local.command_timeout,
        )
        request = DockerAgentRunnerRequest(execution=execution, docker=context)
        from app.runtime.input import stage_runtime_input

        runtime_token = stage_runtime_input(self._input_store, request)
        args = self._docker_create_arguments(_container_name(execution), context)
        args.extend([
            "--label", f"frog-agent.execution={execution.execution_id}",
            "--label", f"frog-agent.attempt={execution.attempt}",
            "--label", f"frog-agent.event-token={token}",
            "--env", "FROG_RUNTIME_TOKEN", self._settings.image,
            f"--event-token={token}", "--cancel-file=/tmp/frog-agent-runner-cancel",
            f"--execution-id={execution.execution_id}",
            f"--control-plane-url={self._settings.control_plane_url}",
        ])
        environment = os.environ.copy()
        for name in credential_names + self._settings.environment + self._settings.ticket_environment:
            if name in self._environment:
                environment[name] = self._environment[name]
            else:
                environment.pop(name, None)
        environment["FROG_RUNTIME_TOKEN"] = runtime_token
        result = self._command(args, env=environment)
        if result.exit_code != 0:
            # A previous launch may have created the named runtime before the host crashed.
            existing = self.find(execution)
            if existing is not None:
                return existing
            from app.repositories.git.workspace import GitError
            raise GitError("runtime", result.stderr[-4000:] or "Docker create failed")
        runtime_id = result.stdout.strip()
        if not re.fullmatch(r"[0-9a-f]{64}", runtime_id):
            raise ValueError("Docker create returned an invalid container ID")
        self.runtime_id = runtime_id
        return RuntimeHandle("docker", runtime_id, {
            "event_token": token, "created_at": datetime.now(timezone.utc).isoformat(),
            "timeout_seconds": self._settings.timeout_seconds,
        })

    def _inspect(self, runtime_id: str) -> dict | None:
        result = self._command(["inspect", "--type", "container", runtime_id])
        if result.exit_code != 0:
            if "no such" in result.stderr.lower():
                return None
            raise ObservationPaused("Docker inspect unavailable: " + result.stderr[-1000:])
        rows = json.loads(result.stdout)
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            raise ObservationPaused("Docker inspect returned invalid runtime state")
        return rows[0]

    def find(self, execution: AgentExecutionSpec) -> RuntimeHandle | None:
        info = self._inspect(_container_name(execution))
        if info is None:
            return None
        labels = info.get("Config", {}).get("Labels", {})
        if labels.get("frog-agent.execution") != execution.execution_id or labels.get("frog-agent.attempt") != str(execution.attempt):
            raise ValueError("Named Docker container belongs to another execution")
        token = labels.get("frog-agent.event-token")
        if not isinstance(token, str) or not token:
            raise ValueError("Docker container has no recoverable event channel")
        return RuntimeHandle("docker", info["Id"], {"event_token": token, "created_at": info["Created"]})

    def status(self, runtime_id: str) -> RuntimeStatus:
        info = self._inspect(runtime_id)
        if info is None:
            return RuntimeStatus("MISSING")
        state = info["State"]
        if state["Status"] == "created":
            return RuntimeStatus("CREATED")
        if state.get("Running") or state["Status"] in {"paused", "restarting"}:
            return RuntimeStatus("RUNNING")
        code = state.get("ExitCode")
        return RuntimeStatus("SUCCEEDED" if code == 0 else "FAILED", code,
                             "Container killed by OOM" if state.get("OOMKilled") else state.get("Error") or None)

    def observe(self, handle: RuntimeHandle, on_output: Callable[[str, str], None],
                cancel_event: Event | None = None) -> RuntimeStatus:
        self.runtime_id = handle.runtime_id
        try:
            current = self.status(handle.runtime_id)
            if current.state == "MISSING":
                return current
            if current.state == "CREATED":
                started = self._command(["start", handle.runtime_id])
                if started.exit_code != 0:
                    raise ObservationPaused("Docker start failed: " + started.stderr[-1000:])
            timeout = handle.metadata.get("timeout_seconds", self._settings.timeout_seconds)
            if timeout is not None:
                created = datetime.fromisoformat(handle.metadata["created_at"].replace("Z", "+00:00"))
                timeout = max(0.01, timeout - (datetime.now(timezone.utc) - created).total_seconds())
            result = self._command(["logs", "--follow", handle.runtime_id],
                                   on_output=on_output, cancel_event=cancel_event, timeout=timeout)
            if result.timed_out:
                self.cancel(handle.runtime_id)
                return RuntimeStatus("FAILED", error="AgentRunner Docker container exceeded its configured timeout")
            current = self.status(handle.runtime_id)
            if result.exit_code != 0 and current.state != "MISSING":
                # Container exit codes come from inspect; a logs failure means
                # its durable output may still need importing before cleanup.
                raise ObservationPaused("Docker logs unavailable: " + result.stderr[-1000:])
            if current.state in {"CREATED", "RUNNING"}:
                raise ObservationPaused("Docker log observation stopped before the runtime completed")
            return current
        except RunCancelled:
            self.cancel(handle.runtime_id)
            raise
        except ProcessCancelled as error:
            raise ObservationPaused("Server stopped observing its Docker runtime") from error

    def cancel(self, runtime_id: str) -> None:
        if self.status(runtime_id).state in {"CREATED", "RUNNING"}:
            # A separate runner must remain usable after the supervisor's shutdown event.
            result = run_coroutine_sync(ProcessRunner().run(ProcessRequest(
                executable=self._settings.executable, args=["kill", runtime_id], cwd=self._config_root,
            )))
            if result.exit_code != 0 and self.status(runtime_id).state == "RUNNING":
                raise RuntimeError("Could not cancel Docker runtime")

    def cleanup(self, runtime_id: str) -> None:
        current = self.status(runtime_id)
        if current.state == "RUNNING":
            raise ValueError("Cannot clean up a running task runtime")
        if current.state != "MISSING":
            result = self._command(["rm", runtime_id])
            if result.exit_code != 0:
                raise ObservationPaused("Could not clean up Docker runtime")

    def run(self, execution: AgentExecutionSpec, local: LocalRunnerContext, *,
            registry: RunRegistry | None = None, event_handler: Any | None = None) -> bool:
        """Standalone compatibility path; persisted launches use the lifecycle contract."""
        handle = self.launch(execution, local)
        identity = RunIdentity(execution.work_item.source, execution.work_item.connection_id,
                               execution.work_item.external_id)
        channel = _RegistryEventChannel(handle.metadata["event_token"], registry, identity,
                                        execution.execution_id, expose_workspace=False, event_handler=event_handler)
        try:
            current = self.observe(handle, channel.on_output,
                                   registry.cancellation_event(identity) if registry else None)
        except RunCancelled:
            if registry is not None:
                registry.finish(identity, "CANCELLED", "Cancelled by user")
            self.cleanup(handle.runtime_id)
            return False
        channel.finish()
        if channel.persistence_error:
            from app.repositories.git.workspace import GitError
            raise GitError("persistence", channel.persistence_error)
        self.cleanup(handle.runtime_id)
        return current.state == "SUCCEEDED"

    def _docker_create_arguments(self, container_name: str, context: DockerRunnerContext) -> list[str]:
        args = [
            "create", "--init", "--read-only", "--name", container_name,
            "--add-host", "host.docker.internal:host-gateway",
            "--tmpfs", "/workspace:rw,nosuid,nodev,exec,size=8g,uid=10001,gid=10001",
            "--tmpfs", "/tmp:rw,nosuid,nodev,size=1g",
            "--tmpfs", "/home/runner:rw,nosuid,nodev,size=512m,uid=10001,gid=10001",
            "--env", "PYTHONDONTWRITEBYTECODE=1",
        ]
        for name in dict.fromkeys(context.credential_environment + context.runtime_environment + context.ticket_environment):
            args.extend(["--env", name])
        return args


def create_docker_agent_runner(
    configuration: Mapping[str, Any],
    config_root: Path,
    *,
    shutdown_event=None,
    input_store: RunStore | None = None,
    control_plane_url: str | None = None,
) -> DockerAgentRunner:
    settings = DockerRunnerSettings.from_configuration(configuration)
    if control_plane_url is not None and "control_plane_url" not in configuration.get("agent_runner", {}):
        settings = settings.model_copy(update={"control_plane_url": control_plane_url})
    return DockerAgentRunner(
        configuration,
        config_root,
        settings=settings,
        shutdown_event=shutdown_event,
        input_store=input_store,
    )


def _worker_configuration(
    source: Mapping[str, Any],
    repository: str,
    database_configuration: Mapping[str, Any],
) -> dict[str, Any]:
    """Copy only runtime policy; host paths and backend settings stay on host."""
    allowed = (
        "agents",
        "codex_cli",
        "cli_backends",
        "test_command",
        "repository_profile",
        "python_version",
        "evidence",
    )
    result = {
        name: _json_value(source[name]) for name in allowed if name in source
    }
    repositories = source.get("repositories")
    if isinstance(repositories, Mapping):
        settings = repositories.get(repository)
        if isinstance(settings, Mapping):
            entry = {
                key: _json_value(settings[key])
                for key in (
                    "credentials",
                    "test_command",
                    "test_profile",
                    "repository_profile",
                )
                if key in settings
            }
            result["repositories"] = {repository: entry}
    agents = result.get("agents")
    if isinstance(agents, dict):
        for settings in agents.values():
            if isinstance(settings, dict):
                settings["session_persistence"] = "transient"
    result["repository_runtime"] = {"mode": "local"}
    result["workspace_root"] = "/workspace/worktrees"
    result.update(database_configuration)
    return result


def _required_credentials(
    execution: AgentExecutionSpec,
    local: LocalRunnerContext,
    configuration: Mapping[str, Any],
    environment: Mapping[str, str],
    *,
    database_environment: list[str],
) -> list[str]:
    required: set[str] = set(database_environment)
    optional: set[str] = set()
    if local.credential_source == "repository_config":
        repositories = configuration.get("repositories")
        repository = (
            repositories.get(execution.repository)
            if isinstance(repositories, Mapping)
            else None
        )
        credentials = repository.get("credentials") if isinstance(repository, Mapping) else None
        if not isinstance(credentials, Mapping):
            raise ValueError(
                "Repository Git credentials cannot be reconstructed in the Docker runner"
            )
        _add_environment_name(required, credentials.get("username_env"), "credentials.username_env")
        _add_environment_name(required, credentials.get("password_env"), "credentials.password_env")
    elif local.credential_source == "bitbucket_environment":
        optional.update(
            {"BITBUCKET_USERNAME", "BITBUCKET_EMAIL", "BITBUCKET_API_TOKEN", "BITBUCKET_TOKEN"}
        )
        has_username = any(
            environment.get(name)
            for name in optional & {"BITBUCKET_USERNAME", "BITBUCKET_EMAIL"}
        )
        has_token = any(
            environment.get(name)
            for name in optional & {"BITBUCKET_API_TOKEN", "BITBUCKET_TOKEN"}
        )
        if not has_username or not has_token:
            raise ValueError("Bitbucket Git credentials are missing for the Docker runner")
    for provider in execution.agent_provider.values():
        if provider == "codex_cli":
            required.add(
                CodexCliSettings.from_configuration(
                    configuration.get("codex_cli")
                ).credential_environment
            )
        elif provider == "claude_code":
            required.add("ANTHROPIC_API_KEY")
        else:
            backends = configuration.get("cli_backends")
            custom = backends.get(provider) if isinstance(backends, Mapping) else None
            if isinstance(custom, Mapping):
                names = custom.get("credential_environment", [])
                if isinstance(names, list):
                    for name in names:
                        _add_environment_name(optional, name, "cli_backends credential_environment")
    for name in _credential_references(configuration.get("evidence")):
        optional.add(name)
    missing = sorted(name for name in required if not environment.get(name))
    if missing:
        raise ValueError(
            "Docker runner credentials are missing from the server environment: "
            + ", ".join(missing)
        )
    selected = required | {name for name in optional if environment.get(name)}
    for name in selected:
        _validate_environment_name(name)
    return sorted(selected)


def _credential_references(value: Any) -> set[str]:
    result: set[str] = set()
    if isinstance(value, Mapping):
        for key, child in value.items():
            if isinstance(key, str) and (key.endswith("_env") or key == "token_env"):
                if isinstance(child, str) and _ENVIRONMENT_NAME.fullmatch(child):
                    result.add(child)
            result.update(_credential_references(child))
    elif isinstance(value, list):
        for child in value:
            result.update(_credential_references(child))
    return result


def _container_name(execution: AgentExecutionSpec) -> str:
    identity = f"{execution.execution_id}:{execution.attempt}"
    return "frog-agent-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]



def _add_environment_name(target: set[str], value: Any, path: str) -> None:
    if not isinstance(value, str) or not _ENVIRONMENT_NAME.fullmatch(value):
        raise ValueError(f"{path} must name a valid environment variable")
    target.add(value)


def _validate_environment_name(name: str) -> None:
    if not _ENVIRONMENT_NAME.fullmatch(name):
        raise ValueError("Docker environment entries must be variable names")
    if name.startswith(PACKAGE_ENV_PREFIXES):
        raise ValueError(f"Docker runner cannot receive protected environment variable {name!r}")
    if name in {"DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG", "GIT_USERNAME", "GIT_PASSWORD"}:
        raise ValueError(f"Docker runner cannot receive protected environment variable {name!r}")


def _validate_environment_names(names: list[str], path: str) -> None:
    if len(names) != len(set(names)):
        raise ValueError(f"{path} must not contain duplicate names")
    for name in names:
        try:
            _validate_environment_name(name)
        except ValueError as error:
            raise ValueError(f"{path}: {error}") from error


def _json_mapping(value: Mapping[str, Any]) -> dict[str, Any]:
    return _json_value(dict(value))


def _json_value(value: Any) -> Any:
    try:
        return json.loads(json.dumps(value))
    except (TypeError, ValueError):
        raise ValueError("Docker runtime configuration must contain JSON values") from None

