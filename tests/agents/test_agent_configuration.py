import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

from app.agents.configuration import (
    command_backends,
    create_configured_agents,
    configured_agent_planner,
    configured_execution_backend,
)
from app.agents.policy import (
    AgentPolicy,
    SessionPersistence,
    SubmissionContract,
    SubmissionMode,
)
from app.agents.submission import validate_submission_payload
from app.domain import AgentRequest, WorkItem, WorkKind
from app.integrations.trackers.jira.agent_planning import jira_agent_planner
from app.runtime.execution import LocalExecutionBackend
from app.runtime.process_runner import ProcessRunner
from app.workflows.engine import AgentExecutionContext
from app.workflows.models import AgentStep


def local_execution_backend():
    return LocalExecutionBackend(ProcessRunner())


def test_agent_composition_passes_external_sandbox_to_codex_cli():
    with patch(
        "app.agents.configuration.available_backends", return_value={}
    ) as build_backends:
        create_configured_agents(
            ProcessRunner(), {}, {}, externally_sandboxed=True
        )

    assert build_backends.call_args.kwargs["codex_cli_externally_sandboxed"] is True


def test_configured_cli_receives_prompt_on_stdin_and_worktree():
    import asyncio
    import sys
    with tempfile.TemporaryDirectory() as directory:
        workspace = Path(directory)
        backends = command_backends(local_execution_backend(), {"custom": {"argv": [sys.executable, "-c", "import sys; print(sys.stdin.read())"]}})
        item = WorkItem("custom", "task-1", "change", "ready", "Title", "", "repo", "branch", workspace)
        result = asyncio.run(backends["custom"].execute(AgentRequest(item, "implementer", "expected prompt", workspace, AgentPolicy())))
        assert result.success
        assert result.stdout.strip() == "expected prompt"


@pytest.mark.parametrize(
    ("mode", "payload"),
    [
        (SubmissionMode.REVIEW, {"summary": "Reviewed", "findings": [], "responses": []}),
        (SubmissionMode.BUG_REVIEW, {"status": "approved", "summary": "Verified", "findings": []}),
        (SubmissionMode.ISSUE_COMMENT, {"body": "Checked"}),
        (SubmissionMode.INVESTIGATION, {"status": "needs_evidence", "missing_evidence": ["logs"]}),
        (SubmissionMode.PR_FIX, {"status": "fixed", "summary": "Applied fix"}),
    ],
)
def test_configured_cli_returns_schema_validated_json_submission(mode, payload):
    import asyncio

    envelope = json.dumps({"kind": mode.value, "payload": payload})
    script = f"print({envelope!r})"
    with tempfile.TemporaryDirectory() as directory:
        workspace = Path(directory)
        backend = command_backends(
            local_execution_backend(),
            {
                "custom": {
                    "argv": [sys.executable, "-c", script],
                    "json_submissions": [mode.value],
                }
            },
        )["custom"]
        item = WorkItem(
            "custom", "task-1", "change", "ready", "Title", "", "repo", "branch", workspace
        )
        request = AgentRequest(
            item,
            "reviewer",
            "Return the submission as JSON",
            workspace,
            AgentPolicy(submission=SubmissionContract(mode, required=True)),
        )

        result = asyncio.run(backend.execute(request))

    assert result.success
    assert result.parsed_output == validate_submission_payload(mode, payload)


@pytest.mark.parametrize(
    "stdout",
    [
        'progress\\n{"kind":"review","payload":{"summary":"ok","findings":[],"responses":[]}}',
        '{"kind":"pr_fix","payload":{"status":"fixed","summary":"ok"}}',
        '{"kind":"review","payload":{"summary":"ok","findings":[],"responses":[],"extra":true}}',
        '{"kind":"review","kind":"review","payload":{"summary":"ok","findings":[],"responses":[]}}',
    ],
)
def test_configured_cli_rejects_mixed_mismatched_or_schema_invalid_submission(stdout):
    import asyncio

    with tempfile.TemporaryDirectory() as directory:
        workspace = Path(directory)
        script = f"print({stdout!r})"
        backend = command_backends(
            local_execution_backend(),
            {
                "custom": {
                    "argv": [sys.executable, "-c", script],
                    "json_submissions": ["review"],
                }
            },
        )["custom"]
        item = WorkItem(
            "custom", "task-1", "change", "ready", "Title", "", "repo", "branch", workspace
        )
        request = AgentRequest(
            item,
            "reviewer",
            "Return JSON",
            workspace,
            AgentPolicy(
                submission=SubmissionContract(SubmissionMode.REVIEW, required=True)
            ),
        )
        result = asyncio.run(backend.execute(request))

    assert not result.success
    assert result.parsed_output is None
    assert "invalid JSON submission" in result.error


@pytest.mark.parametrize(
    ("required", "expected_success"), [(True, False), (False, True)]
)
def test_configured_cli_handles_absent_optional_submission(required, expected_success):
    import asyncio

    with tempfile.TemporaryDirectory() as directory:
        workspace = Path(directory)
        backend = command_backends(
            local_execution_backend(),
            {
                "custom": {
                    "argv": [sys.executable, "-c", "pass"],
                    "json_submissions": ["review"],
                }
            },
        )["custom"]
        item = WorkItem(
            "custom", "task-1", "change", "ready", "Title", "", "repo", "branch", workspace
        )
        request = AgentRequest(
            item,
            "reviewer",
            "Return JSON",
            workspace,
            AgentPolicy(
                submission=SubmissionContract(SubmissionMode.REVIEW, required=required)
            ),
        )
        result = asyncio.run(backend.execute(request))

    assert result.success is expected_success
    assert result.parsed_output is None
    if required:
        assert "was not returned" in result.error


@pytest.mark.parametrize("settings", [{"custom": {"argv": "echo"}}, {"custom": {"argv": ["echo"], "read_only": "true"}}, {"custom": {"argv": ["echo"], "json_submissions": ["unknown"]}}, {"custom": {"argv": ["echo"], "typo": True}}])
def test_invalid_cli_configuration_is_rejected(settings):
    with pytest.raises((TypeError, ValueError)):
        command_backends(local_execution_backend(), settings)


def test_execution_backend_defaults_to_local_and_accepts_local_explicitly():
    assert isinstance(
        configured_execution_backend(ProcessRunner(), {}), LocalExecutionBackend
    )
    assert isinstance(
        configured_execution_backend(
            ProcessRunner(), {"execution": {"backend": "local"}}
        ),
        LocalExecutionBackend,
    )


@pytest.mark.parametrize(
    "configuration",
    [
        {"execution": "local"},
        {"execution": {"backend": "docker"}},
        {"execution": {"backend": "local", "namespace": "agents"}},
    ],
)
def test_unsupported_execution_backend_configuration_is_rejected(configuration):
    with pytest.raises((TypeError, ValueError)):
        configured_execution_backend(ProcessRunner(), configuration)


def test_jira_planner_can_explicitly_use_transient_configured_cli():
    import asyncio

    with tempfile.TemporaryDirectory() as directory:
        workspace = Path(directory)
        backend = command_backends(
            local_execution_backend(),
            {
                "custom": {
                    "argv": [sys.executable, "-c", "import sys; sys.stdin.read()"],
                    "json_submissions": ["issue_comment"],
                }
            },
        )["custom"]
        item = WorkItem(
            "jira", "ENG-42", "Task", "Open", "Change", "Details",
            "service", "agent/ENG-42", workspace,
        )
        context = AgentExecutionContext(
            cwd=workspace,
            on_output=lambda _stream, _text: None,
            cancel_event=None,
            test_command=(),
            managed_test_runtime=False,
        )
        planner = configured_agent_planner(
            jira_agent_planner,
            {"agents": {"implementer": {"session_persistence": "transient"}}},
        )
        prepared = planner(
            item,
            AgentStep(id="implement", type="agent", agent="implementer"),
            context,
        )

        assert prepared.request.policy.session is SessionPersistence.TRANSIENT
        result = asyncio.run(backend.execute(prepared.request))

    assert result.success


def test_session_policy_override_is_explicit_and_preserves_planner_defaults():
    from app.workflows.bug_planning import bug_agent_plan

    with tempfile.TemporaryDirectory() as directory:
        workspace = Path(directory)
        item = WorkItem(
            "linear", "ENG-42", "Bug", "Open", "Crash", "Details",
            "service", "agent/ENG-42", workspace, kind=WorkKind.BUG,
        )
        context = AgentExecutionContext(
            cwd=workspace,
            on_output=lambda _stream, _text: None,
            cancel_event=None,
            test_command=(),
            managed_test_runtime=False,
        )
        step = AgentStep(id="investigate", type="agent", agent="investigator")

        default = configured_agent_planner(bug_agent_plan, {})(item, step, context)
        transient = configured_agent_planner(
            bug_agent_plan,
            {"agents": {"investigator": {"session_persistence": "transient"}}},
        )(item, step, context)

    assert default.request.policy.session is SessionPersistence.RESUMABLE
    assert transient.request.policy.session is SessionPersistence.TRANSIENT
    assert default.request.policy.submission == transient.request.policy.submission


@pytest.mark.parametrize("value", [True, "auto", "TRANSIENT", 1])
def test_invalid_agent_session_persistence_is_rejected(value):
    with pytest.raises((TypeError, ValueError)):
        configured_agent_planner(
            jira_agent_planner,
            {"agents": {"implementer": {"session_persistence": value}}},
        )
