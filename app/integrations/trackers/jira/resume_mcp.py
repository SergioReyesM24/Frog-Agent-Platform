"""Build temporary Jira tools for a resumed agent CLI session."""

import json
import os
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from app.paths import PROJECT_ROOT

_APPLICATION_ROOT = PROJECT_ROOT
_SERVER_MODULE = "app.integrations.trackers.jira.comment_server"


@dataclass(frozen=True)
class ResumeMcpConfiguration:
    server_name: str
    cli_arguments: tuple[str, ...]
    cleanup_path: Path
    cleanup_directory: bool = False

    def cleanup(self) -> None:
        if self.cleanup_directory:
            shutil.rmtree(self.cleanup_path, ignore_errors=True)
        else:
            self.cleanup_path.unlink(missing_ok=True)


def create_resume_mcp_configuration(
    backend: str,
    issue_key: str,
    endpoint: str,
    capability: str,
    followup_endpoint: str | None = None,
    followup_capability: str | None = None,
) -> ResumeMcpConfiguration:
    """Create session-scoped Jira MCP config without passing Jira tokens to CLIs."""
    if (followup_endpoint is None) != (followup_capability is None):
        raise ValueError(
            "Follow-up endpoint and capability must be configured together"
        )
    server_name = f"orchestrator_jira_{uuid4().hex[:10]}"
    server_args = [
        "-m",
        _SERVER_MODULE,
        "--issue-key",
        issue_key,
        "--endpoint",
        endpoint,
        "--capability",
        capability,
    ]
    if followup_endpoint is not None:
        assert followup_capability is not None
        server_args.extend(
            (
                "--followup-endpoint",
                followup_endpoint,
                "--followup-capability",
                followup_capability,
            )
        )

    if backend == "claude_code":
        directory = Path(tempfile.mkdtemp(prefix="orchestrator-resume-mcp-"))
        config_path = directory / "claude-mcp.json"
        config_path.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        server_name: {
                            "command": sys.executable,
                            "args": server_args,
                            "env": {"PYTHONPATH": str(_APPLICATION_ROOT)},
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        return ResumeMcpConfiguration(
            server_name,
            ("--mcp-config", str(config_path)),
            directory,
            cleanup_directory=True,
        )

    if backend == "codex_cli":
        codex_home = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
        if not codex_home.is_dir():
            raise FileNotFoundError(
                f"Codex configuration directory is missing: {codex_home}"
            )
        profile_name = f"orchestrator_resume_{uuid4().hex}"
        profile_path = codex_home / f"{profile_name}.config.toml"
        profile_path.write_text(
            "\n".join(
                (
                    f"[mcp_servers.{server_name}]",
                    f"command = {_toml_string(sys.executable)}",
                    "args = ["
                    + ", ".join(_toml_string(value) for value in server_args)
                    + "]",
                    f"env = {{ PYTHONPATH = {_toml_string(str(_APPLICATION_ROOT))} }}",
                    "",
                )
            ),
            encoding="utf-8",
        )
        return ResumeMcpConfiguration(
            server_name,
            ("--profile", profile_name),
            profile_path,
        )

    raise ValueError(f"Unknown agent backend: {backend}")


def _toml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)
