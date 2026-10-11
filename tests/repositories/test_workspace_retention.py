import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

import tomllib
from fastapi.testclient import TestClient

from app.agents.configuration import create_resume_configuration
from app.agents.resume import (
    ResumeBackendRegistry,
    ResumeCommand,
    process_exists,
    valid_session_id,
)
from app.domain import WorkItem, WorkKind
from app.integrations.trackers.jira.client import JiraClient
from app.integrations.trackers.jira.poller import JiraPoller
from app.integrations.trackers.jira.retention import JiraWorkspaceRetention
from app.repositories.git.workspace import GitWorkspace
from app.repositories.retention import (
    WorkspaceRetentionError,
    WorkspaceRetentionPolicy,
)
from app.runtime.environment import agent_environment
from app.storage.persistence import RunStore
from app.web.composition import create_composed_app as create_app


def git(cwd: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", *arguments], cwd=cwd, capture_output=True, text=True, check=True
    ).stdout.strip()


class _ResumedProcess:
    def __init__(self, pid: int = 9876):
        self.pid = pid
        self._finished = threading.Event()

    def wait(self):
        self._finished.wait(timeout=10)
        return 0

    def terminate(self):
        self._finished.set()


class _RecordingTerminalLauncher:
    def __init__(self, available=True):
        self.calls = []
        self.available = available

    def can_launch(self, _command):
        return self.available

    def launch(self, command, *, cwd, environment):
        process = _ResumedProcess(len(self.calls) + 9000)
        self.calls.append((command, cwd, dict(environment), process))
        return process


class _ExternalResumeBackend:
    display_name = "External CLI"

    def command(self, session_id):
        return ResumeCommand("external-cli", ("resume", session_id), self.display_name)

    def can_resume(self, session_id):
        return valid_session_id(session_id)


class WorkspaceRetentionTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        remote = self.root / "remote.git"
        seed = self.root / "seed"
        git(self.root, "init", "--bare", str(remote))
        git(self.root, "init", "-b", "main", str(seed))
        git(seed, "config", "user.name", "Test")
        git(seed, "config", "user.email", "test@example.com")
        (seed / "tracked.txt").write_text("base\n", encoding="utf-8")
        git(seed, "add", "tracked.txt")
        git(seed, "commit", "-m", "Initial")
        git(seed, "remote", "add", "origin", str(remote))
        git(seed, "push", "origin", "main")

        self.git_workspace = GitWorkspace(
            self.root / "checkout", "main", self.root / "worktrees", str(remote)
        )
        self.workspace, self.branch = self.git_workspace.prepare("ABC-1")
        self.store = RunStore(self.root / "data" / "runs.db")
        self.terminal = _RecordingTerminalLauncher()
        self.resume_backends, self.resume_environment_factory = (
            create_resume_configuration(os.environ.copy())
        )
        self.retention = JiraWorkspaceRetention(
            self.store,
            WorkspaceRetentionPolicy(completed_days=1, failed_days=2),
            terminal_launcher=self.terminal,
            resume_backends=self.resume_backends,
            resume_environment_factory=self.resume_environment_factory,
            process_is_active=process_exists,
        )
        self.retention.register(self.git_workspace, "ABC-1", self.branch)
        self.retention.retain("ABC-1", "completed")

    def expire_workspace(self):
        connection = sqlite3.connect(self.root / "data" / "runs.db")
        try:
            connection.execute(
                "UPDATE workspace_retention SET last_used_at = ? WHERE workspace = ?",
                ("2000-01-01T00:00:00+00:00", str(self.workspace.resolve())),
            )
            connection.commit()
        finally:
            connection.close()

    def test_listing_uses_logical_repository_of_matching_connection(self):
        for connection_id, repository in (
            ("default", "payments-service"),
            ("other", "unrelated-service"),
        ):
            self.store.save_work_item(
                WorkItem(
                    source="jira",
                    connection_id=connection_id,
                    external_id="ABC-1",
                    type="task",
                    state="ready",
                    title="Keep workspace",
                    description="Details",
                    repository=repository,
                    base_branch="main",
                    branch=self.branch,
                    workspace=self.workspace,
                )
            )
        snapshots = self.retention.list_snapshots()
        self.assertEqual(len(snapshots), 1)
        self.assertEqual(snapshots[0]["repository"], "payments-service")

    def test_expiry_removes_worktree_but_keeps_branch(self):
        self.expire_workspace()

        self.assertEqual(self.retention.cleanup_expired(), 1)

        self.assertFalse(self.workspace.exists())
        self.assertEqual(
            git(self.git_workspace.repo, "branch", "--list", self.branch), self.branch
        )
        self.assertIsNone(self.store.get_retained_workspace("jira", "ABC-1"))

    def test_pinned_or_dirty_workspaces_are_not_removed(self):
        self.retention.set_pinned("ABC-1", True)
        self.expire_workspace()
        self.assertEqual(self.retention.cleanup_expired(), 0)
        self.assertTrue(self.workspace.exists())

        self.retention.set_pinned("ABC-1", False)
        (self.workspace / "pending.txt").write_text("keep me\n", encoding="utf-8")
        self.expire_workspace()
        self.assertEqual(self.retention.cleanup_expired(), 0)
        self.assertTrue((self.workspace / "pending.txt").exists())
        self.assertIsNotNone(self.store.get_retained_workspace("jira", "ABC-1"))

    def test_manual_delete_refuses_uncommitted_changes(self):
        (self.workspace / "pending.txt").write_text("keep me\n", encoding="utf-8")

        with self.assertRaisesRegex(
            WorkspaceRetentionError, "uncommitted changes"
        ) as failure:
            self.retention.delete_now("ABC-1")

        self.assertEqual(failure.exception.changed_files, ["pending.txt"])
        self.assertTrue((self.workspace / "pending.txt").exists())
        self.assertIsNotNone(self.store.get_retained_workspace("jira", "ABC-1"))

    def test_process_check_does_not_terminate_a_live_process(self):
        process = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"]
        )
        try:
            self.assertTrue(process_exists(process.pid))
            self.assertIsNone(process.poll())
        finally:
            process.terminate()
            process.wait(timeout=5)

        self.assertFalse(process_exists(process.pid))

    def test_active_terminal_prevents_cleanup(self):
        work_item = WorkItem(
            source="jira",
            external_id="ABC-1",
            type="task",
            state="ready",
            title="Keep workspace",
            description="Details",
            repository="checkout",
            base_branch="main",
            branch=self.branch,
            workspace=self.workspace,
        )
        item_id = self.store.save_work_item(work_item)
        run_id = self.store.start_workflow(item_id, "test")
        step_id = self.store.start_step(run_id, "implement", "agent")
        agent_run_id = self.store.record_agent_run(
            step_id,
            "codex_cli",
            "implementer",
            "Continue",
            "",
            None,
            0,
            "2026-01-01T00:00:00+00:00",
            "2026-01-01T00:00:01+00:00",
            str(uuid4()),
        )
        self.store.set_agent_session_pid(agent_run_id, os.getpid())
        self.expire_workspace()

        self.assertEqual(self.retention.cleanup_expired(), 0)
        self.assertTrue(self.workspace.exists())

    def test_workspace_retention_policy_defaults_and_validation(self):
        policy = WorkspaceRetentionPolicy.from_config({})
        self.assertEqual((policy.completed_days, policy.failed_days), (3, 7))
        with self.assertRaisesRegex(ValueError, "completed_days"):
            WorkspaceRetentionPolicy.from_config(
                {"workspace_retention": {"completed_days": 0}}
            )

    def test_open_session_resumes_latest_saved_codex_session_in_new_console(self):
        work_item = WorkItem(
            source="jira",
            external_id="ABC-1",
            type="task",
            state="ready",
            title="Keep workspace",
            description="Details",
            repository="checkout",
            base_branch="main",
            branch=self.branch,
            workspace=self.workspace,
        )
        item_id = self.store.save_work_item(work_item)
        run_id = self.store.start_workflow(item_id, "test")
        step_id = self.store.start_step(run_id, "implement", "agent")
        session_id = str(uuid4())
        agent_run_id = self.store.record_agent_run(
            step_id,
            "codex_cli",
            "implementer",
            "Continue",
            "",
            None,
            0,
            "2026-01-01T00:00:00+00:00",
            "2026-01-01T00:00:01+00:00",
            session_id,
        )
        self.retention.open_session("ABC-1", "codex_cli")

        command, cwd, _environment, process = self.terminal.calls[0]
        self.assertIn(session_id, command.arguments)
        self.assertEqual(cwd, self.workspace)
        self.assertEqual(
            self.store.latest_agent_sessions("jira", "ABC-1")[0]["active_pid"],
            process.pid,
        )
        self.assertEqual(
            self.store.active_agent_sessions(str(self.workspace.resolve()))[0][
                "agent_run_id"
            ],
            agent_run_id,
        )

    def test_open_session_attaches_ticket_scoped_jira_mcp_to_both_backends(self):
        work_item = WorkItem(
            source="jira",
            external_id="ABC-1",
            type="task",
            state="ready",
            title="Keep workspace",
            description="Details",
            repository="checkout",
            base_branch="main",
            branch=self.branch,
            workspace=self.workspace,
        )
        item_id = self.store.save_work_item(work_item)
        run_id = self.store.start_workflow(item_id, "test")
        step_id = self.store.start_step(run_id, "implement", "agent")
        for backend in ("claude_code", "codex_cli"):
            self.store.record_agent_run(
                step_id,
                backend,
                "implementer",
                "Continue",
                "",
                None,
                0,
                "2026-01-01T00:00:00+00:00",
                "2026-01-01T00:00:01+00:00",
                str(uuid4()),
            )

        jira = Mock(spec=JiraClient)
        jira.token = "stable-test-token"
        jira.base_url = "https://jira.invalid/"
        retention = JiraWorkspaceRetention(
            self.store,
            WorkspaceRetentionPolicy(),
            jira_client=jira,
            orchestrator_url="http://127.0.0.1:8123",
            terminal_launcher=_RecordingTerminalLauncher(),
            resume_backends=self.resume_backends,
            resume_environment_factory=self.resume_environment_factory,
            process_is_active=lambda _pid: False,
        )
        self.assertEqual(retention.connection_id, "https://jira.invalid")
        self.assertIsNone(self.store.get_retained_workspace("jira", "ABC-1"))
        self.assertIsNotNone(
            self.store.get_retained_workspace(
                "jira", "ABC-1", connection_id=retention.connection_id
            )
        )
        terminal = retention._terminal_launcher
        with tempfile.TemporaryDirectory() as codex_home:
            with patch.dict(
                os.environ,
                {"CODEX_HOME": codex_home, "JIRA_TOKEN": "do-not-pass"},
            ):
                retention.open_session("ABC-1", "claude_code")
                retention.open_session("ABC-1", "codex_cli")

            commands = [call[0].arguments for call in terminal.calls]
            claude_path = commands[0][commands[0].index("--mcp-config") + 1]
            claude_directory = Path(claude_path).parent
            self.addCleanup(shutil.rmtree, claude_directory, ignore_errors=True)
            claude_config = json.loads(Path(claude_path).read_text(encoding="utf-8"))
            claude_server = next(iter(claude_config["mcpServers"].values()))
            self.assertIn("ABC-1", claude_server["args"])
            self.assertIn(
                "http://127.0.0.1:8123/api/resume-mcp/jira-comment",
                claude_server["args"],
            )
            self.assertNotIn(
                "http://127.0.0.1:8123/api/resume-mcp/bug-follow-up",
                claude_server["args"],
            )
            self.assertNotIn("do-not-pass", json.dumps(claude_config))

            profile_name = commands[1][commands[1].index("--profile") + 1]
            profile = Path(codex_home) / f"{profile_name}.config.toml"
            codex_config = tomllib.loads(profile.read_text(encoding="utf-8"))
            codex_server = next(iter(codex_config["mcp_servers"].values()))
            self.assertIn("ABC-1", codex_server["args"])
            self.assertIn(
                "http://127.0.0.1:8123/api/resume-mcp/jira-comment",
                codex_server["args"],
            )
            self.assertNotIn(
                "http://127.0.0.1:8123/api/resume-mcp/bug-follow-up",
                codex_server["args"],
            )
            self.assertNotIn("do-not-pass", profile.read_text(encoding="utf-8"))
            self.assertNotIn("JIRA_TOKEN", terminal.calls[0][2])
            for call in terminal.calls:
                call[3].terminate()

    def test_only_completed_bug_reviewer_sessions_receive_followup_tool(self):
        work_item = WorkItem(
            source="jira",
            external_id="ABC-1",
            type="Bug",
            kind=WorkKind.BUG,
            state="ready",
            title="Original bug",
            description="Details",
            repository="checkout",
            base_branch="main",
            branch=self.branch,
            workspace=self.workspace,
        )
        item_id = self.store.save_work_item(work_item)
        run_id = self.store.start_workflow(item_id, "issue-review-with-custom-name")
        step_id = self.store.start_step(run_id, "review", "agent")
        self.store.record_agent_run(
            step_id,
            "codex_cli",
            "reviewer",
            "Review the fix",
            "",
            None,
            0,
            "2026-01-01T00:00:00+00:00",
            "2026-01-01T00:00:01+00:00",
            str(uuid4()),
        )
        self.store.finish_step(step_id, "SUCCESS", 0)
        self.store.finish_workflow(run_id, "SUCCESS")
        self.store.set_workflow_gate_status(run_id, "BUG_COMPLETED")

        jira = Mock(spec=JiraClient)
        jira.token = "stable-test-token"
        jira.base_url = "https://jira.invalid/"
        retention = JiraWorkspaceRetention(
            self.store,
            WorkspaceRetentionPolicy(),
            jira_client=jira,
            orchestrator_url="http://127.0.0.1:8123",
            terminal_launcher=_RecordingTerminalLauncher(),
            resume_backends=self.resume_backends,
            resume_environment_factory=self.resume_environment_factory,
            process_is_active=lambda _pid: False,
        )
        terminal = retention._terminal_launcher
        with tempfile.TemporaryDirectory() as codex_home:
            with patch.dict(os.environ, {"CODEX_HOME": codex_home}):
                retention.open_session("ABC-1", "codex_cli")

            command = terminal.calls[0][0].arguments
            profile_name = command[command.index("--profile") + 1]
            profile = Path(codex_home) / f"{profile_name}.config.toml"
            self.addCleanup(profile.unlink, missing_ok=True)
            text = profile.read_text(encoding="utf-8")
            server = next(iter(tomllib.loads(text)["mcp_servers"].values()))
            self.assertIn(
                "http://127.0.0.1:8123/api/resume-mcp/bug-follow-up",
                server["args"],
            )
            comment_capability = server["args"][
                server["args"].index("--capability") + 1
            ]
            followup_capability = server["args"][
                server["args"].index("--followup-capability") + 1
            ]
            self.assertNotEqual(comment_capability, followup_capability)
            terminal.calls[0][3].terminate()

    def test_continue_requires_a_saved_provider_session(self):
        with self.assertRaisesRegex(
            WorkspaceRetentionError, "No resumable Claude Code"
        ):
            self.retention.open_session("ABC-1", "claude_code")

    def test_resume_accepts_composed_backend_and_scoped_credential_environment(self):
        item = WorkItem(
            source="jira",
            external_id="ABC-1",
            type="task",
            state="ready",
            title="Keep workspace",
            description="Details",
            repository="checkout",
            base_branch="main",
            branch=self.branch,
            workspace=self.workspace,
        )
        item_id = self.store.save_work_item(item)
        run_id = self.store.start_workflow(item_id, "test")
        step_id = self.store.start_step(run_id, "implement", "agent")
        self.store.record_agent_run(
            step_id,
            "external_cli",
            "implementer",
            "Continue",
            "",
            None,
            0,
            "2026-01-01T00:00:00+00:00",
            "2026-01-01T00:00:01+00:00",
            "session-token-without-uuid",
        )
        environment_snapshot = {
            "EXTERNAL_API_KEY": "external-secret",
            "JIRA_TOKEN": "jira-secret",
            "ANTHROPIC_API_KEY": "anthropic-secret",
            "SAFE": "value",
        }
        terminal = _RecordingTerminalLauncher()
        retention = JiraWorkspaceRetention(
            self.store,
            WorkspaceRetentionPolicy(),
            terminal_launcher=terminal,
            resume_backends=ResumeBackendRegistry(
                {"external_cli": _ExternalResumeBackend()}
            ),
            resume_environment_factory=lambda backend: agent_environment(
                environment_snapshot,
                credential_names=(
                    ("EXTERNAL_API_KEY",) if backend == "external_cli" else ()
                ),
            ),
            process_is_active=lambda _pid: False,
        )

        retention_snapshot = retention.snapshot("ABC-1")
        self.assertEqual(
            retention_snapshot["sessions"]["external_cli"],
            {"available": True, "active": False, "display_name": "External CLI"},
        )
        unavailable_retention = JiraWorkspaceRetention(
            self.store,
            WorkspaceRetentionPolicy(),
            terminal_launcher=_RecordingTerminalLauncher(available=False),
            resume_backends=ResumeBackendRegistry(
                {"external_cli": _ExternalResumeBackend()}
            ),
            process_is_active=lambda _pid: False,
        )
        unavailable_snapshot = unavailable_retention.snapshot("ABC-1")
        self.assertFalse(unavailable_snapshot["sessions"]["external_cli"]["available"])

        retention.open_session("ABC-1", "external_cli")

        command, _cwd, environment, _process = terminal.calls[0]
        self.assertEqual(command.arguments[0], "resume")
        self.assertEqual(environment["EXTERNAL_API_KEY"], "external-secret")
        self.assertEqual(environment["SAFE"], "value")
        self.assertNotIn("JIRA_TOKEN", environment)
        self.assertNotIn("ANTHROPIC_API_KEY", environment)

    def test_resume_mcp_can_comment_only_on_its_bound_jira_ticket(self):
        jira = Mock(spec=JiraClient)
        jira.token = "stable-test-token"
        jira.base_url = "https://jira.invalid/"
        retention = JiraWorkspaceRetention(
            self.store,
            WorkspaceRetentionPolicy(),
            jira_client=jira,
        )
        capability = retention.create_jira_comment_capability("ABC-1")
        with patch(
            "app.integrations.trackers.jira.retention._COMMENT_CAPABILITY_TTL",
            timedelta(seconds=-1),
        ):
            expired_capability = retention.create_jira_comment_capability("ABC-1")
        with TestClient(
            create_app(None, store=self.store, workspace_retention=retention)
        ) as client:
            response = client.post(
                "/api/resume-mcp/jira-comment",
                headers={"Authorization": f"Bearer {capability}"},
                json={"body": "Comentario de prueba"},
            )
            unauthorized = client.post(
                "/api/resume-mcp/jira-comment",
                headers={"Authorization": "Bearer invalid"},
                json={"body": "Comentario no autorizado"},
            )
            expired = client.post(
                "/api/resume-mcp/jira-comment",
                headers={"Authorization": f"Bearer {expired_capability}"},
                json={"body": "Comentario caducado"},
            )
            arbitrary_issue = client.post(
                "/api/resume-mcp/jira-comment",
                headers={"Authorization": f"Bearer {capability}"},
                json={"body": "Comentario fuera de alcance", "issue_key": "ABC-2"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "PUBLISHED"})
        self.assertEqual(unauthorized.status_code, 401)
        self.assertEqual(expired.status_code, 401)
        self.assertEqual(arbitrary_issue.status_code, 422)
        jira.comment_on_issue.assert_called_once_with("ABC-1", "Comentario de prueba")

    def test_jira_comment_capability_survives_orchestrator_restart(self):
        original_jira = JiraClient("https://jira.invalid", "stable-token")
        original = JiraWorkspaceRetention(
            self.store,
            WorkspaceRetentionPolicy(),
            jira_client=original_jira,
        )
        capability = original.create_jira_comment_capability("ABC-1")

        restarted_jira = Mock(spec=JiraClient)
        restarted_jira.token = "stable-token"
        restarted_jira.base_url = "https://jira.invalid"
        restarted = JiraWorkspaceRetention(
            self.store,
            WorkspaceRetentionPolicy(),
            jira_client=restarted_jira,
        )
        restarted.publish_jira_comment(capability, "Hola")

        restarted_jira.comment_on_issue.assert_called_once_with("ABC-1", "Hola")

        different_jira = JiraWorkspaceRetention(
            self.store,
            WorkspaceRetentionPolicy(),
            jira_client=JiraClient("https://jira.invalid", "rotated-token"),
        )
        with self.assertRaisesRegex(WorkspaceRetentionError, "Invalid or expired"):
            different_jira.publish_jira_comment(capability, "Hola")

        another_endpoint = JiraWorkspaceRetention(
            self.store,
            WorkspaceRetentionPolicy(),
            jira_client=JiraClient("https://other-jira.invalid", "stable-token"),
        )
        with self.assertRaisesRegex(WorkspaceRetentionError, "Invalid or expired"):
            another_endpoint.publish_jira_comment(capability, "Hola")

    def test_dashboard_can_pin_unpin_and_delete_retained_workspace(self):
        work_item = WorkItem(
            source="jira",
            external_id="ABC-1",
            type="task",
            state="ready",
            title="Keep workspace",
            description="Details",
            repository="checkout",
            base_branch="main",
            branch=self.branch,
            workspace=self.workspace,
        )
        item_id = self.store.save_work_item(work_item)
        run_id = self.store.start_workflow(item_id, "test")
        self.store.finish_workflow(run_id, "SUCCESS")
        self.store.record_event(
            item_id,
            "regression_test_protected",
            {
                "path": "tests/test_regression.py",
                "sha256": "a" * 64,
                "verification": "RED",
            },
        )

        async def search():
            return []

        async def process(_issue):
            return None

        with TestClient(
            create_app(
                JiraPoller(60, search, process),
                store=self.store,
                workspace_retention=self.retention,
            )
        ) as client:
            retained = client.get("/api/workspaces").json()
            self.assertEqual([item["issue_key"] for item in retained], ["ABC-1"])
            detail = client.get("/api/runs/ABC-1").json()
            self.assertFalse(detail["workspace_retention"]["pinned"])
            self.assertEqual(
                client.post("/api/workspaces/ABC-1/pin").json()["status"], "PINNED"
            )
            self.assertTrue(
                client.get("/api/runs/ABC-1").json()["workspace_retention"]["pinned"]
            )
            self.assertEqual(
                client.post("/api/workspaces/ABC-1/unpin").json()["status"], "UNPINNED"
            )
            (self.workspace / "pending.txt").write_text(
                "discard only after confirmation\n", encoding="utf-8"
            )
            blocked_delete = client.post("/api/workspaces/ABC-1/delete")
            self.assertEqual(blocked_delete.status_code, 409)
            self.assertEqual(
                blocked_delete.json()["detail"],
                {
                    "code": "UNCOMMITTED_CHANGES",
                    "message": "Workspace has uncommitted changes",
                    "changed_files": ["pending.txt"],
                },
            )
            deleted = client.post("/api/workspaces/ABC-1/delete?discard_changes=true")
            self.assertEqual(deleted.status_code, 200)
            self.assertEqual(deleted.json()["status"], "DELETED")
            self.assertEqual(client.get("/api/workspaces").json(), [])

        self.assertFalse(self.workspace.exists())
        self.assertEqual(
            git(self.git_workspace.repo, "branch", "--list", self.branch),
            self.branch,
        )
        self.assertIsNone(self.store.get_retained_workspace("jira", "ABC-1"))
        self.assertEqual(self.store.protected_regression_tests("jira", "ABC-1"), [])


if __name__ == "__main__":
    unittest.main()
