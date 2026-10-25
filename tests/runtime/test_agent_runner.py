import asyncio
import contextlib
import json
import os
import tempfile
import threading
import unittest
from dataclasses import replace
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from app.domain import RunIdentity, WorkItem, WorkKind
from app.evidence.models import EvidenceBundle, EvidenceStatus, LogRecord
from app.repositories.git.auth import GitCredentials
from app.repositories.git.workspace import GitWorkspace
from app.run_registry import RunRegistry
from app.runner import (
    _prepare_cli_home_directories,
    _structured_error,
    execute_input,
    main,
)
from app.runtime.agent_runner import (
    AgentExecutionSpec,
    FollowupWorkspaceIdentity,
    LocalAgentRunner,
    LocalAgentRunnerRequest,
    LocalRunnerContext,
    LocalWorkspaceProvider,
    prepare_agent_execution,
    require_shared_database,
    run_persisted_execution,
)
from app.runtime.events import EVENT_MARKER, RunnerEvent
from app.runtime.process_runner import ProcessResult, RunCancelled
from app.runtime.redaction import RedactionRegistry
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
        event = RunnerEvent(
            execution_id=execution.execution_id,
            sequence=1,
            type="registry",
            payload={
                "operation": "update",
                "identity": {
                    "source": execution.work_item.source,
                    "connection_id": execution.work_item.connection_id,
                    "external_id": execution.work_item.external_id,
                },
                "phase": "RUNNING_AGENT",
                "fields": {"current_agent": "codex_cli"},
            },
        ).model_dump(mode="json")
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


class FailingAgentRunner:
    def __init__(self, *, report_failure=False):
        self.report_failure = report_failure

    def run(self, execution, local, *, registry=None, event_handler=None):
        if self.report_failure:
            event_handler(
                RunnerEvent(
                    execution_id=execution.execution_id,
                    sequence=1,
                    type="registry",
                    payload={
                        "operation": "event",
                        "identity": {
                            "source": execution.work_item.source,
                            "connection_id": execution.work_item.connection_id,
                            "external_id": execution.work_item.external_id,
                        },
                        "message": "Failed: CODEX_FAILED",
                    },
                ).model_dump(mode="json")
            )
        raise RuntimeError("runner exited before returning a result")


class _CapturingRunnerEvents:
    def __init__(self, execution_id):
        self.execution_id = execution_id
        self.sequence = 0
        self.events = []

    def emit(self, event_type, payload):
        self.sequence += 1
        event = RunnerEvent(
            execution_id=self.execution_id,
            sequence=self.sequence,
            type=event_type,
            payload=dict(payload),
        )
        self.events.append(event)
        return event

    def emit_history(self, payload):
        self.emit("execution_history", payload)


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


class RunnerErrorTest(unittest.TestCase):
    def test_structured_provider_error_keeps_sanitized_cause_details(self):
        cause = ValueError("Azure rejected credential secret-marker")
        cause.provider = "azure"
        cause.operation = "responses.create"
        cause.status_code = 429
        error = RuntimeError("Codex provider request failed")
        error.__cause__ = cause

        with patch(
            "app.runner.redact_output",
            side_effect=lambda value: value.replace("secret-marker", "[redacted]"),
        ):
            details = _structured_error(error)

        self.assertEqual(details["provider"], "azure")
        self.assertEqual(details["operation"], "responses.create")
        self.assertEqual(details["error_type"], "ValueError")
        self.assertEqual(details["http_status"], 429)
        self.assertIn("[redacted]", details["message"])
        self.assertNotIn("secret-marker", details["message"])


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
            start_commit_sha="a" * 40,
            expected_remote_head_sha=None,
            remote_head_observed=True,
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

    def test_historical_spec_without_runner_image_uses_global_fallback(self):
        execution, _local = self.input()
        payload = execution.model_dump(mode="json")
        payload.pop("runner_image")

        restored = AgentExecutionSpec.model_validate_json(json.dumps(payload))

        self.assertIsNone(restored.runner_image)

    def test_remote_execution_pins_repository_image_or_global_fallback(self):
        configuration = {
            **self.configuration,
            "agent_runner": {"backend": "docker", "image": "global-runner:v3"},
            "repositories": {
                "backend": {"runner_image": "backend-runner@sha256:" + "a" * 64},
                "worker": {"runner_image": "worker-runner:v2"},
            },
        }

        def prepare(repository):
            item = replace(self.item, repository=repository)
            return AgentExecutionSpec.from_task(
                item,
                self.plan,
                self.git,
                configuration,
                base_commit_sha="a" * 40,
                start_commit_sha="a" * 40,
                expected_remote_head_sha=None,
                remote_head_observed=True,
                execution_id="execution-" + repository,
                attempt=1,
            )

        self.assertEqual(
            prepare("backend").runner_image, "backend-runner@sha256:" + "a" * 64
        )
        self.assertEqual(prepare("worker").runner_image, "worker-runner:v2")
        self.assertEqual(prepare("unconfigured").runner_image, "global-runner:v3")

        default_configuration = {
            **self.configuration,
            "agent_runner": {"backend": "kubernetes"},
        }
        default_execution = AgentExecutionSpec.from_task(
            self.item,
            self.plan,
            self.git,
            default_configuration,
            base_commit_sha="a" * 40,
            start_commit_sha="a" * 40,
            expected_remote_head_sha=None,
            remote_head_observed=True,
            execution_id="execution-default-image",
            attempt=1,
        )
        restored = AgentExecutionSpec.model_validate_json(default_execution.model_dump_json())
        self.assertEqual(restored.runner_image, "frog-agent-runner:latest")

    def test_remote_execution_rejects_unsafe_runner_image_references(self):
        configuration = {
            **self.configuration,
            "agent_runner": {"backend": "docker"},
        }
        for image in (
            "", " has-space", "has\t-tab", "has\x01-control", "-option", None, 12
        ):
            with self.subTest(image=image):
                invalid_configuration = {
                    **configuration,
                    "repositories": {"backend": {"runner_image": image}},
                }
                with self.assertRaises(ValueError):
                    AgentExecutionSpec.from_task(
                        self.item,
                        self.plan,
                        self.git,
                        invalid_configuration,
                        base_commit_sha="a" * 40,
                        start_commit_sha="a" * 40,
                        expected_remote_head_sha=None,
                        remote_head_observed=True,
                        execution_id="execution-invalid-image",
                        attempt=1,
                    )

    def test_spec_validates_the_embedded_workflow_version(self):
        execution, _local = self.input()
        payload = execution.model_dump(mode="json")
        payload["workflow_version"] = "0" * 64

        with self.assertRaisesRegex(ValueError, "version does not match"):
            AgentExecutionSpec.model_validate_json(json.dumps(payload))

    def test_spec_rejects_a_start_commit_outside_the_observed_snapshot(self):
        execution, _local = self.input()
        payload = execution.model_dump(mode="json")
        payload["start_commit_sha"] = "f" * 40

        with self.assertRaisesRegex(ValueError, "remote branch snapshot"):
            AgentExecutionSpec.model_validate_json(json.dumps(payload))

    def test_spec_rejects_unsupported_v1_schema(self):
        execution, _local = self.input()
        payload = execution.model_dump(mode="json")
        payload["schema_version"] = 1
        payload.pop("start_commit_sha")
        payload.pop("expected_remote_head_sha")
        payload.pop("remote_head_observed")

        with self.assertRaisesRegex(ValueError, "Unsupported AgentExecutionSpec schema_version=1"):
            AgentExecutionSpec.model_validate_json(json.dumps(payload))

    def test_spec_requires_explicit_schema_version(self):
        execution, _local = self.input()
        payload = execution.model_dump(mode="json")
        payload.pop("schema_version")

        with self.assertRaisesRegex(ValueError, "Unsupported AgentExecutionSpec schema_version=None"):
            AgentExecutionSpec.model_validate_json(json.dumps(payload))

    def test_start_and_expected_remote_head_are_required_fields(self):
        execution, _local = self.input()
        for field in ("start_commit_sha", "expected_remote_head_sha"):
            with self.subTest(field=field):
                payload = execution.model_dump(mode="json")
                payload.pop(field)
                with self.assertRaisesRegex(ValueError, field):
                    AgentExecutionSpec.model_validate_json(json.dumps(payload))

    def test_remote_execution_pins_branch_head_before_launch(self):
        store = RunStore(self.root / "runs.db")
        self.addCleanup(store.close)
        configuration = {
            **self.configuration,
            "agent_runner": {"backend": "kubernetes"},
        }
        with (
            patch.object(self.git, "resolve_commit_sha", return_value="c" * 40),
            patch.object(self.git, "resolve_remote_branch_sha", return_value="e" * 40) as resolve_head,
        ):
            execution, _local = prepare_agent_execution(
                self.item,
                self.plan,
                self.git,
                configuration,
                config_path=self.root / "config.json",
                config_root=self.root,
                store=store,
            )

        resolve_head.assert_called_once_with("agent/ABC-1")
        self.assertEqual(execution.branch_name, "agent/ABC-1")
        self.assertEqual(execution.base_commit_sha, "c" * 40)
        self.assertEqual(execution.start_commit_sha, "e" * 40)
        self.assertEqual(execution.expected_remote_head_sha, "e" * 40)
        self.assertTrue(execution.remote_head_observed)

    def test_remote_execution_starts_from_base_when_branch_is_absent(self):
        store = RunStore(self.root / "runs.db")
        self.addCleanup(store.close)
        configuration = {
            **self.configuration,
            "agent_runner": {"backend": "docker"},
        }
        with (
            patch.object(self.git, "resolve_commit_sha", return_value="c" * 40),
            patch.object(self.git, "resolve_remote_branch_sha", return_value=None),
        ):
            execution, _local = prepare_agent_execution(
                self.item,
                self.plan,
                self.git,
                configuration,
                config_path=self.root / "config.json",
                config_root=self.root,
                store=store,
            )

        self.assertEqual(execution.start_commit_sha, "c" * 40)
        self.assertIsNone(execution.expected_remote_head_sha)
        self.assertTrue(execution.remote_head_observed)

    def test_local_execution_keeps_its_existing_workspace_selection(self):
        store = RunStore(self.root / "runs.db")
        self.addCleanup(store.close)
        with (
            patch.object(self.git, "resolve_commit_sha", return_value="c" * 40),
            patch.object(self.git, "resolve_remote_branch_sha") as resolve_head,
        ):
            execution, _local = prepare_agent_execution(
                self.item,
                self.plan,
                self.git,
                self.configuration,
                config_path=self.root / "config.json",
                config_root=self.root,
                store=store,
            )

        resolve_head.assert_not_called()
        self.assertEqual(execution.start_commit_sha, "c" * 40)
        self.assertIsNone(execution.expected_remote_head_sha)
        self.assertFalse(execution.remote_head_observed)
        self.assertIsNone(execution.branch_name)

    def test_followup_execution_does_not_resolve_or_replace_retained_git_state(self):
        store = RunStore(self.root / "runs.db")
        self.addCleanup(store.close)
        configuration = {
            **self.configuration,
            "agent_runner": {"backend": "kubernetes"},
        }
        followup = FollowupWorkspaceIdentity(
            repository="backend", base_branch="main", branch="agent/ABC-1"
        )
        with (
            patch.object(self.git, "resolve_commit_sha", return_value="c" * 40),
            patch.object(self.git, "resolve_remote_branch_sha") as resolve_head,
        ):
            execution, _local = prepare_agent_execution(
                self.item,
                self.plan,
                self.git,
                configuration,
                config_path=self.root / "config.json",
                config_root=self.root,
                store=store,
                followup_workspace=followup,
            )

        resolve_head.assert_not_called()
        self.assertEqual(execution.start_commit_sha, "c" * 40)
        self.assertIsNone(execution.expected_remote_head_sha)
        self.assertFalse(execution.remote_head_observed)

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
        self.configuration["agent_runner"] = {"backend": "docker"}
        self.configuration["repositories"]["backend"]["runner_image"] = "backend-runner:v4"
        execution, local = self.input()
        store = RunStore(self.root / "runs.db")
        self.addCleanup(store.close)

        class PersistedSpecRunner(SuccessfulAgentRunner):
            runtime_backend = "docker"

            def run(inner_self, received_execution, received_local, *, registry=None):
                row = store.get_task_execution(received_execution.execution_id)
                inner_self.persisted_image = row["spec"]["runner_image"]
                return super(PersistedSpecRunner, inner_self).run(
                    received_execution, received_local, registry=registry
                )

        runner = PersistedSpecRunner()

        self.assertTrue(run_persisted_execution(runner, execution, local, store))

        persisted = store.get_task_execution(execution.execution_id)
        self.assertEqual(persisted["status"], "SUCCESS")
        self.assertEqual(persisted["spec"]["base_commit_sha"], "a" * 40)
        self.assertEqual(persisted["spec"]["start_commit_sha"], "a" * 40)
        self.assertIsNone(persisted["spec"]["expected_remote_head_sha"])
        self.assertEqual(persisted["spec"]["runner_image"], "backend-runner:v4")
        self.assertEqual(runner.persisted_image, "backend-runner:v4")
        self.assertNotIn(str(self.root), json.dumps(persisted["spec"]))
        self.assertEqual(runner.received, (execution, local))
        self.assertNotIn("work_item_db_id", persisted["spec"])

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

    def test_runner_exception_publishes_control_plane_fallback_failure(self):
        execution, local = self.input()
        store = RunStore(self.root / "runs.db")
        self.addCleanup(store.close)
        reports = []

        with self.assertRaisesRegex(RuntimeError, "runner exited"):
            run_persisted_execution(
                FailingAgentRunner(),
                execution,
                local,
                store,
                failure_reporter=reports.append,
            )

        self.assertEqual(len(reports), 1)
        self.assertIn("runner exited", reports[0])
        self.assertEqual(
            store.get_task_execution(execution.execution_id)["status"], "FAILED"
        )

    def test_control_plane_fallback_does_not_duplicate_reported_worker_failure(self):
        execution, local = self.input()
        store = RunStore(self.root / "runs.db")
        self.addCleanup(store.close)
        reports = []

        with self.assertRaisesRegex(RuntimeError, "runner exited"):
            run_persisted_execution(
                FailingAgentRunner(report_failure=True),
                execution,
                local,
                store,
                failure_reporter=reports.append,
            )

        self.assertEqual(reports, [])

    def test_local_worker_keeps_workflow_writes_private_until_history_import(self):
        execution, local = self.input()
        config_path = self.root / "config.json"
        host_database = self.root / "control-plane.db"
        config_path.write_text(
            json.dumps(
                {
                    "database_path": str(host_database),
                    "repositories": {"backend": {"url": self.git.url}},
                    "agents": {},
                }
            ),
            encoding="utf-8",
        )
        local = local.model_copy(
            update={"config_path": config_path, "credential_source": "none"}
        )
        control = RunStore(host_database)
        self.addCleanup(control.close)
        host_item_id = control.save_work_item(self.item)
        identity = RunIdentity("jira", "jira-example", "ABC-1")
        control.create_task_execution(
            execution.execution_id,
            identity,
            execution.attempt,
            execution.base_commit_sha,
            execution.model_dump(mode="json"),
            work_item_db_id=host_item_id,
        )
        control.update_task_execution(execution.execution_id, "RUNNING")
        control.update_task_execution_runtime(execution.execution_id, "local")
        emitter = _CapturingRunnerEvents(execution.execution_id)
        worker_database = {}

        def fake_run(_execution, _local, _registry, store, _control_store, _git, item, _plan, _config):
            worker_database["path"] = str(store._engine.url.database)
            item_id = store.save_work_item(item)
            run_id = store.start_workflow(
                item_id, "portable-workflow", execution_id=execution.execution_id
            )
            step_id = store.start_step(run_id, "implement", "agent")
            store.finish_step(step_id, "SUCCESS", 0, "done")
            store.finish_workflow(run_id, "SUCCESS")
            return True

        with patch("app.runner._run_jira", side_effect=fake_run):
            self.assertTrue(
                execute_input(
                    execution,
                    local,
                    emitter,
                    self.root / "cancel",
                )
            )

        self.assertNotEqual(worker_database["path"], str(host_database))
        self.assertEqual(control.list_runs(), [])
        history = next(event for event in emitter.events if event.type == "execution_history")
        self.assertTrue(control.apply_runner_event(history.model_dump(mode="json")))
        self.assertEqual(control.list_runs()[0]["status"], "SUCCESS")

    def test_retention_failure_preserves_cancelled_or_timed_out_outcome(self):
        execution, local = self.input()
        config_path = self.root / "config.json"
        config_path.write_text(
            json.dumps(
                {
                    "database_path": str(self.root / "control.db"),
                    "repositories": {"backend": {"url": self.git.url}},
                }
            ),
            encoding="utf-8",
        )
        local = local.model_copy(
            update={"config_path": config_path, "credential_source": "none"}
        )
        retention_secret = "q10-retention-secret"

        class Timer:
            def __init__(self, callback):
                self.callback = callback

            def start(self):
                return None

            def cancel(self):
                return None

        def run_case(timed_out, expected_status):
            timers = []
            emitter = _CapturingRunnerEvents(execution.execution_id)
            retention = unittest.mock.Mock()
            retention.retain.side_effect = RuntimeError(
                f"retention backend exposed {retention_secret}"
            )

            def make_timer(_seconds, callback):
                timer = Timer(callback)
                timers.append(timer)
                return timer

            def cancel_workflow(*_args):
                if timed_out:
                    timers[-1].callback()
                raise RunCancelled()

            with (
                patch.dict(os.environ, {"Q10_TEST_TOKEN": retention_secret}),
                patch("app.runtime.redaction.redactions", RedactionRegistry()),
                patch("app.runner.threading.Timer", side_effect=make_timer),
                patch("app.runner._run_jira", side_effect=cancel_workflow),
                patch(
                    "app.integrations.trackers.jira.orchestrator._jira_workspace_retention",
                    return_value=retention,
                ),
                patch("app.runner.JiraClient.from_environment", return_value=object()),
                self.assertLogs("app.runner", level="WARNING") as captured,
            ):
                succeeded = execute_input(
                    execution,
                    local,
                    emitter,
                    self.root / "cancel",
                    execution_timeout_seconds=30,
                )

            self.assertFalse(succeeded)
            self.assertEqual(retention.retain.call_args.args, ("ABC-1", "failed"))
            self.assertTrue(captured.records)
            warning = "\n".join(record.getMessage() for record in captured.records)
            self.assertIn("[redacted]", warning)
            self.assertNotIn(retention_secret, warning)
            finished = [
                event.payload
                for event in emitter.events
                if event.type == "registry" and event.payload.get("operation") == "finish"
            ]
            self.assertEqual(finished[-1]["status"], expected_status)
            errors = [event for event in emitter.events if event.type == "runner_error"]
            self.assertEqual(len(errors), int(timed_out))
            if timed_out:
                self.assertEqual(errors[0].payload["phase"], "execution_timeout")

        run_case(False, "CANCELLED")
        run_case(True, "FAILED")

    def test_main_emits_redacted_structured_runner_error_and_exit_two(self):
        execution, local = self.input()
        request = LocalAgentRunnerRequest(execution=execution, local=local)
        secret = "q10-main-error-secret"
        stdout = StringIO()
        stderr = StringIO()

        with (
            patch.dict(
                os.environ,
                {
                    "Q10_RUNNER_INPUT": request.model_dump_json(),
                    "Q10_TEST_TOKEN": secret,
                },
            ),
            patch("app.runtime.redaction.redactions", RedactionRegistry()),
            patch("app.runner.execute_input", side_effect=RuntimeError(f"failed with {secret}")),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            result = main(
                [
                    "--event-token",
                    "q10-token",
                    "--cancel-file",
                    str(self.root / "cancel"),
                    "--input-environment",
                    "Q10_RUNNER_INPUT",
                ]
            )

        self.assertEqual(result, 2)
        self.assertNotIn(secret, stdout.getvalue())
        self.assertNotIn(secret, stderr.getvalue())
        self.assertIn("[redacted]", stdout.getvalue())
        self.assertIn("[redacted]", stderr.getvalue())
        framed = [
            line.split(EVENT_MARKER + "q10-token:", 1)[1]
            for line in stdout.getvalue().split("\n")
            if EVENT_MARKER + "q10-token:" in line
        ]
        events = [RunnerEvent.model_validate_json(line) for line in framed]
        errors = [event for event in events if event.type == "runner_error"]
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].payload["phase"], "workflow")
        self.assertEqual(errors[0].payload["error_type"], "RuntimeError")
        self.assertIn("[redacted]", errors[0].payload["message"])
        self.assertFalse(any("checkpoint" in event.type for event in events))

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
