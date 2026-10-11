import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.agents.submission import BugFollowUpFinding
from app.domain import RunIdentity, WorkItem, WorkKind
from app.integrations.trackers.jira.followup_worker import BugFollowUpWorker
from app.integrations.trackers.jira.retention import (
    JiraWorkspaceRetention as WorkspaceRetention,
)
from app.repositories.retention import WorkspaceRetentionPolicy
from app.storage.persistence import RunStore
from app.web.composition import create_composed_app as create_app


def finding(title="Another affected case"):
    return {
        "title": title,
        "description": "A different input triggers the same failure.",
        "impact": "The request cannot be completed.",
        "suggested_reproduction": "Send a request with the alternate input.",
        "evidence": ["The failing response from the resumed review."],
    }


class BugFollowUpFindingTest(unittest.TestCase):
    def test_requires_a_complete_nonblank_finding_and_rejects_extra_fields(self):
        parsed = BugFollowUpFinding.model_validate(finding())
        self.assertEqual(parsed.title, "Another affected case")

        for invalid in (
            {**finding(), "impact": "  "},
            {**finding(), "unexpected": "value"},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                BugFollowUpFinding.model_validate(invalid)


class BugFollowUpPersistenceTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.store = RunStore(self.root / "runs.db")
        item = WorkItem(
            source="jira",
            external_id="ABC-1",
            type="Bug",
            kind=WorkKind.BUG,
            state="ready",
            title="Original failure",
            description="The initial report.",
            repository="backend",
            base_branch="main",
            branch="agent/ABC-1",
            workspace=self.root / "worktrees" / "ABC-1",
        )
        self.work_item_id = self.store.save_work_item(item)
        parent_run = self.store.start_workflow(self.work_item_id, "bug-review")
        self.store.finish_workflow(parent_run, "SUCCESS")
        self.store.set_workflow_gate_status(parent_run, "BUG_COMPLETED")
        self.store.register_workspace(
            source="jira",
            external_id="ABC-1",
            workspace=item.workspace,
            repository_path=self.root / "checkout",
            workspace_root=self.root / "worktrees",
            base_branch="main",
            branch=item.branch,
        )
        self.store.retain_workspace("jira", "ABC-1", "completed", 3)

    def test_enqueue_is_idempotent_and_returns_the_current_state(self):
        queued = self.store.enqueue_bug_followup(
            RunIdentity("jira", "default", "ABC-1"), finding()
        )
        duplicate = self.store.enqueue_bug_followup(
            RunIdentity("jira", "default", "ABC-1"), finding()
        )
        self.assertEqual(duplicate, queued)

        claimed = self.store.claim_bug_followup(source="jira")
        self.assertEqual(claimed["id"], queued["id"])
        duplicate = self.store.enqueue_bug_followup(
            RunIdentity("jira", "default", "ABC-1"), finding()
        )
        self.assertEqual(duplicate["status"], "RUNNING")

        with self.assertRaisesRegex(ValueError, "already active"):
            self.store.enqueue_bug_followup(
                RunIdentity("jira", "default", "ABC-1"), finding("Different report")
            )

    def test_only_the_latest_completed_bug_review_can_start_a_followup(self):
        later_run = self.store.start_workflow(self.work_item_id, "another-workflow")
        with self.assertRaisesRegex(LookupError, "completed bug review"):
            self.store.enqueue_bug_followup(
                RunIdentity("jira", "default", "ABC-1"), finding()
            )
        self.store.finish_workflow(later_run, "FAILED")

    def test_followup_identity_supports_another_source_and_workflow_name(self):
        identity = RunIdentity("custom_tracker", "default", "ABC-1")
        workspace = self.root / "other-workspace"
        item = WorkItem(
            source=identity.source,
            connection_id=identity.connection_id,
            external_id=identity.external_id,
            type="incident",
            kind=WorkKind.BUG,
            state="ready",
            title="Other task",
            description="",
            repository="backend",
            branch="topic",
            workspace=workspace,
        )
        item_id = self.store.save_work_item(item)
        run_id = self.store.start_workflow(item_id, "renamed-review-workflow")
        self.store.finish_workflow(run_id, "SUCCESS")
        self.store.set_workflow_gate_status(run_id, "BUG_COMPLETED")
        self.store.register_workspace(
            source=identity.source,
            connection_id=identity.connection_id,
            external_id=identity.external_id,
            workspace=workspace,
            repository_path=self.root / "checkout",
            workspace_root=self.root,
            base_branch="main",
            branch="topic",
        )
        self.store.retain_workspace(
            identity.source, identity.external_id, "completed", 3
        )
        first = self.store.enqueue_bug_followup(
            RunIdentity("jira", "default", "ABC-1"), finding()
        )
        second = self.store.enqueue_bug_followup(identity, finding())
        self.assertNotEqual(first["id"], second["id"])
        claimed = self.store.claim_bug_followup(source=identity.source)
        self.assertEqual(claimed["parent_run_id"], run_id)
        self.assertEqual(claimed["source"], identity.source)

    def test_comment_capability_cannot_submit_a_followup(self):
        jira = Mock()
        jira.token = "test-jira-token"
        jira.base_url = "https://jira.invalid"
        retention = WorkspaceRetention(
            self.store, WorkspaceRetentionPolicy(), jira_client=jira
        )
        comment_capability = retention.create_jira_comment_capability("ABC-1")
        followup_capability = retention.create_bug_followup_capability("ABC-1")
        app = create_app(None, store=self.store, workspace_retention=retention)
        with TestClient(app) as client:
            url = "/api/resume-mcp/bug-follow-up"
            self.assertEqual(client.post(url, json=finding()).status_code, 401)
            self.assertEqual(
                client.post(
                    url,
                    headers={"Authorization": f"Bearer {comment_capability}"},
                    json=finding(),
                ).status_code,
                401,
            )
            response = client.post(
                url,
                headers={"Authorization": f"Bearer {followup_capability}"},
                json=finding(),
            )
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["status"], "PENDING")

    def test_protected_regression_tests_accumulate_by_path(self):
        self.store.record_event(
            self.work_item_id,
            "regression_test_protected",
            {"path": "tests/test_first.py", "sha256": "a" * 64, "verification": "RED"},
        )
        self.store.record_event(
            self.work_item_id,
            "regression_test_protected",
            {"path": "tests/test_second.py", "sha256": "b" * 64, "verification": "RED"},
        )
        self.store.record_event(
            self.work_item_id,
            "regression_test_protected",
            {"path": "tests/test_first.py", "sha256": "c" * 64, "verification": "RED"},
        )

        self.assertEqual(
            self.store.protected_regression_tests("jira", "ABC-1"),
            [
                {"path": "tests/test_first.py", "sha256": "c" * 64},
                {"path": "tests/test_second.py", "sha256": "b" * 64},
            ],
        )

        self.store.reset_protected_regression_tests("jira", "ABC-1")
        self.assertEqual(self.store.protected_regression_tests("jira", "ABC-1"), [])

        self.store.record_event(
            self.work_item_id,
            "regression_test_protected",
            {"path": "tests/test_next.py", "sha256": "d" * 64, "verification": "RED"},
        )
        self.assertEqual(
            self.store.protected_regression_tests("jira", "ABC-1"),
            [{"path": "tests/test_next.py", "sha256": "d" * 64}],
        )


class BugFollowUpWorkerTest(unittest.IsolatedAsyncioTestCase):
    async def test_waits_until_the_resumed_session_releases_the_workspace(self):
        class Store:
            def __init__(self):
                self.claimed = False
                self.finished = []

            def claim_bug_followup(self, connection_id="default", *, source):
                self.claimed_scope = (source, connection_id)
                if self.claimed:
                    return None
                self.claimed = True
                return {"id": 7, "issue_key": "ABC-1", "parent_run_id": 3}

            def find_latest_run(self, _source, _issue_key, *, connection_id="default"):
                self.latest_scope = (_source, connection_id)
                return {"id": 4}

            def finish_bug_followup(self, followup_id, **result):
                self.finished.append((followup_id, result))

            def defer_bug_followup(self, followup_id):
                self.deferred = followup_id

        store = Store()
        released = False
        calls = []
        worker = None

        def process(job):
            calls.append(job["id"])
            worker.stop()
            return True

        worker = BugFollowUpWorker(
            store,
            process,
            can_process=lambda _job: released,
            source="jira",
            connection_id="jira-test",
            interval_seconds=0.01,
        )
        task = asyncio.create_task(worker.run())
        await asyncio.sleep(0.03)
        self.assertEqual(calls, [])

        released = True
        await asyncio.wait_for(task, timeout=1)
        self.assertEqual(calls, [7])
        self.assertEqual(store.finished[0][1]["success"], True)
        self.assertEqual(store.finished[0][1]["run_id"], 4)
        self.assertEqual(store.claimed_scope, ("jira", "jira-test"))
        self.assertEqual(store.latest_scope, ("jira", "jira-test"))

    async def test_worker_returns_unstarted_job_to_queue_on_shutdown(self):
        class Store:
            def claim_bug_followup(self, connection_id="default", *, source):
                return {"id": 9, "issue_key": "ABC-1", "parent_run_id": 3}

            def defer_bug_followup(self, followup_id):
                self.deferred = followup_id

        store = Store()
        worker = BugFollowUpWorker(
            store,
            lambda _job: self.fail("The workflow must not start yet"),
            can_process=lambda _job: False,
            interval_seconds=0.01,
        )
        task = asyncio.create_task(worker.run())
        await asyncio.sleep(0.02)
        worker.stop()
        await asyncio.wait_for(task, timeout=1)
        self.assertEqual(store.deferred, 9)


if __name__ == "__main__":
    unittest.main()
