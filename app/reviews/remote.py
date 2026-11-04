"""Persist and supervise remote reviews independently of runtime technology."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from collections.abc import Callable, Mapping
from typing import Any

from app.agents.codex_cli import CodexCliSettings
from app.reviews.runtime import (
    DockerReviewContext,
    DockerReviewRequest,
    ReviewExecutionSpec,
    ReviewSnapshotInput,
    ReviewWorkerResult,
    workflow_version,
)
from app.reviews.settings import (
    RemoteReviewSettings,
    _validate_environment_name,
    _validate_repository_url,
)
from app.reviews.task_runtime import ReviewRuntimeBackend
from app.runtime.events import EVENT_MARKER, RunnerEvent
from app.runtime.input import stage_review_runtime_input, validate_control_plane_url
from app.runtime.process_runner import RunCancelled
from app.runtime.redaction import redact_output, redactions
from app.runtime.task_runtime import ObservationPaused, RuntimeHandle
from app.storage.persistence import RunStore
from app.workflows.models import Workflow

LOGGER = logging.getLogger(__name__)


class RemoteReviewRunner:
    """Durable review lifecycle independent of its remote runtime provider."""

    def __init__(self, configuration: Mapping[str, Any], store: RunStore,
                 settings: RemoteReviewSettings, runtime: ReviewRuntimeBackend, *,
                 environment: Mapping[str, str] | None = None,
                 shutdown_event: threading.Event | None = None) -> None:
        self._configuration = dict(configuration)
        self._store = store
        validate_control_plane_url(settings.control_plane_url)
        self._settings = settings
        self._runtime: ReviewRuntimeBackend = runtime
        self.runtime_backend = runtime.runtime_backend
        self._environment = dict(os.environ if environment is None else environment)
        self._shutdown_event = shutdown_event
        self._execution_lock = threading.RLock()

    def run(
        self,
        repository_url: str,
        snapshot,
        workflow: Workflow,
        cancel_event: threading.Event | None = None,
        on_change: Callable[[dict], None] | None = None,
    ) -> ReviewWorkerResult:
        with self._execution_lock:
            return self._run_locked(repository_url, snapshot, workflow, cancel_event, on_change)

    def _run_locked(
        self,
        repository_url: str,
        snapshot,
        workflow: Workflow,
        cancel_event: threading.Event | None = None,
        on_change: Callable[[dict], None] | None = None,
    ) -> ReviewWorkerResult:
        _validate_repository_url(repository_url)
        if self._shutdown_event is not None and self._shutdown_event.is_set():
            raise RuntimeError("Remote review runner is shutting down")
        credentials = self._credential_names()
        forbidden = self._protected_credential_names()
        if set(credentials) & forbidden:
            raise ValueError("Review worker credentials must not include forge API credentials")
        redactions.register_authentication_environment(
            self._environment,
            names=tuple(credentials),
            purpose="Remote PR review runtime credentials",
        )
        portable_snapshot = ReviewSnapshotInput.from_snapshot(snapshot)
        version = workflow_version(workflow)
        prior = self._store.latest_review_execution(
            snapshot.identity,
            snapshot_input=portable_snapshot.model_dump(mode="json"),
            workflow_version=version,
            repository_url=repository_url,
        )
        if prior is not None and prior["status"] == "SUCCESS" and prior.get("result"):
            if prior.get("runtime_cleaned_at") is None:
                self._cleanup_finished(prior["execution_id"])
            return ReviewWorkerResult.model_validate(prior["result"])
        if prior is not None and prior["status"] in {"QUEUED", "RUNNING"}:
            resumed = self.recover(prior, cancel_event)
            if resumed is not None:
                return resumed
        attempt = int(prior["attempt"]) + 1 if prior is not None else 1
        identity_payload = json.dumps(
            [snapshot.identity.source, snapshot.identity.connection_id,
             snapshot.identity.repository_id, snapshot.identity.pull_request_id,
             repository_url, portable_snapshot.model_dump(mode="json"), version],
            sort_keys=True,
            separators=(",", ":"),
        )
        execution_id = f"review-{hashlib.sha256(identity_payload.encode()).hexdigest()[:24]}-{attempt}"
        spec = ReviewExecutionSpec(
            execution_id=execution_id,
            attempt=attempt,
            repository_url=repository_url,
            snapshot=portable_snapshot,
            workflow_id=workflow.name,
            workflow_version=version,
            workflow=workflow,
            reviewer_provider=self._reviewer_provider(),
        )
        worker_config = self._worker_configuration()
        context = DockerReviewContext(
            control_plane_url=self._settings.control_plane_url,
            configuration=worker_config,
            credential_environment=credentials,
            git_username_environment=(
                self._settings.git_credentials["username_env"]
                if self._settings.git_credentials else None
            ),
            git_password_environment=(
                self._settings.git_credentials["password_env"]
                if self._settings.git_credentials else None
            ),
        )
        request = DockerReviewRequest(execution=spec, docker=context)
        identity = snapshot.identity
        self._store.create_review_execution(
            execution_id,
            identity,
            attempt,
            spec.model_dump(mode="json"),
        )
        self._store.mark_review_runtime_backend(execution_id, self.runtime_backend)
        try:
            handle = self._runtime.launch(request, lambda: stage_review_runtime_input(self._store, request))
            self._store.attach_review_runtime(execution_id, handle.runtime_id, handle.metadata,
                                             backend=self.runtime_backend)
            return self._complete(spec, handle, cancel_event, on_change)
        except ObservationPaused:
            # The Job/container may have been created even if its response was lost.
            raise
        except RunCancelled:
            self._store.finish_review_execution(execution_id, "CANCELLED", error="Review cancelled")
            self._cleanup_finished(execution_id)
            raise
        except Exception as error:
            # Preserve launched runtimes if observing or persisting their output
            # failed; cleanup is legal only after a durable terminal result.
            raise ObservationPaused("Review supervision requires recovery") from error

    def _complete(self, spec, handle, cancel_event=None, on_change=None):
        channel = ReviewResultChannel(handle.metadata["event_token"], spec, on_change)
        outcome = self._runtime.observe(handle, channel.receive, cancel_event)
        if outcome.state == "MISSING":
            self._store.finish_review_execution(spec.execution_id, "INTERRUPTED", error=outcome.error)
            self._cleanup_finished(spec.execution_id)
            return ReviewWorkerResult(execution_id=spec.execution_id, status="FAILED",
                base_sha=spec.snapshot.base_sha, head_sha=spec.snapshot.head_sha,
                error=outcome.error or "Review runtime was not found")
        result = channel.result
        if (result is None or channel.error
                or (outcome.state != "SUCCEEDED" and result.status == "SUCCESS")):
            result = ReviewWorkerResult(execution_id=spec.execution_id, status="FAILED",
                base_sha=spec.snapshot.base_sha, head_sha=spec.snapshot.head_sha,
                error=channel.error or outcome.error or "Review worker exited without a successful result")
        self._store.finish_review_execution(spec.execution_id, result.status,
            result=result.model_dump(mode="json"), error=result.error)
        self._cleanup_finished(spec.execution_id)
        return result

    def _cleanup_finished(self, execution_id):
        row = self._store.get_review_execution(execution_id)
        if row and row.get("runtime_id"):
            self._runtime.cleanup(row["runtime_id"])
        self._store.mark_review_runtime_cleaned(execution_id)

    def recover(self, row, cancel_event=None):
        with self._execution_lock:
            # Recovery must not observe stale startup state after a poll completed it.
            row = self._store.get_review_execution(row["execution_id"])
            if row["runtime_backend"] != self.runtime_backend:
                raise ObservationPaused("Review runtime backend differs from configured backend")
            if row["status"] not in {"QUEUED", "RUNNING"}:
                self._cleanup_finished(row["execution_id"])
                return ReviewWorkerResult.model_validate(row["result"]) if row.get("result") else None
            spec = ReviewExecutionSpec.model_validate_json(json.dumps(row["spec"]))
            handle = (RuntimeHandle(self.runtime_backend, row["runtime_id"], row["runtime_metadata"])
                      if row.get("runtime_id") and row.get("runtime_metadata") else self._runtime.find(spec))
            if handle is None:
                self._store.finish_review_execution(spec.execution_id, "INTERRUPTED", error="Review runtime was not found")
                self._store.mark_review_runtime_cleaned(spec.execution_id)
                return None
            self._store.attach_review_runtime(spec.execution_id, handle.runtime_id, handle.metadata,
                                             backend=self.runtime_backend)
            try:
                return self._complete(spec, handle, cancel_event)
            except RunCancelled:
                self._store.finish_review_execution(spec.execution_id, "CANCELLED", error="Review cancelled")
                self._cleanup_finished(spec.execution_id)
                raise

    def _reviewer_provider(self) -> str:
        agents = self._configuration.get("agents", {})
        reviewer = agents.get("reviewer", {}) if isinstance(agents, Mapping) else {}
        return reviewer.get("backend", "codex_cli") if isinstance(reviewer, Mapping) else "codex_cli"

    def _credential_names(self) -> list[str]:
        names: list[str] = []
        git = self._settings.git_credentials
        git_names = {git["username_env"], git["password_env"]} if git else set()
        provider = self._reviewer_provider()
        if provider == "codex_cli":
            names.append(CodexCliSettings.from_configuration(self._configuration.get("codex_cli")).credential_environment)
        elif provider == "claude_code":
            names.append("ANTHROPIC_API_KEY")
        else:
            adapters = self._configuration.get("cli_backends", {})
            settings = adapters.get(provider) if isinstance(adapters, Mapping) else None
            if isinstance(settings, Mapping):
                raw = settings.get("credential_environment", [])
                if not isinstance(raw, list) or any(not isinstance(name, str) for name in raw):
                    raise ValueError("Configured reviewer credential_environment is invalid")
                names.extend(raw)
        if git_names & set(names):
            raise ValueError("Git read credentials must be separate from reviewer credentials")
        names = list(dict.fromkeys([*sorted(git_names), *names]))
        for name in names:
            _validate_environment_name(name)
            if not self._environment.get(name):
                raise ValueError(f"Review worker credential {name!r} is empty")
        return names

    def _protected_credential_names(self) -> set[str]:
        names: set[str] = set()
        names.update({
            "DATABASE_URL",
            "GITHUB_TOKEN",
            "KUBECONFIG",
            "JIRA_URL",
            "JIRA_TOKEN",
            "LINEAR_API_KEY",
            "BITBUCKET_USERNAME",
            "BITBUCKET_EMAIL",
            "BITBUCKET_API_TOKEN",
            "BITBUCKET_TOKEN",
        })
        database_env = self._configuration.get("database_url_env")
        if isinstance(database_env, str):
            names.add(database_env)
        linear = self._configuration.get("linear")
        if isinstance(linear, Mapping) and isinstance(linear.get("token_env"), str):
            names.add(linear["token_env"])
        for source in ("github", "bitbucket"):
            settings = self._configuration.get(source)
            if isinstance(settings, Mapping) and isinstance(settings.get("token_env"), str):
                names.add(settings["token_env"])
        repositories = self._configuration.get("repositories", {})
        if isinstance(repositories, Mapping):
            for repository in repositories.values():
                publication = repository.get("pull_request") if isinstance(repository, Mapping) else None
                if isinstance(publication, Mapping) and isinstance(publication.get("token_env"), str):
                    names.add(publication["token_env"])
        from app.evaluations.deployments import ci_credential_names
        names.update(ci_credential_names(self._configuration))
        return names

    def _worker_configuration(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            key: self._configuration[key]
            for key in ("agents", "codex_cli", "claude_code", "cli_backends")
            if key in self._configuration
        }
        agents = result.get("agents")
        if isinstance(agents, Mapping):
            result["agents"] = {"reviewer": dict(agents.get("reviewer", {"backend": "codex_cli"}))}
        result["execution"] = {"backend": "local"}
        return result



class ReviewResultChannel:
    """Validate untrusted log frames against the exact durable review spec."""

    def __init__(self, event_token, spec, on_change=None):
        self._prefix = f"{EVENT_MARKER}{event_token}:"
        self._spec = spec
        self._on_change = on_change
        self._buffer = ""
        self._sequence = 0
        self.result = None
        self.error: str | None = None

    def receive(self, stream, chunk):
        if stream == "stderr":
            LOGGER.warning("Review worker diagnostic execution_id=%s: %s",
                           self._spec.execution_id, redact_output(chunk)[-8192:])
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
            if event.type == "review_result":
                try:
                    candidate = ReviewWorkerResult.model_validate(event.payload)
                except ValueError:
                    self.error = "Review worker returned an invalid result"
                else:
                    if (candidate.execution_id, candidate.base_sha, candidate.head_sha) != (
                        self._spec.execution_id, self._spec.snapshot.base_sha, self._spec.snapshot.head_sha
                    ):
                        self.error = "Review result does not match execution and revision"
                    else:
                        self.result = candidate
            elif event.type == "review_progress" and self._on_change:
                change = event.payload.get("change")
                if isinstance(change, dict):
                    self._on_change(change)
            self._sequence = event.sequence
        if len(self._buffer) > 1_000_000:
            raise ObservationPaused("Review log frame exceeds the supported limit")
