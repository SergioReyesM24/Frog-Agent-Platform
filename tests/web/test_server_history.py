import asyncio
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.domain import RunIdentity, WorkItem
from app.run_registry import RunRegistry
from app.integrations.trackers.jira.poller import JiraPoller
from app.storage.persistence import RunStore
from app.storage.recovery import detect_interrupted_runs
from app.web.composition import create_composed_app as create_app


class StoredRunApiTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db_path = Path(directory.name) / "runs.db"
        self.store = RunStore(self.db_path)

    def start_run(self):
        work_item_id = self.store.save_work_item(
            WorkItem(
                source="jira",
                external_id="ABC-1",
                type="Bug",
                state="ready",
                title="Fix",
                description="Details",
                repository="backend",
                base_branch="main",
                branch="agent/ABC-1",
                workspace=self.db_path.parent / "workspace",
            )
        )
        return work_item_id, self.store.start_workflow(work_item_id, "simple-change")

    def get_reopened_run(self):
        async def search():
            return []

        async def process(_):
            await asyncio.sleep(0)

        poller = JiraPoller(3600, search, process)
        with TestClient(create_app(poller, store=RunStore(self.db_path))) as client:
            response = client.get("/api/runs")
            self.assertEqual(response.status_code, 200)
            return response.json()["recent"][0]

    def test_history_preserves_context_and_post_push_failure_status(self):
        work_item_id, run_id = self.start_run()
        step_id = self.store.start_step(run_id, "verify", "command")
        self.store.finish_step(step_id, "SUCCESS", 0)
        self.store.finish_workflow(run_id, "SUCCESS")
        self.store.record_event(
            work_item_id,
            "changes_reviewed",
            {"run_id": run_id, "files": ["example.py"]},
        )
        self.store.record_event(
            work_item_id,
            "tests_completed",
            {"run_id": run_id, "status": "SUCCESS"},
        )
        self.store.record_event(
            work_item_id, "commit_created", {"run_id": run_id, "sha": "a1b2c3d4"}
        )
        self.store.record_event(work_item_id, "push_completed", {"run_id": run_id})

        completed = self.get_reopened_run()
        self.assertEqual(completed["status"], "HISTORIAL")
        self.assertEqual(completed["phase"], "HISTORIAL")
        self.assertEqual(completed["workflow_status"], "SUCCESS")
        self.assertEqual(completed["base_branch"], "main")
        self.assertEqual(completed["changed_files"], ["example.py"])
        self.assertEqual(completed["tests_status"], "SUCCESS")
        self.assertEqual(completed["commit_sha"], "a1b2c3d4")
        self.assertEqual(completed["push_status"], "SUCCESS")

        self.store.record_event(
            work_item_id,
            "lifecycle_failed",
            {"run_id": run_id, "code": "JIRA_FAILED"},
        )
        failed = self.get_reopened_run()
        self.assertEqual(failed["workflow_status"], "SUCCESS")
        self.assertEqual(failed["status"], "HISTORIAL")
        self.assertEqual(failed["phase"], "HISTORIAL")
        self.assertEqual(failed["error"], "JIRA_FAILED")
        self.assertEqual(failed["push_status"], "SUCCESS")

    def test_recovered_run_has_terminal_phase_and_last_step(self):
        _, run_id = self.start_run()
        self.store.start_step(run_id, "tests", "command")
        detect_interrupted_runs(RunStore(self.db_path))

        interrupted = self.get_reopened_run()
        self.assertEqual(interrupted["status"], "HISTORIAL")
        self.assertEqual(interrupted["phase"], "HISTORIAL")
        self.assertEqual(interrupted["workflow_status"], "INTERRUPTED")
        self.assertEqual(interrupted["current_step"], "tests")

    def test_recent_snapshot_links_exact_workflow_attempt(self):
        from app.web.server import create_app as core_app

        work_item_id, _ = self.start_run()
        identity = RunIdentity("jira", "default", "ABC-1")
        for attempt in (1, 2):
            self.store.create_task_execution(
                f"attempt-{attempt}", identity, attempt, "a" * 40, {},
                work_item_db_id=work_item_id,
            )
        for execution_id in ("attempt-1", None):
            with self.subTest(execution_id=execution_id):
                run_id = self.store.start_workflow(
                    work_item_id, "review", execution_id=execution_id,
                )
                registry = RunRegistry()
                registry.start(identity)
                registry.workflow_event(identity, {
                    "kind": "workflow_started", "run_id": run_id,
                    "workflow": "review", "status": "RUNNING",
                })
                registry.finish(identity, "SUCCESS")
                with TestClient(core_app(registry, store=self.store)) as client:
                    snapshot = client.get("/api/runs").json()
                    recent = next(row for row in snapshot["recent"] if row.get("workflow_run_id") == run_id)
                    self.assertEqual(recent.get("execution_id"), execution_id)
                    if execution_id:
                        detail = client.get(f"/api/executions/{execution_id}")
                        self.assertEqual(detail.status_code, 200)
                        self.assertEqual(detail.json()["execution_id"], execution_id)

    def test_bug_review_history_keeps_prior_tdd_gates_visible(self):
        work_item_id, fix_run_id = self.start_run()
        self.store.finish_workflow(fix_run_id, "SUCCESS")
        for status in ("RED_CONFIRMED", "GREEN_CONFIRMED", "FIX_VERIFIED"):
            self.store.set_workflow_gate_status(fix_run_id, status)
            self.store.record_event(
                work_item_id,
                "bug_stage",
                {"run_id": fix_run_id, "status": status},
            )

        review_run_id = self.store.start_workflow(work_item_id, "bug-review")
        step_id = self.store.start_step(review_run_id, "review_fix", "agent")
        self.store.finish_step(step_id, "SUCCESS", 0)
        self.store.finish_workflow(review_run_id, "SUCCESS")
        for status in (
            "REVIEW_APPROVED",
            "COMMIT_SUCCESS",
            "PUSH_SUCCESS",
            "BUG_COMPLETED",
        ):
            self.store.set_workflow_gate_status(review_run_id, status)
            self.store.record_event(
                work_item_id,
                "bug_stage",
                {"run_id": review_run_id, "status": status},
            )

        run = self.get_reopened_run()
        self.assertEqual(run["workflow_name"], "bug-review")
        self.assertEqual(run["status"], "HISTORIAL")
        self.assertEqual(run["gate_status"], "BUG_COMPLETED")
        self.assertEqual(run["tests_status"], "PASS")
        self.assertEqual(
            [event["message"] for event in run["events"]],
            [
                "Bug gate: RED_CONFIRMED",
                "Bug gate: GREEN_CONFIRMED",
                "Bug gate: FIX_VERIFIED",
                "Bug gate: REVIEW_APPROVED",
                "Bug gate: COMMIT_SUCCESS",
                "Bug gate: PUSH_SUCCESS",
                "Bug gate: BUG_COMPLETED",
            ],
        )


if __name__ == "__main__":
    unittest.main()

