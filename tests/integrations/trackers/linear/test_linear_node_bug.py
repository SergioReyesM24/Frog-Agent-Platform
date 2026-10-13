import shutil
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from app.agents.backend import FakeAgentBackend
from app.domain import AgentResult
from app.integrations.trackers.linear.client import LinearIssue
from app.integrations.trackers.linear.composition import run_linear_issue
from app.storage.persistence import RunStore
from tests.integrations.trackers.linear.test_linear_composition import git


@pytest.mark.skipif(
    shutil.which("node") is None,
    reason="Node is required for this ecosystem integration test",
)
@pytest.mark.parametrize("assertion_red", [True, False])
def test_linear_bug_uses_node_profile_and_requires_real_red_before_implementation(
    tmp_path, monkeypatch, assertion_red
):
    remote, seed = tmp_path / "remote.git", tmp_path / "seed"
    git(tmp_path, "init", "--bare", str(remote))
    git(tmp_path, "init", "-b", "main", str(seed))
    git(seed, "config", "user.email", "test@example.com")
    git(seed, "config", "user.name", "Test")
    (seed / "value.js").write_text("module.exports = 1;\n", encoding="utf-8")
    git(seed, "add", ".")
    git(seed, "commit", "-m", "Initial")
    git(seed, "remote", "add", "origin", str(remote))
    git(seed, "push", "origin", "main")
    (tmp_path / "bug.yaml").write_text(
        "name: custom-node-bug\nsteps:\n"
        "  - {id: setup, type: command, command: repository_setup}\n"
        "  - {id: investigate, type: agent, agent: investigator}\n"
        "  - {id: write, type: agent, agent: test_writer}\n"
        "  - {id: implement, type: agent, agent: implementer}\n",
        encoding="utf-8",
    )
    client = MagicMock()
    client.connection_id = "tenant-node"
    client.fetch_issue.return_value = LinearIssue(
        "uuid-1",
        "ENG-1",
        "Return the correct value",
        "Return 2",
        "https://linear.invalid/ENG-1",
        "team-1",
        "Team",
        "ENG",
        None,
        None,
        None,
        "Todo",
        "unstarted",
        ("bug",),
    )
    store = RunStore(tmp_path / "state.db")

    class Writer(FakeAgentBackend):
        async def execute(self, request):
            assert request.cwd.name == "spec"
            assertion = (
                "assert.equal(require('../value.js'), 2)"
                if assertion_red
                else "assert.equal(1, 1)"
            )
            (request.cwd / "bug.test.js").write_text(
                "const test = require('node:test'); const assert = require('node:assert/strict');\n"
                + f"test('regression', () => {{ {assertion}; }});\n",
                encoding="utf-8",
            )
            return await super().execute(request)

    class Implementer(FakeAgentBackend):
        async def execute(self, request):
            assert any(
                run["gate_status"] == "RED_CONFIRMED" for run in store.list_runs()
            )
            (request.cwd / "value.js").write_text(
                "module.exports = 2;\n", encoding="utf-8"
            )
            return await super().execute(request)

    investigator = FakeAgentBackend(
        AgentResult(
            True,
            0,
            "",
            "",
            "",
            parsed_output={
                "kind": "investigation",
                "payload": {
                    "status": "reproducible",
                    "suspected_component": "value.js",
                    "hypothesis": "The export returns 1 instead of 2",
                    "evidence": ["value.js exports 1"],
                    "suggested_reproduction": "Assert that the export equals 2",
                    "missing_evidence": ["Production logs"],
                },
            },
        )
    )
    writer = Writer(
        AgentResult(True, 0, "Regression test written", "", "Regression test written")
    )
    implementer = Implementer(
        AgentResult(
            True, 0, "Fixed\nCommit summary: correct exported value", "", "Fixed"
        )
    )
    reviewer = FakeAgentBackend(
        AgentResult(
            True,
            0,
            "",
            "",
            "",
            parsed_output={
                "kind": "bug_review",
                "payload": {
                    "status": "approved",
                    "summary": "El valor corregido pasa la regresión.",
                    "findings": [],
                },
            },
        )
    )
    monkeypatch.setenv("NODE_TEST_LINEAR_AUTH", "test-token")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Linear Node Test")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "linear-node-test@example.com")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Linear Node Test")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "linear-node-test@example.com")
    configuration = {
        "linear": {
            "token_env": "NODE_TEST_LINEAR_AUTH",
            "connection_id": "tenant-node",
            "repositories": [{"team_id": "team-1", "repository": "node-repo"}],
        },
        "workspace_root": str(tmp_path / "workspaces"),
        "repositories": {
            "node-repo": {
                "local_path": str(seed),
                "remote_url": str(remote),
                "base_branch": "main",
                "test_command": [
                    "node",
                    "--test",
                    "--test-reporter=junit",
                    "--test-reporter-destination={junit_report}",
                    "{test_paths}",
                ],
                "repository_profile": {
                    "name": "junit_command",
                    "test_root": "spec",
                    "test_patterns": ["*.test.js"],
                },
            }
        },
        "routing": {"default": "bug.yaml"},
    }
    with (
        patch(
            "app.integrations.trackers.linear.composition.LinearClient"
        ) as create_client,
        patch(
            "app.integrations.trackers.linear.composition.create_configured_agents",
            return_value={
                "investigator": investigator,
                "test_writer": writer,
                "implementer": implementer,
                "reviewer": reviewer,
            },
        ),
    ):
        create_client.return_value.__enter__.return_value = client
        result = run_linear_issue("ENG-1", configuration, tmp_path, store=store)
    assert result is assertion_red
    work_item = store.find_by_external_id(
        "linear", "ENG-1", connection_id="tenant-node"
    )
    assert work_item is not None
    workspace = Path(work_item["workspace"])
    if assertion_red:
        assert len(implementer.calls) == 1
        assert len(reviewer.calls) == 1
        assert any(run["gate_status"] == "BUG_COMPLETED" for run in store.list_runs())
        assert "module.exports = 2" in (workspace / "value.js").read_text()
    else:
        assert implementer.calls == []
        assert reviewer.calls == []
        assert "module.exports = 1" in (workspace / "value.js").read_text()
