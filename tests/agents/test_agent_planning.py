import tempfile
import unittest
from pathlib import Path

from app.agents.policy import (
    AgentAccess,
    SessionPersistence,
    SubmissionMode,
)
from app.domain import AgentResult, WorkItem, WorkKind
from app.evidence.models import EvidenceBundle, EvidenceStatus
from app.integrations.forges.bitbucket.agent_planning import bitbucket_agent_planner
from app.integrations.trackers.jira.agent_planning import jira_agent_planner
from app.workflows.engine import AgentExecutionContext
from app.workflows.models import AgentStep


class AgentPlanningTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.workspace = Path(self.directory.name)
        self.context = AgentExecutionContext(
            cwd=self.workspace,
            on_output=lambda _stream, _text: None,
            cancel_event=None,
            test_command=(".venv/Scripts/python.exe", "-m", "pytest"),
            managed_test_runtime=True,
        )

    def item(self, source, kind):
        return WorkItem(
            source=source,
            external_id="item-1",
            type="provider-specific-type",
            state="open",
            title="A change",
            description="Details",
            repository="service",
            branch="agent/item-1",
            workspace=self.workspace,
            kind=kind,
        )

    def test_jira_bug_policy_is_explicit_and_source_independent(self):
        item = self.item("linear", WorkKind.BUG)
        item.evidence = EvidenceBundle(EvidenceStatus.NO_EVIDENCE_FOUND, "logs", {}, [])
        prepared = jira_agent_planner(
            item,
            AgentStep(id="investigate", type="agent", agent="investigator"),
            self.context,
        )

        self.assertEqual(prepared.request.policy.access, AgentAccess.WORKSPACE_WRITE)
        self.assertEqual(prepared.request.policy.session, SessionPersistence.RESUMABLE)
        self.assertEqual(
            prepared.request.policy.submission.mode, SubmissionMode.INVESTIGATION
        )
        self.assertTrue(prepared.request.policy.submission.required)
        self.assertIn("Evidence bundle", prepared.request.prompt)
        outcome = prepared.process_result(
            AgentResult(
                True,
                0,
                "",
                "",
                "",
                {
                    "kind": "investigation",
                    "payload": {
                        "status": "needs_evidence",
                        "missing_evidence": ["stack trace"],
                    },
                },
            )
        )
        self.assertEqual(outcome.status, "NEEDS_EVIDENCE")

    def test_review_policy_does_not_depend_on_provider_source(self):
        item = self.item("github", WorkKind.CODE_REVIEW)
        item.source_metadata = {"review_context": {"head_sha": "abc123"}}
        prepared = bitbucket_agent_planner(
            item,
            AgentStep(id="review", type="agent", agent="reviewer"),
            self.context,
        )

        self.assertEqual(prepared.request.policy.access, AgentAccess.READ_ONLY)
        self.assertEqual(prepared.request.policy.session, SessionPersistence.TRANSIENT)
        self.assertEqual(prepared.request.policy.submission.mode, SubmissionMode.REVIEW)
        self.assertIn('"head_sha": "abc123"', prepared.request.prompt)

    def test_fix_policy_uses_explicit_kind_and_staged_submission(self):
        item = self.item("linear", WorkKind.CODE_FIX)
        item.source_metadata = {"fix_context": {"finding": "Avoid retrying twice"}}
        prepared = bitbucket_agent_planner(
            item,
            AgentStep(id="implement", type="agent", agent="implementer"),
            self.context,
        )

        self.assertEqual(prepared.request.policy.access, AgentAccess.WORKSPACE_WRITE)
        self.assertEqual(prepared.request.policy.submission.mode, SubmissionMode.PR_FIX)
        self.assertTrue(prepared.request.policy.submission.required)
        self.assertIn("Avoid retrying twice", prepared.request.prompt)


if __name__ == "__main__":
    unittest.main()
