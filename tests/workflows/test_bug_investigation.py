"""The investigation decision is structured and does not write code."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock

from app.agents.backend import ClaudeCodeBackend, CodexCliBackend, FakeAgentBackend
from app.agents.mcp.session import submission_session_for
from app.agents.policy import (
    AgentAccess,
    AgentPolicy,
    SessionPersistence,
    SubmissionContract,
    SubmissionMode,
)
from app.domain import AgentRequest, AgentResult, WorkItem, WorkKind
from app.evidence.models import EvidenceBundle, EvidenceStatus, LogRecord
from app.integrations.trackers.jira.agent_planning import jira_agent_planner
from app.paths import PROJECT_ROOT
from app.runtime.process_runner import ProcessResult, ProcessRunner
from app.storage.persistence import RunStore
from app.workflows.engine import WorkflowEngine
from app.workflows.models import AgentStep, Workflow, WorkflowLoader

_BUG_WORKFLOW = (
    PROJECT_ROOT / "workflows" / "bug-investigation.yaml"
)


def investigation(status="reproducible", *, missing_evidence=None):
    return {
        "kind": "investigation",
        "payload": {
            "status": status,
            "suspected_component": "PolicyService"
            if status == "reproducible"
            else None,
            "hypothesis": "The retry is not idempotent"
            if status == "reproducible"
            else None,
            "evidence": ["policy.py:1"] if status == "reproducible" else [],
            "suggested_reproduction": (
                "Send two requests with the same id"
                if status == "reproducible"
                else None
            ),
            "missing_evidence": missing_evidence or [],
        },
    }


class BugInvestigationTest(unittest.IsolatedAsyncioTestCase):
    async def run_investigation(self, evidence, submission, source_metadata=None):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "policy.py").write_text(
                "def retry():\n    return None\n", encoding="utf-8"
            )
            item = WorkItem(
                source="jira",
                external_id="ABC-1",
                type="Bug",
                state="ready",
                title="Duplicate operation on retry",
                description="Two retries may overlap",
                repository="backend",
                branch="agent/ABC-1",
                workspace=workspace,
                kind=WorkKind.BUG,
                evidence=evidence,
                comments=("Check the production branch", "session_id=followup123"),
                source_metadata=source_metadata or {},
            )
            backend = FakeAgentBackend(AgentResult(True, 0, "", "", "", submission))
            store = RunStore(workspace / "runs.db")
            workflow = WorkflowLoader.load(_BUG_WORKFLOW)
            result = await WorkflowEngine(
                ProcessRunner(),
                {"investigator": backend},
                store,
                {},
                agent_planner=jira_agent_planner,
            ).execute(
                item,
                Workflow(
                    name=workflow.name,
                    steps=[next(step for step in workflow.steps if isinstance(step, AgentStep))],
                ),
            )
            prompt = backend.calls[0].prompt
            stored = store.get_run(result.run_id)
            self.assertNotIn(
                "log marker",
                (workspace / "runs.db").read_bytes().decode("utf-8", errors="ignore"),
            )
            return result, prompt, stored

    async def run_bug_agent(self, role, source_metadata, repository_commands=None):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "tests").mkdir()
            item = WorkItem(
                source="jira",
                external_id="ABC-1",
                type="Bug",
                state="ready",
                title="Original bug",
                description="Original description",
                repository="backend",
                branch="agent/ABC-1",
                workspace=workspace,
                kind=WorkKind.BUG,
                source_metadata=source_metadata,
            )
            backend = FakeAgentBackend(AgentResult(True, 0, "done", "", "done"))
            store = RunStore(workspace / "runs.db")
            await WorkflowEngine(
                ProcessRunner(),
                {role: backend},
                store,
                repository_commands or {},
                agent_planner=jira_agent_planner,
            ).execute(
                item,
                Workflow(
                    name="prompt-check",
                    steps=[AgentStep(id=role, type="agent", agent=role)],
                ),
            )
            return backend.calls[0].prompt

    async def test_valid_logs_reach_investigator(self):
        evidence = EvidenceBundle(
            EvidenceStatus.EVIDENCE_FOUND,
            "logs",
            {"session_id": ["abc123"]},
            [LogRecord(message="retry failed")],
        )
        result, prompt, stored = await self.run_investigation(evidence, investigation())
        self.assertEqual(result.status, "SUCCESS")
        self.assertIn("Duplicate operation on retry", prompt)
        self.assertIn("Two retries may overlap", prompt)
        self.assertIn("retry failed", prompt)
        self.assertIn(
            "policy.py:1", str(result.agent_results["investigate"].parsed_output)
        )
        self.assertNotIn("retry failed", str(stored))

    async def test_no_logs_still_allows_code_based_reproduction(self):
        evidence = EvidenceBundle(EvidenceStatus.NO_SOURCE_CONFIGURED, None, {}, [])
        result, prompt, _stored = await self.run_investigation(
            evidence, investigation(missing_evidence=["logs"])
        )
        self.assertEqual(result.status, "SUCCESS")
        self.assertIn("no_source_configured", prompt)

    async def test_investigator_can_use_temporary_reproduction_files_outside_worktree(
        self,
    ):
        evidence = EvidenceBundle(EvidenceStatus.NO_SOURCE_CONFIGURED, None, {}, [])
        _result, prompt, _stored = await self.run_investigation(
            evidence, investigation()
        )
        self.assertIn("temporary scripts or tests outside the worktree", prompt)
        self.assertIn("then remove them", prompt)
        self.assertIn("Do not change project code, tests, or configuration", prompt)
        self.assertIn("Do not implement changes or add permanent tests", prompt)

    async def test_test_writer_prompt_requires_local_setup_and_assertion_red(self):
        prompt = await self.run_bug_agent(
            "test_writer",
            {},
            {"backend": [".venv/Scripts/python.exe", "-m", "pytest"]},
        )
        self.assertIn("Configured test command", prompt)
        self.assertIn('".venv/Scripts/python.exe"', prompt)
        self.assertIn('"pytest"', prompt)
        self.assertIn("existing fixture conventions", prompt)
        self.assertIn("A valid RED is an assertion", prompt)

    async def test_human_jira_comments_reach_investigator_prompt(self):
        evidence = EvidenceBundle(EvidenceStatus.EVIDENCE_FOUND, "logs", {}, [])
        result, prompt, _stored = await self.run_investigation(
            evidence, investigation()
        )
        self.assertEqual(result.status, "SUCCESS")
        self.assertIn("Check the production branch", prompt)
        self.assertIn("session_id=followup123", prompt)

    async def test_followup_context_reaches_investigator_and_later_agents(self):
        followup = {
            "title": "Failure with a second input",
            "description": "The alternate input returns an error.",
            "impact": "A second class of requests fails.",
            "suggested_reproduction": "Send the alternate input.",
            "evidence": ["The resumed review reproduced the response."],
        }
        protected = [{"path": "tests/test_previous.py", "sha256": "a" * 64}]
        evidence = EvidenceBundle(EvidenceStatus.NO_SOURCE_CONFIGURED, None, {}, [])
        _result, investigator_prompt, _stored = await self.run_investigation(
            evidence,
            investigation(),
            {"bug_followup": followup},
        )
        self.assertIn("Failure with a second input", investigator_prompt)
        self.assertIn("alternate input", investigator_prompt)

        for role in ("test_writer", "implementer", "reviewer"):
            prompt = await self.run_bug_agent(
                role,
                {
                    "bug_followup": followup,
                    "investigation": investigation()["payload"],
                    "protected_regression_test": protected[0],
                    "protected_regression_tests": protected,
                    "bug_review_context": {"protected_regression_tests": protected},
                },
            )
            with self.subTest(role=role):
                self.assertIn("Failure with a second input", prompt)
                self.assertIn("A second class of requests fails", prompt)
                if role in {"test_writer", "implementer"}:
                    self.assertIn("tests/test_previous.py", prompt)

    async def test_needs_evidence_stops_workflow(self):
        evidence = EvidenceBundle(EvidenceStatus.NO_EVIDENCE_FOUND, "logs", {}, [])
        result, _prompt, stored = await self.run_investigation(
            evidence, investigation("needs_evidence", missing_evidence=["stack trace"])
        )
        self.assertEqual(result.status, "NEEDS_EVIDENCE")
        self.assertEqual(result.failed_step, "investigate")
        self.assertEqual(stored["status"], "NEEDS_EVIDENCE")
        self.assertEqual(stored["steps"][0]["status"], "NEEDS_EVIDENCE")

    async def test_needs_evidence_skips_following_steps(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            item = WorkItem(
                source="jira",
                external_id="ABC-1",
                type="Bug",
                state="ready",
                title="Bug",
                description="Unknown failure",
                repository="backend",
                branch="agent/ABC-1",
                workspace=workspace,
                kind=WorkKind.BUG,
                evidence=EvidenceBundle(
                    EvidenceStatus.NO_EVIDENCE_FOUND, "logs", {}, []
                ),
            )
            investigator = FakeAgentBackend(
                AgentResult(
                    True,
                    0,
                    "",
                    "",
                    "",
                    investigation("needs_evidence", missing_evidence=["stack trace"]),
                )
            )
            following = FakeAgentBackend(AgentResult(True, 0, "", "", ""))
            workflow = Workflow(
                name="investigation-gate",
                steps=[
                    AgentStep(id="investigate", type="agent", agent="investigator"),
                    AgentStep(id="following", type="agent", agent="following"),
                ],
            )
            result = await WorkflowEngine(
                ProcessRunner(),
                {"investigator": investigator, "following": following},
                RunStore(workspace / "runs.db"),
                {},
                agent_planner=jira_agent_planner,
            ).execute(item, workflow)
            self.assertEqual(result.status, "NEEDS_EVIDENCE")
            self.assertEqual(following.calls, [])

    async def test_missing_logs_must_be_reported(self):
        evidence = EvidenceBundle(EvidenceStatus.NO_SOURCE_CONFIGURED, None, {}, [])
        result, _prompt, _stored = await self.run_investigation(
            evidence, investigation()
        )
        self.assertEqual(result.status, "FAILED")

    async def test_inline_code_reference_is_accepted(self):
        evidence = EvidenceBundle(EvidenceStatus.EVIDENCE_FOUND, "logs", {}, [])
        submission = investigation()
        submission["payload"]["evidence"] = [
            "The retry implementation is discussed in policy.py:1."
        ]
        result, _prompt, _stored = await self.run_investigation(evidence, submission)
        self.assertEqual(result.status, "SUCCESS")

    async def test_descriptive_code_evidence_without_line_numbers_is_accepted(self):
        evidence = EvidenceBundle(EvidenceStatus.EVIDENCE_FOUND, "logs", {}, [])
        submission = investigation()
        submission["payload"]["evidence"] = [
            "The application factory mounts routers from a private dependency."
        ]
        result, _prompt, _stored = await self.run_investigation(evidence, submission)
        self.assertEqual(result.status, "SUCCESS")

    async def test_investigator_can_run_local_checks_and_requires_submission(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / "worktree"
            workspace.mkdir()
            item = WorkItem(
                source="jira",
                external_id="ABC-1",
                type="Bug",
                state="ready",
                title="Bug",
                description="Description",
                repository="backend",
                branch="agent/ABC-1",
                workspace=workspace,
            )
            investigation_policy = AgentPolicy(
                access=AgentAccess.WORKSPACE_WRITE,
                session=SessionPersistence.RESUMABLE,
                submission=SubmissionContract(SubmissionMode.INVESTIGATION, True),
                allow_repository_checks=True,
            )
            with submission_session_for(investigation_policy) as session:
                self.assertEqual(session.mode, "investigation")
                self.assertTrue(session.required)
                self.assertIn("submit_investigation", session.read_result().error)

            runner = Mock()
            runner.run = AsyncMock(return_value=ProcessResult(0, "", "", 0.01))
            request = AgentRequest(
                item, "investigator", "Investigate", workspace, investigation_policy
            )
            await CodexCliBackend(runner, "codex.cmd").execute(request)
            codex_args = runner.run.await_args.args[0].args
            self.assertEqual(
                codex_args[:4], ["exec", "--sandbox", "workspace-write", "--json"]
            )
            self.assertNotIn("--ephemeral", codex_args)

            runner.run.reset_mock()
            await ClaudeCodeBackend(runner, "claude.cmd").execute(request)
            claude_args = runner.run.await_args.args[0].args
            self.assertIn("--permission-mode", claude_args)
            self.assertEqual(
                claude_args[claude_args.index("--permission-mode") + 1],
                "acceptEdits",
            )
            self.assertIn("Bash", claude_args)

            runner.run.reset_mock()
            test_writer_request = AgentRequest(
                item,
                "test_writer",
                "Write test",
                workspace,
                AgentPolicy(
                    access=AgentAccess.WORKSPACE_WRITE,
                    session=SessionPersistence.RESUMABLE,
                    submission=SubmissionContract(SubmissionMode.ISSUE_COMMENT, False),
                    allow_repository_checks=True,
                ),
            )
            await ClaudeCodeBackend(runner, "claude.cmd").execute(test_writer_request)
            claude_args = runner.run.await_args.args[0].args
            self.assertIn("--permission-mode", claude_args)
            self.assertEqual(
                claude_args[claude_args.index("--permission-mode") + 1],
                "acceptEdits",
            )
            self.assertIn("Bash", claude_args)
