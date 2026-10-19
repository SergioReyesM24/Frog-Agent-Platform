"""Run provider-neutral PR reviews in disposable Docker containers."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import threading
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from app.agents.codex_cli import CodexCliSettings
from app.reviews.runtime import (
    DockerReviewContext,
    DockerReviewRequest,
    ReviewExecutionSpec,
    ReviewSnapshotInput,
    ReviewWorkerResult,
    workflow_version,
)
from app.runtime.events import EVENT_MARKER, RunnerEvent
from app.runtime.input import stage_review_runtime_input, validate_control_plane_url
from app.runtime.process_runner import ProcessRequest, ProcessRunner, RunCancelled
from app.runtime.redaction import redact_output, redactions
from app.storage.persistence import RunStore
from app.workflows.models import Workflow


class DockerReviewSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    image: str = "frog-agent-runner:latest"
    executable: str = "docker"
    control_plane_url: str = "http://host.docker.internal:8000"
    timeout_seconds: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    git_credentials: dict[str, str] | None = None

    @classmethod
    def from_configuration(cls, configuration: Mapping[str, Any]) -> DockerReviewSettings:
        common = configuration.get("agent_runner", {})
        review = configuration.get("review_runner", {})
        if not isinstance(common, Mapping) or not isinstance(review, Mapping):
            raise TypeError("agent_runner and review_runner must be objects")
        values = {
            key: common[key]
            for key in ("image", "executable", "control_plane_url", "timeout_seconds")
            if key in common
        }
        values.update({key: value for key, value in review.items() if key != "backend"})
        if "control_plane_url" not in values:
            values["control_plane_url"] = common.get(
                "control_plane_url", "http://host.docker.internal:8000"
            )
        settings = cls.model_validate(values)
        validate_control_plane_url(settings.control_plane_url)
        credentials = settings.git_credentials
        if credentials is not None:
            if credentials.keys() != {"username_env", "password_env"}:
                raise ValueError("review_runner.git_credentials requires username_env and password_env")
            for name in credentials.values():
                _validate_environment_name(name)
            if credentials["username_env"] == credentials["password_env"]:
                raise ValueError("Review Git username and password variables must differ")
        if not settings.image.strip() or not settings.executable.strip():
            raise ValueError("Review Docker image and executable must be nonempty")
        return settings


class DockerReviewRunner:
    """Clone a pinned review snapshot in an isolated, read-only-root container."""

    runtime_backend = "docker"

    def __init__(
        self,
        configuration: Mapping[str, Any],
        config_root: Path,
        store: RunStore,
        *,
        settings: DockerReviewSettings | None = None,
        environment: Mapping[str, str] | None = None,
        process_runner: ProcessRunner | None = None,
        shutdown_event: threading.Event | None = None,
    ) -> None:
        self._configuration = dict(configuration)
        self._config_root = config_root.resolve()
        self._store = store
        self._settings = settings or DockerReviewSettings.from_configuration(configuration)
        self._environment = dict(os.environ if environment is None else environment)
        self._process_runner = process_runner or ProcessRunner(cancel_event=shutdown_event)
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
            raise RuntimeError("Review Docker runner is shutting down")
        credentials = self._credential_names()
        forbidden = self._protected_credential_names()
        if set(credentials) & forbidden:
            raise ValueError("Review worker credentials must not include forge API credentials")
        redactions.register_authentication_environment(
            self._environment,
            names=tuple(credentials),
            purpose="Docker PR review runtime credentials",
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
            return ReviewWorkerResult.model_validate(prior["result"])
        if prior is not None and prior["status"] == "RUNNING" and prior.get("runtime_id"):
            event_token = (prior.get("runtime_metadata") or {}).get("event_token")
            if isinstance(event_token, str) and event_token:
                resumed = self._observe(
                    prior["runtime_id"], event_token, prior["execution_id"], cancel_event,
                    created_at=(prior.get("runtime_metadata") or {}).get("created_at"),
                    timeout_seconds=(prior.get("runtime_metadata") or {}).get("timeout_seconds"),
                )
                self._store.finish_review_execution(
                    prior["execution_id"], resumed.status,
                    result=resumed.model_dump(mode="json"), error=resumed.error,
                )
                self._cleanup(prior["runtime_id"])
                self._store.mark_review_runtime_cleaned(prior["execution_id"])
                return resumed
        if prior is not None and prior["status"] in {"QUEUED", "RUNNING"}:
            self._store.finish_review_execution(
                prior["execution_id"], "INTERRUPTED", error="Review runtime identity was lost"
            )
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
        event_token = secrets.token_urlsafe(24)
        runtime_token = stage_review_runtime_input(self._store, request)
        container_name = f"frog-review-{execution_id[:20]}"
        try:
            self._store.mark_review_runtime_backend(execution_id, "docker")
            runtime_id = self._create_container(
                container_name, spec.execution_id, event_token, runtime_token, credentials
            )
            metadata = {
                "event_token": event_token,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "timeout_seconds": self._settings.timeout_seconds,
            }
            self._store.attach_review_runtime(execution_id, runtime_id, metadata)
            result = self._observe(
                runtime_id, event_token, execution_id, cancel_event,
                created_at=metadata["created_at"],
                timeout_seconds=metadata["timeout_seconds"],
                on_change=on_change,
            )
            self._store.finish_review_execution(
                execution_id,
                result.status,
                result=result.model_dump(mode="json"),
                error=result.error,
            )
            return result
        except RunCancelled:
            self._store.finish_review_execution(execution_id, "CANCELLED", error="Review cancelled")
            raise
        except Exception as error:
            self._store.finish_review_execution(
                execution_id, "FAILED", error=redact_output(str(error))[-4000:]
            )
            raise
        finally:
            row = self._store.get_review_execution(execution_id)
            if row and row.get("runtime_id"):
                self._cleanup(row["runtime_id"])
            self._store.mark_review_runtime_cleaned(execution_id)

    def recover(
        self,
        row: Mapping[str, Any],
        cancel_event: threading.Event | None = None,
    ) -> ReviewWorkerResult | None:
        """Observe a previously launched container and persist its final result."""
        with self._execution_lock:
            execution_id = row["execution_id"]
            runtime_id = row.get("runtime_id")
            metadata = row.get("runtime_metadata") or {}
            if row.get("status") not in {"QUEUED", "RUNNING"}:
                if runtime_id:
                    self._cleanup(runtime_id)
                self._store.mark_review_runtime_cleaned(execution_id)
                return (
                    ReviewWorkerResult.model_validate(row["result"])
                    if row.get("result")
                    else None
                )
            if not runtime_id:
                recovered = self._find_container(execution_id)
                if recovered is not None:
                    runtime_id, metadata = recovered
                    self._store.attach_review_runtime(execution_id, runtime_id, metadata)
                else:
                    if row.get("status") in {"QUEUED", "RUNNING"}:
                        self._store.finish_review_execution(
                            execution_id, "INTERRUPTED", error="Review container was not found"
                        )
                    self._store.mark_review_runtime_cleaned(execution_id)
                    return None
            if not metadata.get("event_token"):
                if row.get("status") in {"QUEUED", "RUNNING"}:
                    self._store.finish_review_execution(
                        execution_id, "INTERRUPTED", error="Review runtime identity was lost"
                    )
                self._cleanup(runtime_id)
                self._store.mark_review_runtime_cleaned(execution_id)
                return None
            try:
                result = self._observe(
                    runtime_id,
                    metadata["event_token"],
                    execution_id,
                    cancel_event or self._shutdown_event,
                    created_at=metadata.get("created_at"),
                    timeout_seconds=metadata.get("timeout_seconds"),
                    on_change=None,
                )
                self._store.finish_review_execution(
                    execution_id,
                    result.status,
                    result=result.model_dump(mode="json"),
                    error=result.error,
                )
                return result
            except RunCancelled:
                return None
            except Exception as error:
                current = self._store.get_review_execution(execution_id)
                if current is not None and current["status"] in {"QUEUED", "RUNNING"}:
                    self._store.finish_review_execution(
                        execution_id,
                        "FAILED",
                        error=redact_output(str(error))[-4000:],
                    )
                raise
            finally:
                current = self._store.get_review_execution(execution_id)
                if current is not None and current["status"] not in {"QUEUED", "RUNNING"}:
                    self._cleanup(runtime_id)
                    self._store.mark_review_runtime_cleaned(execution_id)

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
        return names

    def _worker_configuration(self) -> dict[str, Any]:
        result = {
            key: self._configuration[key]
            for key in ("agents", "codex_cli", "cli_backends")
            if key in self._configuration
        }
        agents = result.get("agents")
        if isinstance(agents, Mapping):
            result["agents"] = {"reviewer": dict(agents.get("reviewer", {"backend": "codex_cli"}))}
        result["execution"] = {"backend": "local"}
        return result

    def _create_container(self, name, execution_id, event_token, runtime_token, credentials) -> str:
        args = [
            "create", "--init", "--read-only", "--name", name,
            "--add-host", "host.docker.internal:host-gateway",
            "--tmpfs", "/workspace:rw,nosuid,nodev,exec,size=8g,uid=10001,gid=10001",
            "--tmpfs", "/tmp:rw,nosuid,nodev,size=1g",
            "--tmpfs", "/home/runner:rw,nosuid,nodev,size=512m,uid=10001,gid=10001",
        ]
        for env_name in credentials:
            args.extend(("--env", env_name))
        args.extend((
            "--label", f"frog-review.execution={execution_id}",
            "--label", f"frog-review.event-token={event_token}",
            "--env", "FROG_RUNTIME_TOKEN",
            "--entrypoint", "python", self._settings.image,
            "-m", "app.review_runner",
            "--execution-id", execution_id,
            "--control-plane-url", self._settings.control_plane_url,
            "--event-token", event_token,
        ))
        environment = dict(self._environment)
        environment["FROG_RUNTIME_TOKEN"] = runtime_token
        result = self._run_docker(args, env=environment)
        if result.exit_code != 0:
            raise RuntimeError("Docker review container creation failed: " + result.stderr[-2000:])
        runtime_id = result.stdout.strip()
        if not re.fullmatch(r"[0-9a-f]{64}", runtime_id):
            raise RuntimeError("Docker returned an invalid review container ID")
        return runtime_id

    def _observe(
        self,
        runtime_id,
        event_token,
        execution_id,
        cancel_event,
        *,
        created_at=None,
        timeout_seconds=None,
        on_change: Callable[[dict], None] | None = None,
    ):
        state = self._run_docker(["inspect", "--format", "{{.State.Status}}", runtime_id])
        if state.exit_code != 0:
            raise RuntimeError("Could not inspect Docker review container")
        if state.stdout.strip() == "created":
            started = self._run_docker(["start", runtime_id])
            if started.exit_code != 0:
                raise RuntimeError("Could not start Docker review container")
        prefix = f"{EVENT_MARKER}{event_token}:"
        buffer = ""
        result_payload = None

        def receive(stream: str, chunk: str) -> None:
            nonlocal buffer, result_payload
            if stream != "stdout":
                return
            buffer += chunk
            while "\n" in buffer:
                line, buffer = buffer.split("\n", 1)
                if prefix not in line:
                    continue
                try:
                    event = RunnerEvent.model_validate_json(line[line.index(prefix) + len(prefix):])
                except ValueError:
                    continue
                if event.execution_id != execution_id:
                    continue
                if event.type == "review_progress":
                    change = event.payload.get("change")
                    if on_change is not None and isinstance(change, dict):
                        on_change(change)
                elif event.type == "review_result":
                    candidate = ReviewWorkerResult.model_validate(event.payload)
                    if candidate.execution_id != execution_id:
                        raise ValueError("Review result belongs to another execution")
                    result_payload = candidate
            if len(buffer) > 1_000_000:
                buffer = buffer[-1_000_000:]

        timeout = timeout_seconds
        if timeout is not None and created_at:
            created = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
            timeout = max(0.01, timeout - (datetime.now(timezone.utc) - created).total_seconds())
        logs = self._run_docker(["logs", "--follow", runtime_id], on_output=receive,
                                cancel_event=cancel_event, timeout=timeout)
        if logs.timed_out:
            self._run_docker(["kill", runtime_id])
            raise TimeoutError("Docker review exceeded its configured timeout")
        if result_payload is None:
            code = self._run_docker(["wait", runtime_id])
            raise RuntimeError(f"Review container exited without a valid result (exit {code.stdout.strip()})")
        return result_payload

    def _cleanup(self, runtime_id: str) -> None:
        self._run_docker(["rm", "--force", runtime_id])

    def _find_container(self, execution_id: str):
        name = f"frog-review-{execution_id[:20]}"
        inspected = self._run_docker(["inspect", name])
        if inspected.exit_code != 0:
            return None
        try:
            values = json.loads(inspected.stdout)
            info = values[0]
            labels = info["Config"]["Labels"]
            if labels.get("frog-review.execution") != execution_id:
                raise ValueError("Review container name belongs to another execution")
            event_token = labels.get("frog-review.event-token")
            if not isinstance(event_token, str) or not event_token:
                raise ValueError("Review container has no event channel label")
            metadata = {
                "event_token": event_token,
                "created_at": info["Created"],
                "timeout_seconds": self._settings.timeout_seconds,
            }
            return info["Id"], metadata
        except (KeyError, IndexError, TypeError, json.JSONDecodeError) as error:
            raise RuntimeError("Docker returned invalid review container metadata") from error

    def _run_docker(self, args, *, env=None, on_output=None, cancel_event=None, timeout=None):
        from app.runtime.async_bridge import run_coroutine_sync

        return run_coroutine_sync(self._process_runner.run(ProcessRequest(
            executable=self._settings.executable,
            args=args,
            cwd=self._config_root,
            env=env,
            on_output=on_output,
            cancel_event=cancel_event,
            timeout_seconds=timeout,
        )))


def _validate_repository_url(value: str) -> None:
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Docker PR review requires a portable HTTPS repository URL")


def _validate_environment_name(name: str) -> None:
    if not isinstance(name, str) or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) is None:
        raise ValueError("Review runtime environment names must be valid identifiers")
