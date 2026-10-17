import json
import logging
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from app.domain import RunIdentity, WorkItem
from app.storage.persistence import RunStore
from app.storage.recovery import detect_interrupted_runs


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db_path = Path(directory.name) / "runs.db"

    def save_work_item(self, store: RunStore) -> int:
        return store.save_work_item(
            WorkItem(
                source="jira",
                external_id="ABC-1",
                type="ticket",
                state="ready",
                title="Resume workflow",
                description="Details",
                repository="backend",
                branch="agent/ABC-1",
                workspace=self.db_path.parent / "workspace",
            )
        )

    def test_reopened_running_workflow_is_interrupted_without_reexecuting_agent(self):
        store = RunStore(self.db_path)
        work_item_id = self.save_work_item(store)
        run_id = store.start_workflow(work_item_id, "ticket-workflow")
        step_run_id = store.start_step(run_id, "implement", "agent")
        agent_run_id = store.record_agent_run(
            step_run_id,
            "codex",
            "implementer",
            "private prompt",
            "private raw output",
            {"result": "done"},
            0,
            "2026-09-25T09:00:00+00:00",
            "2026-09-25T09:01:00+00:00",
        )
        del store

        reopened = RunStore(self.db_path)
        logger = Mock(spec=logging.Logger)
        snapshots = detect_interrupted_runs(reopened, logger)

        self.assertEqual(len(snapshots), 1)
        snapshot = snapshots[0]
        self.assertEqual(snapshot, reopened.get_run(run_id))
        self.assertEqual(snapshot["status"], "INTERRUPTED")
        self.assertEqual(snapshot["current_step"], "implement")
        self.assertIsNotNone(snapshot["finished_at"])
        self.assertEqual(snapshot["steps"][0]["status"], "RUNNING")
        self.assertEqual(
            [agent["id"] for agent in snapshot["agent_runs"]], [agent_run_id]
        )
        self.assertEqual(reopened.incomplete_runs(), [])
        self.assertEqual(detect_interrupted_runs(reopened, logger), [])
        self.assertEqual(reopened.get_run(run_id), snapshot)
        logger.info.assert_any_call(
            "Interrupted workflow run id=%s work_item_id=%s source=%s external_id=%s current_step=%s",
            run_id,
            work_item_id,
            "jira",
            "ABC-1",
            "implement",
        )
        logger.info.assert_any_call("Interrupted incomplete task executions count=%s", 1)
        self.assertNotIn("private prompt", json.dumps(snapshots))
        self.assertNotIn("private raw output", json.dumps(snapshots))
        self.assertNotIn("private raw output", str(logger.info.call_args))

    def test_only_running_workflows_are_interrupted(self):
        store = RunStore(self.db_path)
        work_item_id = self.save_work_item(store)
        completed_id = store.start_workflow(work_item_id, "ticket-workflow")
        store.finish_workflow(completed_id, "SUCCESS")
        first_id = store.start_workflow(work_item_id, "ticket-workflow")
        second_id = store.start_workflow(work_item_id, "ticket-workflow")
        del store

        reopened = RunStore(self.db_path)
        snapshots = detect_interrupted_runs(reopened)

        self.assertEqual([run["id"] for run in snapshots], [second_id, first_id])
        self.assertTrue(all(run["status"] == "INTERRUPTED" for run in snapshots))
        self.assertEqual(reopened.get_run(completed_id)["status"], "SUCCESS")
        self.assertEqual(reopened.incomplete_runs(), [])

    def test_queued_and_running_task_executions_are_interrupted_on_restart(self):
        store = RunStore(self.db_path)
        identity = RunIdentity("jira", "default", "ABC-1")
        store.create_task_execution(
            "queued-execution", identity, 1, "a" * 40, {"attempt": 1}
        )
        store.create_task_execution(
            "running-execution", identity, 2, "a" * 40, {"attempt": 2}
        )
        store.update_task_execution("running-execution", "RUNNING")
        del store

        reopened = RunStore(self.db_path)
        self.assertEqual(detect_interrupted_runs(reopened), [])

        queued = reopened.get_task_execution("queued-execution")
        running = reopened.get_task_execution("running-execution")
        self.assertEqual(queued["status"], "INTERRUPTED")
        self.assertEqual(running["status"], "INTERRUPTED")
        self.assertIsNotNone(queued["finished_at"])
        self.assertIsNotNone(running["finished_at"])
