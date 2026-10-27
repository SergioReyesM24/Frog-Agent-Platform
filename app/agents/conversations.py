"""Durable task conversations dispatched through the existing task runtimes."""

import asyncio
import json
import logging
from pathlib import Path
from threading import Event
from uuid import uuid4

from app.agents.checkpoints import ProviderCheckpoint
from app.agents.codex_sessions import validate_codex_checkpoint
from app.domain import RunIdentity
from app.runtime.agent_runner import (
    AgentExecutionSpec,
    ConversationContinuation,
    DockerRunnerContext,
    _supervise_execution,
    create_agent_runner,
    resume_persisted_execution,
)
from app.runtime.task_runtime import ObservationPaused
from app.storage.persistence import RunStore, TaskExecutionAttemptConflict

LOGGER = logging.getLogger(__name__)


class ConversationUnavailable(ValueError):
    def __init__(self, reason: str, status_code: int = 409):
        super().__init__(reason)
        self.status_code = status_code


class AgentConversations:
    def __init__(
        self, store: RunStore, registry, configuration: dict, config_path: Path
    ):
        self.store = store
        self.registry = registry
        self.configuration = configuration
        self.config_path = config_path
        self._stop = Event()
        self._tasks: set[asyncio.Task] = set()
        self._draining = Event()
        self.running = False

    def list_sessions(self, limit: int = 50) -> list[dict]:
        return [
            {
                key: value
                for key, value in self.snapshot(sid).items()
                if key not in {"messages", "activity", "executions"}
            }
            for sid in self.store.list_agent_conversations(limit)
        ]

    def snapshot(self, session_id: str) -> dict:
        session = self.store.get_agent_conversation(session_id)
        if session is None:
            raise ConversationUnavailable("Conversation not found", 404)
        executions = session["executions"]
        initial, last = executions[0], executions[-1]
        reason = None
        configured_backend = self.configuration.get("agent_runner", {}).get(
            "backend", "local"
        )
        if session["active_execution_id"] or any(
            e["runtime_cleaned_at"] is None
            and e["runtime_backend"] in {"docker", "kubernetes"}
            for e in executions
        ):
            reason = "execution_active"
        elif last["runtime_backend"] != configured_backend:
            reason = "runtime_configuration_changed"
        elif configured_backend == "local":
            reason = "local_legacy_resume_only"
        elif session["provider"] != "codex_cli":
            reason = "provider_not_supported"
        elif not session["provider_session_id"]:
            reason = "session_state_missing"
        elif not session["checkpoint_execution_id"]:
            reason = "checkpoint_missing"
        elif last["publication_status"] != "PUSHED" or not last["result_commit_sha"]:
            reason = "git_state_not_published"
        elif not session["runtime_policy"]:
            reason = "runtime_input_missing"
        elif (
            self.configuration.get("agents", {})
            .get(session["agent_role"], {})
            .get("backend")
            != session["provider"]
        ) or session["runtime_policy"].get("configuration", {}).get(
            "codex_cli"
        ) != self.configuration.get("codex_cli"):
            reason = "provider_configuration_changed"
        if reason is None:
            reason = self._checkpoint_unavailable_reason(session)
        activity = []
        for execution in executions:
            history = self.store.get_task_execution_history(execution["execution_id"])
            assert history is not None
            for workflow in history["workflows"]:
                activity.append(
                    {
                        "execution_id": execution["execution_id"],
                        "workflow": workflow["workflow_name"],
                        "status": workflow["status"],
                        "steps": [
                            {
                                key: step.get(key)
                                for key in (
                                    "step_id",
                                    "step_type",
                                    "status",
                                    "exit_code",
                                    "started_at",
                                    "finished_at",
                                )
                            }
                            for step in workflow.get("steps", [])
                        ],
                        "events": [
                            event
                            for event in workflow.get("events", [])
                            if event["type"] == "agent_activity"
                        ],
                    }
                )
        repository = initial["spec"].get("repository")
        repository_settings = (
            self.configuration.get("repositories", {}).get(repository, {})
            if isinstance(repository, str)
            else {}
        )
        repository_display_name = repository_settings.get("display_name")
        if (
            not isinstance(repository_display_name, str)
            or not repository_display_name.strip()
        ):
            repository_display_name = (
                repository.replace("-", " ").replace("_", " ")
                if isinstance(repository, str)
                else None
            )
        return {
            "id": session_id,
            "provider": session["provider"],
            "provider_session_id": session["provider_session_id"],
            "repository": initial["spec"]["repository"],
            "repository_display_name": repository_display_name,
            "work_item": initial["spec"]["work_item"]["external_id"],
            "branch": last["result_branch"],
            "status": last["status"],
            "active_execution_id": session["active_execution_id"],
            "messages": [
                {
                    **message,
                    "execution_status": next(
                        e["status"]
                        for e in executions
                        if e["execution_id"] == message["execution_id"]
                    ),
                }
                for message in session["messages"]
            ],
            "created_at": session["created_at"],
            "updated_at": session["updated_at"],
            "resume_available": reason is None,
            "resume_unavailable_reason": reason,
            "executions": [
                {
                    key: e.get(key)
                    for key in (
                        "execution_id",
                        "status",
                        "runtime_backend",
                        "runtime_id",
                        "validation_status",
                        "publication_status",
                        "result_commit_sha",
                        "pull_request",
                        "created_at",
                        "finished_at",
                        "error",
                    )
                }
                for e in executions
            ],
            "activity": activity,
        }

    def _checkpoint_unavailable_reason(self, session: dict) -> str | None:
        expected = (
            self.configuration.get("agent_sessions", {})
            .get("provider_versions", {})
            .get("codex_cli")
        )
        try:
            saved = self.store.get_session_checkpoint(
                session["checkpoint_execution_id"]
            )
            if saved is None:
                return "checkpoint_missing"
            checkpoint = ProviderCheckpoint.model_validate(saved)
            validate_codex_checkpoint(
                checkpoint,
                self.store.checkpoint_max_bytes,
                expected_session_id=session["provider_session_id"],
                expected_provider_version=expected,
            )
        except ValueError as error:
            if str(error) == "provider_version_incompatible":
                return "provider_version_incompatible"
            return "checkpoint_invalid"
        return None

    async def submit(self, session_id: str, message: str) -> dict:
        if self._stop.is_set() or self._draining.is_set():
            raise ConversationUnavailable("Server is shutting down", 503)
        if not message.strip():
            raise ConversationUnavailable("Message must not be empty", 422)
        view = self.snapshot(session_id)
        if not view["resume_available"]:
            raise ConversationUnavailable(view["resume_unavailable_reason"])
        session = self.store.get_agent_conversation(session_id)
        assert session is not None
        # Re-read after the snapshot, using the same rule if another turn advanced it.
        reason = self._checkpoint_unavailable_reason(session)
        if reason:
            raise ConversationUnavailable(reason)
        initial, previous = session["executions"][0], session["executions"][-1]
        identity = RunIdentity(
            previous["source"], previous["connection_id"], previous["work_item_id"]
        )
        active = self.registry.get(identity) if self.registry else None
        if active and active["status"] == "RUNNING":
            raise ConversationUnavailable("work_item_active")
        spec = AgentExecutionSpec.model_validate_json(json.dumps(initial["spec"]))
        spec = spec.model_copy(
            update={
                "execution_id": str(uuid4()),
                "attempt": self.store.next_task_execution_attempt(identity),
                "schema_version": 2,
                "start_commit_sha": previous["result_commit_sha"],
                "expected_remote_head_sha": previous["result_commit_sha"],
                "remote_head_observed": True,
                "branch_name": previous["result_branch"],
                "protected_regression_tests": self.store.protected_regression_tests(
                    identity.source,
                    identity.external_id,
                    connection_id=identity.connection_id,
                ),
                "continuation": ConversationContinuation(
                    session_id=session_id,
                    provider_session_id=session["provider_session_id"],
                    checkpoint_execution_id=session["checkpoint_execution_id"],
                    previous_execution_id=previous["execution_id"],
                    agent_role=session["agent_role"],
                    message=message,
                ),
                "followup_workspace": None,
                "followup_finding": None,
                "followup_id": None,
            }
        )
        spec = AgentExecutionSpec.model_validate_json(spec.model_dump_json())
        context = DockerRunnerContext.model_validate(session["runtime_policy"])
        runner = create_agent_runner(
            self.configuration,
            self.config_path,
            shutdown_event=self._stop,
            input_store=self.store,
        )
        validate = getattr(runner, "validate", None)
        if not callable(validate):
            raise ConversationUnavailable("runtime_validation_unavailable")
        try:
            validate(spec, context)
            self.store.create_conversation_turn(
                session_id, spec.model_dump(mode="json")
            )
        except TaskExecutionAttemptConflict as error:
            raise ConversationUnavailable(str(error)) from error
        except ValueError as error:
            raise ConversationUnavailable(str(error)) from error
        task = asyncio.create_task(
            asyncio.to_thread(self._execute, spec, context, runner)
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return {
            "session_id": session_id,
            "execution_id": spec.execution_id,
            "status": "QUEUED",
        }

    def _execute(self, spec, context, runner):
        from app.integrations.forges.publication import publish_configured_pull_request

        identity = RunIdentity(
            spec.work_item.source,
            spec.work_item.connection_id,
            spec.work_item.external_id,
        )
        publish = lambda eid: publish_configured_pull_request(
            self.configuration, self.store, eid
        )
        first = True
        while not self._stop.is_set():
            try:
                LOGGER.info(
                    "Conversation turn session_id=%s execution_id=%s",
                    spec.continuation.session_id,
                    spec.execution_id,
                )
                if first:
                    first = False
                    _supervise_execution(
                        runner,
                        spec,
                        context,
                        self.store,
                        registry=self.registry,
                        pull_request_publisher=publish,
                    )
                else:
                    resume_persisted_execution(
                        runner,
                        spec,
                        self.store,
                        registry=self.registry,
                        pull_request_publisher=publish,
                    )
                self.store.mark_tracker_finalized(identity)
                return
            except ObservationPaused:
                LOGGER.exception(
                    "Preserving conversation runtime for recovery execution_id=%s",
                    spec.execution_id,
                )
                if self._stop.wait(5):
                    return
            except Exception:
                LOGGER.exception(
                    "Conversation turn failed execution_id=%s", spec.execution_id
                )
                self.store.finalize_conversation_turn(spec.execution_id)
                return

    async def run(self):
        self.running = True
        try:
            while not self._stop.is_set() and not self._draining.is_set():
                await asyncio.sleep(0.5)
            if self._tasks:
                await asyncio.gather(*self._tasks)
        finally:
            self.running = False

    def drain(self) -> None:
        self._draining.set()

    def stop(self):
        self._stop.set()
