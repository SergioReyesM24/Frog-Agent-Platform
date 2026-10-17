import json
import os
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine, event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import NullPool

from app.domain import RunIdentity, WorkItem
from app.runtime.events import RunnerEvent
from app.storage.persistence import NormalizedFixRequest, RunStore, open_run_store


class RunStoreTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db_path = Path(directory.name) / "data" / "runs.db"
        self.store = RunStore(self.db_path)

    def work_item(self, source="jira", revision=None):
        return WorkItem(
            source=source,
            external_id="ABC-1",
            type="ticket",
            state="ready",
            title="Fix workflow",
            description="Details",
            repository="backend",
            base_branch="main",
            branch="agent/ABC-1",
            workspace=self.db_path.parent / "workspace",
            source_revision=revision,
            source_metadata={"labels": ["backend"]},
        )

    def test_reopening_backfills_execution_identity_for_legacy_workflows(self):
        work_item_id = self.store.save_work_item(self.work_item(revision="a83cd12"))
        run_id = self.store.start_workflow(work_item_id, "ticket-workflow")
        self.store.finish_workflow(run_id, "SUCCESS")

        reopened = RunStore(self.db_path)
        workflow = reopened.get_run(run_id)
        execution = reopened.get_task_execution(workflow["execution_id"])

        self.assertTrue(workflow["execution_id"])
        self.assertEqual(execution["work_item_id"], "ABC-1")
        self.assertEqual(execution["base_commit_sha"], "a83cd12")
        self.assertEqual(execution["status"], "SUCCESS")

    def test_successful_workflow_and_agent_history_survive_reopening(self):
        work_item_id = self.store.save_work_item(self.work_item(revision="a83cd12"))
        run_id = self.store.start_workflow(work_item_id, "ticket-workflow")
        step_run_id = self.store.start_step(run_id, "implement", "agent")
        started_at = datetime.now(timezone.utc)
        agent_run_id = self.store.record_agent_run(
            step_run_id,
            "codex",
            "implementer",
            "Make changes",
            "Edited file",
            {"changed_files": ["app/main.py"]},
            0,
            started_at,
            started_at,
        )
        event_id = self.store.record_event(
            work_item_id, "detected", {"origin": "poller"}
        )
        self.store.finish_step(step_run_id, "SUCCESS", 0, "PASS")
        self.store.finish_workflow(run_id, "SUCCESS")

        reopened = RunStore(self.db_path)
        self.assertEqual(reopened.incomplete_runs(), [])
        item = reopened.find_by_external_id("jira", "ABC-1")
        self.assertEqual(item["id"], work_item_id)
        self.assertEqual(item["workspace"], str(self.db_path.parent / "workspace"))
        self.assertEqual(item["source_revision"], "a83cd12")
        self.assertEqual(item["base_branch"], "main")
        self.assertEqual(item["source_metadata"], {"labels": ["backend"]})
        self.assertIsNone(reopened.find_by_external_id("bitbucket_pr", "ABC-1"))
        run = reopened.get_run(run_id)
        self.assertEqual(run["status"], "SUCCESS")
        self.assertEqual(run["source"], "jira")
        self.assertEqual(run["repository"], "backend")
        self.assertEqual(run["base_branch"], "main")
        self.assertEqual(run["branch"], "agent/ABC-1")
        self.assertEqual(run["workspace"], str(self.db_path.parent / "workspace"))
        self.assertEqual(run["current_step"], "implement")
        self.assertIsNotNone(run["finished_at"])
        self.assertEqual(run["steps"][0]["id"], step_run_id)
        self.assertEqual(run["steps"][0]["status"], "SUCCESS")
        self.assertEqual(run["agent_runs"][0]["id"], agent_run_id)
        self.assertEqual(run["events"][0]["id"], event_id)
        self.assertEqual(run["events"][0]["payload"], {"origin": "poller"})
        self.assertEqual(
            datetime.fromisoformat(run["started_at"]).utcoffset(),
            timezone.utc.utcoffset(None),
        )
        json.dumps(run)

        with closing(sqlite3.connect(self.db_path)) as connection:
            agent = connection.execute(
                "SELECT prompt, raw_output, parsed_output FROM agent_runs WHERE id = ?",
                (agent_run_id,),
            ).fetchone()
            self.assertEqual(agent[0:2], ("Make changes", "Edited file"))
            self.assertEqual(json.loads(agent[2]), {"changed_files": ["app/main.py"]})
            step = connection.execute(
                "SELECT stdout, stderr FROM step_runs WHERE id = ?", (step_run_id,)
            ).fetchone()
            self.assertEqual(step, ("PASS", ""))

    def test_task_execution_is_durable_and_workflow_runs_link_to_it(self):
        identity = RunIdentity("jira", "jira-connection", "ABC-1")
        execution_id = "execution-abc-1"
        attempt = self.store.next_task_execution_attempt(identity)
        self.assertEqual(attempt, 1)
        self.store.create_task_execution(
            execution_id,
            identity,
            attempt,
            "a" * 40,
            {"execution_id": execution_id, "base_commit_sha": "a" * 40},
        )
        self.assertEqual(self.store.next_task_execution_attempt(identity), 2)
        self.store.update_task_execution(execution_id, "RUNNING")
        self.store.update_task_execution_runtime(
            execution_id, "docker", "a" * 64
        )
        work_item_id = self.store.save_work_item(self.work_item())
        run_id = self.store.start_workflow(
            work_item_id, "ticket-workflow", execution_id=execution_id
        )

        self.assertEqual(self.store.get_run(run_id)["execution_id"], execution_id)
        self.assertEqual(
            self.store.get_task_execution(execution_id)["status"], "RUNNING"
        )
        self.store.update_task_execution(execution_id, "SUCCESS")
        self.store.close()
        reopened = RunStore(self.db_path)
        self.assertEqual(
            reopened.get_task_execution(execution_id)["spec"]["base_commit_sha"],
            "a" * 40,
        )
        self.assertEqual(
            reopened.get_task_execution(execution_id)["status"], "SUCCESS"
        )
        persisted_execution = reopened.get_task_execution(execution_id)
        self.assertEqual(persisted_execution["runtime_backend"], "docker")
        self.assertEqual(persisted_execution["runtime_id"], "a" * 64)

    def test_workspace_retention_and_resumable_agent_session_survive_reopening(self):
        workspace = self.db_path.parent / "workspace"
        repository = self.db_path.parent / "repository"
        repository.mkdir()
        work_item = self.work_item()
        work_item_id = self.store.save_work_item(work_item)
        run_id = self.store.start_workflow(work_item_id, "ticket-workflow")
        step_id = self.store.start_step(run_id, "implement", "agent")
        agent_run_id = self.store.record_agent_run(
            step_id,
            "codex_cli",
            "implementer",
            "Fix it",
            "Done",
            None,
            0,
            datetime.now(timezone.utc),
            datetime.now(timezone.utc),
            "123e4567-e89b-12d3-a456-426614174000",
        )
        self.store.register_workspace(
            source="jira",
            external_id="ABC-1",
            workspace=workspace,
            repository_path=repository,
            workspace_root=workspace.parent,
            base_branch="main",
            branch="agent/ABC-1",
        )
        self.assertTrue(self.store.retain_workspace("jira", "ABC-1", "completed", 3))
        self.assertTrue(self.store.set_workspace_pinned("jira", "ABC-1", True))
        self.store.set_agent_session_pid(agent_run_id, 4321)

        reopened = RunStore(self.db_path)
        retained = reopened.get_retained_workspace("jira", "ABC-1")
        sessions = reopened.latest_agent_sessions("jira", "ABC-1")
        active = reopened.active_agent_sessions(str(workspace.resolve()))
        self.assertEqual(retained["retention_days"], 3)
        self.assertTrue(retained["pinned"])
        self.assertEqual(
            sessions[0]["session_id"], "123e4567-e89b-12d3-a456-426614174000"
        )
        self.assertEqual(sessions[0]["active_pid"], 4321)
        self.assertEqual(active, [{"agent_run_id": agent_run_id, "active_pid": 4321}])

    def test_resumable_sessions_do_not_fall_back_to_a_previous_workflow(self):
        work_item_id = self.store.save_work_item(self.work_item())
        previous_run = self.store.start_workflow(work_item_id, "bug-workflow")
        previous_step = self.store.start_step(previous_run, "investigate", "agent")
        for backend, session_id in (
            ("claude_code", "claude-previous-session"),
            ("codex_cli", "codex-previous-session"),
        ):
            self.store.record_agent_run(
                previous_step,
                backend,
                "investigator",
                "Investigate",
                "Done",
                None,
                0,
                "2026-01-01T00:00:00+00:00",
                "2026-01-01T00:00:01+00:00",
                session_id,
            )
        self.store.finish_workflow(previous_run, "SUCCESS")

        current_run = self.store.start_workflow(work_item_id, "bug-workflow")
        current_step = self.store.start_step(current_run, "investigate", "agent")
        self.store.record_agent_run(
            current_step,
            "codex_cli",
            "investigator",
            "Investigate",
            "Needs evidence",
            None,
            0,
            "2026-01-02T00:00:00+00:00",
            "2026-01-02T00:00:01+00:00",
            "codex-current-session",
        )

        sessions = self.store.latest_agent_sessions("jira", "ABC-1")

        self.assertEqual([session["backend"] for session in sessions], ["codex_cli"])
        self.assertEqual(sessions[0]["session_id"], "codex-current-session")

    def test_failure_and_retry_attempts_are_persisted(self):
        work_item_id = self.store.save_work_item(self.work_item())
        run_id = self.store.start_workflow(work_item_id, "ticket-workflow")
        first = self.store.start_step(run_id, "tests", "command")
        self.store.finish_step(first, "FAILED", 1, stderr="test failed")
        retry = self.store.start_step(run_id, "tests", "command", attempt=2)
        self.store.finish_step(retry, "FAILED", 2)
        self.store.finish_workflow(run_id, "FAILED")

        snapshot = RunStore(self.db_path).get_run(run_id)
        self.assertEqual(snapshot["status"], "FAILED")
        self.assertEqual([step["attempt"] for step in snapshot["steps"]], [1, 2])
        self.assertEqual([step["exit_code"] for step in snapshot["steps"]], [1, 2])
        self.assertEqual(snapshot["current_step"], "tests")
        self.assertEqual(self.store.incomplete_runs(), [])

    def test_running_step_can_be_found_after_reopening_without_recovery(self):
        work_item_id = self.store.save_work_item(self.work_item())
        run_id = self.store.start_workflow(work_item_id, "ticket-workflow")
        step_id = self.store.start_step(run_id, "tests", "command")

        reopened = RunStore(self.db_path)
        self.assertEqual(reopened.incomplete_runs(), reopened.list_runs())
        self.assertEqual(reopened.incomplete_runs()[0]["current_step"], "tests")
        self.assertIsNone(reopened.get_run(run_id)["finished_at"])
        self.assertEqual(reopened.get_run(run_id)["steps"][0]["status"], "RUNNING")
        with closing(sqlite3.connect(self.db_path)) as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT status FROM step_runs WHERE id = ?", (step_id,)
                ).fetchone()[0],
                "RUNNING",
            )

    def test_workflow_gate_status_is_persisted_separately_from_execution_status(self):
        work_item_id = self.store.save_work_item(self.work_item())
        run_id = self.store.start_workflow(work_item_id, "bug-fix")
        self.store.finish_workflow(run_id, "SUCCESS")
        self.store.set_workflow_gate_status(run_id, "FIX_VERIFIED")

        reopened = RunStore(self.db_path)
        run = reopened.get_run(run_id)
        self.assertEqual(run["status"], "SUCCESS")
        self.assertEqual(run["gate_status"], "FIX_VERIFIED")
        with self.assertRaisesRegex(ValueError, "Invalid workflow gate status"):
            reopened.set_workflow_gate_status(run_id, "SUCCESS")

    def test_existing_database_is_migrated_for_workflow_gate_status(self):
        legacy_path = self.db_path.parent / "legacy.db"
        with closing(sqlite3.connect(legacy_path)) as connection:
            connection.execute(
                "CREATE TABLE workflow_runs ("
                "id INTEGER PRIMARY KEY, work_item_id INTEGER NOT NULL, "
                "workflow_name VARCHAR NOT NULL, status VARCHAR NOT NULL, "
                "current_step VARCHAR, started_at VARCHAR NOT NULL, "
                "finished_at VARCHAR)"
            )
            connection.execute(
                "CREATE TABLE poll_cursors ("
                "source VARCHAR NOT NULL, external_id VARCHAR NOT NULL, "
                "initialized INTEGER NOT NULL, activity_id VARCHAR NOT NULL, "
                "updated_at VARCHAR NOT NULL, PRIMARY KEY (source, external_id))"
            )
            connection.execute(
                "INSERT INTO poll_cursors VALUES (?, ?, ?, ?, ?)",
                ("bitbucket_pr", "repo#4", 1, "100:12", "2026-01-01T00:00:00+00:00"),
            )
            connection.commit()

        migrated = RunStore(legacy_path)
        with closing(sqlite3.connect(legacy_path)) as connection:
            columns = {
                row[1] for row in connection.execute("PRAGMA table_info(workflow_runs)")
            }
        self.assertIn("gate_status", columns)
        self.assertEqual(migrated.list_runs(), [])
        self.assertEqual(
            migrated.get_poll_cursor("bitbucket_pr", "repo#4"),
            {
                "source": "bitbucket_pr",
                "connection_id": "default",
                "external_id": "repo#4",
                "initialized": 1,
                "cursor": "100:12",
                "updated_at": "2026-01-01T00:00:00+00:00",
            },
        )

    def test_source_revision_and_list_limit(self):
        previous = self.store.save_work_item(self.work_item(revision="old"))
        first = self.store.start_workflow(previous, "ticket-workflow")
        self.store.finish_workflow(first, "SUCCESS")
        current = self.store.save_work_item(self.work_item(revision="new"))
        second = self.store.start_workflow(current, "ticket-workflow")

        self.assertEqual(self.store.find_by_external_id("jira", "ABC-1")["id"], current)
        self.assertEqual([run["id"] for run in self.store.list_runs()], [second, first])
        self.assertEqual([run["id"] for run in self.store.list_runs(1)], [second])
        self.assertEqual(self.store.list_runs(0), [])
        self.assertEqual([run["id"] for run in self.store.incomplete_runs()], [second])
        self.assertIsNone(self.store.get_run(-1))

    def test_find_latest_run_matches_source_and_ignores_work_items_without_runs(self):
        previous = self.store.save_work_item(self.work_item(revision="old"))
        first = self.store.start_workflow(previous, "old")
        self.store.finish_workflow(first, "SUCCESS")
        current = self.store.save_work_item(self.work_item(revision="new"))
        second = self.store.start_workflow(current, "new")
        self.store.save_work_item(self.work_item(revision="not-started"))

        reopened = RunStore(self.db_path)
        self.assertEqual(reopened.find_latest_run("jira", "ABC-1")["id"], second)
        self.assertIsNone(reopened.find_latest_run("bitbucket_pr", "ABC-1"))
        self.assertIsNone(reopened.find_latest_run("jira", "missing"))

    def test_run_history_uses_connection_scope_and_persists_family_metadata(self):
        first_item = self.work_item()
        first_item.connection_id = "jira-account-a"
        first_item_id = self.store.save_work_item(first_item)
        first_run = self.store.start_workflow(
            first_item_id,
            "bug-fix-attempt-1",
            workflow_family="bug-fix",
            parent_run_id=17,
            group_id="group-a",
            execution_kind="bug_fix",
        )
        second_item = self.work_item()
        second_item.connection_id = "jira-account-b"
        second_item_id = self.store.save_work_item(second_item)
        second_run = self.store.start_workflow(second_item_id, "other-workflow")

        self.assertEqual(
            self.store.find_by_external_id(
                "jira", "ABC-1", connection_id="jira-account-a"
            )["id"],
            first_item_id,
        )
        self.assertEqual(
            self.store.find_latest_run("jira", "ABC-1", connection_id="jira-account-a")[
                "id"
            ],
            first_run,
        )
        run = self.store.get_run(first_run)
        self.assertEqual(run["connection_id"], "jira-account-a")
        self.assertEqual(run["workflow_family"], "bug-fix")
        self.assertEqual(run["parent_run_id"], 17)
        self.assertEqual(run["group_id"], "group-a")
        self.assertEqual(run["execution_kind"], "bug_fix")
        self.assertEqual(self.store.list_runs()[0]["id"], second_run)

    def test_poll_cursors_survive_reopening_and_update_idempotently(self):
        self.store.set_poll_cursor("bitbucket_pr", "PROJ:repo#4", True, "100:12")
        self.store.set_poll_cursor("bitbucket_pr", "PROJ:repo#4", True, "200:18")

        reopened = RunStore(self.db_path)
        cursor = reopened.get_poll_cursor("bitbucket_pr", "PROJ:repo#4")
        self.assertEqual(cursor["initialized"], 1)
        self.assertEqual(cursor["cursor"], "200:18")
        self.assertEqual(
            [
                item["external_id"]
                for item in reopened.list_poll_cursors("bitbucket_pr")
            ],
            ["PROJ:repo#4"],
        )
        reopened.delete_poll_cursor("bitbucket_pr", "PROJ:repo#4")
        self.assertIsNone(reopened.get_poll_cursor("bitbucket_pr", "PROJ:repo#4"))

    def test_poll_cursors_are_isolated_by_connection(self):
        self.store.set_poll_cursor(
            "bitbucket_pr", "repo#4", True, "first", connection_id="account-a"
        )
        self.store.set_poll_cursor(
            "bitbucket_pr", "repo#4", True, "second", connection_id="account-b"
        )

        self.assertEqual(
            self.store.get_poll_cursor(
                "bitbucket_pr", "repo#4", connection_id="account-a"
            )["cursor"],
            "first",
        )
        self.assertEqual(
            self.store.get_poll_cursor(
                "bitbucket_pr", "repo#4", connection_id="account-b"
            )["cursor"],
            "second",
        )
        self.store.delete_poll_cursor(
            "bitbucket_pr", "repo#4", connection_id="account-a"
        )
        self.assertIsNone(
            self.store.get_poll_cursor(
                "bitbucket_pr", "repo#4", connection_id="account-a"
            )
        )
        self.assertIsNotNone(
            self.store.get_poll_cursor(
                "bitbucket_pr", "repo#4", connection_id="account-b"
            )
        )

    def test_run_store_can_be_opened_from_a_sqlalchemy_database_url(self):
        database = self.db_path.parent / "url-configured.db"
        store = open_run_store(
            {"database_url": f"sqlite:///{database.as_posix()}"},
            self.db_path.parent,
        )
        self.addCleanup(store.close)

        self.assertTrue(database.exists())
        self.assertEqual(store.list_runs(), [])

    def test_run_store_can_read_database_url_from_named_environment_variable(self):
        database = self.db_path.parent / "environment-configured.db"
        with patch.dict(
            os.environ,
            {"TEST_RUN_STORE_DATABASE_URL": f"sqlite:///{database.as_posix()}"},
        ):
            store = open_run_store(
                {"database_url_env": "TEST_RUN_STORE_DATABASE_URL"},
                self.db_path.parent,
            )
        self.addCleanup(store.close)

        self.assertTrue(database.exists())
        self.assertEqual(store.list_runs(), [])

    def test_run_store_rejects_database_url_and_environment_reference_together(self):
        with self.assertRaisesRegex(ValueError, "either database_url or database_url_env"):
            open_run_store(
                {
                    "database_url": "sqlite:///:memory:",
                    "database_url_env": "TEST_RUN_STORE_DATABASE_URL",
                },
                self.db_path.parent,
            )

    def test_worker_store_open_does_not_recover_live_workflows(self):
        database = self.db_path.parent / "worker-open.db"
        server_store = RunStore(database)
        work_item_id = server_store.save_work_item(self.work_item())
        run_id = server_store.start_workflow(work_item_id, "ticket-workflow")
        server_store.close()

        worker_store = open_run_store(
            {"database_path": str(database)},
            self.db_path.parent,
            recover=False,
            initialize_schema=False,
        )
        self.addCleanup(worker_store.close)

        self.assertEqual(worker_store.get_run(run_id)["status"], "RUNNING")

    def test_fix_requests_are_source_connection_scoped_and_retry_on_new_occurrence(
        self,
    ):
        first = NormalizedFixRequest(
            RunIdentity("bitbucket_pr", "connection-a", "opaque-pr"),
            "comment-1",
            "resolved-1",
            {"threadResolved": "opaque remote field", "text": "proposal"},
        )
        self.store.request_fix(first)
        self.store.update_fix(
            RunIdentity("bitbucket_pr", "connection-a", "opaque-pr"),
            "comment-1",
            "DONE",
            retryable=True,
        )
        self.store.request_fix(
            NormalizedFixRequest(
                RunIdentity("bitbucket_pr", "connection-a", "opaque-pr"),
                "comment-1",
                "resolved-2",
                {"text": "updated"},
            )
        )
        self.assertEqual(
            self.store.pending_fixes(
                RunIdentity("bitbucket_pr", "connection-a", "opaque-pr")
            )[0]["payload"],
            {"text": "updated"},
        )
        self.store.request_fix(
            NormalizedFixRequest(
                RunIdentity("bitbucket_pr", "connection-b", "opaque-pr"),
                "comment-1",
                "resolved-2",
                {"text": "other scope"},
            )
        )
        self.assertEqual(
            len(
                self.store.pending_fixes(
                    RunIdentity("bitbucket_pr", "connection-b", "opaque-pr")
                )
            ),
            1,
        )
        self.assertEqual(
            len(
                self.store.pending_fixes(
                    RunIdentity("bitbucket_pr", "connection-a", "opaque-pr")
                )
            ),
            1,
        )
        self.store.request_fix(
            NormalizedFixRequest(
                RunIdentity("github_pr", "connection-a", "opaque-pr"),
                "comment-1",
                "resolved-2",
                {"text": "other source"},
            )
        )
        self.assertEqual(
            len(
                self.store.pending_fixes(
                    RunIdentity("github_pr", "connection-a", "opaque-pr")
                )
            ),
            1,
        )
        self.store.update_fix(
            RunIdentity("bitbucket_pr", "connection-a", "opaque-pr"),
            "comment-1",
            "DONE",
            retryable=False,
        )
        self.assertEqual(
            self.store.pending_fixes(
                RunIdentity("github_pr", "connection-a", "opaque-pr")
            )[0]["status"],
            "PENDING",
        )
        self.store.request_fix(
            NormalizedFixRequest(
                RunIdentity("bitbucket_pr", "connection-a", "opaque-pr"),
                "comment-1",
                "resolved-3",
                {"text": "updated again"},
            )
        )
        self.assertEqual(
            self.store.pending_fixes(
                RunIdentity("bitbucket_pr", "connection-a", "opaque-pr")
            ),
            [],
        )

    def test_legacy_fix_requests_migrate_into_default_connection(self):
        legacy_path = self.db_path.parent / "legacy-fixes.db"
        with closing(sqlite3.connect(legacy_path)) as connection:
            connection.execute(
                "CREATE TABLE pr_fixes (external_id VARCHAR NOT NULL, comment_id INTEGER NOT NULL, "
                "comment JSON NOT NULL, status VARCHAR NOT NULL, claimed_status VARCHAR, "
                "delivery JSON NOT NULL, result VARCHAR, PRIMARY KEY (external_id, comment_id))"
            )
            connection.execute(
                "INSERT INTO pr_fixes VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("old-pr", 42, '{"text":"saved"}', "PENDING", None, "{}", None),
            )
            connection.execute(
                "INSERT INTO pr_fixes VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    "other-pr",
                    43,
                    '{"text":"saved too"}',
                    "COMMITTED",
                    None,
                    '{"sha":"abc"}',
                    None,
                ),
            )
            connection.commit()
        migrated = RunStore(legacy_path)
        adopted_identity = RunIdentity("bitbucket_pr", "only-connection", "old-pr")
        with migrated._engine.connect() as connection:
            request = (
                connection.exec_driver_sql(
                    "SELECT source, comment_id, occurrence_id, payload FROM pr_fixes "
                    "WHERE connection_id = '' AND external_id = 'old-pr'"
                )
                .mappings()
                .one()
            )
        self.assertEqual(request["source"], "bitbucket_pr")
        self.assertEqual(request["comment_id"], "42")
        self.assertEqual(request["occurrence_id"], "")
        self.assertEqual(json.loads(request["payload"]), {"text": "saved"})
        migrated.request_fix(
            NormalizedFixRequest(adopted_identity, "42", "new", {"text": "new request"})
        )
        with self.assertRaisesRegex(ValueError, "conflict"):
            migrated.adopt_legacy_fix_connection("bitbucket_pr", "only-connection")
        with migrated._engine.connect() as connection:
            legacy_state = (
                connection.exec_driver_sql(
                    "SELECT status, connection_id FROM pr_fixes "
                    "WHERE source = 'bitbucket_pr' AND connection_id = '' "
                    "AND external_id = 'old-pr' AND comment_id = '42'"
                )
                .mappings()
                .one()
            )
        self.assertEqual(legacy_state["status"], "PENDING")
        self.assertEqual(legacy_state["connection_id"], "")
        self.assertEqual(
            migrated.pending_fixes(adopted_identity)[0]["payload"],
            {"text": "new request"},
        )
        self.assertEqual(
            migrated.adopt_legacy_fix_connection("bitbucket_pr", "actual-connection"), 2
        )
        adopted = migrated.pending_fixes(
            RunIdentity("bitbucket_pr", "actual-connection", "other-pr")
        )[0]
        self.assertEqual(adopted["status"], "COMMITTED")
        self.assertEqual(adopted["delivery"], {"sha": "abc"})
        self.assertEqual(
            migrated.pending_fixes(
                RunIdentity("bitbucket_pr", "actual-connection", "old-pr")
            )[0]["status"],
            "PENDING",
        )

    def test_connection_scoped_fix_rows_migrate_to_source_scope_preserving_delivery(
        self,
    ):
        database = self.db_path.parent / "connection-scoped-fixes.db"
        with closing(sqlite3.connect(database)) as connection:
            connection.execute(
                "CREATE TABLE pr_fixes (connection_id VARCHAR NOT NULL, external_id VARCHAR NOT NULL, "
                "comment_id VARCHAR NOT NULL, occurrence_id VARCHAR NOT NULL, payload JSON NOT NULL, "
                "status VARCHAR NOT NULL, claimed_status VARCHAR, delivery JSON NOT NULL, "
                "result VARCHAR, retryable INTEGER NOT NULL, "
                "PRIMARY KEY (connection_id, external_id, comment_id))"
            )
            connection.execute(
                "INSERT INTO pr_fixes VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "bb-url",
                    "pull-7",
                    "comment-2",
                    "resolved-2",
                    '{"text":"saved"}',
                    "RESULT_READY",
                    None,
                    '{"sha":"abc"}',
                    "done",
                    1,
                ),
            )
            connection.commit()
        migrated = RunStore(database)
        requests = migrated.pending_fixes(
            RunIdentity("bitbucket_pr", "bb-url", "pull-7")
        )
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]["status"], "RESULT_READY")
        self.assertEqual(requests[0]["delivery"], {"sha": "abc"})
        self.assertEqual(requests[0]["result"], "done")
        self.assertEqual(requests[0]["retryable"], 1)

    def test_sqlite_fix_migration_rolls_back_all_ddl_on_injected_failure(self):
        legacy_path = self.db_path.parent / "atomic-legacy-fixes.db"
        with closing(sqlite3.connect(legacy_path)) as connection:
            connection.execute(
                "CREATE TABLE pr_fixes (external_id VARCHAR NOT NULL, comment_id INTEGER NOT NULL, "
                "comment JSON NOT NULL, status VARCHAR NOT NULL, claimed_status VARCHAR, "
                "delivery JSON NOT NULL, result VARCHAR, PRIMARY KEY (external_id, comment_id))"
            )
            connection.execute(
                "INSERT INTO pr_fixes VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    "pull-9",
                    8,
                    '{"text":"keep me"}',
                    "RESULT_READY",
                    "COMMITTED",
                    '{"sha":"abc"}',
                    "saved",
                ),
            )
            connection.commit()

        engine = create_engine(
            f"sqlite:///{legacy_path.as_posix()}", poolclass=NullPool
        )

        def fail_before_drop(
            connection, cursor, statement, parameters, context, executemany
        ):
            if statement.strip().upper() == "DROP TABLE PR_FIXES_LEGACY":
                raise RuntimeError("injected migration failure")

        event.listen(engine, "before_cursor_execute", fail_before_drop)
        with (
            patch("app.storage.persistence.create_engine", return_value=engine),
            self.assertRaisesRegex(RuntimeError, "injected migration failure"),
        ):
            RunStore(legacy_path)
        engine.dispose()

        with closing(sqlite3.connect(legacy_path)) as connection:
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            columns = [
                row[1] for row in connection.execute("PRAGMA table_info(pr_fixes)")
            ]
            primary_key = [
                row[1]
                for row in sorted(
                    connection.execute("PRAGMA table_info(pr_fixes)").fetchall(),
                    key=lambda column: column[5],
                )
                if row[5]
            ]
            rows = connection.execute("SELECT * FROM pr_fixes").fetchall()
        self.assertIn("pr_fixes", tables)
        self.assertNotIn("pr_fixes_legacy", tables)
        self.assertEqual(primary_key, ["external_id", "comment_id"])
        self.assertEqual(
            columns,
            [
                "external_id",
                "comment_id",
                "comment",
                "status",
                "claimed_status",
                "delivery",
                "result",
            ],
        )
        self.assertEqual(
            rows,
            [
                (
                    "pull-9",
                    8,
                    '{"text":"keep me"}',
                    "RESULT_READY",
                    "COMMITTED",
                    '{"sha":"abc"}',
                    "saved",
                )
            ],
        )

        migrated = RunStore(legacy_path)
        self.assertEqual(
            migrated.adopt_legacy_fix_connection("bitbucket_pr", "only-connection"), 1
        )
        request = migrated.pending_fixes(
            RunIdentity("bitbucket_pr", "only-connection", "pull-9")
        )[0]
        self.assertEqual(request["status"], "RESULT_READY")
        self.assertEqual(request["claimed_status"], "COMMITTED")
        self.assertEqual(request["delivery"], {"sha": "abc"})
        self.assertEqual(request["result"], "saved")

    def test_sqlite_fix_claim_is_exclusive_across_store_instances(self):
        identity = RunIdentity("bitbucket_pr", "shared-connection", "pull-11")
        self.store.request_fix(
            NormalizedFixRequest(identity, "comment-5", "resolved-5", {"text": "fix"})
        )
        second_store = RunStore(self.db_path)
        barrier = threading.Barrier(2)

        def claim(store):
            barrier.wait()
            return store.claim_fix(identity, "comment-5")

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(claim, (self.store, second_store)))

        self.assertEqual(sum(result is not None for result in results), 1)

    def test_invalid_transition_and_foreign_key_do_not_leave_partial_records(self):
        with self.assertRaises(IntegrityError):
            self.store.start_workflow(9999, "missing")
        work_item_id = self.store.save_work_item(self.work_item())
        run_id = self.store.start_workflow(work_item_id, "ticket-workflow")
        with self.assertRaisesRegex(ValueError, "Step status"):
            self.store.finish_step(1234, "RUNNING")
        with self.assertRaisesRegex(ValueError, "Workflow status"):
            self.store.finish_workflow(run_id, "RUNNING")
        self.store.finish_workflow(run_id, "SUCCESS")
        with self.assertRaisesRegex(ValueError, "not running"):
            self.store.start_step(run_id, "tests", "command")
        self.assertEqual(self.store.get_run(run_id)["steps"], [])

    def test_captured_text_is_redacted_and_not_exposed_in_snapshots(self):
        with patch.dict(os.environ, {"JIRA_TOKEN": "sensitive-token"}):
            item = self.work_item()
            item.title = "Ticket sensitive-token"
            item.description = "Details sensitive-token"
            work_item_id = self.store.save_work_item(item)
            run_id = self.store.start_workflow(work_item_id, "ticket-workflow")
            step_id = self.store.start_step(run_id, "implement", "agent")
            self.store.record_agent_run(
                step_id,
                "codex",
                "worker",
                "prompt sensitive-token",
                "output sensitive-token",
                {"value": ["sensitive-token"]},
                0,
                "2026-09-25T09:00:00+00:00",
                "2026-09-25T09:01:00+00:00",
            )
            self.store.finish_step(step_id, "SUCCESS", stdout="sensitive-token")
            self.store.record_event(work_item_id, "note", {"text": "sensitive-token"})
            public = json.dumps([self.store.list_runs(), self.store.get_run(run_id)])
            self.assertNotIn("sensitive-token", public)
            self.assertNotIn("prompt", public)
            self.assertNotIn("raw_output", public)
            with closing(sqlite3.connect(self.db_path)) as connection:
                agent = connection.execute(
                    "SELECT prompt, raw_output, parsed_output FROM agent_runs"
                ).fetchone()
                step = connection.execute("SELECT stdout FROM step_runs").fetchone()
                work_item = connection.execute(
                    "SELECT title, description FROM work_items"
                ).fetchone()
                self.assertNotIn("sensitive-token", json.dumps((agent, step)))
                self.assertNotIn("sensitive-token", json.dumps(work_item))
                self.assertIn("[redacted]", agent[0])

    def test_terminal_execution_atomically_reconciles_running_workflow_and_step(self):
        item_id = self.store.save_work_item(self.work_item())
        identity = RunIdentity("jira", "default", "ABC-1")
        execution_id = "execution-reconcile"
        self.store.create_task_execution(
            execution_id, identity, 1, "a" * 40, {"execution_id": execution_id}
        )
        self.store.update_task_execution(execution_id, "RUNNING")
        run_id = self.store.start_workflow(
            item_id, "ticket-workflow", execution_id=execution_id
        )
        step_id = self.store.start_step(run_id, "implement", "agent")

        with patch.object(
            self.store,
            "finish_step",
            side_effect=sqlite3.OperationalError("unable to open database file"),
        ):
            with self.assertRaisesRegex(
                sqlite3.OperationalError, "unable to open database file"
            ):
                self.store.finish_step(step_id, "SUCCESS")

        self.store.finish_task_execution(
            execution_id, "FAILED", "sqlite: unable to open database file"
        )

        execution = self.store.get_task_execution(execution_id)
        snapshot = self.store.get_run(run_id)
        self.assertEqual(execution["status"], "FAILED")
        self.assertIn("unable to open database file", execution["error"])
        self.assertEqual(snapshot["status"], "FAILED")
        self.assertEqual(snapshot["steps"][0]["status"], "FAILED")
        self.assertIn("unable to open database file", snapshot["error"])
        self.assertIn("unable to open database file", snapshot["steps"][0]["error"])

    def test_runner_history_import_is_ordered_idempotent_and_remaps_storage_ids(self):
        item_id = self.store.save_work_item(self.work_item())
        identity = RunIdentity("jira", "default", "ABC-1")
        execution_id = "execution-runner-history"
        self.store.create_task_execution(
            execution_id,
            identity,
            1,
            "b" * 40,
            {"execution_id": execution_id},
            work_item_db_id=item_id,
        )
        self.store.update_task_execution(execution_id, "RUNNING")
        event = RunnerEvent(
            execution_id=execution_id,
            sequence=2,
            type="execution_history",
            payload={
                "runs": [
                    {
                        "id": 17,
                        "work_item_id": 1,
                        "workflow_name": "ticket-workflow",
                        "status": "SUCCESS",
                        "workflow_family": None,
                        "parent_run_id": None,
                        "group_id": None,
                        "execution_kind": None,
                        "execution_id": execution_id,
                        "gate_status": None,
                        "current_step": "implement",
                        "started_at": "2026-10-13T00:00:00+00:00",
                        "finished_at": "2026-10-13T00:01:00+00:00",
                        "error": None,
                        "steps": [
                            {
                                "id": 29,
                                "workflow_run_id": 17,
                                "step_id": "implement",
                                "step_type": "agent",
                                "status": "SUCCESS",
                                "started_at": "2026-10-13T00:00:10+00:00",
                                "finished_at": "2026-10-13T00:00:50+00:00",
                                "attempt": 1,
                                "exit_code": 0,
                                "stdout": "done",
                                "stderr": "",
                                "error": None,
                            }
                        ],
                        "agent_runs": [],
                    }
                ],
                "events": [
                    {
                        "id": 43,
                        "work_item_id": 1,
                        "type": "workflow_started",
                        "payload": {"run_id": 17},
                        "created_at": "2026-10-13T00:00:00+00:00",
                    }
                ],
            },
        )

        self.assertTrue(self.store.apply_runner_event(event.model_dump(mode="json")))
        self.assertFalse(self.store.apply_runner_event(event.model_dump(mode="json")))
        run = self.store.list_runs()[0]
        snapshot = self.store.get_run(run["id"])
        self.assertEqual(run["execution_id"], execution_id)
        self.assertEqual(snapshot["steps"][0]["status"], "SUCCESS")
        self.assertEqual(snapshot["events"][0]["payload"], {"run_id": run["id"]})
