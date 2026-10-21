import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

from fastapi.testclient import TestClient

from app.domain import RunIdentity, WorkItem
from app.integrations.trackers.jira.poller import JiraPoller
from app.run_registry import RunRegistry
from app.storage.persistence import RunStore
from app.web.composition import create_composed_app as create_app


class FrontendTest(unittest.TestCase):
    def setUp(self):
        async def search():
            return []

        async def process(issue):
            pass

        self.poller = JiraPoller(60, search, process)
        self.registry = RunRegistry()

    def test_existing_health_status_and_new_health_share_lifecycle(self):
        with TestClient(create_app(self.poller)) as client:
            self.assertEqual(client.get("/health").json(), {"status": "ok"})
            self.assertEqual(client.get("/api/health").json(), {"status": "ok"})
            self.assertTrue(client.get("/status").json()["poller_running"])
            self.assertEqual(
                client.get("/api/runs").json(), {"current": [], "recent": []}
            )
            self.assertEqual(client.get("/api/runs/ABC-1").status_code, 404)
        self.assertFalse(self.poller.running)

    def test_runs_api_returns_registry_snapshots_and_404_for_unknown_issue(self):
        self.registry.start("ABC-1", source="jira")
        self.registry.update(
            "ABC-1", "RUNNING_TESTS", repository="backend", source="jira"
        )
        self.registry.start("ABC-2", source="jira")
        self.registry.finish(
            "ABC-2", "FAILED", error="internal log details", source="jira"
        )
        with TestClient(create_app(self.poller, self.registry)) as client:
            listed = client.get("/api/runs").json()
            self.assertEqual(listed["current"][0]["issue_key"], "ABC-1")
            self.assertEqual(listed["recent"][0]["issue_key"], "ABC-2")
            self.assertEqual(listed["recent"][0]["error"], "Run failed")
            by_issue = {
                run["issue_key"]: run
                for run in listed["current"] + listed["recent"]
            }
            for issue_key in ("ABC-1", "ABC-2"):
                with self.subTest(issue_key=issue_key):
                    self.assertEqual(
                        client.get("/api/runs/" + issue_key).status_code, 404
                    )
                    self.assertEqual(
                        by_issue[issue_key]["phase"],
                        self.registry.get(issue_key, source="jira")["phase"],
                    )
            response = client.get("/api/runs/ABC-999")
            self.assertEqual(response.status_code, 404)
        self.assertEqual(
            self.registry.get("ABC-1", source="jira")["phase"], "RUNNING_TESTS"
        )

    def test_jira_runs_include_safe_ticket_url(self):
        issue_key = "ABC-12"
        pull_request = "PROJ:repo#14"
        self.registry.start(issue_key, source="jira")
        self.registry.start(pull_request, source="bitbucket_pr")
        with patch.dict(
            os.environ,
            {"JIRA_URL": "https://jira.example/jira?token=must-not-leak"},
        ):
            app = create_app(self.poller, self.registry)
        with TestClient(app) as client:
            listed = client.get("/api/runs").json()
            runs = listed["current"] + listed["recent"]
            jira_run = next(run for run in runs if run["external_id"] == issue_key)
            pr_run = next(run for run in runs if run["external_id"] == pull_request)

        self.assertEqual(
            jira_run["jira_issue_url"],
            "https://jira.example/jira/browse/ABC-12",
        )
        self.assertEqual(
            next(run for run in listed["current"] if run["issue_key"] == issue_key)[
                "jira_issue_url"
            ],
            "https://jira.example/jira/browse/ABC-12",
        )
        self.assertNotIn("jira_issue_url", pr_run)
        self.assertNotIn("must-not-leak", str(listed) + str(jira_run))

    def test_dashboard_ignores_legacy_issue_query(self):
        self.registry.start("ABC-1", source="jira")
        self.registry.event(
            "ABC-1", "Test started: token=private\nraw logs", source="jira"
        )
        self.registry.finish(
            "ABC-1",
            "FAILED",
            error="Tests failed: Bearer private\nraw logs",
            source="jira",
        )
        with TestClient(create_app(self.poller, self.registry)) as client:
            response = client.get("/")
            detail = client.get("/?issue=ABC-1")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers["content-type"].startswith("text/html"))
        self.assertEqual(detail.text, response.text)
        monitor = (Path(__file__).parents[2] / "frontend/src/RunsPage.tsx").read_text(encoding="utf-8")
        for behavior in ("/api/health", "/api/runs", "/api/workspaces", "/api/executions/", "workflow_history", "execution_history", "discard_changes", "changed_files", "run.external_url", "RED_CONFIRMED", "summary"):
            self.assertIn(behavior, monitor)
        self.assertNotIn('params.get("issue")', monitor)
        self.assertNotIn("/api/runs/${encodeURIComponent(issue)}", monitor)
        self.assertIn('id="root"', response.text)
        self.assertIn("data-section=\"runs\"", response.text)
        self.assertNotIn("token=private", response.text)
        self.assertNotIn("Bearer private", response.text)
        with TestClient(create_app(self.poller, self.registry)) as client:
            self.assertNotIn("token=private", client.get("/api/runs").text)
            self.assertNotIn("Bearer private", client.get("/api/runs/ABC-1").text)

    def test_active_workflow_events_are_visible_without_captured_text(self):
        self.registry.start("42", source="bitbucket_pr")
        self.registry.workflow_event(
            "42",
            {
                "kind": "workflow_started",
                "run_id": 7,
                "workflow": "review",
                "status": "RUNNING",
                "timestamp": "2026-09-25T09:00:00+00:00",
                "external_id": "42",
                "prompt": "secret prompt",
            },
            source="bitbucket_pr",
        )
        self.registry.workflow_event(
            "42",
            {
                "kind": "step_started",
                "run_id": 7,
                "step_id": "inspect",
                "type": "agent",
                "status": "RUNNING",
                "backend": "codex",
                "timestamp": "2026-09-25T09:00:01+00:00",
                "raw_output": "secret output",
            },
            source="bitbucket_pr",
        )
        previous = self.registry.get("42", source="bitbucket_pr")
        self.registry.workflow_event(
            "42",
            {
                "kind": "step_finished",
                "run_id": 7,
                "step_id": "inspect",
                "status": "SUCCESS",
                "exit_code": 0,
                "duration_seconds": 2.5,
                "timestamp": "2026-09-25T09:00:03+00:00",
            },
            source="bitbucket_pr",
        )
        with TestClient(create_app(self.poller, self.registry)) as client:
            self.assertEqual(client.get("/api/runs/42").status_code, 404)
            run = client.get("/api/runs").json()["current"][0]
        self.assertEqual(previous["steps"][0]["status"], "RUNNING")
        self.assertEqual(run["workflow_name"], "review")
        self.assertEqual(run["workflow_status"], "RUNNING")
        self.assertEqual(run["current_step"], "inspect")
        self.assertEqual(
            run["steps"],
            [
                {
                    "id": "inspect",
                    "type": "agent",
                    "role": None,
                    "status": "SUCCESS",
                    "started_at": "2026-09-25T09:00:01+00:00",
                    "finished_at": "2026-09-25T09:00:03+00:00",
                    "duration": 2.5,
                    "backend": "codex",
                    "exit_code": 0,
                }
            ],
        )
        self.assertNotIn("secret", json.dumps(run))

    def test_sqlite_history_survives_restart_and_keeps_latest_revision(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "runs.db"
            store = RunStore(path)
            item = WorkItem(
                source="bitbucket_pr",
                external_id="42",
                type="pull_request",
                state="open",
                title="Review",
                description="private description",
                repository="service",
                branch="agent/42",
                workspace=Path(directory),
            )
            work_item_id = store.save_work_item(item)
            previous_id = store.start_workflow(work_item_id, "old")
            store.finish_workflow(previous_id, "SUCCESS")
            run_id = store.start_workflow(work_item_id, "review")
            step_id = store.start_step(run_id, "inspect", "agent")
            store.record_agent_run(
                step_id,
                "codex",
                "reviewer",
                "private prompt",
                "private output",
                None,
                0,
                "2026-09-25T09:00:00+00:00",
                "2026-09-25T09:00:01+00:00",
            )
            store.finish_step(step_id, "SUCCESS", 0, stdout="private stdout")
            store.finish_workflow(run_id, "SUCCESS")
            store.record_event(work_item_id, "private", {"raw_output": "private event"})
            store.record_event(
                work_item_id,
                "tests_completed",
                {"run_id": run_id, "status": "SUCCESS", "raw_output": "private tests"},
            )
            store.record_event(
                work_item_id,
                "commit_created",
                {"run_id": run_id, "sha": "a1b2c3d4", "prompt": "private commit"},
            )
            store.record_event(
                work_item_id,
                "push_completed",
                {"run_id": run_id, "secret": "private push"},
            )
            reopened = RunStore(path)
            active = RunRegistry()
            active.start("42", source="bitbucket_pr")
            active.workflow_event(
                "42",
                {
                    "kind": "workflow_started",
                    "run_id": run_id,
                    "workflow": "review",
                    "status": "RUNNING",
                    "timestamp": "2026-09-25T09:00:00+00:00",
                },
                source="bitbucket_pr",
            )
            with TestClient(create_app(self.poller, active, reopened)) as client:
                live = client.get("/api/runs").json()
            self.assertEqual(len(live["current"]), 1)
            self.assertNotIn(run_id, [run["workflow_run_id"] for run in live["recent"]])
            with TestClient(create_app(self.poller, RunRegistry(), reopened)) as client:
                listed = client.get("/api/runs").json()
                self.assertEqual(client.get("/api/runs/42").status_code, 404)
            self.assertEqual(listed["current"], [])
            self.assertEqual(
                [run["workflow_name"] for run in listed["recent"]], ["review", "old"]
            )
            run = next(
                item for item in listed["recent"]
                if item["workflow_run_id"] == run_id
            )
            self.assertEqual(run["workflow_run_id"], run_id)
            self.assertEqual(run["workflow_status"], "SUCCESS")
            self.assertEqual(run["steps"][0]["id"], "inspect")
            self.assertEqual(run["steps"][0]["backend"], "codex")
            self.assertEqual(run["steps"][0]["exit_code"], 0)
            self.assertIsInstance(run["steps"][0]["duration"], float)
            self.assertEqual(run["tests_status"], "SUCCESS")
            self.assertEqual(run["commit_sha"], "a1b2c3d4")
            self.assertEqual(run["push_status"], "SUCCESS")
            self.assertEqual(
                [event["message"] for event in run["events"]],
                ["Tests completed", "Commit created", "Push completed"],
            )
            for secret in (
                "private prompt",
                "private output",
                "private stdout",
                "private event",
                "private tests",
                "private commit",
                "private push",
            ):
                self.assertNotIn(secret, json.dumps(listed))

    def test_post_workflow_push_failure_remains_failed_after_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            store = RunStore(Path(directory) / "runs.db")
            work_item_id = store.save_work_item(
                WorkItem(
                    source="jira",
                    external_id="ABC-1",
                    type="issue",
                    state="ready",
                    title="Fix change",
                    description="Details",
                    repository="backend",
                    branch="agent/ABC-1",
                    workspace=Path(directory),
                )
            )
            run_id = store.start_workflow(work_item_id, "simple-change")
            store.finish_workflow(run_id, "SUCCESS")
            store.record_event(
                work_item_id,
                "push_failed",
                {
                    "run_id": run_id,
                    "code": "PUSH_FAILED",
                    "detail": "remote rejected: non-fast-forward",
                    "secret": "hidden",
                },
            )
            with TestClient(
                create_app(
                    self.poller, RunRegistry(), RunStore(Path(directory) / "runs.db")
                )
            ) as client:
                listed = client.get("/api/runs").json()
            run = listed["recent"][0]
            self.assertEqual(run["workflow_status"], "SUCCESS")
            self.assertEqual(run["status"], "HISTORIAL")
            self.assertEqual(run["push_status"], "FAILED")
            self.assertEqual(run["error"], "PUSH_FAILED")
            self.assertEqual(run["error_detail"], "remote rejected: non-fast-forward")
            self.assertNotIn("hidden", json.dumps(listed))

    def test_red_confirmation_status_survives_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            store = RunStore(Path(directory) / "runs.db")
            work_item_id = store.save_work_item(
                WorkItem(
                    source="jira",
                    external_id="ABC-1",
                    type="Bug",
                    state="ready",
                    title="Fix bug",
                    description="Details",
                    repository="backend",
                    branch="agent/ABC-1",
                    workspace=Path(directory),
                )
            )
            run_id = store.start_workflow(work_item_id, "bug-investigation")
            store.finish_workflow(run_id, "SUCCESS")
            store.record_event(
                work_item_id,
                "regression_test_protected",
                {
                    "run_id": run_id,
                    "path": "tests/test_bug.py",
                    "sha256": "a" * 64,
                    "verification": "RED",
                },
            )
            with TestClient(
                create_app(
                    self.poller, RunRegistry(), RunStore(Path(directory) / "runs.db")
                )
            ) as client:
                run = client.get("/api/runs").json()["recent"][0]
                page = client.get("/").text
            self.assertEqual(run["workflow_status"], "SUCCESS")
            self.assertEqual(run["status"], "HISTORIAL")
            self.assertEqual(run["phase"], "HISTORIAL")
            self.assertEqual(run["tests_status"], "RED")
            self.assertEqual(run["events"][0]["message"], "RED confirmed")
            monitor = (Path(__file__).parents[2] / "frontend/src/RunsPage.tsx").read_text(encoding="utf-8")
            self.assertIn('RED_CONFIRMED: "success"', monitor)

    def test_fix_verified_gate_survives_restart_and_is_shown_in_dashboard(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "runs.db"
            store = RunStore(db_path)
            work_item_id = store.save_work_item(
                WorkItem(
                    source="jira",
                    external_id="ABC-2",
                    type="Bug",
                    state="ready",
                    title="Fix bug",
                    description="Details",
                    repository="backend",
                    branch="agent/ABC-2",
                    workspace=Path(directory),
                )
            )
            run_id = store.start_workflow(work_item_id, "bug-fix")
            store.finish_workflow(run_id, "SUCCESS")
            store.set_workflow_gate_status(run_id, "FIX_VERIFIED")
            store.record_event(
                work_item_id,
                "bug_stage",
                {
                    "run_id": run_id,
                    "status": "FIX_VERIFIED",
                    "phase": "FIX_VERIFIED",
                },
            )

            with TestClient(
                create_app(self.poller, RunRegistry(), RunStore(db_path))
            ) as client:
                run = client.get("/api/runs").json()["recent"][0]
                page = client.get("/").text
            self.assertEqual(run["workflow_status"], "SUCCESS")
            self.assertEqual(run["gate_status"], "FIX_VERIFIED")
            self.assertEqual(run["status"], "HISTORIAL")
            self.assertTrue(
                any("FIX_VERIFIED" in event["message"] for event in run["events"])
            )
            monitor = (Path(__file__).parents[2] / "frontend/src/RunsPage.tsx").read_text(encoding="utf-8")
            self.assertIn('["Gate de Bug", run.gate_status]', monitor)

    def test_registry_exposes_specific_bug_gate_failure(self):
        registry = RunRegistry()
        registry.start("ABC-3", source="jira")
        registry.update(
            "ABC-3", "verify green", gate_status="FIX_FAILED", source="jira"
        )
        registry.finish("ABC-3", "FIX_FAILED", "FIX_FAILED", source="jira")

        with TestClient(create_app(self.poller, registry)) as client:
            run = client.get("/api/runs").json()["recent"][0]
        self.assertEqual(run["status"], "FIX_FAILED")
        self.assertEqual(run["gate_status"], "FIX_FAILED")
        self.assertEqual(run["error"], "FIX_FAILED")

    def test_dashboard_renders_work_item_source_and_sequential_steps(self):
        monitor = (Path(__file__).parents[2] / "frontend/src/RunsPage.tsx").read_text(encoding="utf-8")
        for label in ("Work Item", "Source", "Workflow", "Paso actual", "run.steps || []", "step.duration", "run.commit_sha", "run.push_status", "connection_id", "renderLogs"):
            if label == "renderLogs":
                self.assertIn("Logs de ejecución", monitor)
            else:
                self.assertIn(label, monitor if label != "run.steps || []" else "...(run.steps || [])")
        self.assertIn("logsRequested", monitor)
        self.assertIn('"cancel"', monitor)
        self.assertIn("window.setTimeout(refresh, 1500)", monitor)
        self.assertNotIn("innerHTML", monitor)

    def test_cancel_endpoint_requires_a_running_agent_and_is_source_scoped(self):
        issue = "ABC-1"
        self.registry.start(issue, source="jira")
        pr = "PROJ:repo#17"
        self.registry.start(pr, source="bitbucket_pr")
        self.registry.workflow_event(
            pr,
            {
                "kind": "workflow_started",
                "run_id": 17,
                "workflow": "pr-review",
                "status": "RUNNING",
                "timestamp": "2026-09-25T09:00:00+00:00",
            },
            source="bitbucket_pr",
        )
        self.registry.workflow_event(
            pr,
            {
                "kind": "step_started",
                "run_id": 17,
                "step_id": "review",
                "type": "agent",
                "status": "RUNNING",
                "timestamp": "2026-09-25T09:00:01+00:00",
            },
            source="bitbucket_pr",
        )
        with tempfile.TemporaryDirectory() as directory:
            store = RunStore(Path(directory) / "runs.db")
            identity = RunIdentity("bitbucket_pr", "default", pr)
            execution_id = "execution-pr-17"
            store.create_task_execution(
                execution_id, identity, 1, "a" * 40, {"workflow_name": "pr-review"}
            )
            store.update_task_execution(execution_id, "RUNNING")
            with TestClient(create_app(self.poller, self.registry, store)) as client:
                self.assertEqual(
                    client.post(f"/api/runs/{issue}/cancel").status_code, 404
                )
                self.assertEqual(
                    client.post(
                        "/api/runs/" + quote(pr, safe="") + "/cancel?source=bitbucket_pr"
                    ).status_code,
                    404,
                )
                response = client.post(f"/api/executions/{execution_id}/cancel")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "CANCELLING"})
        self.assertTrue(
            self.registry.get(pr, source="bitbucket_pr")["cancellation_requested"]
        )

    def test_run_logs_endpoint_returns_step_output_without_exposing_it_elsewhere(self):
        with tempfile.TemporaryDirectory() as directory:
            store = RunStore(Path(directory) / "runs.db")
            work_item_id = store.save_work_item(
                WorkItem(
                    source="bitbucket_pr",
                    external_id="PROJ:repo#17",
                    type="code_review",
                    state="open",
                    title="Review change",
                    description="Private PR context",
                    repository="repo",
                    branch="feature",
                    base_branch="develop",
                    workspace=Path(directory) / "worktree",
                )
            )
            identity = RunIdentity("bitbucket_pr", "default", "PROJ:repo#17")
            execution_id = "execution-pr-17"
            store.create_task_execution(
                execution_id, identity, 1, "a" * 40, {"workflow_name": "pr-review"},
                work_item_db_id=work_item_id,
            )
            store.update_task_execution(execution_id, "RUNNING")
            run_id = store.start_workflow(
                work_item_id, "pr-review", execution_id=execution_id
            )
            step_id = store.start_step(run_id, "review", "agent")
            timestamp = "2026-09-25T09:00:00+00:00"
            store.record_agent_run(
                step_id,
                "codex_cli",
                "reviewer",
                "Private prompt",
                "Agent output",
                None,
                0,
                timestamp,
                timestamp,
            )
            store.finish_step(
                step_id,
                "SUCCESS",
                0,
                stdout="Agent output",
                stderr="Agent diagnostic",
            )
            store.finish_workflow(run_id, "SUCCESS")
            store.finish_task_execution(execution_id, "SUCCESS")

            issue_key = quote("PROJ:repo#17", safe="")
            with TestClient(create_app(self.poller, store=store)) as client:
                legacy_logs = client.get(f"/api/runs/{issue_key}/logs?source=bitbucket_pr")
                legacy_detail = client.get(f"/api/runs/{issue_key}?source=bitbucket_pr")
                execution = client.get(f"/api/executions/{execution_id}")
                execution_logs = client.get(f"/api/executions/{execution_id}/logs")

        self.assertEqual(legacy_logs.status_code, 404)
        self.assertEqual(legacy_detail.status_code, 404)
        self.assertEqual(execution.status_code, 200)
        self.assertEqual(execution.json()["execution_id"], execution_id)
        self.assertEqual(execution.json()["workflows"][0]["workflow_run_id"], run_id)
        self.assertEqual(execution_logs.json()["steps"][0]["workflow_run_id"], run_id)
        self.assertEqual(execution_logs.json()["steps"][0]["stdout"], "Agent output")
        self.assertEqual(execution_logs.json()["steps"][0]["stderr"], "Agent diagnostic")
        self.assertNotIn("Private prompt", execution_logs.text)
        self.assertNotIn("Agent output", execution.text)

    def test_bitbucket_fix_attempts_and_validation_share_one_history_card(self):
        with tempfile.TemporaryDirectory() as directory:
            store = RunStore(Path(directory) / "runs.db")
            issue_key = "PROJ:repo#18"
            work_item_id = store.save_work_item(
                WorkItem(
                    source="bitbucket_pr",
                    external_id=issue_key,
                    type="code_fix",
                    state="open",
                    title="Fix finding",
                    description="Finding details",
                    repository="repo",
                    branch="feature",
                    workspace=Path(directory) / "worktree",
                    source_metadata={
                        "fix_execution_id": "execution-814",
                        "fix_context": {"comment_id": 814},
                        "execution": {
                            "workflow_family": "bitbucket_pr_fix",
                            "group_id": "execution-814",
                            "execution_kind": "bitbucket_pr_fix",
                        },
                    },
                )
            )
            registry = RunRegistry()
            registry.start(
                issue_key,
                source="bitbucket_pr",
                workflow_family="bitbucket_pr_fix",
                group_id="execution-814",
                execution_kind="bitbucket_pr_fix",
            )

            def record_workflow(name, step_specs, status):
                run_id = store.start_workflow(
                    work_item_id,
                    name,
                    workflow_family="bitbucket_pr_fix",
                    group_id="execution-814",
                    execution_kind="bitbucket_pr_fix",
                )
                for step_name, step_type, step_status, exit_code, backend in step_specs:
                    step_run_id = store.start_step(run_id, step_name, step_type)
                    step_started_at = datetime.now(timezone.utc).isoformat()
                    if step_type == "agent":
                        store.record_agent_run(
                            step_run_id,
                            backend,
                            "implementer",
                            "Private prompt",
                            "",
                            None,
                            exit_code,
                            step_started_at,
                            datetime.now(timezone.utc).isoformat(),
                        )
                    store.finish_step(step_run_id, step_status, exit_code)
                store.finish_workflow(run_id, status)
                return run_id

            record_workflow(
                "bitbucket-pr-fix-attempt-1",
                [("implement", "agent", "SUCCESS", 0, "codex_cli")],
                "SUCCESS",
            )
            record_workflow(
                "pr-fix-validation",
                [
                    ("setup", "command", "SUCCESS", 0, None),
                    ("tests", "command", "FAILED", 1, None),
                ],
                "FAILED",
            )
            latest_agent_run = record_workflow(
                "bitbucket-pr-fix-attempt-2",
                [("implement", "agent", "SUCCESS", 0, "codex_cli")],
                "SUCCESS",
            )
            latest = store.get_run(latest_agent_run)
            registry.workflow_event(
                issue_key,
                {
                    "kind": "workflow_started",
                    "run_id": latest_agent_run,
                    "workflow": latest["workflow_name"],
                    "status": "RUNNING",
                    "source": "bitbucket_pr",
                    "external_id": issue_key,
                    "workflow_family": "bitbucket_pr_fix",
                    "group_id": "execution-814",
                    "execution_kind": "bitbucket_pr_fix",
                    "timestamp": latest["started_at"],
                },
                source="bitbucket_pr",
            )
            with TestClient(create_app(self.poller, registry, store)) as client:
                current = client.get("/api/runs").json()
                registry.finish(issue_key, "FAILED", source="bitbucket_pr")
                listed = client.get("/api/runs").json()
            with TestClient(create_app(self.poller, RunRegistry(), store)) as client:
                restarted = client.get("/api/runs").json()

        self.assertEqual(len(current["current"]), 1)
        self.assertEqual(len(current["recent"]), 0)
        self.assertEqual(len(current["current"][0]["workflow_history"]), 3)
        self.assertEqual(len(listed["recent"]), 1)
        card = listed["recent"][0]
        self.assertEqual(card["workflow_name"], "Corrección automática de PR")
        self.assertEqual(card["group_id"], "execution-814")
        self.assertEqual(card["workflow_family"], "bitbucket_pr_fix")
        self.assertEqual(card["status"], "FAILED")
        self.assertEqual(
            [run["workflow_name"] for run in card["workflow_history"]],
            [
                "bitbucket-pr-fix-attempt-1",
                "pr-fix-validation",
                "bitbucket-pr-fix-attempt-2",
            ],
        )
        self.assertEqual(
            [step["status"] for step in card["workflow_history"][1]["steps"]],
            ["SUCCESS", "FAILED"],
        )
        latest_history = card["workflow_history"][-1]
        self.assertEqual(latest_history["workflow_name"], "bitbucket-pr-fix-attempt-2")
        self.assertEqual(latest_history["status"], "SUCCESS")
        self.assertEqual(len(restarted["recent"]), 1)
        self.assertEqual(
            restarted["recent"][0]["workflow_name"], "Corrección automática de PR"
        )
        self.assertEqual(restarted["recent"][0]["status"], "HISTORIAL")
        self.assertEqual(len(restarted["recent"][0]["workflow_history"]), 3)

    def test_resolving_same_comment_again_creates_a_new_execution_card(self):
        with tempfile.TemporaryDirectory() as directory:
            store = RunStore(Path(directory) / "runs.db")
            issue_key = "PROJ:repo#19"
            registry = RunRegistry()

            def record_attempt(execution_id):
                work_item_id = store.save_work_item(
                    WorkItem(
                        source="bitbucket_pr",
                        external_id=issue_key,
                        type="code_fix",
                        state="open",
                        title="Fix finding",
                        description="Finding details",
                        repository="repo",
                        branch="feature",
                        workspace=Path(directory) / "worktree",
                        source_metadata={
                            "fix_execution_id": execution_id,
                            "fix_context": {"comment_id": 815},
                            "execution": {
                                "workflow_family": "bitbucket_pr_fix",
                                "group_id": execution_id,
                                "execution_kind": "bitbucket_pr_fix",
                            },
                        },
                    )
                )
                run_id = store.start_workflow(
                    work_item_id,
                    "bitbucket-pr-fix-attempt-1",
                    workflow_family="bitbucket_pr_fix",
                    group_id=execution_id,
                    execution_kind="bitbucket_pr_fix",
                )
                store.finish_workflow(run_id, "SUCCESS")
                registry.workflow_event(
                    issue_key,
                    {
                        "kind": "workflow_started",
                        "run_id": run_id,
                        "workflow": "bitbucket-pr-fix-attempt-1",
                        "status": "RUNNING",
                        "source": "bitbucket_pr",
                        "external_id": issue_key,
                        "workflow_family": "bitbucket_pr_fix",
                        "group_id": execution_id,
                        "execution_kind": "bitbucket_pr_fix",
                        "timestamp": store.get_run(run_id)["started_at"],
                    },
                    source="bitbucket_pr",
                )

            registry.start(
                issue_key,
                source="bitbucket_pr",
                workflow_family="bitbucket_pr_fix",
                group_id="first-execution",
                execution_kind="bitbucket_pr_fix",
            )
            record_attempt("first-execution")
            registry.finish(issue_key, "FAILED", source="bitbucket_pr")
            registry.start(
                issue_key,
                source="bitbucket_pr",
                workflow_family="bitbucket_pr_fix",
                group_id="second-execution",
                execution_kind="bitbucket_pr_fix",
            )
            record_attempt("second-execution")

            with TestClient(create_app(self.poller, registry, store)) as client:
                current = client.get("/api/runs").json()
                registry.finish(issue_key, "SUCCESS", source="bitbucket_pr")
                recent = client.get("/api/runs").json()

        self.assertEqual(len(current["current"]), 1)
        self.assertEqual(len(current["recent"]), 1)
        self.assertEqual(len(current["current"][0]["workflow_history"]), 1)
        self.assertEqual(len(current["recent"][0]["workflow_history"]), 1)
        self.assertNotEqual(
            current["current"][0]["group_id"],
            current["recent"][0]["group_id"],
        )
        self.assertEqual(current["current"][0]["group_id"], "second-execution")
        self.assertEqual(current["recent"][0]["group_id"], "first-execution")
        self.assertEqual(len(recent["recent"]), 2)
        self.assertEqual(
            {len(run["workflow_history"]) for run in recent["recent"]}, {1}
        )
        self.assertEqual(
            {run["workflow_family"] for run in recent["recent"]}, {"bitbucket_pr_fix"}
        )

    def test_failed_push_history_omits_event_payload(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "runs.db"
            store = RunStore(path)
            work_item_id = store.save_work_item(
                WorkItem(
                    source="jira",
                    external_id="ABC-1",
                    type="ticket",
                    state="ready",
                    title="Fix",
                    description="details",
                    repository="service",
                    branch="agent/ABC-1",
                    workspace=Path(directory),
                )
            )
            run_id = store.start_workflow(work_item_id, "change")
            step_id = store.start_step(run_id, "tests", "command")
            store.finish_step(step_id, "FAILED", 1)
            store.finish_workflow(run_id, "FAILED")
            store.record_event(
                work_item_id,
                "push_failed",
                {
                    "run_id": run_id,
                    "stderr": "secret failure output",
                },
            )
            with TestClient(create_app(self.poller, store=RunStore(path))) as client:
                listed = client.get("/api/runs").json()
            run = listed["recent"][0]
            self.assertEqual(run["tests_status"], "FAILED")
            self.assertEqual(run["push_status"], "FAILED")
            self.assertEqual(run["events"][-1]["message"], "Push failed")
            self.assertNotIn("secret failure output", json.dumps(listed))


if __name__ == "__main__":
    unittest.main()
