import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from app.domain import RunIdentity
from app.run_registry import RunRegistry


class RunRegistryTest(unittest.TestCase):
    def setUp(self):
        self.registry = RunRegistry()

    def assert_utc(self, timestamp):
        self.assertEqual(
            datetime.fromisoformat(timestamp).utcoffset(), UTC.utcoffset(None)
        )

    def test_creation_and_initial_snapshot(self):
        self.assertIsNone(self.registry.get("ABC-1"))
        self.registry.start("ABC-1")

        run = self.registry.get("ABC-1")
        self.assertEqual(
            set(run),
            {
                "source",
                "connection_id",
                "external_id",
                "issue_key",
                "repository",
                "base_branch",
                "branch",
                "workspace",
                "status",
                "phase",
                "current_agent",
                "started_at",
                "finished_at",
                "changed_files",
                "tests_status",
                "gate_status",
                "commit_sha",
                "push_status",
                "error",
                "cancellation_requested",
                "workflow_family",
                "parent_run_id",
                "group_id",
                "execution_kind",
                "events",
            },
        )
        self.assertEqual(run["issue_key"], "ABC-1")
        self.assertEqual(run["external_id"], "ABC-1")
        self.assertEqual(run["source"], "default")
        self.assertEqual(run["connection_id"], "default")
        self.assertNotIn("jira_project", run)
        self.assertEqual((run["status"], run["phase"]), ("RUNNING", "QUEUED"))
        self.assertIsNone(run["finished_at"])
        self.assertEqual(run["changed_files"], [])
        self.assertIsNone(run["gate_status"])
        self.assertEqual(
            run["events"],
            [{"timestamp": run["started_at"], "message": "Issue detected"}],
        )
        self.assert_utc(run["started_at"])
        self.assertEqual(self.registry.list_runs(), {"current": [run], "recent": []})
        json.dumps(self.registry.list_runs())

    def test_cancel_only_requests_stop_while_an_agent_step_is_running(self):
        self.registry.start("ABC-1")
        self.assertFalse(self.registry.request_cancel("ABC-1"))

        self.registry.workflow_event(
            "ABC-1",
            {
                "kind": "workflow_started",
                "run_id": 1,
                "workflow": "simple-change",
                "status": "RUNNING",
                "timestamp": "2026-09-25T09:00:00+00:00",
            },
        )
        self.registry.workflow_event(
            "ABC-1",
            {
                "kind": "step_started",
                "run_id": 1,
                "step_id": "implement",
                "type": "agent",
                "status": "RUNNING",
                "timestamp": "2026-09-25T09:00:01+00:00",
            },
        )

        cancel_event = self.registry.cancellation_event("ABC-1")
        self.assertTrue(self.registry.request_cancel("ABC-1"))
        self.assertTrue(cancel_event.is_set())
        run = self.registry.get("ABC-1")
        self.assertEqual(run["phase"], "CANCELLING")
        self.assertTrue(run["cancellation_requested"])
        self.assertTrue(self.registry.request_cancel("ABC-1"))

    def test_update_and_event_keep_independent_snapshots(self):
        self.registry.start("ABC-1")
        files = ["app/main.py"]
        previous = self.registry.get("ABC-1")
        self.registry.update(
            "ABC-1",
            "RUNNING_TESTS",
            repository="backend",
            base_branch="main",
            branch="agent/ABC-1",
            workspace="/tmp/ABC-1",
            current_agent="codex",
            changed_files=files,
            tests_status="RUNNING",
            commit_sha="abc123",
            push_status="PENDING",
        )
        self.registry.event("ABC-1", "Tests started")
        files.append("leak.py")
        run = self.registry.get("ABC-1")
        self.assertEqual(run["phase"], "RUNNING_TESTS")
        self.assertEqual(run["repository"], "backend")
        self.assertEqual(run["base_branch"], "main")
        self.assertEqual(run["branch"], "agent/ABC-1")
        self.assertEqual(run["workspace"], "/tmp/ABC-1")
        self.assertEqual(run["current_agent"], "codex")
        self.assertEqual(run["changed_files"], ["app/main.py"])
        self.assertEqual(run["tests_status"], "RUNNING")
        self.assertEqual(run["commit_sha"], "abc123")
        self.assertEqual(run["push_status"], "PENDING")
        self.assertEqual(run["events"][1]["message"], "Tests started")
        self.assert_utc(run["events"][1]["timestamp"])
        self.assertEqual(previous["phase"], "QUEUED")
        self.assertEqual(len(previous["events"]), 1)

        run["events"][0]["message"] = "altered"
        run["changed_files"].append("injected.py")
        listed = self.registry.list_runs()
        listed["current"][0]["events"].clear()
        listed["current"][0]["changed_files"].clear()
        self.assertEqual(self.registry.get("ABC-1")["changed_files"], ["app/main.py"])
        self.assertEqual(len(self.registry.get("ABC-1")["events"]), 2)
        json.dumps(self.registry.get("ABC-1"))

    def test_success_and_failed_runs_are_recent_newest_first(self):
        self.registry.start("ABC-1")
        self.registry.update("ABC-1", "PUSHING", push_status="SUCCESS")
        self.registry.finish("ABC-1", "SUCCESS")
        success = self.registry.get("ABC-1")
        self.assertEqual((success["status"], success["phase"]), ("SUCCESS", "SUCCESS"))
        self.assertIsNone(success["error"])
        self.assert_utc(success["finished_at"])
        self.assertLessEqual(success["started_at"], success["finished_at"])

        self.registry.start("ABC-2")
        self.registry.update("ABC-2", "RUNNING_TESTS", tests_status="FAILED")
        self.registry.finish("ABC-2", "FAILED", error="tests exited 1")
        failed = self.registry.get("ABC-2")
        self.assertEqual((failed["status"], failed["phase"]), ("FAILED", "FAILED"))
        self.assertEqual(failed["error"], "tests exited 1")
        self.assert_utc(failed["finished_at"])
        self.assertEqual(
            self.registry.list_runs(), {"current": [], "recent": [failed, success]}
        )

    def test_repeated_issue_and_bounded_recent_history(self):
        for number in range(22):
            issue_key = f"ABC-{number}"
            self.registry.start(issue_key)
            self.registry.finish(issue_key, "SUCCESS")
        self.assertIsNone(self.registry.get("ABC-0"))
        self.assertEqual(len(self.registry.list_runs()["recent"]), 20)
        self.assertEqual(self.registry.list_runs()["recent"][0]["issue_key"], "ABC-21")

    def test_identity_scopes_same_external_id_by_source_and_connection(self):
        first = RunIdentity("linear", "tenant-a", "42")
        second = RunIdentity("linear", "tenant-b", "42")
        self.registry.start(first, workflow_family="fix", group_id="fix-42")
        self.registry.start(second, workflow_family="review")

        self.assertNotEqual(self.registry.get(first), self.registry.get(second))
        self.assertEqual(self.registry.get(first)["group_id"], "fix-42")
        self.registry.finish(first, "SUCCESS")
        self.registry.finish(second, "FAILED")
        recent = self.registry.list_runs()["recent"]
        self.assertEqual({run["connection_id"] for run in recent}, {"tenant-a", "tenant-b"})

        self.registry.start("ABC-21")
        self.assertEqual(self.registry.get("ABC-21")["status"], "RUNNING")
        self.registry.finish("ABC-21", "FAILED", error="retry failed")
        self.assertEqual(self.registry.get("ABC-21")["status"], "FAILED")

    def test_invalid_changes_leave_active_run_unchanged(self):
        self.registry.start("ABC-1")
        with self.assertRaises(ValueError):
            self.registry.start("ABC-1")
        with self.assertRaises(ValueError):
            self.registry.update("ABC-1", "PUSHING", finished_at="fake")
        with self.assertRaises(TypeError):
            self.registry.update("ABC-1", "PUSHING", changed_files=[object()])
        with self.assertRaises(ValueError):
            self.registry.finish("ABC-1", "RUNNING")
        self.assertEqual(self.registry.get("ABC-1")["phase"], "QUEUED")
        with self.assertRaises(KeyError):
            self.registry.event("ABC-unknown", "Tests started")

    def test_concurrent_writers_and_readers(self):
        self.registry.start("ABC-1")

        def write_events(index):
            for step in range(25):
                self.registry.event("ABC-1", f"{index}-{step}")
                json.dumps(self.registry.list_runs())

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(write_events, range(8)))

        events = self.registry.get("ABC-1")["events"]
        self.assertEqual(len(events), 201)
        self.assertEqual(len({event["message"] for event in events}), 201)


if __name__ == "__main__":
    unittest.main()


def test_execution_cancellation_targets_exact_attempt_in_any_phase():
    registry = RunRegistry()
    identity = RunIdentity("native_api", "client", "task")
    registry.start(identity)
    registry.update(identity, "STARTING", execution_id="current")
    assert not registry.request_execution_cancel(identity, "previous")
    assert not registry.cancellation_event(identity).is_set()
    assert registry.request_execution_cancel(identity, "current")
    assert registry.cancellation_event(identity).is_set()
    events = len(registry.get(identity)["events"])
    assert registry.request_execution_cancel(identity, "current")
    assert len(registry.get(identity)["events"]) == events
