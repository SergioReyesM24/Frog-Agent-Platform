"""Launch complete AgentRunner workflows in disposable Linux containers."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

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
from app.runtime.process_runner import ProcessRequest, ProcessRunner, RunCancelled
from app.runtime.redaction import (
    PACKAGE_ENV_PREFIXES,
    redactions,
)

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

    @classmethod
    def from_configuration(cls, configuration: Mapping[str, Any]) -> DockerRunnerSettings:
        settings = configuration.get("agent_runner", {})
        if not isinstance(settings, Mapping):
            raise TypeError("agent_runner must be an object")
        return cls.model_validate(dict(settings))

    def validate_environment_names(self) -> None:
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

    The only host bind mount is the configured SQLite state directory. A remote
    database needs no host filesystem mount. Repository clones and worktrees live
    in tmpfs and disappear with the container.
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
    ) -> None:
        self._configuration = _json_mapping(configuration)
        self._config_root = config_root.resolve()
        self._settings = settings or DockerRunnerSettings.from_configuration(
            configuration
        )
        self._settings.validate_environment_names()
        self._environment = dict(os.environ if environment is None else environment)
        self._process_runner = process_runner or ProcessRunner(
            cancel_event=shutdown_event
        )
        self._shutdown_event = shutdown_event
        self.runtime_id: str | None = None
        self._database_mount, self._database_configuration, self._database_environment = (
            _database_runtime(configuration, self._config_root, self._environment)
        )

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

    def run(
        self,
        execution: AgentExecutionSpec,
        local: LocalRunnerContext,
        *,
        registry: RunRegistry | None = None,
    ) -> bool:
        self.runtime_id = None
        credential_names = self.validate(execution, local)
        item = execution.work_item
        identity = RunIdentity(item.source, item.connection_id, item.external_id)
        token = secrets.token_urlsafe(24)
        channel = _RegistryEventChannel(
            token, registry, identity, expose_workspace=False
        )
        cancel_event = (
            registry.cancellation_event(identity) if registry is not None else None
        )
        container_name = _container_name(execution)
        context = DockerRunnerContext(
            control_plane_url=local.control_plane_url,
            configuration=_worker_configuration(
                self._configuration,
                execution.repository,
                self._database_configuration,
            ),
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
        runtime_directory = tempfile.TemporaryDirectory(prefix="frog-agent-runtime-")
        runtime_id_file = Path(runtime_directory.name) / "container-id"
        args = self._docker_run_arguments(container_name, context, runtime_id_file)
        args.extend(
            [
                self._settings.image,
                f"--event-token={token}",
                "--cancel-file=/tmp/frog-agent-runner-cancel",
            ]
        )
        child_environment = os.environ.copy()
        for name in dict.fromkeys(
            credential_names
            + self._settings.environment
            + self._settings.ticket_environment
        ):
            value = self._environment.get(name)
            if value is None:
                child_environment.pop(name, None)
            else:
                child_environment[name] = value

        try:
            result = run_coroutine_sync(
                self._process_runner.run(
                    ProcessRequest(
                        executable=self._settings.executable,
                        args=args,
                        cwd=self._config_root,
                        env=child_environment,
                        stdin=request.model_dump_json(),
                        on_output=channel.on_output,
                        cancel_event=cancel_event,
                        timeout_seconds=self._settings.timeout_seconds,
                    )
                )
            )
        except RunCancelled:
            if registry is not None and registry.get(identity) is not None:
                registry.event(identity, "Execution cancelled")
                registry.finish(identity, "CANCELLED", "Cancelled by user")
            return False
        finally:
            channel.finish()
            self.runtime_id = _read_runtime_id(runtime_id_file)
            self._remove_container(container_name)
            runtime_directory.cleanup()

        if result.exit_code == 0:
            return True
        if result.exit_code == 1:
            return False
        if channel.error is not None:
            phase = channel.error.get("phase")
            message = channel.error.get("message")
            if isinstance(phase, str) and isinstance(message, str):
                from app.repositories.git.workspace import GitError

                raise GitError(phase, message)
        details = result.stderr.strip() or "AgentRunner Docker container failed"
        if result.timed_out:
            details = "AgentRunner Docker container exceeded its configured timeout"
        from app.repositories.git.workspace import GitError

        raise GitError("workflow", details[-4000:])

    def _docker_run_arguments(
        self,
        container_name: str,
        context: DockerRunnerContext,
        runtime_id_file: Path,
    ) -> list[str]:
        args = [
            "run",
            "--rm",
            "--cidfile",
            str(runtime_id_file),
            "--init",
            "--interactive",
            "--read-only",
            "--name",
            container_name,
            "--label",
            "frog-agent.execution",
            "--add-host",
            "host.docker.internal:host-gateway",
            "--tmpfs",
            "/workspace:rw,nosuid,nodev,exec,size=8g,uid=10001,gid=10001",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,size=1g",
            "--tmpfs",
            "/home/runner:rw,nosuid,nodev,size=512m,uid=10001,gid=10001",
            "--env",
            "PYTHONDONTWRITEBYTECODE=1",
        ]
        if self._database_mount is not None:
            args.extend(["--mount", self._database_mount])
        for name in dict.fromkeys(
            context.credential_environment
            + context.runtime_environment
            + context.ticket_environment
        ):
            args.extend(["--env", name])
        return args

    def _remove_container(self, container_name: str) -> None:
        try:
            result = run_coroutine_sync(
                ProcessRunner().run(
                    ProcessRequest(
                        executable=self._settings.executable,
                        args=["rm", "--force", container_name],
                        cwd=self._config_root,
                    )
                )
            )
            if result.exit_code not in {0, 1}:
                LOGGER.warning(
                    "Could not remove AgentRunner container %s", container_name
                )
        except (OSError, RuntimeError):
            LOGGER.warning(
                "Could not remove AgentRunner container %s", container_name
            )


def create_docker_agent_runner(
    configuration: Mapping[str, Any],
    config_root: Path,
    *,
    shutdown_event=None,
) -> DockerAgentRunner:
    settings = DockerRunnerSettings.from_configuration(configuration)
    return DockerAgentRunner(
        configuration,
        config_root,
        settings=settings,
        shutdown_event=shutdown_event,
    )


def _database_runtime(
    configuration: Mapping[str, Any],
    config_root: Path,
    environment: Mapping[str, str],
) -> tuple[str | None, dict[str, Any], list[str]]:
    """Map SQLite state into one intentional mount or retain a network URL."""
    reference = configuration.get("database_url_env")
    url_value = configuration.get("database_url")
    if reference is not None:
        if not isinstance(reference, str) or not _ENVIRONMENT_NAME.fullmatch(reference):
            raise ValueError("database_url_env must name an environment variable")
        if url_value is not None:
            raise ValueError("Configure either database_url or database_url_env, not both")
        url_value = environment.get(reference)
        if not url_value:
            raise ValueError(f"Database environment variable {reference!r} is empty")

    if url_value is not None:
        if not isinstance(url_value, str) or not url_value.strip():
            raise ValueError("database_url must be a nonempty SQLAlchemy URL")
        try:
            parsed = make_url(url_value)
        except ArgumentError:
            raise ValueError("database_url is not a valid SQLAlchemy URL") from None
        if parsed.get_backend_name() != "sqlite":
            sensitive_query = any(
                any(
                    marker in name.casefold()
                    for marker in (
                        "password",
                        "token",
                        "secret",
                        "credential",
                        "private_key",
                    )
                )
                for name in parsed.query
            )
            if reference is None and (
                parsed.username or parsed.password or sensitive_query
            ):
                raise ValueError(
                    "Docker runner database credentials must use database_url_env"
                )
            runtime_database = (
                {"database_url_env": reference}
                if reference is not None
                else {"database_url": url_value}
            )
            return None, runtime_database, [reference] if reference else []
        database = parsed.database
        if not database or database.casefold() == ":memory:":
            raise ValueError("Docker AgentRunner does not support SQLite in-memory databases")
        if parsed.query.get("mode") == "memory":
            raise ValueError("Docker AgentRunner does not support SQLite memory mode")
        path = Path(unquote(database)).expanduser()
        if not path.is_absolute():
            path = config_root / path
        path = path.resolve()
        return _sqlite_mount(path)

    raw_path = configuration.get("database_path", "data/orchestrator.db")
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError("database_path must be a nonempty path")
    path = Path(raw_path).expanduser()
    if not path.is_absolute():
        path = config_root / path
    return _sqlite_mount(path.resolve())


def _sqlite_mount(database_path: Path) -> tuple[str, dict[str, Any], list[str]]:
    if not database_path.parent.is_dir():
        raise ValueError("SQLite database directory does not exist for the Docker mount")
    mount_source = str(database_path.parent)
    if "," in mount_source:
        raise ValueError("SQLite database directory path cannot contain a comma for Docker")
    mount = f"type=bind,source={mount_source},target=/frog-data"
    configuration = {"database_path": f"/frog-data/{database_path.name}"}
    return mount, configuration, []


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
    for tracker in ("jira", "linear"):
        settings = source.get(tracker)
        if not isinstance(settings, Mapping):
            continue
        keys = (
            ("base_branch",)
            if tracker == "jira"
            else ("connection_id", "endpoint", "auth_scheme", "token_env")
        )
        result[tracker] = {
            key: _json_value(settings[key]) for key in keys if key in settings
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
    if execution.work_item.source == "jira":
        required.update({"JIRA_URL", "JIRA_TOKEN"})
    elif execution.work_item.source == "linear":
        settings = configuration.get("linear")
        token_name = (
            settings.get("token_env", "LINEAR_API_KEY")
            if isinstance(settings, Mapping)
            else "LINEAR_API_KEY"
        )
        _add_environment_name(required, token_name, "linear.token_env")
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


def _read_runtime_id(path: Path) -> str | None:
    try:
        value = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return None
    return value if re.fullmatch(r"[0-9a-f]{64}", value, re.IGNORECASE) else None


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

