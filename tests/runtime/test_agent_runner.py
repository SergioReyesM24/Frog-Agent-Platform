import asyncio
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from app.runner import _prepare_cli_home_directories
from app.domain import RunIdentity, WorkItem, WorkKind
from app.evidence.models import EvidenceBundle, EvidenceStatus, LogRecord
from app.repositories.git.auth import GitCredentials
from app.repositories.git.workspace import GitWorkspace
from app.run_registry import RunRegistry
from app.runtime.agent_runner import (
    AgentExecutionSpec,
    LocalAgentRunner,
    LocalAgentRunnerRequest,
    LocalRunnerContext,
    LocalWorkspaceProvider,
    run_persisted_execution,
    require_shared_database,
)
from app.runtime.process_runner import ProcessResult
from app.storage.persistence import RunStore
from app.workflows.models import AgentStep, Workflow
from app.workflows.router import WorkflowRoute
from app.workflows.tasks import TaskExecutionPlan


class FakeProcessRunner:
    async def run(self, request):
        request_data = LocalAgentRunnerRequest.model_validate_json(request.stdin)
        execution = request_data.execution
        self.execution = (execution, request_data.local)
        token_index = request.args.index("--event-token") + 1
        token = request.args[token_index]
        event = {
            "operation": "update",
            "identity": {
                "source": execution.work_item.source,
                "connection_id": execution.work_item.connection_id,
                "external_id": execution.work_item.external_id,
            },
            "phase": "RUNNING_AGENT",
            "fields": {"current_agent": "codex_cli"},
        }
        request.on_output(
            "stdout",
            "\x1eFROG_AGENT_RUNNER:" + token + ":" + json.dumps(event) + "\n",
        )
        return ProcessResult(0, "", "", 0.01)


class FakeCancelableProcessRunner:
    def __init__(self):
        self.cancel_file_seen = False

    async def run(self, request):
        cancel_file = Path(request.args[request.args.index("--cancel-file") + 1])
        for _ in range(20):
            if cancel_file.is_file():
                self.cancel_file_seen = True
                return ProcessResult(1, "", "", 0.01)
            await asyncio.sleep(0.01)
        return ProcessResult(0, "", "", 0.2)


class SuccessfulAgentRunner:
    def run(self, execution, local, *, registry=None):
        self.received = execution, local
        return True


class AgentRunnerHomeTest(unittest.TestCase):
    def test_prepare_cli_homes_after_ephemeral_home_mount(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / "runner"
            codex_home = home / ".codex"
            with (
                patch.dict(os.environ, {"CODEX_HOME": str(codex_home)}),
                patch("app.runner.Path.home", return_value=home),
            ):
                _prepare_cli_home_directories()

            self.assertTrue(codex_home.is_dir())
            self.assertTrue((home / ".claude").is_dir())


class AgentExecutionSpecTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.item = WorkItem(
            source="jira",
            connection_id="jira-example",
            external_id="ABC-1",
            type="Bug",
            state="ready",
            title="Fix the regression",
            description="Reproduce the crash",
            repository="backend",
            branch="agent/ABC-1",
            workspace=self.root / "worktrees" / "ABC-1",
            kind=WorkKind.BUG,
            comments=("A comment",),
            evidence=EvidenceBundle(
                status=EvidenceStatus.EVIDENCE_FOUND,
                source="logs",
                identifiers={"trace_id": ["trace-1"]},
                records=[LogRecord(trace_id="trace-1", message="failed")],
            ),
        )
        self.workflow = Workflow(
            name="bug-investigation",
            steps=[AgentStep(id="investigate", type="agent", agent="investigator")],
        )
        self.plan = TaskExecutionPlan(
            workflow_route=WorkflowRoute(self.root / "bug.yaml", "main"),
            workflow=self.workflow,
            test_command=("python", "-m", "pytest"),
        )
        self.git = GitWorkspace(
            self.root / "repo",
            "main",
            self.root / "worktrees",
            "https://example.test/team/backend.git",
            GitCredentials("git-user", "git-secret"),
        )
        self.configuration = {
            "repositories": {"backend": {"credentials": {"username_env": "GIT_USER"}}}
        }

    def input(self):
        execution = AgentExecutionSpec.from_task(
            self.item,
            self.plan,
            self.git,
            self.configuration,
            base_commit_sha="a" * 40,
            execution_id="execution-1",
            attempt=1,
        )
        local = LocalRunnerContext.from_task(
            self.git,
            self.item.repository,
            self.configuration,
            self.item.source,
            self.root / "config.json",
            self.root,
        )
        return execution, local

    def test_full_task_input_round_trips_as_json_without_credentials(self):
        execution, local = self.input()
        encoded = execution.model_dump_json()
        restored = AgentExecutionSpec.model_validate_json(encoded)

        work_item = restored.work_item.to_work_item(
            self.root / "worker" / "ABC-1",
            repository=restored.repository,
            base_branch=restored.base_branch,
            branch=restored.branch_name or "agent/ABC-1",
        )
        self.assertEqual(work_item.comments, ("A comment",))
        self.assertEqual(
            work_item.evidence.records[0].trace_id,
            "trace-1",
        )
        self.assertEqual(restored.to_task_plan().workflow, self.workflow)
        self.assertEqual(local.credential_source, "repository_config")
        self.assertNotIn("git-secret", encoded)
        self.assertNotIn("git-user", encoded)
        self.assertNotIn(str(self.root), encoded)
        self.assertEqual(restored.base_commit_sha, "a" * 40)
        self.assertEqual(restored.execution_id, "execution-1")

    def test_spec_validates_the_embedded_workflow_version(self):
        execution, _local = self.input()
        payload = execution.model_dump(mode="json")
        payload["workflow_version"] = "0" * 64

        with self.assertRaisesRegex(ValueError, "version does not match"):
            AgentExecutionSpec.model_validate_json(json.dumps(payload))

    def test_local_repository_source_stays_in_local_context(self):
        self.git.url = str(self.root / "remote.git")

        execution, local = self.input()

        self.assertIsNone(execution.repository_url)
        self.assertNotIn(str(self.root), execution.model_dump_json())
        self.assertEqual(local.repository_source, str(self.root / "remote.git"))

    def test_relative_repository_source_stays_in_local_context(self):
        self.git.url = "../mirrors/backend.git"

        execution, local = self.input()

        self.assertIsNone(execution.repository_url)
        self.assertNotIn("../mirrors/backend.git", execution.model_dump_json())
        self.assertEqual(local.repository_source, "../mirrors/backend.git")

    def test_serialized_spec_rejects_relative_repository_url(self):
        execution, _local = self.input()
        payload = execution.model_dump(mode="json")
        payload["repository_url"] = "../mirrors/backend.git"

        with self.assertRaisesRegex(ValueError, "portable Git remote"):
            AgentExecutionSpec.model_validate_json(json.dumps(payload))

    def test_local_workspace_provider_owns_retained_workspace_selection(self):
        from unittest.mock import Mock

        execution, _local = self.input()
        retention = Mock()
        retention.bind_registered_workspace.return_value = (
            self.git,
            "agent/ABC-1",
        )

        git, branch = LocalWorkspaceProvider().acquire(
            self.git,
            retention,
            self.item,
            execution,
        )

        self.assertIs(git, self.git)
        self.assertEqual(branch, "agent/ABC-1")
        retention.bind_registered_workspace.assert_called_once_with(
            self.git,
            "ABC-1",
            None,
            require_existing=False,
        )

    def test_portable_contract_is_persisted_before_runner_completion(self):
        execution, local = self.input()
        store = RunStore(self.root / "runs.db")
        self.addCleanup(store.close)
        runner = SuccessfulAgentRunner()

        self.assertTrue(run_persisted_execution(runner, execution, local, store))

        persisted = store.get_task_execution(execution.execution_id)
        self.assertEqual(persisted["status"], "SUCCESS")
        self.assertEqual(persisted["spec"]["base_commit_sha"], "a" * 40)
        self.assertNotIn(str(self.root), json.dumps(persisted["spec"]))
        self.assertEqual(runner.received, (execution, local))

    def test_attempt_collision_is_retried_with_next_durable_attempt(self):
        execution, local = self.input()
        store = RunStore(self.root / "runs.db")
        self.addCleanup(store.close)
        identity = RunIdentity("jira", "jira-example", "ABC-1")
        store.create_task_execution(
            "previous-execution",
            identity,
            1,
            "b" * 40,
            {"execution_id": "previous-execution", "attempt": 1},
        )
        runner = SuccessfulAgentRunner()

        self.assertTrue(run_persisted_execution(runner, execution, local, store))

        self.assertEqual(runner.received[0].attempt, 2)
        persisted = store.get_task_execution(execution.execution_id)
        self.assertEqual(persisted["attempt"], 2)
        self.assertEqual(persisted["spec"]["attempt"], 2)

    def test_local_runner_relays_child_status_to_server_registry(self):
        execution, local = self.input()
        registry = RunRegistry()
        identity = RunIdentity("jira", "jira-example", "ABC-1")
        registry.start(identity)
        process_runner = FakeProcessRunner()

        result = LocalAgentRunner(process_runner).run(
            execution, local, registry=registry
        )

        self.assertTrue(result)
        self.assertEqual(process_runner.execution, (execution, local))
        self.assertEqual(registry.get(identity)["phase"], "RUNNING_AGENT")
        self.assertEqual(registry.get(identity)["current_agent"], "codex_cli")

    def test_local_runner_relays_server_shutdown_as_worker_cancellation(self):
        shutdown_event = threading.Event()
        shutdown_event.set()
        process_runner = FakeCancelableProcessRunner()
        execution, local = self.input()

        result = LocalAgentRunner(
            process_runner, shutdown_event=shutdown_event
        ).run(execution, local)

        self.assertFalse(result)
        self.assertTrue(process_runner.cancel_file_seen)

    def test_rejects_in_memory_database_url_for_worker_execution(self):
        configuration = {
            **self.configuration,
            "database_url": "sqlite:///:memory:",
        }

        with self.assertRaisesRegex(ValueError, "SQLite in-memory"):
            require_shared_database(configuration)


if __name__ == "__main__":
    unittest.main()
