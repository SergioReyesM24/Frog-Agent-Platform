import asyncio
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.agents.backend import ClaudeCodeBackend
from app.agents.claude_code import ClaudeCodeSettings
from app.agents.configuration import (
    create_configured_agents,
    create_resume_configuration,
)
from app.agents.policy import AgentAccess, AgentPolicy
from app.domain import AgentRequest, WorkItem
from app.runtime.task_input import _worker_configuration


@pytest.mark.parametrize("value", [
    {"base_url": "https://user:secret@gateway.example"}, {"base_url": "https://gateway.example?token=secret"},
    {"base_url": "file:///tmp/gateway"}, {"base_url": "https://gateway.example:invalid"},
    {"base_url": "https://gate way.example"}, {"model": "--unexpected-flag"},
    {"base_url": "https://gateway.example/v1/messages"},
])
def test_invalid_endpoint_or_model_is_rejected(value):
    with pytest.raises(ValueError):
        ClaudeCodeSettings.from_configuration(value)


def test_claude_endpoint_survives_worker_projection_and_resume():
    configuration = {"claude_code": {"base_url": "https://models.example/claude", "model": "my-model"},
                     "agents": {"implementer": {"backend": "claude_code"}}}
    worker = _worker_configuration(configuration, "demo", {"database_path": ":memory:"})
    assert worker["claude_code"] == configuration["claude_code"]
    with patch("app.agents.backend.shutil.which", return_value="cli"):
        agents = create_configured_agents(SimpleNamespace(), worker, {})
    assert agents["implementer"]._settings.base_url == "https://models.example/claude"
    _, resume = create_resume_configuration({"ANTHROPIC_API_KEY": "test-key", "JIRA_TOKEN": "private-jira"},
                                            claude_code_settings=ClaudeCodeSettings.from_configuration(worker["claude_code"]))
    environment = resume("claude_code")
    assert environment["ANTHROPIC_BASE_URL"] == "https://models.example/claude"
    assert environment["ANTHROPIC_MODEL"] == "my-model"
    assert environment["ANTHROPIC_API_KEY"] == "test-key"
    assert "JIRA_TOKEN" not in environment


def test_claude_launch_uses_configured_endpoint_model_and_isolated_credentials():
    execution = SimpleNamespace(run=AsyncMock(return_value=SimpleNamespace(exit_code=0, timed_out=False, stdout="OK", stderr="")))
    with tempfile.TemporaryDirectory(prefix="frog-claude-test-") as directory:
        root = Path(directory)
        item = WorkItem(source="native_api", external_id="demo", type="change", state="ready", title="Demo",
                        description="Demo", repository="demo", branch="demo", workspace=root)
        request = AgentRequest(work_item=item, role="implementer", prompt="Demo", cwd=root,
                               policy=AgentPolicy(access=AgentAccess.READ_ONLY))
        settings = ClaudeCodeSettings.from_configuration({"base_url": "https://models.example/gateway/", "model": "gateway-model"})
        with patch.dict("os.environ", {"ANTHROPIC_API_KEY": "model-key", "JIRA_TOKEN": "tracker-secret"}, clear=True):
            result = asyncio.run(ClaudeCodeBackend(execution, executable="claude", settings=settings).execute(request))
        assert result.success
        launched = execution.run.await_args.args[0]
        assert launched.env["ANTHROPIC_BASE_URL"] == "https://models.example/gateway"
        assert launched.env["ANTHROPIC_API_KEY"] == "model-key" and "JIRA_TOKEN" not in launched.env
        assert launched.args[launched.args.index("--model") + 1] == "gateway-model"
