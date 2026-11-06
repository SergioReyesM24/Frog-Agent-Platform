"""Shared input construction and credential policy for remote task workers."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from threading import Event
from typing import Any, Self
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from app.agents.codex_cli import CodexCliSettings
from app.agents.policy import CONVERSATION_AGENT_ROLE
from app.configuration import BOOTSTRAP_ENV_NAMES
from app.repositories.git.auth import git_author_environment
from app.runtime.agent_runner import (
    DEFAULT_AGENT_RUNNER_IMAGE,
    AgentExecutionSpec,
    DockerAgentRunnerRequest,
    DockerRunnerContext,
    LocalRunnerContext,
    validate_agent_runner_image,
)
from app.runtime.redaction import (
    PACKAGE_ENV_PREFIXES,
    redactions,
)

LOGGER = logging.getLogger(__name__)
_ENVIRONMENT_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class RemoteTaskSettings(BaseModel):
    """Portable worker settings shared by Docker and Kubernetes."""

    model_config = ConfigDict(extra="forbid", strict=True)

    image: str = DEFAULT_AGENT_RUNNER_IMAGE
    environment: list[str] = Field(default_factory=list)
    ticket_environment: list[str] = Field(default_factory=list)
    git_author_name: str = "Frog Agent"
    git_author_email: str = "frog-agent@users.noreply.github.com"
    timeout_seconds: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    control_plane_url: str = "http://host.docker.internal:8000"

    @classmethod
    def from_configuration(cls, configuration: Mapping[str, Any]) -> Self:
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
        validate_agent_runner_image(self.image)
        git_author_environment(self.git_author_name, self.git_author_email)


class RemoteTaskInput:
    """Prepare the same portable task input for both remote runtimes."""

    def __init__(self, configuration: Mapping[str, Any], settings: RemoteTaskSettings,
                 environment: Mapping[str, str], shutdown_event: Event | None = None) -> None:
        self._configuration = _json_mapping(configuration)
        self._settings = settings
        self._settings.validate_environment_names()
        self._environment = environment
        self._shutdown_event = shutdown_event
        self._database_configuration = {"database_path": "/tmp/orchestrator.db"}
        self._database_environment: list[str] = []

    def validate(
        self, execution: AgentExecutionSpec, local: LocalRunnerContext | DockerRunnerContext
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
        native_api = self._configuration.get("native_api")
        if isinstance(native_api, Mapping) and isinstance(native_api.get("token_env"), str):
            protected.add(native_api["token_env"])
        database_env = self._configuration.get("database_url_env")
        if isinstance(database_env, str):
            protected.add(database_env)
        from app.evaluations.deployments import ci_credential_names
        protected.update(ci_credential_names(self._configuration))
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

    def prepare(self, execution: AgentExecutionSpec, local: LocalRunnerContext | DockerRunnerContext) -> DockerAgentRunnerRequest:
        configuration = _worker_configuration(self._configuration, execution.repository, self._database_configuration)
        if isinstance(configuration.get("agents"), dict):
            configuration["agents"] = {
                role: settings for role, settings in configuration["agents"].items()
                if role in execution.agent_provider
            }
        context = DockerRunnerContext(
            control_plane_url=self._settings.control_plane_url,
            configuration=configuration,
            credential_environment=self.validate(execution, local),
            runtime_environment=self._settings.environment,
            ticket_environment=self._settings.ticket_environment,
            git_author_name=self._settings.git_author_name,
            git_author_email=self._settings.git_author_email,
            default_branch_prefix=local.default_branch_prefix,
            credential_source=local.credential_source,
            command_timeout=local.command_timeout,
        )
        request = DockerAgentRunnerRequest(execution=execution, docker=context)
        return request


def _worker_configuration(
    source: Mapping[str, Any],
    repository: str,
    database_configuration: Mapping[str, Any],
) -> dict[str, Any]:
    """Copy only runtime policy; host paths and backend settings stay on host."""
    allowed = (
        "agents",
        "codex_cli",
        "claude_code",
        "cli_backends",
        "test_command",
        "repository_profile",
        "python_version",
        "python_package_indexes",
        "evidence",
        "agent_sessions",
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
                    "python_package_indexes",
                )
                if key in settings
            }
            result["repositories"] = {repository: entry}
    agents = result.get("agents")
    if isinstance(agents, dict):
        for settings in agents.values():
            if isinstance(settings, dict):
                settings["session_persistence"] = "transient"
        implementer = agents.get(CONVERSATION_AGENT_ROLE)
        if isinstance(implementer, dict) and implementer.get("backend") == "codex_cli":
            implementer["session_persistence"] = "resumable"
    result["repository_runtime"] = {"mode": "local"}
    result["workspace_root"] = "/workspace/worktrees"
    result.update(database_configuration)
    return result


def _required_credentials(
    execution: AgentExecutionSpec,
    local: LocalRunnerContext | DockerRunnerContext,
    configuration: Mapping[str, Any],
    environment: Mapping[str, str],
    *,
    database_environment: list[str],
) -> list[str]:
    from app.testing.package_indexes import python_package_index_credentials

    package_credentials = python_package_index_credentials(configuration, execution.repository)
    required: set[str] = set(database_environment) | package_credentials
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
        _validate_environment_name(name, allow_package_credentials=name in package_credentials)
    return sorted(selected)


def _credential_references(value: Any) -> set[str]:
    result: set[str] = set()
    if isinstance(value, Mapping):
        for key, child in value.items():
            if (isinstance(key, str) and (key.endswith("_env") or key == "token_env")
                    and isinstance(child, str) and _ENVIRONMENT_NAME.fullmatch(child)):
                result.add(child)
            result.update(_credential_references(child))
    elif isinstance(value, list):
        for child in value:
            result.update(_credential_references(child))
    return result


def _add_environment_name(target: set[str], value: Any, path: str) -> None:
    if not isinstance(value, str) or not _ENVIRONMENT_NAME.fullmatch(value):
        raise ValueError(f"{path} must name a valid environment variable")
    target.add(value)


def _validate_environment_name(name: str, *, allow_package_credentials: bool = False) -> None:
    if not _ENVIRONMENT_NAME.fullmatch(name):
        raise ValueError("Docker environment entries must be variable names")
    if name in BOOTSTRAP_ENV_NAMES:
        raise ValueError(f"Docker runner cannot receive protected control-plane credentials: {name!r}")
    if name.startswith(PACKAGE_ENV_PREFIXES) and not allow_package_credentials:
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

