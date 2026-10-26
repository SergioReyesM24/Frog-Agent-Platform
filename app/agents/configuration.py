"""Build explicitly configured CLI adapters at the application boundary."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID

from app.agents.backend import (
    CommandCliBackend,
    CommandCliCapabilities,
    available_backends,
    configured_agents,
)
from app.agents.claude_code import ClaudeCodeSettings
from app.agents.codex_cli import CodexCliSettings
from app.agents.policy import SessionPersistence, SubmissionMode
from app.agents.resume import ResumeBackendRegistry, ResumeCommand, ResumeError
from app.domain import WorkItem
from app.runtime.environment import agent_environment
from app.runtime.execution import ExecutionBackend, LocalExecutionBackend
from app.runtime.process_runner import ProcessRunner
from app.workflows.engine import AgentExecutionContext, PreparedAgentStep
from app.workflows.models import AgentStep

AgentPlanner = Callable[
    [WorkItem, AgentStep, AgentExecutionContext], PreparedAgentStep
]


@dataclass(frozen=True)
class _CliResumeBackend:
    executable: str
    arguments_for_session: Callable[[str], tuple[str, ...]]
    display_name: str

    def can_resume(self, session_id: str) -> bool:
        try:
            UUID(session_id)
        except (AttributeError, TypeError, ValueError):
            return False
        return True

    def command(self, session_id: str) -> ResumeCommand:
        if not self.can_resume(session_id):
            raise ResumeError("Saved agent session ID is invalid", 409) from None
        return ResumeCommand(
            self.executable,
            self.arguments_for_session(session_id),
            self.display_name,
        )


def create_resume_configuration(
    environment: Mapping[str, str],
    *, claude_code_settings: ClaudeCodeSettings | None = None,
) -> tuple[ResumeBackendRegistry, Callable[[str], dict[str, str]]]:
    """Compose supported CLI resume commands and their explicit auth environments."""
    credential_names = {
        "codex_cli": ("OPENAI_API_KEY",),
        "claude_code": ("ANTHROPIC_API_KEY",),
    }
    backends = {
        "codex_cli": _CliResumeBackend(
            "codex",
            lambda session_id: (
                "resume",
                "--include-non-interactive",
                session_id,
            ),
            "Codex",
        ),
        "claude_code": _CliResumeBackend(
            "claude", lambda session_id: ("--resume", session_id), "Claude Code"
        ),
    }
    snapshot = dict(environment)
    if claude_code_settings and claude_code_settings.base_url is not None:
        snapshot["ANTHROPIC_BASE_URL"] = claude_code_settings.base_url
    if claude_code_settings and claude_code_settings.model is not None:
        snapshot["ANTHROPIC_MODEL"] = claude_code_settings.model
    return (
        ResumeBackendRegistry(backends),
        lambda backend: agent_environment(
            snapshot, credential_names=credential_names.get(backend, ())
        ),
    )


def command_backends(
    execution_backend: ExecutionBackend, settings: object
) -> dict[str, CommandCliBackend]:
    if not isinstance(settings, Mapping):
        raise TypeError("cli_backends must be an object")
    result = {}
    for name, specification in settings.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError("CLI backend names must be nonempty strings")
        if not isinstance(specification, Mapping):
            raise TypeError(f"cli_backends.{name} must be an object")
        unknown = specification.keys() - {
            "argv",
            "read_only",
            "repository_checks",
            "credential_environment",
            "json_submissions",
        }
        if unknown:
            raise ValueError(f"Unknown CLI backend settings: {sorted(unknown)}")
        argv = specification.get("argv")
        if (
            not isinstance(argv, list)
            or not argv
            or any(
                not isinstance(argument, str) or not argument or "\x00" in argument
                for argument in argv
            )
        ):
            raise ValueError(
                f"cli_backends.{name}.argv must be a nonempty argument list"
            )
        configured_capabilities: dict[str, bool] = {}
        for capability in ("read_only", "repository_checks"):
            value = specification.get(capability, False)
            if not isinstance(value, bool):
                raise TypeError(f"cli_backends.{name}.{capability} must be boolean")
            configured_capabilities[capability] = value
        submission_modes = specification.get("json_submissions", [])
        if not isinstance(submission_modes, list) or any(
            not isinstance(mode, str) for mode in submission_modes
        ):
            raise TypeError(
                f"cli_backends.{name}.json_submissions must be an array of mode names"
            )
        try:
            json_submissions = frozenset(
                SubmissionMode(mode) for mode in submission_modes
            )
        except ValueError as error:
            raise ValueError(
                f"cli_backends.{name}.json_submissions contains an unknown mode"
            ) from error
        credentials = specification.get("credential_environment", [])
        if not isinstance(credentials, list) or any(
            not isinstance(value, str) for value in credentials
        ):
            raise ValueError(
                f"cli_backends.{name}.credential_environment must be a list of variable names"
            )
        result[name] = CommandCliBackend(
            execution_backend,
            argv,
            capabilities=CommandCliCapabilities(
                read_only=configured_capabilities["read_only"],
                repository_checks=configured_capabilities["repository_checks"],
                json_submissions=json_submissions,
            ),
            credential_names=tuple(credentials),
        )
    return result


def create_configured_agents(
    runner: ProcessRunner,
    configuration: Mapping[str, Any],
    default_agents: Mapping[str, Any],
    *,
    externally_sandboxed: bool = False,
) -> dict[str, Any]:
    """Build the configured agent catalog from explicit application settings."""
    execution_backend = configured_execution_backend(runner, configuration)
    return configured_agents(
        configuration.get("agents", default_agents),
        available_backends(
            execution_backend,
            command_backends(
                execution_backend, configuration.get("cli_backends", {})
            ),
            codex_cli_settings=CodexCliSettings.from_configuration(
                configuration.get("codex_cli")
            ),
            claude_code_settings=ClaudeCodeSettings.from_configuration(configuration.get("claude_code")),
            codex_cli_externally_sandboxed=externally_sandboxed,
        ),
    )


def configured_execution_backend(
    runner: ProcessRunner, configuration: Mapping[str, Any]
) -> ExecutionBackend:
    """Select the configured execution runtime, defaulting to local subprocesses."""
    settings = configuration.get("execution", {})
    if not isinstance(settings, Mapping):
        raise TypeError("execution must be an object")
    unknown = settings.keys() - {"backend"}
    if unknown:
        raise ValueError(f"Unknown execution settings: {sorted(unknown)}")
    backend = settings.get("backend", "local")
    if not isinstance(backend, str):
        raise TypeError("execution.backend must be a string")
    if backend != "local":
        raise ValueError(
            f"Unsupported execution backend {backend!r}; only 'local' is available"
        )
    return LocalExecutionBackend(runner)


def configured_agent_planner(
    planner: AgentPlanner, configuration: Mapping[str, Any]
) -> AgentPlanner:
    """Apply explicit per-role session settings without changing planner policy defaults."""
    configured = configuration.get("agents", {})
    if not isinstance(configured, Mapping):
        raise TypeError("agents must be an object")
    sessions: dict[str, SessionPersistence] = {}
    for role, settings in configured.items():
        if not isinstance(role, str) or not isinstance(settings, Mapping):
            raise TypeError("agents entries must map role names to objects")
        session = settings.get("session_persistence")
        if session is None:
            continue
        if not isinstance(session, str):
            raise TypeError(f"agents.{role}.session_persistence must be a string")
        try:
            sessions[role] = SessionPersistence(session)
        except ValueError as error:
            raise ValueError(
                f"agents.{role}.session_persistence must be transient or resumable"
            ) from error

    def prepare(
        item: WorkItem, step: AgentStep, context: AgentExecutionContext
    ) -> PreparedAgentStep:
        prepared = planner(item, step, context)
        prepared = replace(prepared, request=replace(prepared.request, on_activity=context.on_activity))
        session = sessions.get(step.agent)
        if session is None:
            return prepared
        request = replace(
            prepared.request,
            policy=replace(prepared.request.policy, session=session),
        )
        return replace(prepared, request=request)

    return prepare
