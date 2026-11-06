import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.domain import WorkItem, WorkKind
from app.repositories.git.workspace import GitWorkspace
from app.run_registry import RunIdentity, RunRegistry
from app.runtime.agent_runner import (
    AgentExecutionSpec,
    DockerAgentRunnerRequest,
    LocalRunnerContext,
    WorkItemInput,
    _workflow_version,
)
from app.runtime.docker_runner import DockerAgentRunner, DockerRunnerSettings
from app.runtime.events import RunnerEvent
from app.runtime.process_runner import ProcessResult, RunCancelled
from app.runtime.task_runtime import ObservationPaused
from app.storage.persistence import RunStore
from app.workflows.models import AgentStep, Workflow


class _RecordingDockerRunner:
    def __init__(self, *, result=None, error=None):
        self.requests = []
        self.result = result or ProcessResult(0, "", "", 0.01)
        self.error = error

    async def run(self, request):
        self.requests.append(request)
        command = request.args[0]
        if command == "create":
            from app.runtime.input import token_digest
            execution_id = next(arg.split("=", 1)[1] for arg in request.args if arg.startswith("--execution-id="))
            payload = self.input_store.runtime_input_for_token(execution_id, token_digest(request.env["FROG_RUNTIME_TOKEN"]))
            self.request_data = DockerAgentRunnerRequest.model_validate_json(json.dumps(payload))
            self.token = next(arg.split("=", 1)[1] for arg in request.args if arg.startswith("--event-token="))
            self.state = "created"
            return ProcessResult(0, "a" * 64, "", 0.01)
        if command == "inspect":
            if not hasattr(self, "state"):
                return ProcessResult(1, "", "No such container", 0.01)
            return ProcessResult(0, json.dumps([{"Id": "a" * 64, "Created": "2026-10-17T00:00:00Z",
                "State": {"Status": self.state, "Running": self.state == "running", "ExitCode": self.result.exit_code},
                "Config": {"Labels": {"frog-agent.execution": self.request_data.execution.execution_id,
                                       "frog-agent.attempt": "1", "frog-agent.event-token": self.token}}}]), "", 0.01)
        if command == "start":
            self.state = "running"
            return ProcessResult(0, "a" * 64, "", 0.01)
        if command == "logs":
            self.state = "exited"
            if self.error is not None:
                raise self.error
            item = self.request_data.execution.work_item
            update = RunnerEvent(
                execution_id=self.request_data.execution.execution_id, sequence=1, type="registry",
                payload={"operation": "update", "identity": {"source": item.source,
                         "connection_id": item.connection_id, "external_id": item.external_id},
                         "phase": "RUNNING_AGENT", "fields": {"current_agent": "synthetic",
                         "workspace": "/workspace/worktrees/TASK-1"}},
            )
            request.on_output("stdout", "\x1eFROG_AGENT_RUNNER:" + self.token + ":" + update.model_dump_json() + "\n")
            return self.result
        return ProcessResult(0, "", "", 0.01)


class DockerAgentRunnerTest(unittest.TestCase):
    def test_package_credentials_are_automatically_forwarded_as_references(self):
        from app.runtime.task_input import RemoteTaskInput, RemoteTaskSettings

        self.configuration["python_package_indexes"] = [
            {
                "url": "https://packages.example.test/simple",
                "username_env": "ARTIFACTORY_USERNAME",
                "password_env": "ARTIFACTORY_PASSWORD",
            }
        ]
        self.environment.update(
            ARTIFACTORY_USERNAME="package-user", ARTIFACTORY_PASSWORD="package-secret"
        )
        builder = RemoteTaskInput(
            self.configuration, RemoteTaskSettings(), self.environment
        )
        request = builder.prepare(self.execution, self.local)
        self.assertIn("ARTIFACTORY_PASSWORD", request.docker.credential_environment)
        self.assertNotIn("package-secret", request.model_dump_json())
        del self.environment["ARTIFACTORY_PASSWORD"]
        with self.assertRaisesRegex(ValueError, "ARTIFACTORY_PASSWORD"):
            builder.prepare(self.execution, self.local)

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.data = self.root / "data"
        self.data.mkdir()
        self.database = self.data / "orchestrator.db"
        store = RunStore(self.database)
        store.close()
        self.secret = "linear-test-secret-should-not-cross-input"
        self.environment = {"LINEAR_TEST_TOKEN": self.secret}
        self.repository_url = "https://example.invalid/group/repository.git"
        self.configuration = {
            "database_path": str(self.database),
            "workspace_root": str(self.root / "private-host-workspaces"),
            "routing": {"default": str(self.root / "private-host-workflow.yaml")},
            "repositories": {
                "backend": {
                    "url": self.repository_url,
                    "path": str(self.root / "private-host-repository"),
                    "credentials": None,
                    "test_command": ["python", "-m", "pytest"],
                }
            },
            "agents": {"implementer": {"backend": "synthetic"}},
            "cli_backends": {
                "synthetic": {
                    "argv": ["python", "-c", "print('Commit summary: tested')"],
                    "credential_environment": [],
                }
            },
            "linear": {
                "connection_id": "linear-test",
                "token_env": "LINEAR_TEST_TOKEN",
                "endpoint": "https://linear.invalid/graphql",
                "auth_scheme": "api_key",
                "repositories": [{"local_path": str(self.root)}],
            },
            "repository_runtime": {"mode": "docker", "image": "user-test-image"},
        }
        workflow = Workflow(
            name="docker-portability",
            steps=[AgentStep(id="implement", type="agent", agent="implementer")],
        )
        item = WorkItem(
            source="linear",
            connection_id="linear-test",
            external_id="TASK-1",
            type="Task",
            state="started",
            title="Write a marker",
            description="Create a portable workspace",
            repository="backend",
            branch="agent/TASK-1",
            workspace=self.root / "private-host-workspaces" / "TASK-1",
            kind=WorkKind.CHANGE,
            source_metadata={"linear": {"issue_id": "linear-uuid"}},
        )
        self.execution = AgentExecutionSpec(
            schema_version=2,
            execution_id="execution-docker-test",
            attempt=1,
            repository="backend",
            repository_url=self.repository_url,
            base_branch="main",
            base_commit_sha="a" * 40,
            start_commit_sha="a" * 40,
            expected_remote_head_sha=None,
            remote_head_observed=True,
            work_item=WorkItemInput.from_work_item(item),
            workflow_id=workflow.name,
            workflow_version=_workflow_version(workflow),
            workflow=workflow,
            test_command=["python", "-c", "pass"],
            agent_provider={"implementer": "synthetic"},
        )
        git = GitWorkspace(
            self.root / "private-host-repository",
            "main",
            self.root / "private-host-workspaces",
            self.repository_url,
        )
        self.local = LocalRunnerContext.from_task(
            git,
            "backend",
            self.configuration,
            "linear",
            self.root / "private-host-config.json",
            self.root,
        )

        self.input_store = RunStore(self.database)
        self.addCleanup(self.input_store.close)
        self.input_store.create_task_execution(self.execution.execution_id,
            RunIdentity("linear", "linear-test", "TASK-1"), 1, self.execution.base_commit_sha,
            self.execution.model_dump(mode="json"))

    def _runner(self, process_runner, input_store=None):
        process_runner.input_store = input_store or self.input_store
        return DockerAgentRunner(
            self.configuration,
            self.root,
            settings=DockerRunnerSettings(
                image="frog-agent-runner:test",
                environment=[],
                ticket_environment=[],
            ),
            process_runner=process_runner,
            environment=self.environment,
            input_store=process_runner.input_store,
        )

    def test_sends_filtered_context_and_imports_only_credential_references(self):
        process_runner = _RecordingDockerRunner()
        cleanup_runner = _RecordingDockerRunner(
            result=ProcessResult(1, "", "not found", 0.01)
        )
        registry = RunRegistry()
        identity = RunIdentity("linear", "linear-test", "TASK-1")
        registry.start(identity)
        runner = self._runner(process_runner)

        with (
            patch("app.runtime.docker_runner.ProcessRunner", return_value=cleanup_runner),
            patch(
                "app.runtime.docker_runner.secrets.token_urlsafe",
                return_value="-event-token",
            ),
        ):
            self.assertTrue(runner.run(self.execution, self.local, registry=registry))

        request = next(request for request in process_runner.requests if request.args[0] == "create")
        self.assertIn("frog-agent-runner:test", request.args)
        self.assertEqual(request.args[request.args.index("--cpus") + 1], "2.0")
        self.assertEqual(request.args[request.args.index("--memory") + 1], "4g")
        self.assertEqual(request.args[request.args.index("--pids-limit") + 1], "256")
        self.assertEqual(runner.runtime_backend, "docker")
        self.assertEqual(runner.runtime_id, "a" * 64)
        docker_request = process_runner.request_data
        encoded_input = process_runner.request_data.model_dump_json()
        self.assertNotIn("FROG_AGENT_RUNNER_INPUT", request.env)
        self.assertNotIn(str(self.root), encoded_input)
        self.assertNotIn(self.secret, encoded_input)
        self.assertNotIn(self.secret, " ".join(request.args))
        self.assertIn("--event-token=-event-token", request.args)
        self.assertEqual(docker_request.docker.credential_environment, [])
        self.assertNotIn("linear", docker_request.docker.configuration)
        self.assertNotIn("jira", docker_request.docker.configuration)
        self.assertEqual(
            docker_request.docker.configuration["database_path"],
            "/tmp/orchestrator.db",
        )
        self.assertEqual(
            docker_request.docker.configuration["repository_runtime"], {"mode": "local"}
        )
        self.assertEqual(
            set(docker_request.docker.configuration["repositories"]["backend"]),
            {"credentials", "test_command"},
        )
        self.assertIsNone(registry.get(identity)["workspace"])
        self.assertEqual(process_runner.requests[-1].args, ["rm", "a" * 64])
        self.assertNotIn("--mount", request.args)
        self.assertNotIn(str(self.data), request.args)
        self.assertEqual(request.args[request.args.index("--env") + 1], "PYTHONDONTWRITEBYTECODE=1")
        self.assertNotIn("LINEAR_TEST_TOKEN", request.args)
        self.assertIn("--read-only", request.args)
        self.assertEqual(request.args.count("--tmpfs"), 3)
        self.assertIn(
            "/workspace:rw,nosuid,nodev,exec,size=8g,uid=10001,gid=10001",
            request.args,
        )
        self.assertIn("host.docker.internal:host-gateway", request.args)
        self.assertNotIn("--volume", request.args)

    def test_pinned_image_and_resource_limits_are_used_for_docker_create(self):
        process_runner = _RecordingDockerRunner()
        execution = self.execution.model_copy(update={"runner_image": "repo-runner:v4"})
        store = RunStore(self.root / "pinned-image.db")
        self.addCleanup(store.close)
        store.create_task_execution(
            execution.execution_id,
            RunIdentity("linear", "linear-test", "TASK-1"),
            execution.attempt,
            execution.base_commit_sha,
            execution.model_dump(mode="json"),
        )
        process_runner.input_store = store
        runner = DockerAgentRunner(
            self.configuration,
            self.root,
            settings=DockerRunnerSettings(
                image="global-runner:latest", cpus=1.5, memory="6g", pids_limit=192
            ),
            process_runner=process_runner,
            environment=self.environment,
            input_store=store,
        )

        runner.launch(execution, self.local)

        create_request = next(
            request for request in process_runner.requests if request.args[0] == "create"
        )
        create_args = create_request.args
        self.assertIn("repo-runner:v4", create_args)
        self.assertNotIn("global-runner:latest", create_args)
        self.assertEqual(process_runner.request_data.execution.runner_image, "repo-runner:v4")
        self.assertEqual(create_args[create_args.index("--cpus") + 1], "1.5")
        self.assertEqual(create_args[create_args.index("--memory") + 1], "6g")
        self.assertEqual(create_args[create_args.index("--pids-limit") + 1], "192")

    def test_checkpoint_environment_does_not_displace_docker_create_for_image_named_create(self):
        secret = "azure-key-for-checkpoint-test"
        configuration = {
            **self.configuration,
            "codex_cli": {
                "provider": "azure",
                "base_url": "https://resource.openai.azure.com/openai/v1",
                "model": "deployment-name",
            },
        }
        execution = self.execution.model_copy(
            update={
                "agent_provider": {"implementer": "codex_cli"},
                "runner_image": "create",
            }
        )
        store = RunStore(self.root / "checkpoint-image.db")
        self.addCleanup(store.close)
        store.create_task_execution(
            execution.execution_id,
            RunIdentity("linear", "linear-test", "TASK-1"),
            execution.attempt,
            execution.base_commit_sha,
            execution.model_dump(mode="json"),
        )
        process_runner = _RecordingDockerRunner()
        process_runner.input_store = store
        runner = DockerAgentRunner(
            configuration,
            self.root,
            settings=DockerRunnerSettings(image="global-runner:latest"),
            process_runner=process_runner,
            environment={**self.environment, "AZURE_OPENAI_API_KEY": secret},
            input_store=store,
        )

        runner.launch(execution, self.local)

        create_request = next(
            request for request in process_runner.requests if request.args[0] == "create"
        )
        args = create_request.args
        self.assertEqual(args[0], "create")
        self.assertEqual(process_runner.request_data.execution.runner_image, "create")
        checkpoint_env_index = args.index("FROG_CHECKPOINT_TOKEN")
        image_index = args.index("FROG_RUNTIME_TOKEN") + 1
        self.assertEqual(args[checkpoint_env_index - 1], "--env")
        self.assertLess(checkpoint_env_index, image_index)
        self.assertEqual(args[image_index], "create")

    def test_docker_resource_limits_are_validated(self):
        for values in (
            {"cpus": 0},
            {"cpus": float("inf")},
            {"memory": "0g"},
            {"memory": "4 g"},
            {"memory": "--mount"},
            {"pids_limit": 0},
        ):
            with self.subTest(values=values), self.assertRaises(ValueError):
                DockerRunnerSettings(**values)

    def test_persists_docker_backend_and_container_id_on_execution(self):
        process_runner = _RecordingDockerRunner()
        cleanup_runner = _RecordingDockerRunner(
            result=ProcessResult(1, "", "not found", 0.01)
        )
        store = RunStore(self.root / "persisted-execution.db")
        self.addCleanup(store.close)
        runner = self._runner(process_runner, input_store=store)

        with patch("app.runtime.docker_runner.ProcessRunner", return_value=cleanup_runner):
            from app.runtime.agent_runner import run_persisted_execution

            self.assertTrue(
                run_persisted_execution(runner, self.execution, self.local, store)
            )

        persisted = store.get_task_execution(self.execution.execution_id)
        self.assertEqual(persisted["status"], "SUCCESS")
        self.assertEqual(persisted["runtime_backend"], "docker")
        self.assertEqual(persisted["runtime_id"], "a" * 64)

    def test_local_repository_is_rejected_before_any_container_or_database_record(self):
        local_execution = self.execution.model_copy(update={"repository_url": None})
        store = RunStore(self.root / "validation.db")
        self.addCleanup(store.close)
        runner = self._runner(_RecordingDockerRunner())

        with self.assertRaisesRegex(ValueError, "Repository is local-only.*remote clone URL"):
            from app.runtime.agent_runner import run_persisted_execution

            run_persisted_execution(runner, local_execution, self.local, store)

        self.assertIsNone(store.get_task_execution(local_execution.execution_id))

    def test_retained_workspace_followup_is_rejected_by_preflight(self):
        followup = self.execution.model_copy(
            update={
                "followup_workspace": {
                    "base_branch": "main",
                    "branch": "agent/TASK-1",
                    "repository": "backend",
                }
            }
        )
        runner = self._runner(_RecordingDockerRunner())

        with self.assertRaisesRegex(ValueError, "cannot use a workspace retained"):
            runner.validate(followup, self.local)

    def test_ssh_repository_requires_explicitly_supported_git_authentication(self):
        runner = self._runner(_RecordingDockerRunner())

        for repository_url in (
            "ssh://git@example.invalid/group/repository.git",
            "git@example.invalid:group/repository.git",
        ):
            with self.subTest(repository_url=repository_url):
                ssh_execution = self.execution.model_copy(
                    update={"repository_url": repository_url}
                )
                with self.assertRaisesRegex(
                    ValueError, "does not forward SSH agents or keys"
                ):
                    runner.validate(ssh_execution, self.local)

    def test_database_credentials_are_never_forwarded_to_worker(self):
        configuration = {
            **self.configuration,
            "database_url": "postgresql://database.invalid/frog?access_token=secret",
        }

        runner = DockerAgentRunner(
            configuration,
            self.root,
            environment=self.environment,
        )
        self.assertEqual(runner._database_environment, [])

    def test_tracker_credentials_are_not_required_for_container_launch(self):
        runner = DockerAgentRunner(self.configuration, self.root, environment={})
        self.assertEqual(runner.validate(self.execution, self.local), [])

    def test_explicit_environment_cannot_bypass_control_plane_boundary(self):
        self.configuration["native_api"] = {"token_env": "NATIVE_CLIENT_TOKEN"}
        for name in ("LINEAR_TEST_TOKEN", "JIRA_TOKEN", "DATABASE_URL", "NATIVE_CLIENT_TOKEN",
                     "FROG_DATABASE_URL", "FROG_CONFIG_ENCRYPTION_KEY", "FROG_ADMIN_TOKEN"):
            for option in ("environment", "ticket_environment"):
                with self.subTest(name=name, option=option), self.assertRaisesRegex(ValueError, "control-plane credentials"):
                    runner = DockerAgentRunner(
                        self.configuration, self.root,
                        settings=DockerRunnerSettings(**{option: [name]}),
                        environment={name: "secret"},
                    )
                    runner.validate(self.execution, self.local)

    def test_log_read_failure_preserves_exited_container_for_recovery(self):
        process_runner = _RecordingDockerRunner(result=ProcessResult(1, "", "logs unavailable", 0.01))
        runner = self._runner(process_runner)
        handle = runner.launch(self.execution, self.local)
        with self.assertRaisesRegex(ObservationPaused, "Docker logs unavailable"):
            runner.observe(handle, lambda stream, text: None)
        self.assertFalse(any(request.args[0] == "rm" for request in process_runner.requests))

    def test_failed_container_preserves_redacted_bootstrap_stderr(self):
        from app.runtime.redaction import redactions

        redactions.register_secret("bootstrap-test-private-value", purpose="test")

        class FailedBootstrap(_RecordingDockerRunner):
            async def run(self, request):
                result = await super().run(request)
                if request.args[0] == "logs":
                    return ProcessResult(0, "", "Runtime input unavailable: bootstrap-test-private-value", 0.01)
                return result

        process_runner = FailedBootstrap(result=ProcessResult(1, "", "", 0.01))
        runner = self._runner(process_runner)
        handle = runner.launch(self.execution, self.local)
        status = runner.observe(handle, lambda stream, text: None)
        self.assertEqual(status.state, "FAILED")
        self.assertIn("Runtime input unavailable", status.error)
        self.assertNotIn("bootstrap-test-private-value", status.error)

    def test_failed_container_without_stderr_reports_exit_code(self):
        class FailedBootstrap(_RecordingDockerRunner):
            async def run(self, request):
                result = await super().run(request)
                return ProcessResult(0, "", "", 0.01) if request.args[0] == "logs" else result

        process_runner = FailedBootstrap(result=ProcessResult(1, "", "", 0.01))
        runner = self._runner(process_runner)
        status = runner.observe(runner.launch(self.execution, self.local), lambda *_: None)
        self.assertEqual(status.error, "Docker container exited with code 1")

    def test_cancellation_force_removes_container_and_finishes_registry(self):
        process_runner = _RecordingDockerRunner(error=RunCancelled("cancelled"))
        cleanup_runner = _RecordingDockerRunner(
            result=ProcessResult(0, "", "", 0.01)
        )
        registry = RunRegistry()
        identity = RunIdentity("linear", "linear-test", "TASK-1")
        registry.start(identity)
        runner = self._runner(process_runner)

        with patch("app.runtime.docker_runner.ProcessRunner", return_value=cleanup_runner):
            self.assertFalse(runner.run(self.execution, self.local, registry=registry))

        self.assertEqual(process_runner.requests[-1].args, ["rm", "a" * 64])
        self.assertEqual(registry.get(identity)["status"], "CANCELLED")

    def test_azure_codex_key_is_injected_by_name_and_config_is_serializable(self):
        secret = "azure-key-not-in-runner-input"
        configuration = {
            **self.configuration,
            "codex_cli": {
                "provider": "azure",
                "base_url": "https://resource.openai.azure.com/openai/v1",
                "model": "deployment-name",
            },
        }
        execution = self.execution.model_copy(
            update={"agent_provider": {"implementer": "codex_cli"}}
        )
        process_runner = _RecordingDockerRunner()
        cleanup_runner = _RecordingDockerRunner(
            result=ProcessResult(1, "", "not found", 0.01)
        )
        process_runner.input_store = self.input_store
        runner = DockerAgentRunner(
            configuration,
            self.root,
            settings=DockerRunnerSettings(image="frog-agent-runner:test"),
            process_runner=process_runner,
            environment={**self.environment, "AZURE_OPENAI_API_KEY": secret},
            input_store=self.input_store,
        )

        with patch("app.runtime.docker_runner.ProcessRunner", return_value=cleanup_runner):
            self.assertTrue(runner.run(execution, self.local))

        request = next(request for request in process_runner.requests if request.args[0] == "create")
        docker_request = process_runner.request_data
        self.assertNotIn(secret, process_runner.request_data.model_dump_json())
        self.assertIn("AZURE_OPENAI_API_KEY", request.args)
        self.assertIn(
            "AZURE_OPENAI_API_KEY", docker_request.docker.credential_environment
        )
        self.assertEqual(
            docker_request.docker.configuration["codex_cli"]["model"],
            "deployment-name",
        )


if __name__ == "__main__":
    unittest.main()
