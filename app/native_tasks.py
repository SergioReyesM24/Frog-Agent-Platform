"""Native task admission and its single-owner durable runtime dispatcher."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import secrets
from collections.abc import Mapping
from pathlib import Path
from threading import Event
from typing import Any
from uuid import uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.exc import SQLAlchemyError

from app.configuration import BOOTSTRAP_ENV_NAMES
from app.domain import RunIdentity, WorkItem
from app.evaluations.models import evaluation_automation, task_evaluation_plan
from app.integrations.forges.publication import publish_configured_pull_request
from app.repositories.catalog import RepositoryCatalog
from app.repositories.git.workspace import GitBranchNotFound, GitError
from app.repositories.namespace import scope_git_workspace
from app.run_registry import RunRegistry
from app.runtime.agent_runner import (
    AgentExecutionSpec,
    DockerRunnerContext,
    LocalAgentRunner,
    LocalRunnerContext,
    create_agent_runner,
    prepare_agent_execution,
    resume_persisted_execution,
    run_admitted_execution,
)
from app.runtime.docker_runner import DockerAgentRunner
from app.runtime.kubernetes_runner import KubernetesAgentRunner
from app.runtime.redaction import redactions
from app.runtime.task_runtime import ObservationPaused
from app.storage.persistence import (
    NativeTaskAdmission,
    NativeTaskAttemptConflict,
    RunStore,
)
from app.workflows.models import WorkflowLoader
from app.workflows.router import WorkflowRouter
from app.workflows.tasks import TaskExecutionPlan

LOGGER = logging.getLogger(__name__)


class NativeTaskRequestError(ValueError):
    """Client-safe explanation of a request that cannot satisfy configured policy."""


class NativeTaskAccessError(PermissionError):
    """The client cannot access the requested repository."""


class NativeTaskUnavailable(RuntimeError):
    """Admission cannot currently prepare the configured runtime."""


class NativeTaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    title: str = Field(min_length=1, max_length=300)
    instructions: str = Field(min_length=1, max_length=100_000)
    repository: str = Field(min_length=1, max_length=200)
    workflow: str = Field(min_length=1, max_length=200)
    acceptance_criteria: list[str] = Field(default_factory=list, max_length=30)

    @field_validator("acceptance_criteria")
    @classmethod
    def bounded_criteria(cls, values: list[str]) -> list[str]:
        if any(not value.strip() or len(value.strip()) > 3000 for value in values):
            raise ValueError("Cada criterio debe contener entre 1 y 3000 caracteres")
        return [value.strip() for value in values]

    @field_validator("title", "instructions", "repository", "workflow")
    @classmethod
    def nonempty_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Native task fields must not be blank")
        return value


class NativeTasks:
    def __init__(
        self,
        configuration: dict[str, Any],
        config_path: Path,
        store: RunStore,
        registry: RunRegistry,
        *,
        environment: Mapping[str, str] | None = None,
    ) -> None:
        environment = os.environ if environment is None else environment
        settings = configuration.get("native_api")
        if not isinstance(settings, dict):
            raise TypeError("native_api must be an object")
        unknown = settings.keys() - {"token_env", "scope", "repositories"}
        if unknown:
            raise ValueError("Unknown native_api settings: " + ", ".join(sorted(unknown)))
        scope, token_env, repositories = (
            settings.get("scope"), settings.get("token_env"), settings.get("repositories")
        )
        if not isinstance(scope, str) or not scope.strip():
            raise ValueError("native_api.scope must be a nonempty string")
        if not isinstance(token_env, str) or not token_env.isidentifier():
            raise ValueError("native_api.token_env must name an environment variable")
        if token_env in BOOTSTRAP_ENV_NAMES | {"FROG_RUNTIME_TOKEN", "FROG_CHECKPOINT_TOKEN"}:
            raise ValueError("Native client authentication must use its own credential")
        if not isinstance(repositories, list) or not repositories or any(
            not isinstance(name, str) or not name.strip() for name in repositories
        ):
            raise ValueError("native_api.repositories must contain explicit repository aliases")
        token = environment.get(token_env)
        if not token or not token.strip() or any(character.isspace() for character in token):
            raise ValueError("Configured native API credential is unavailable")
        if configuration.get("agent_runner", {}).get("backend") not in {"local", "docker", "kubernetes"}:
            raise ValueError("Native tasks require agent_runner.backend=local, docker or kubernetes")
        redactions.register_authentication_environment(
            environment, names=(token_env,), purpose="Native API client authentication"
        )
        self.scope = scope.strip()
        self.repositories = frozenset(repositories)
        self.token_env = token_env
        self._token = token
        self.store = store
        self.registry = registry
        self.configuration = configuration
        self.config_path = config_path.resolve()
        self._catalog = RepositoryCatalog(configuration, environment=environment)
        for name in self.repositories:
            self._catalog.repository(name)
        self._router = WorkflowRouter(self.config_path.parent, configuration.get("routing"))
        self._stop = Event()
        self._draining = Event()
        self.running = False

    def authenticate_token(self, token: str) -> bool:
        return secrets.compare_digest(token.encode("utf-8"), self._token.encode("utf-8"))

    def admission_options(self) -> dict[str, Any]:
        return {"repositories": sorted(self.repositories),
                "workflows": self._router.configured_types("native_api"),
                "evaluation": {name: evaluation_automation(self.configuration, name).model_dump()
                               for name in sorted(self.repositories)}}

    def list_executions(self) -> dict[str, list[dict[str, Any]]]:
        return self.store.list_native_task_cards(self.scope, self.repositories)

    def can_access_execution(self, row: Mapping[str, Any]) -> bool:
        spec = row.get("spec")
        return (
            row.get("source") == "native_api"
            and row.get("connection_id") == self.scope
            and isinstance(spec, Mapping)
            and spec.get("repository") in self.repositories
        )

    def _require_repository(self, repository: str) -> None:
        if repository not in self.repositories:
            raise NativeTaskAccessError("Repository is not available to this API client")

    @staticmethod
    def _request_hash(request: NativeTaskRequest) -> str:
        values = request.model_dump()
        if not values["acceptance_criteria"]:
            values.pop("acceptance_criteria")
        canonical = json.dumps(values, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def _runner(self, backend: str | None = None) -> LocalAgentRunner | DockerAgentRunner | KubernetesAgentRunner:
        # Recovery must use the admitted backend even if installation settings changed.
        configuration = self.configuration
        if backend is not None and backend != configuration["agent_runner"]["backend"]:
            raise NativeTaskUnavailable("Restore the admitted runtime configuration before recovery")
        runner = create_agent_runner(
            configuration, self.config_path, shutdown_event=self._stop, input_store=self.store,
        )
        if not isinstance(runner, (LocalAgentRunner, DockerAgentRunner, KubernetesAgentRunner)):
            raise NativeTaskUnavailable("Unsupported native task runtime")
        return runner

    def submit(self, request: NativeTaskRequest, idempotency_key: str) -> dict[str, Any]:
        if self._stop.is_set() or self._draining.is_set():
            raise NativeTaskUnavailable("Native task admission is stopping")
        if not idempotency_key or len(idempotency_key) > 128 or not idempotency_key.isascii():
            raise NativeTaskRequestError("Idempotency-Key must contain 1 to 128 ASCII characters")
        self._require_repository(request.repository)
        request_hash = self._request_hash(request)
        existing = self.store.find_native_task_request(self.scope, idempotency_key, request_hash)
        if existing is not None:
            return self._admission_result(existing)
        task_id = "nt_" + uuid4().hex
        item, execution, policy = self._prepare(request, task_id, 1)
        admission = self.store.admit_native_task(
            self.scope, idempotency_key, request_hash, task_id, execution.execution_id,
            item, execution.model_dump(mode="json"), policy.model_dump(mode="json"),
            runtime_backend=self.configuration["agent_runner"]["backend"],
        )
        return self._admission_result(admission)

    def _prepare(
        self, request: NativeTaskRequest, task_id: str, attempt: int,
        *, source_metadata: dict[str, Any] | None = None,
    ) -> tuple[WorkItem, AgentExecutionSpec, LocalRunnerContext | DockerRunnerContext]:
        try:
            route = self._router.require_source_and_type("native_api", request.workflow)
        except ValueError as error:
            raise NativeTaskRequestError("Workflow is not available to this API client") from error
        if source_metadata is None:
            try:
                plan = task_evaluation_plan(self.configuration, request.repository,
                    request.title, request.instructions, request.acceptance_criteria)
            except ValueError as error:
                raise NativeTaskRequestError(str(error)) from error
            source_metadata = {"evaluation": plan} if plan else {}
        identity = RunIdentity("native_api", self.scope, task_id)
        repository = self._catalog.repository(request.repository)
        git = repository.git
        if route.base_branch is not None:
            git = git.with_base_branch(route.base_branch)
        git = scope_git_workspace(git, identity)
        item = WorkItem(
            source=identity.source, connection_id=identity.connection_id,
            external_id=task_id, type=request.workflow, state="ready",
            title=request.title, description=request.instructions,
            repository=request.repository, branch=git.default_branch(task_id),
            workspace=Path(), base_branch=git.base_branch, source_metadata=source_metadata,
        )
        try:
            workflow = WorkflowLoader.load(route.workflow_path)
            plan = TaskExecutionPlan(route, workflow, tuple(repository.test_command))
            execution, local = prepare_agent_execution(
                item,
                plan,
                git,
                self.configuration,
                config_path=self.config_path,
                config_root=self.config_path.parent,
                store=self.store,
            )
            runner = self._runner()
            if isinstance(runner, LocalAgentRunner):
                attempt_root = Path(self.configuration["workspace_root"]).resolve() / ".native" / execution.execution_id
                local = local.model_copy(update={"repository_path": attempt_root / "repository", "workspace_root": attempt_root / "worktrees"})
            policy = local if isinstance(runner, LocalAgentRunner) else runner.prepare_input(execution, local).docker
        except GitBranchNotFound as error:
            label = self.configuration["repositories"][request.repository].get("display_name") or request.repository
            setting = "del workflow" if route.base_branch is not None else "del repositorio"
            raise NativeTaskRequestError(
                f"La rama base «{error.branch}» no existe en el repositorio «{label}». "
                f"Corrige la rama base {setting} en Configuración y aplica los cambios."
            ) from error
        except (GitError, OSError, ValueError) as error:
            raise NativeTaskUnavailable(
                "Native task preflight could not prepare execution"
            ) from error
        if execution.attempt != attempt:
            raise NativeTaskAttemptConflict("Native task changed during execution preflight")
        forwarded = policy.credential_environment + policy.runtime_environment + policy.ticket_environment if isinstance(policy, DockerRunnerContext) else []
        if self.token_env in forwarded:
            raise NativeTaskAccessError(
                "Native client credentials cannot be forwarded to a runtime"
            )
        return item, execution, policy

    def _admission_result(self, admission: NativeTaskAdmission) -> dict[str, Any]:
        task = self.get_task(admission.task_id)
        execution = self.store.get_task_execution(admission.execution_id)
        if execution is None or not self.can_access_execution(execution):
            raise LookupError("Native execution not found")
        return {
            **task,
            "execution_id": admission.execution_id,
            "attempt": execution["attempt"],
            "status": execution["status"],
            "reports": self.store.get_native_task_reports(
                self.scope, admission.execution_id
            ),
        }

    def retry(self, task_id: str, idempotency_key: str) -> dict[str, Any]:
        if self._stop.is_set() or self._draining.is_set():
            raise NativeTaskUnavailable("Native task admission is stopping")
        task = self.get_task(task_id)
        fingerprint = hashlib.sha256(
            json.dumps({"operation": "retry", "task_id": task_id}, sort_keys=True).encode("utf-8")
        ).hexdigest()
        previous = self.store.find_native_task_request(self.scope, idempotency_key, fingerprint)
        if previous is not None:
            return self._admission_result(previous)
        if task["status"] in {"QUEUED", "RUNNING"}:
            raise NativeTaskAttemptConflict("The latest attempt is still active")
        request = NativeTaskRequest(
            title=task["title"], instructions=task["instructions"],
            repository=task["repository"], workflow=task["workflow"],
        )
        _, execution, policy = self._prepare(request, task_id, task["attempt"] + 1,
            source_metadata={"evaluation": task["evaluation"]} if task["evaluation"] else {})
        admission = self.store.retry_native_task(
            self.scope, idempotency_key, fingerprint, task_id, execution.execution_id,
            execution.model_dump(mode="json"), policy.model_dump(mode="json"),
            runtime_backend=self.configuration["agent_runner"]["backend"],
        )
        return self._admission_result(admission)

    def cancel(self, execution_id: str) -> dict[str, str]:
        row = self.store.get_task_execution(execution_id)
        if row is None:
            raise LookupError("Native execution not found")
        if not self.can_access_execution(row):
            raise NativeTaskAccessError("Execution access denied")
        if self.store.cancel_queued_native_execution(self.scope, execution_id):
            return {"status": "CANCELLED"}
        row = self.store.get_task_execution(execution_id)
        if row is None:
            raise LookupError("Native execution not found")
        if row["status"] not in {"QUEUED", "RUNNING"}:
            return {"status": row["status"]}
        identity = RunIdentity("native_api", self.scope, row["work_item_id"])
        if not self.registry.request_execution_cancel(identity, execution_id):
            raise NativeTaskAttemptConflict("Execution observation is not ready for cancellation; retry")
        return {"status": "CANCELLING"}

    def get_task(self, task_id: str) -> dict[str, Any]:
        task = self.store.get_native_task(self.scope, task_id)
        if task is None:
            raise LookupError("Native task not found")
        item, execution = task["work_item"], task["latest_execution"]
        self._require_repository(item["repository"])
        return {
            "task_id": task_id, "source": "native_api", "connection_id": self.scope,
            "title": item["title"], "instructions": item["description"],
            "repository": item["repository"], "workflow": item["type"],
            "evaluation": execution["spec"]["work_item"].get("source_metadata", {}).get("evaluation"),
            "execution_id": execution["execution_id"], "status": execution["status"],
            "attempt": execution["attempt"],
            "executions": [
                {key: row[key] for key in (
                    "execution_id", "attempt", "status", "created_at", "started_at", "finished_at",
                    "error", "result_branch", "result_commit_sha", "validation_status",
                    "publication_status", "pull_request",
                ) if key in row}
                for row in task["executions"]
            ],
            "reports": self.store.get_native_task_reports(self.scope, execution["execution_id"]),
        }

    def _dispatch(self, row: dict[str, Any]) -> None:
        if not self.can_access_execution(row):
            raise NativeTaskAccessError("Execution is outside configured native access")
        execution = AgentExecutionSpec.model_validate_json(json.dumps(row["spec"]))
        runner = self._runner(row["runtime_backend"])
        policy = (LocalRunnerContext.model_validate_json(json.dumps(row["runtime_policy"]))
                  if isinstance(runner, LocalAgentRunner) else DockerRunnerContext.model_validate(row["runtime_policy"]))
        def publisher(execution_id: str) -> None:
            try:
                publish_configured_pull_request(self.configuration, self.store, execution_id)
            except (httpx.HTTPError, OSError, ValueError, RuntimeError, KeyError, SQLAlchemyError) as error:
                raise ObservationPaused("Native pull request publication needs retry") from error
        if row["status"] == "QUEUED":
            run_admitted_execution(
                runner, execution, policy, self.store, registry=self.registry,
                pull_request_publisher=publisher,
            )
            return
        if isinstance(runner, LocalAgentRunner):
            if row["status"] == "RUNNING":
                self.store.finish_task_execution(execution.execution_id, "INTERRUPTED", "Local control process stopped before execution completed")
            if row["status"] in {"SUCCESS", "FAILED"}:
                publisher(execution.execution_id)
            self.store.finalize_conversation_turn(execution.execution_id)
            self.store.mark_runtime_cleaned(execution.execution_id)
            return
        if row["status"] in {"RUNNING", "SUCCESS", "FAILED", "CANCELLED", "INTERRUPTED"}:
            if row["status"] == "CANCELLED":
                handle = runner.find(execution)
                if handle is not None:
                    try:
                        runner.cancel(handle.runtime_id)
                    except RuntimeError as error:
                        raise ObservationPaused("Native runtime cancellation needs retry") from error
                    runner.cleanup(handle.runtime_id)
                self.store.finalize_conversation_turn(execution.execution_id)
                self.store.mark_runtime_cleaned(execution.execution_id)
                return
            if row["status"] != "RUNNING" and not row["runtime_metadata"]:
                self.store.mark_runtime_cleaned(execution.execution_id)
                return
            resume_persisted_execution(
                runner, execution, self.store, registry=self.registry,
                pull_request_publisher=publisher,
            )

    async def run(self) -> None:
        self.running = True
        try:
            while not self._stop.is_set() and not self._draining.is_set():
                try:
                    pending = self.store.list_native_pending(self.scope)
                except SQLAlchemyError as error:
                    LOGGER.error("Native task queue read deferred error_type=%s", type(error).__name__)
                    await asyncio.sleep(0.5)
                    continue
                for row in pending:
                    if self._stop.is_set() or self._draining.is_set():
                        break
                    try:
                        await asyncio.to_thread(self._dispatch, row)
                    except ObservationPaused:
                        LOGGER.info("Native runtime observation paused execution_id=%s", row["execution_id"])
                    except (GitError, OSError, ValueError, SQLAlchemyError, NativeTaskUnavailable) as error:
                        LOGGER.error(
                            "Native task dispatch deferred execution_id=%s error_type=%s",
                            row["execution_id"], type(error).__name__,
                        )
                await asyncio.sleep(0.5)
        finally:
            self.running = False

    def drain(self) -> None:
        self._draining.set()

    def stop(self) -> None:
        self._stop.set()
