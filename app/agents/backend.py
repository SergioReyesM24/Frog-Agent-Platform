"""Agent backends execute prompts without owning workflow or Git operations."""

import json
import shutil
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from app.agents.claude_code import ClaudeCodeSettings
from app.agents.codex_cli import CodexCliSettings
from app.agents.mcp.session import submission_session_for
from app.agents.policy import (
    AgentAccess,
    SessionPersistence,
    SubmissionMode,
)
from app.agents.submission import validate_submission_payload
from app.domain import AgentRequest, AgentResult
from app.runtime.environment import agent_environment
from app.runtime.events import AgentActivity
from app.runtime.execution import ExecutionBackend, ExecutionSpec
from app.runtime.redaction import redact_output, redactions


class AgentBackend(Protocol):
    @property
    def name(self) -> str: ...

    async def execute(self, request: AgentRequest) -> AgentResult: ...


def _write_logs(request: AgentRequest, backend: str, stdout: str, stderr: str) -> None:
    stem = request.policy.log_stem
    if stem is None:
        return
    stem.parent.mkdir(parents=True, exist_ok=True)
    Path(f"{stem}-{backend}-stdout.log").write_text(redact_output(stdout), encoding="utf-8")
    Path(f"{stem}-{backend}-proof.log").write_text(redact_output(stderr), encoding="utf-8")


@dataclass(frozen=True)
class CommandCliCapabilities:
    """Capabilities the configured command can enforce through its own argv."""

    read_only: bool = False
    repository_checks: bool = False
    json_submissions: frozenset[SubmissionMode] = frozenset()

    def __post_init__(self) -> None:
        try:
            modes = frozenset(SubmissionMode(mode) for mode in self.json_submissions)
        except (TypeError, ValueError) as error:
            raise ValueError("json_submissions contains an unknown submission mode") from error
        object.__setattr__(self, "json_submissions", modes)


class CommandCliBackend:
    """Run a caller-configured CLI command and return its process output."""

    name = "command_cli"

    def __init__(
        self,
        execution_backend: ExecutionBackend,
        argv: Sequence[str],
        *,
        capabilities: CommandCliCapabilities | None = None,
        credential_names: tuple[str, ...] = (),
    ) -> None:
        if not argv or not argv[0].strip():
            raise ValueError("A command CLI needs an executable in argv")
        self._execution_backend = execution_backend
        self._argv = tuple(argv)
        self._capabilities = capabilities or CommandCliCapabilities()
        self._credential_names = credential_names
        redactions.register_authentication_environment({}, names=credential_names, purpose="Configured CLI authentication")

    async def execute(self, request: AgentRequest) -> AgentResult:
        policy = request.policy
        if policy.access is AgentAccess.READ_ONLY and not self._capabilities.read_only:
            raise ValueError("Command CLI does not guarantee read-only access")
        if policy.session is SessionPersistence.RESUMABLE:
            raise ValueError("Command CLI does not support resumable sessions")
        if (
            policy.submission is not None
            and policy.submission.mode not in self._capabilities.json_submissions
        ):
            raise ValueError(
                "Command CLI does not support JSON submission mode "
                f"{policy.submission.mode.value}"
            )
        if policy.allow_repository_checks and not self._capabilities.repository_checks:
            raise ValueError("Command CLI does not support repository checks")
        result = await self._execution_backend.run(
            ExecutionSpec(
                executable=self._argv[0],
                args=self._argv[1:],
                cwd=request.cwd,
                stdin=request.prompt,
                env=agent_environment(credential_names=self._credential_names),
                on_output=request.on_output,
                cancel_event=request.cancel_event,
            )
        )
        _write_logs(request, self.name, result.stdout, result.stderr)
        submission = None
        submission_error = None
        if policy.submission is not None:
            submission, submission_error = _command_submission(
                result.stdout,
                policy.submission.mode,
                required=policy.submission.required,
            )
        return AgentResult(
            success=(
                result.exit_code == 0
                and not result.timed_out
                and submission_error is None
            ),
            exit_code=result.exit_code,
            stdout=result.stdout,
            stderr=result.stderr,
            raw_output="\n".join(output for output in (result.stdout, result.stderr) if output),
            parsed_output=submission,
            error=(
                "Command timed out"
                if result.timed_out
                else submission_error
            ),
        )


def _command_submission(
    stdout: str, mode: SubmissionMode, *, required: bool
) -> tuple[dict | None, str | None]:
    if not stdout.strip():
        return (
            (None, f"Required JSON submission mode {mode.value} was not returned")
            if required
            else (None, None)
        )
    try:
        envelope = json.loads(stdout, object_pairs_hook=_unique_json_object)
        if (
            not isinstance(envelope, dict)
            or envelope.keys() != {"kind", "payload"}
            or envelope.get("kind") != mode.value
        ):
            raise ValueError("submission envelope does not match the requested mode")
        return validate_submission_payload(mode, envelope["payload"]), None
    except (json.JSONDecodeError, TypeError, ValueError):
        return None, f"Command CLI returned invalid JSON submission for mode {mode.value}"


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("JSON submission contains a duplicate field")
        result[key] = value
    return result


class CodexCliBackend:
    name = "codex_cli"

    def __init__(
        self,
        execution_backend: ExecutionBackend,
        executable: str | None = None,
        settings: CodexCliSettings | None = None,
        externally_sandboxed: bool = False,
    ):
        self._execution_backend = execution_backend
        self._settings = settings or CodexCliSettings()
        self._externally_sandboxed = externally_sandboxed
        self._executable = (
            executable if executable is not None else shutil.which("codex") or "codex"
        )

    async def execute(self, request: AgentRequest) -> AgentResult:
        environment = agent_environment(
            credential_names=(self._settings.credential_environment,)
        )
        sandbox = (
            "read-only"
            if request.policy.access is AgentAccess.READ_ONLY
            else "workspace-write"
        )
        if self._externally_sandboxed:
            # This pinned CLI has no --ask-for-approval option. Its explicit
            # unattended mode is safe here because the Docker container is the
            # outer execution boundary.
            args = [
                "exec",
                "--dangerously-bypass-approvals-and-sandbox",
                "--json",
            ]
        else:
            args = ["exec", "--sandbox", sandbox, "--json"]
        args.extend(self._settings.config_overrides())
        if request.resume_session_id is not None:
            if request.policy.session is not SessionPersistence.RESUMABLE:
                raise ValueError("Resume requires a resumable agent policy")
            from uuid import UUID
            UUID(request.resume_session_id)
            args.extend(["resume", "--json"])
        if request.policy.session is SessionPersistence.TRANSIENT:
            args.append("--ephemeral")
        stream_output = _CodexStreamOutput(request.on_output, request.on_activity)
        with submission_session_for(request.policy) as session:
            if session is not None:
                args.extend(["-c", session.codex_config_override()])
            if request.resume_session_id is not None:
                args.extend([request.resume_session_id, "-"])
            executable = self._executable
            if self._externally_sandboxed and request.policy.access is AgentAccess.READ_ONLY:
                # Codex's Bubblewrap needs namespaces unavailable in an
                # unprivileged runner. Enforce writes before starting the CLI,
                # so the CLI and every child inherit the same kernel policy.
                args = [str(Path(__file__).with_name("read_only_exec.py")), executable, *args]
                executable = sys.executable
            result = await self._execution_backend.run(
                ExecutionSpec(
                    executable=executable,
                    args=tuple(args),
                    cwd=request.cwd,
                    stdin=request.prompt,
                    env=environment,
                    on_output=stream_output,
                    cancel_event=request.cancel_event,
                )
            )
            submission = session.read_result() if session is not None else None
        stdout = stream_output.finish(result.stdout)
        _write_logs(request, self.name, stdout, result.stderr)
        return AgentResult(
            success=(
                result.exit_code == 0
                and not result.timed_out
                and (submission is None or submission.error is None)
            ),
            exit_code=result.exit_code,
            stdout=stdout,
            final_response=stream_output.final_response,
            stderr=result.stderr,
            raw_output="\n".join(
                output for output in (stdout, result.stderr) if output
            ),
            parsed_output=submission.value if submission is not None else None,
            error=(
                submission.error
                if result.exit_code == 0 and not result.timed_out and submission
                else None
            ),
            session_id=(stream_output.session_id if request.policy.session is SessionPersistence.RESUMABLE else None),
        )


class ClaudeCodeBackend:
    """Run Claude Code through the same prompt/work-item contract as other agents."""

    name = "claude_code"

    def __init__(
        self, execution_backend: ExecutionBackend, executable: str | None = None,
        *, settings: "ClaudeCodeSettings | None" = None,
    ):
        self._execution_backend = execution_backend
        self._settings = settings or ClaudeCodeSettings()
        self._executable = (
            executable if executable is not None else shutil.which("claude") or "claude"
        )

    async def execute(self, request: AgentRequest) -> AgentResult:
        if request.resume_session_id is not None:
            raise ValueError("Remote Claude session restoration is not implemented")
        environment = agent_environment(credential_names=("ANTHROPIC_API_KEY",))
        if self._settings.base_url is not None:
            environment["ANTHROPIC_BASE_URL"] = self._settings.base_url
        read_only = request.policy.access is AgentAccess.READ_ONLY
        args = [
            "--print",
            "--output-format",
            "stream-json",
            "--verbose",
            "--include-partial-messages",
        ]
        if self._settings.model is not None:
            args.extend(["--model", self._settings.model])
        if request.policy.session is SessionPersistence.TRANSIENT:
            args.append("--no-session-persistence")
        if read_only:
            args.extend(["--permission-mode", "plan"])
        else:
            args.extend(["--permission-mode", "acceptEdits"])
        stream_output = _ClaudeStreamOutput(request.on_output)
        with submission_session_for(request.policy) as session:
            allowed_tools = ["Bash"] if request.policy.allow_repository_checks else []
            if session is not None:
                allowed_tools.append(session.claude_tool_name)
            if session is not None:
                args.extend(
                    [
                        "--strict-mcp-config",
                        "--mcp-config",
                        str(session.claude_config_path()),
                    ]
                )
            if allowed_tools:
                args.extend(["--allowedTools", *allowed_tools])
            result = await self._execution_backend.run(
                ExecutionSpec(
                    executable=self._executable,
                    args=tuple(args),
                    cwd=request.cwd,
                    stdin=request.prompt,
                    env=environment,
                    on_output=stream_output,
                    cancel_event=request.cancel_event,
                )
            )
            submission = session.read_result() if session is not None else None
        stdout = stream_output.finish(result.stdout)
        _write_logs(request, self.name, stdout, result.stderr)
        return AgentResult(
            success=(
                result.exit_code == 0
                and not result.timed_out
                and (submission is None or submission.error is None)
            ),
            exit_code=result.exit_code,
            stdout=stdout,
            final_response=stream_output.final_response,
            stderr=result.stderr,
            raw_output="\n".join(
                output for output in (result.stdout, result.stderr) if output
            ),
            parsed_output=submission.value if submission is not None else None,
            error=(
                submission.error
                if result.exit_code == 0 and not result.timed_out and submission
                else None
            ),
            session_id=(stream_output.session_id if request.policy.session is SessionPersistence.RESUMABLE else None),
        )


class _CodexStreamOutput:
    """Extract the saved thread id and readable messages from Codex JSONL."""

    def __init__(self, on_output: Callable[[str, str], None] | None,
                 on_activity: Callable[[dict[str, Any]], None] | None = None) -> None:
        self._on_output = on_output
        self._on_activity = on_activity
        self._buffer = ""
        self._output: list[str] = []
        self.final_response = ""
        self.session_id: str | None = None

    def __call__(self, stream: str, chunk: str) -> None:
        if stream != "stdout":
            if self._on_output is not None:
                self._on_output(stream, chunk)
            return
        self._buffer += chunk
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            self._consume(line)

    def finish(self, raw_stdout: str) -> str:
        if self._buffer:
            self._consume(self._buffer)
            self._buffer = ""
        if not self._output and raw_stdout:
            self._emit(raw_stdout)
        return "".join(self._output)

    def _consume(self, line: str) -> None:
        if not line:
            return
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            self._emit(line + "\n")
            return
        if not isinstance(event, dict):
            return
        item = event.get("item")
        if self._on_activity is not None and event.get("type") in {"item.started", "item.completed"} and isinstance(item, dict):
            item_type = item.get("type")
            activity_type = (
                {
                    "command_execution": "command",
                    "mcp_tool_call": "tool",
                    "file_change": "changes",
                    "web_search": "search",
                }.get(item_type)
                if isinstance(item_type, str)
                else None
            )
            if activity_type:
                summary = item.get("command") or item.get("tool") or item.get("query") or item.get("changes") or item.get("type")
                self._on_activity(AgentActivity.model_validate({"type": activity_type, "summary": redact_output(str(summary))[:4000],
                    "status": item.get("status", "running" if event["type"] == "item.started" else "completed"),
                    "exit_code": item.get("exit_code"), "output": redact_output(str(item.get("aggregated_output", "")))[-4000:]}).model_dump())
        if event.get("type") == "thread.started":
            thread_id = event.get("thread_id")
            if isinstance(thread_id, str):
                self.session_id = thread_id
        elif event.get("type") == "item.started":
            item = event.get("item")
            item_type = item.get("type") if isinstance(item, dict) else None
            if isinstance(item_type, str) and item_type not in {
                "agent_message",
                "reasoning",
            }:
                labels = {
                    "command_execution": "Codex ejecuta un comando",
                    "mcp_tool_call": "Codex usa una herramienta",
                    "web_search": "Codex consulta la web",
                }
                label = labels.get(item_type, f"Codex inicia {item_type}")
                self._emit_progress(f"\n[{label}]\n")
        elif event.get("type") == "item.completed":
            item = event.get("item")
            if (
                isinstance(item, dict)
                and item.get("type") == "agent_message"
                and isinstance(item.get("text"), str)
            ):
                self.final_response = item["text"]
                self._emit(item["text"])

    def _emit(self, text: str) -> None:
        if not text:
            return
        self._output.append(text)
        if self._on_output is not None:
            self._on_output("stdout", text)

    def _emit_progress(self, text: str) -> None:
        if self._on_output is not None:
            self._on_output("stdout", text)


class _ClaudeStreamOutput:
    """Turn Claude's JSONL stream into readable, incremental step output."""

    def __init__(self, on_output: Callable[[str, str], None] | None) -> None:
        self._on_output = on_output
        self._buffer = ""
        self._output: list[str] = []
        self.final_response = ""
        self._assistant_text_streamed = False
        self._assistant_text: list[str] = []
        self._final_message: str | None = None
        self.session_id: str | None = None
        self._tool_ids: set[str] = set()
        self._tool_names: dict[str, str] = {}

    def __call__(self, stream: str, chunk: str) -> None:
        if stream != "stdout":
            if self._on_output is not None:
                self._on_output(stream, chunk)
            return

        self._buffer += chunk
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            self._consume(line)

    def finish(self, raw_stdout: str) -> str:
        if self._buffer:
            self._consume(self._buffer)
            self._buffer = ""
        self.final_response = self._final_message if self._final_message is not None else "".join(self._assistant_text)
        if not self._assistant_text_streamed:
            final_message = self._final_message or "".join(self._assistant_text)
            if not final_message and raw_stdout:
                final_message = raw_stdout
            self._emit(final_message)
        return "".join(self._output)

    def _consume(self, line: str) -> None:
        if not line:
            return
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            self._emit(line + "\n")
            return
        if not isinstance(event, dict):
            return

        event_type = event.get("type")
        if event_type == "system" and event.get("subtype") == "init":
            session_id = event.get("session_id")
            if isinstance(session_id, str):
                self.session_id = session_id
        elif event_type == "stream_event":
            self._stream_event(event.get("event"))
        elif event_type == "assistant":
            self._assistant_message(event.get("message"))
        elif event_type == "user":
            self._tool_results(event.get("message"))
        elif event_type == "result" and isinstance(event.get("result"), str):
            self._final_message = event["result"]

    def _stream_event(self, event: object) -> None:
        if not isinstance(event, dict):
            return
        if event.get("type") == "content_block_start":
            block = event.get("content_block")
            if isinstance(block, dict) and block.get("type") == "tool_use":
                self._tool_use(block)
        elif event.get("type") == "content_block_delta":
            delta = event.get("delta")
            if (
                isinstance(delta, dict)
                and delta.get("type") == "text_delta"
                and isinstance(delta.get("text"), str)
            ):
                self._assistant_text_streamed = True
                self._emit(delta["text"])

    def _assistant_message(self, message: object) -> None:
        if not isinstance(message, dict):
            return
        content = message.get("content")
        if not isinstance(content, list):
            return
        self._assistant_text = []
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and isinstance(block.get("text"), str):
                self._assistant_text.append(block["text"])
            elif block.get("type") == "tool_use":
                self._tool_use(block)

    def _tool_use(self, block: dict[str, Any]) -> None:
        tool_id = block.get("id")
        name = block.get("name")
        if not isinstance(name, str) or not name:
            return
        if isinstance(tool_id, str):
            if tool_id in self._tool_ids:
                return
            self._tool_ids.add(tool_id)
            self._tool_names[tool_id] = name
        self._emit(f"\n[Claude usa {name}]\n")

    def _tool_results(self, message: object) -> None:
        if not isinstance(message, dict):
            return
        content = message.get("content")
        if not isinstance(content, list):
            return
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool_result":
                continue
            tool_id = block.get("tool_use_id")
            name = self._tool_names.get(tool_id) if isinstance(tool_id, str) else None
            if name is not None:
                self._emit(f"[Resultado de {name}]\n")

    def _emit(self, text: str) -> None:
        if not text:
            return
        self._output.append(text)
        if self._on_output is not None:
            self._on_output("stdout", text)


class FakeAgentBackend:
    name = "fake"

    def __init__(self, result: AgentResult):
        self.result = result
        self.calls: list[AgentRequest] = []

    async def execute(self, request: AgentRequest) -> AgentResult:
        self.calls.append(request)
        return self.result


def configured_agents(
    settings: Mapping[str, Mapping[str, str]], available: Mapping[str, AgentBackend]
) -> dict[str, AgentBackend]:
    agents = {}
    for role, configuration in settings.items():
        backend_name = configuration.get("backend")
        if backend_name is None or backend_name not in available:
            raise ValueError(
                f"Unknown agent backend {backend_name!r} for role {role!r}"
            )
        agents[role] = available[backend_name]
    return agents


def available_backends(
    runner: ExecutionBackend,
    additional: Mapping[str, AgentBackend] | None = None,
    *,
    codex_cli_settings: CodexCliSettings | None = None,
    claude_code_settings: "ClaudeCodeSettings | None" = None,
    codex_cli_externally_sandboxed: bool = False,
) -> dict[str, AgentBackend]:
    available: dict[str, AgentBackend] = {}
    codex = shutil.which("codex")
    if codex:
        available["codex_cli"] = CodexCliBackend(
            runner,
            codex,
            settings=codex_cli_settings,
            externally_sandboxed=codex_cli_externally_sandboxed,
        )
    claude = shutil.which("claude")
    if claude:
        available["claude_code"] = ClaudeCodeBackend(runner, claude, settings=claude_code_settings)
    for name, backend in (additional or {}).items():
        if not name.strip() or name in available:
            raise ValueError(f"Duplicate or empty agent backend name: {name!r}")
        available[name] = backend
    return available
