"""Durable supervision for isolated repository analysis and correction workers."""

from __future__ import annotations

import hashlib
import os
import threading
from collections.abc import Mapping
from typing import Any

from app.agents.codex_cli import CodexCliSettings
from app.repositories.action_runtime import (
    DockerRepositoryActionContext,
    DockerRepositoryActionRequest,
    RepositoryActionExecutionSpec,
    RepositoryActionOutput,
    RepositoryActionWorkerResult,
    validate_repository_action_environment_name,
)
from app.repositories.action_runtime_backend import RepositoryActionRuntimeBackend
from app.runtime.events import EVENT_MARKER, RunnerEvent
from app.runtime.input import (
    stage_repository_action_runtime_input,
    validate_control_plane_url,
)
from app.runtime.process_runner import RunCancelled
from app.runtime.task_runtime import ObservationPaused, RuntimeHandle
from app.storage.persistence import RunStore

_PROTECTED_CREDENTIALS = {
    "DATABASE_URL", "KUBECONFIG", "GITHUB_TOKEN", "JIRA_URL", "JIRA_TOKEN",
    "LINEAR_API_KEY", "BITBUCKET_USERNAME", "BITBUCKET_EMAIL",
    "BITBUCKET_API_TOKEN", "BITBUCKET_TOKEN",
}


class RemoteRepositoryActionRunner:
    """Build a business-specific spec and supervise it through Docker or Kubernetes."""

    def __init__(
        self,
        configuration: Mapping[str, Any],
        store: RunStore,
        settings,
        runtime: RepositoryActionRuntimeBackend,
        *,
        environment: Mapping[str, str] | None = None,
        shutdown_event: threading.Event | None = None,
    ) -> None:
        self._configuration = dict(configuration)
        self._store = store
        validate_control_plane_url(settings.control_plane_url)
        self._settings = settings
        self._runtime = runtime
        self.runtime_backend = runtime.runtime_backend
        self.environment = dict(os.environ if environment is None else environment)
        self._shutdown_event = shutdown_event
        self._execution_lock = threading.RLock()

    def reload_configuration(self, configuration, *, environment=None):
        with self._execution_lock:
            self._configuration = dict(configuration)
            if environment is not None:
                self.environment = dict(environment)

    @staticmethod
    def execution_id(action_id: str, attempt: int) -> str:
        digest = hashlib.sha256(action_id.encode("utf-8")).hexdigest()[:24]
        return f"repository-action-{digest}-{attempt}"

    def run(self, job: Mapping[str, Any], parent: Mapping[str, Any] | None,
            repository, cancel_event=None, on_change=None) -> RepositoryActionWorkerResult:
        with self._execution_lock:
            if self._shutdown_event is not None and self._shutdown_event.is_set():
                raise RuntimeError("Repository action runner is shutting down")
            attempt = int(job.get("attempt", 1))
            spec = self._spec(job, parent, repository, attempt)
            execution_id = spec.execution_id
            existing = self._store.get_repository_action_execution(execution_id)
            if existing is not None:
                if existing["status"] in {"QUEUED", "RUNNING"}:
                    result = self.recover(existing, cancel_event, on_change)
                    if result is not None:
                        return result
                elif existing.get("result"):
                    if existing.get("runtime_cleaned_at") is None:
                        self._cleanup_finished(execution_id)
                    return RepositoryActionWorkerResult.model_validate(existing["result"])
                elif spec.action == "corrections":
                    result = self.recover(existing, cancel_event, on_change)
                    if result is not None:
                        return result
                raise ObservationPaused("Repository action execution needs recovery")

            request = self._request(spec)
            self._store.create_repository_action_execution(
                execution_id, spec.action_id, attempt, spec.model_dump(mode="json")
            )
            self._store.mark_repository_action_runtime_backend(execution_id, self.runtime_backend)
            return self._launch_and_complete(request, cancel_event, on_change)

    def recover(self, row: Mapping[str, Any], cancel_event=None,
                on_change=None) -> RepositoryActionWorkerResult | None:
        with self._execution_lock:
            current = self._store.get_repository_action_execution(row["execution_id"])
            if current is None:
                return None
            if current["runtime_backend"] not in {None, self.runtime_backend}:
                raise ObservationPaused("Repository action runtime backend differs from configuration")
            if current["status"] not in {"QUEUED", "RUNNING"}:
                self._cleanup_finished(current["execution_id"])
                if current.get("result"):
                    return RepositoryActionWorkerResult.model_validate(current["result"])
                if current["status"] == "INTERRUPTED" and current["spec"].get("action") == "corrections":
                    spec = RepositoryActionExecutionSpec.model_validate(current["spec"])
                    retry_row = self._store.get_repository_action_execution(
                        self.execution_id(spec.action_id, spec.attempt + 1)
                    )
                    return (
                        self.recover(retry_row, cancel_event, on_change)
                        if retry_row is not None
                        else self._retry_missing_correction(spec, cancel_event, on_change)
                    )
                return None

            spec = RepositoryActionExecutionSpec.model_validate(current["spec"])
            request = self._request(spec)
            if current["runtime_backend"] is None:
                self._store.mark_repository_action_runtime_backend(spec.execution_id, self.runtime_backend)
            handle = (
                RuntimeHandle(self.runtime_backend, current["runtime_id"], current["runtime_metadata"])
                if current.get("runtime_id") and current.get("runtime_metadata")
                else self._runtime.find(spec)
            )
            if handle is None:
                if current["status"] == "QUEUED":
                    return self._launch_and_complete(request, cancel_event, on_change)
                if spec.action == "corrections":
                    return self._retry_missing_correction(spec, cancel_event, on_change)
                failed = RepositoryActionWorkerResult(
                    execution_id=spec.execution_id,
                    action_id=spec.action_id,
                    attempt=spec.attempt,
                    status="FAILED",
                    base_sha=spec.base_sha,
                    error="Repository action runtime was not found during recovery",
                )
                self._finish(spec.execution_id, failed)
                return failed
            self._store.attach_repository_action_runtime(
                spec.execution_id, self.runtime_backend, handle.runtime_id, handle.metadata
            )
            return self._complete(spec, handle, cancel_event, on_change)

    def _launch_and_complete(self, request, cancel_event=None, on_change=None):
        spec = request.execution
        try:
            handle = self._runtime.launch(
                request,
                lambda: stage_repository_action_runtime_input(self._store, request),
            )
            self._store.attach_repository_action_runtime(
                spec.execution_id, self.runtime_backend, handle.runtime_id, handle.metadata
            )
            return self._complete(spec, handle, cancel_event, on_change)
        except ObservationPaused:
            raise
        except RunCancelled:
            self._store.finish_repository_action_execution(
                spec.execution_id, "CANCELLED", error="Repository action cancelled"
            )
            self._cleanup_finished(spec.execution_id)
            raise
        except (TypeError, ValueError) as error:
            result = RepositoryActionWorkerResult(
                execution_id=spec.execution_id,
                action_id=spec.action_id,
                attempt=spec.attempt,
                status="FAILED",
                base_sha=spec.base_sha,
                error=str(error) or type(error).__name__,
            )
            self._finish(spec.execution_id, result)
            return result
        except Exception as error:
            raise ObservationPaused("Repository action supervision requires recovery") from error

    def _complete(self, spec, handle, cancel_event=None, on_change=None):
        channel = RepositoryActionResultChannel(
            self._store, handle.metadata["event_token"], spec, on_change
        )
        try:
            outcome = self._runtime.observe(handle, channel.receive, cancel_event)
        except RunCancelled:
            self._store.finish_repository_action_execution(
                spec.execution_id, "CANCELLED", error="Repository action cancelled"
            )
            self._cleanup_finished(spec.execution_id)
            raise
        finally:
            if channel.screenshots is not None:
                channel.screenshots.close()
        if outcome.state == "MISSING":
            if spec.action == "corrections":
                return self._retry_missing_correction(spec, cancel_event, on_change)
            result = RepositoryActionWorkerResult(
                execution_id=spec.execution_id,
                action_id=spec.action_id,
                attempt=spec.attempt,
                status="FAILED",
                base_sha=spec.base_sha,
                error=outcome.error or "Repository action runtime was not found",
            )
        else:
            result = channel.result
            if result is None or outcome.state != "SUCCEEDED" or channel.error:
                result = RepositoryActionWorkerResult(
                    execution_id=spec.execution_id,
                    action_id=spec.action_id,
                    attempt=spec.attempt,
                    status="FAILED",
                    base_sha=spec.base_sha,
                    error=channel.error or (result.error if result is not None else None)
                    or outcome.error or "Worker exited without a successful result",
                )
        self._finish(spec.execution_id, result)
        return result


    def _finish(self, execution_id, result):
        self._store.finish_repository_action_execution(
            execution_id,
            result.status,
            result=result.model_dump(mode="json"),
            error=result.error,
        )
        self._cleanup_finished(execution_id)

    def _cleanup_finished(self, execution_id):
        row = self._store.get_repository_action_execution(execution_id)
        if row and row.get("runtime_id"):
            self._runtime.cleanup(row["runtime_id"])
        self._store.mark_repository_action_runtime_cleaned(execution_id)

    def _retry_missing_correction(self, spec, cancel_event=None, on_change=None):
        """Recreate a lost correction worker so it can adopt any already-pushed branch."""
        next_attempt = spec.attempt + 1
        retry_spec = spec.model_copy(update={
            "execution_id": self.execution_id(spec.action_id, next_attempt),
            "attempt": next_attempt,
        })
        retry_row = self._store.get_repository_action_execution(retry_spec.execution_id)
        if retry_row is None:
            self._store.create_repository_action_execution(
                retry_spec.execution_id,
                retry_spec.action_id,
                next_attempt,
                retry_spec.model_dump(mode="json"),
            )
            self._store.mark_repository_action_runtime_backend(
                retry_spec.execution_id, self.runtime_backend
            )
            retry_row = self._store.get_repository_action_execution(retry_spec.execution_id)
        self._store.finish_repository_action_execution(
            spec.execution_id,
            "INTERRUPTED",
            error="Correction runtime disappeared; checking its deterministic remote branch",
        )
        self._cleanup_finished(spec.execution_id)
        return self.recover(retry_row, cancel_event, on_change)

    def _request(self, spec):
        repository = spec.repository
        action = spec.action
        read_credentials = "credentials"
        settings = self._repository_settings(repository)
        if action == "corrections" and settings.get("credentials") is None:
            read_credentials = "push_credentials"
        context = DockerRepositoryActionContext(
            control_plane_url=self._settings.control_plane_url,
            configuration=self._worker_configuration(repository, spec.agent, action),
            credential_environment=self._credential_names(repository, spec.agent, action),
            git_username_environment=self._credential_environment(repository, read_credentials, "username_env"),
            git_password_environment=self._credential_environment(repository, read_credentials, "password_env"),
            git_push_username_environment=(
                self._credential_environment(repository, "push_credentials", "username_env", fallback="credentials")
                if action == "corrections" else None
            ),
            git_push_password_environment=(
                self._credential_environment(repository, "push_credentials", "password_env", fallback="credentials")
                if action == "corrections" else None
            ),
        )
        return DockerRepositoryActionRequest(execution=spec, docker=context)

    def _spec(self, job, parent, repository, attempt):
        action_id = job["id"]
        provider = self._agent_provider(job["agent"])
        settings = self._configuration.get("repositories", {}).get(job["repository"], {})
        runtime = settings.get("runtime") if isinstance(settings, Mapping) else None
        test_settings = {
            key: value for key, value in {
                "repository_profile": settings.get("repository_profile", settings.get("test_profile")),
                "python_version": self._configuration.get("python_version"),
                "runtime": runtime,
            }.items() if value is not None
        }
        return RepositoryActionExecutionSpec(
            execution_id=self.execution_id(action_id, attempt),
            action_id=action_id,
            attempt=attempt,
            repository=job["repository"],
            repository_url=repository.git.url or "",
            action=job["action"],
            prompt=job["prompt"],
            agent=job["agent"],
            timeout_minutes=int(job["timeout_minutes"]),
            base_branch=job["base_branch"],
            base_sha=job.get("base_sha"),
            parent_report=parent.get("report") if parent else None,
            test_command=list(repository.test_command),
            repository_test_settings=test_settings,
            agent_provider=provider,
            evaluation=job.get("evaluation"),
        )

    def _credential_names(self, repository, role, action):
        settings = self._repository_settings(repository)
        agent_names = set(self._agent_credential_names(self._agent_provider(role)))
        git_names = set()
        credential_kinds = ["credentials"]
        if action == "corrections":
            credential_kinds.append("push_credentials")
            if settings.get("credentials") is None and settings.get("push_credentials") is not None:
                credential_kinds.remove("credentials")
        for kind in credential_kinds:
            raw = settings.get(kind)
            if raw is None:
                continue
            if not isinstance(raw, Mapping) or raw.keys() != {"username_env", "password_env"}:
                raise ValueError(f"repositories.{repository}.{kind} must define username_env and password_env")
            git_names.update(raw.values())
        runtime_names = set()
        runtime = None
        if action == "corrections":
            runtime = (
                settings.get("runtime")
                if "runtime" in settings
                else self._configuration.get("repository_runtime")
            )
        if isinstance(runtime, Mapping):
            configured_runtime_names = runtime.get("environment", [])
            if not isinstance(configured_runtime_names, list) or any(not isinstance(value, str) for value in configured_runtime_names):
                raise ValueError(f"repositories.{repository}.runtime.environment is invalid")
            runtime_names.update(configured_runtime_names)
        package_names = {
            name for name in self.environment
            if name.startswith(("UV_INDEX_", "PIP_INDEX_", "PACKAGE_"))
        } if action == "corrections" else set()
        if action == "corrections":
            from app.testing.package_indexes import python_package_index_credentials

            package_names.update(python_package_index_credentials(self._configuration, repository))
        names = agent_names | git_names | runtime_names | package_names
        if agent_names & git_names:
            raise ValueError("Repository Git credentials must be separate from agent credentials")
        if agent_names & runtime_names:
            raise ValueError("Repository runtime variables must be separate from agent credentials")
        protected = self._protected_credential_names()
        overlap = names & protected
        if overlap:
            raise ValueError("Repository action worker must not receive control-plane credentials: " + ", ".join(sorted(overlap)))
        for name in names:
            validate_repository_action_environment_name(name)
            if not self.environment.get(name):
                raise ValueError(f"Repository action worker credential {name!r} is empty")
        return sorted(names)

    def _agent_credential_names(self, provider):
        if provider == "codex_cli":
            names = [CodexCliSettings.from_configuration(self._configuration.get("codex_cli")).credential_environment]
        elif provider == "claude_code":
            names = ["ANTHROPIC_API_KEY"]
        else:
            backends = self._configuration.get("cli_backends", {})
            settings = backends.get(provider) if isinstance(backends, Mapping) else None
            names = settings.get("credential_environment", []) if isinstance(settings, Mapping) else []
            if not isinstance(names, list) or any(not isinstance(name, str) for name in names):
                raise ValueError("Configured agent credential_environment is invalid")
        return names

    def _protected_credential_names(self):
        names = set(_PROTECTED_CREDENTIALS)
        database_env = self._configuration.get("database_url_env")
        if isinstance(database_env, str):
            names.add(database_env)
        for key in ("linear", "github", "bitbucket"):
            settings = self._configuration.get(key)
            if isinstance(settings, Mapping) and isinstance(settings.get("token_env"), str):
                names.add(settings["token_env"])
        repositories = self._configuration.get("repositories", {})
        if isinstance(repositories, Mapping):
            for settings in repositories.values():
                publication = settings.get("pull_request") if isinstance(settings, Mapping) else None
                if isinstance(publication, Mapping) and isinstance(publication.get("token_env"), str):
                    names.add(publication["token_env"])
        from app.evaluations.deployments import ci_credential_names
        names.update(ci_credential_names(self._configuration))
        return names

    def _agent_settings(self):
        agents = self._configuration.get("agents", {})
        return agents if isinstance(agents, Mapping) else {}

    def _agent_provider(self, role):
        configured = self._agent_settings().get(role, {})
        return configured.get("backend", "codex_cli") if isinstance(configured, Mapping) else "codex_cli"

    def _repository_settings(self, repository):
        settings = self._configuration.get("repositories", {}).get(repository)
        if not isinstance(settings, Mapping):
            raise ValueError(f"Repository {repository!r} is no longer configured")
        return settings

    def _credential_environment(self, repository, kind, key, *, fallback=None):
        settings = self._repository_settings(repository)
        raw = settings.get(kind)
        if raw is None and fallback:
            raw = settings.get(fallback)
        return raw.get(key) if isinstance(raw, Mapping) else None

    def _worker_configuration(self, repository, role, action):
        source = self._configuration
        repository_settings = self._repository_settings(repository)
        safe_repository_keys = [
            "display_name", "url", "remote_url", "base_branch", "test_command",
            "repository_profile", "test_profile",
        ]
        if action == "corrections":
            safe_repository_keys.extend(("runtime", "credentials", "push_credentials"))
            safe_repository_keys.append("python_package_indexes")
        elif repository_settings.get("credentials") is not None:
            safe_repository_keys.append("credentials")
        safe_repository = {
            key: repository_settings[key]
            for key in safe_repository_keys
            if key in repository_settings
        }
        if (
            action == "corrections"
            and "credentials" not in safe_repository
            and "push_credentials" in safe_repository
        ):
            safe_repository["credentials"] = safe_repository["push_credentials"]
        safe_repository["local_path"] = "/workspace/repository"
        safe_repository.setdefault("remote_url", safe_repository.get("url"))
        agents = self._agent_settings()
        result = {
            "workspace_root": "/workspace/worktrees",
            "repositories": {repository: safe_repository},
            "test_command": source.get("test_command"),
            "python_version": source.get("python_version"),
            "repository_profile": source.get("repository_profile", "python_pytest"),
            "execution": {"backend": "local"},
            "agents": {role: dict(agents.get(role, {"backend": "codex_cli"}))},
        }
        result = {key: value for key, value in result.items() if value is not None}
        for key in ("codex_cli", "claude_code", "cli_backends"):
            if key in source:
                result[key] = source[key]
        if action == "corrections" and "repository_runtime" in source:
            result["repository_runtime"] = source["repository_runtime"]
        if action == "corrections" and "python_package_indexes" in source:
            result["python_package_indexes"] = source["python_package_indexes"]
        if action == "corrections":
            runner = source.get("agent_runner", {})
            result["agent_runner"] = {
                key: runner[key] for key in ("git_author_name", "git_author_email") if key in runner
            }
        return result


class RepositoryActionResultChannel:
    """Validate and persist ordered worker frames against the durable spec."""

    def __init__(self, store, event_token, spec, on_change=None):
        self._store = store
        self._prefix = f"{EVENT_MARKER}{event_token}:"
        self._spec = spec
        self._on_change = on_change
        self._buffer = ""
        self._sequence = 0
        self.result: RepositoryActionWorkerResult | None = None
        self.error: str | None = None
        from app.evaluations.evidence import ScreenshotStore
        self.screenshots = ScreenshotStore(store.database_url) if spec.evaluation and spec.evaluation.environment.evidence.enabled else None

    def receive(self, stream, chunk):
        if stream != "stdout":
            return
        self._buffer += chunk
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            if not line.startswith(self._prefix):
                continue
            try:
                event = RunnerEvent.model_validate_json(line[len(self._prefix):])
            except ValueError:
                continue
            if event.execution_id != self._spec.execution_id or event.sequence <= self._sequence:
                continue
            if event.sequence != self._sequence + 1:
                raise ObservationPaused("Repository action event sequence has a gap")
            if event.type == "repository_action_output":
                try:
                    RepositoryActionOutput.model_validate(event.payload)
                except ValueError as error:
                    raise ObservationPaused("Repository action output is invalid") from error
            if event.type == "evaluation_screenshot":
                # Image bytes never enter durable event/log JSON. Import first; a
                # crash before the metadata event is safe to replay by content ID.
                try:
                    if self.screenshots is None:
                        raise ValueError("Capturas no habilitadas en esta ejecución")
                    metadata = self.screenshots.save(self._spec.action_id, self._spec.execution_id,
                        self._spec.evaluation, event.payload)
                    metadata.pop("expired", None)
                except ValueError:
                    import hashlib
                    import json
                    self.error = "El worker devolvió una captura no válida"
                    metadata = {"rejected": True, "payload_hash": hashlib.sha256(json.dumps(event.payload, sort_keys=True).encode()).hexdigest()}
                except Exception as error:
                    raise ObservationPaused("La captura no pudo persistirse") from error
                event = event.model_copy(update={"payload": metadata})
            try:
                self._store.persist_repository_action_event(self._spec.execution_id, event)
            except Exception as error:
                raise ObservationPaused("Repository action event could not be persisted") from error
            self._sequence = event.sequence
            if event.type == "repository_action_result":
                try:
                    candidate = RepositoryActionWorkerResult.model_validate(event.payload)
                except ValueError:
                    self.error = "Repository action worker returned an invalid result"
                    continue
                if (candidate.execution_id, candidate.action_id, candidate.attempt) != (
                    self._spec.execution_id, self._spec.action_id, self._spec.attempt
                ):
                    self.error = "Repository action result does not match its execution"
                    continue
                if self._spec.base_sha and candidate.base_sha != self._spec.base_sha:
                    self.error = "Repository action result does not match its pinned revision"
                    continue
                if candidate.status == "SUCCESS" and self._spec.action == "corrections" and not candidate.branch_pushed:
                    self.error = "Successful repository correction did not push its branch"
                    continue
                if candidate.status == "SUCCESS" and self._spec.action != "corrections" and candidate.branch_pushed:
                    self.error = "Repository analysis unexpectedly pushed a branch"
                    continue
                if candidate.status == "SUCCESS" and self._spec.evaluation is not None:
                    from app.evaluations.models import parse_result
                    try:
                        functional_result = parse_result(candidate.report, self._spec.evaluation)
                        if self.screenshots is not None:
                            self.screenshots.require_criteria(self._spec.action_id, functional_result.evidence_criteria)
                    except ValueError:
                        self.error = "Invalid functional evaluation result"
                        continue
                self.result = candidate
            elif event.type == "repository_action_progress":
                change = event.payload.get("change")
                if isinstance(change, dict) and self._on_change:
                    self._on_change(change)
            elif event.type == "repository_action_output":
                # Already validated and persisted in sequence above. It is not a report.
                continue
            elif event.type == "evaluation_screenshot":
                continue
            else:
                self.error = "Repository action worker emitted an unsupported event"
        if len(self._buffer) > 1_000_000:
            raise ObservationPaused("Repository action log frame exceeds the supported limit")

