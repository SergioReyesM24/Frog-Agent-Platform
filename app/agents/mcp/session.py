"""Run-scoped MCP submission sessions for agent CLIs."""

import json
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from pydantic import ValidationError

from app.agents.policy import AgentPolicy, SubmissionMode
from app.agents.submission import validate_submission_payload
from app.paths import PROJECT_ROOT

_SERVER_NAME = "orchestrator_submission"
_APPLICATION_ROOT = PROJECT_ROOT
_SERVER_MODULE = "app.agents.mcp.launcher"

@dataclass(frozen=True)
class SubmissionResult:
    value: dict | None
    error: str | None


class McpSubmissionSession:
    """Expose one staged submission tool and read its result after the CLI exits."""

    def __init__(self, mode: SubmissionMode, *, required: bool):
        self.mode = mode.value
        self.required = required
        self._temporary = tempfile.TemporaryDirectory(prefix="orchestrator-mcp-")
        self._directory = Path(self._temporary.name)
        self._result_path = self._directory / "submission.json"

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc_info: object) -> None:
        self._temporary.cleanup()

    @property
    def tool_name(self) -> str:
        return {
            "review": "submit_review",
            "bug_review": "submit_bug_review",
            "issue_comment": "submit_issue_comment",
            "investigation": "submit_investigation",
            "pr_fix": "submit_pr_fix",
        }[self.mode]

    @property
    def claude_tool_name(self) -> str:
        return f"mcp__{_SERVER_NAME}__{self.tool_name}"

    def codex_config_override(self) -> str:
        server = self._server_config()
        server["tools"] = {self.tool_name: {"approval_mode": "approve"}}
        servers = {_SERVER_NAME: server}
        return "mcp_servers=" + _toml_value(servers)

    def claude_config_path(self) -> Path:
        path = self._directory / "claude-mcp.json"
        path.write_text(
            json.dumps({"mcpServers": {_SERVER_NAME: self._server_config()}}),
            encoding="utf-8",
        )
        return path

    def read_result(self) -> SubmissionResult:
        if not self._result_path.is_file():
            if self.required:
                return SubmissionResult(
                    None, f"Required MCP tool {self.tool_name} was not called"
                )
            return SubmissionResult(None, None)

        try:
            handoff = json.loads(self._result_path.read_text(encoding="utf-8"))
            if not isinstance(handoff, dict) or handoff.get("mode") != self.mode:
                raise ValueError("MCP submission belongs to another tool")
            calls = handoff.get("calls")
            if isinstance(calls, bool) or not isinstance(calls, int) or calls != 1:
                raise ValueError(f"MCP tool {self.tool_name} must be called once")
            if handoff.get("error"):
                raise ValueError(str(handoff["error"]))
            payload = handoff.get("payload")
            return SubmissionResult(
                validate_submission_payload(SubmissionMode(self.mode), payload), None
            )
        except (OSError, json.JSONDecodeError, TypeError, ValueError, ValidationError):
            return SubmissionResult(
                None, f"MCP tool {self.tool_name} returned invalid data"
            )

    def _server_config(self) -> dict:
        return {
            "command": sys.executable,
            "args": [
                "-m",
                _SERVER_MODULE,
                "--mode",
                self.mode,
                "--result-file",
                str(self._result_path),
            ],
            "env": {"PYTHONPATH": str(_APPLICATION_ROOT)},
        }


@contextmanager
def submission_session_for(
    policy: AgentPolicy,
) -> Iterator[McpSubmissionSession | None]:
    contract = policy.submission
    session = (
        McpSubmissionSession(contract.mode, required=contract.required)
        if contract is not None
        else None
    )
    if session is None:
        yield None
    else:
        with session:
            yield session


def _toml_value(value: object) -> str:
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    if isinstance(value, dict):
        entries = ", ".join(f"{key}={_toml_value(item)}" for key, item in value.items())
        return "{" + entries + "}"
    raise TypeError(f"Unsupported TOML value: {type(value).__name__}")
