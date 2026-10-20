"""Docker runtime adapter for provider-neutral repository actions."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
from datetime import UTC, datetime
from pathlib import Path
from threading import Event

from app.repositories.action_runtime import DockerRepositoryActionSettings
from app.runtime.async_bridge import run_coroutine_sync
from app.runtime.process_runner import (
    ProcessCancelled,
    ProcessRequest,
    ProcessRunner,
    RunCancelled,
)
from app.runtime.environment import repository_command_environment
from app.runtime.task_runtime import ObservationPaused, RuntimeHandle, RuntimeStatus


class DockerRepositoryActionRuntime:
    runtime_backend = "docker"

    def __init__(self, config_root, settings, *, environment=None,
                 shutdown_event=None, process_runner=None):
        self._config_root = Path(config_root).resolve()
        self._settings = settings
        self._environment = dict(os.environ if environment is None else environment)
        self._runner = process_runner or ProcessRunner(cancel_event=shutdown_event)

    @classmethod
    def settings_from_configuration(cls, configuration):
        common = configuration.get("agent_runner", {})
        values = {
            key: common[key]
            for key in ("image", "control_plane_url", "timeout_seconds", "executable")
            if key in common
        }
        return DockerRepositoryActionSettings.model_validate(values)

    def _command(self, args, *, env=None, on_output=None, cancel_event=None, timeout=None):
        try:
            return run_coroutine_sync(self._runner.run(ProcessRequest(
                executable=self._settings.executable,
                args=args,
                cwd=self._config_root,
                env=env,
                on_output=on_output,
                cancel_event=cancel_event,
                timeout_seconds=timeout,
            )))
        except RunCancelled:
            raise
        except ProcessCancelled as error:
            raise ObservationPaused("Server stopped observing Docker repository action") from error

    def launch(self, request, issue_bootstrap_token):
        spec = request.execution
        existing = self.find(spec)
        if existing is not None:
            return existing
        event_token = secrets.token_urlsafe(24)
        runtime_token = issue_bootstrap_token()
        name = _container_name(spec.execution_id, spec.attempt)
        args = [
            "create", "--init", "--read-only", "--name", name,
            "--add-host", "host.docker.internal:host-gateway",
            "--tmpfs", "/workspace:rw,nosuid,nodev,exec,size=8g,uid=10001,gid=10001",
            "--tmpfs", "/tmp:rw,nosuid,nodev,size=1g",
            "--tmpfs", "/home/runner:rw,nosuid,nodev,size=512m,uid=10001,gid=10001",
            "--label", f"frog-repository-action.execution={spec.execution_id}",
            "--label", f"frog-repository-action.attempt={spec.attempt}",
            "--label", f"frog-repository-action.event-token={event_token}",
        ]
        for variable in request.docker.credential_environment:
            value = self._environment.get(variable)
            if not value:
                raise ValueError(f"Repository action worker credential {variable!r} is empty")
            args.extend(("--env", variable))
        args.extend((
            "--env", "FROG_RUNTIME_TOKEN", "--entrypoint", "python",
            self._settings.image,
            "-m", "app.repository_action_runner",
            f"--execution-id={spec.execution_id}",
            f"--control-plane-url={self._settings.control_plane_url}",
            f"--event-token={event_token}",
            "--cancel-file=/tmp/frog-repository-action-cancel",
        ))
        environment = repository_command_environment(self._environment)
        for variable in request.docker.credential_environment:
            environment[variable] = self._environment[variable]
        environment["FROG_RUNTIME_TOKEN"] = runtime_token
        try:
            result = self._command(args, env=environment)
        except ObservationPaused:
            existing = self.find(spec)
            if existing is not None:
                return existing
            raise
        if result.exit_code != 0:
            existing = self.find(spec)
            if existing is not None:
                return existing
            raise ObservationPaused("Docker repository action container creation failed: " + result.stderr[-2000:])
        runtime_id = result.stdout.strip()
        if not _valid_container_id(runtime_id):
            raise ObservationPaused("Docker returned an invalid repository action runtime ID")
        return RuntimeHandle("docker", runtime_id, {
            "event_token": event_token,
            "created_at": datetime.now(UTC).isoformat(),
            "timeout_seconds": self._settings.timeout_seconds,
        })

    def _inspect(self, runtime_id):
        result = self._command(["inspect", "--type", "container", runtime_id])
        if result.exit_code != 0:
            if "no such" in result.stderr.lower():
                return None
            raise ObservationPaused("Docker repository action inspect is unavailable")
        try:
            values = json.loads(result.stdout)
            if not isinstance(values, list) or len(values) != 1:
                raise ValueError
            return values[0]
        except (ValueError, TypeError, json.JSONDecodeError) as error:
            raise ObservationPaused("Docker returned invalid repository action metadata") from error

    def find(self, spec):
        info = self._inspect(_container_name(spec.execution_id, spec.attempt))
        if info is None:
            return None
        labels = info.get("Config", {}).get("Labels", {})
        if labels.get("frog-repository-action.execution") != spec.execution_id or labels.get(
            "frog-repository-action.attempt"
        ) != str(spec.attempt):
            raise ValueError("Named Docker container belongs to another repository action")
        event_token = labels.get("frog-repository-action.event-token")
        if not isinstance(event_token, str) or not event_token:
            raise ValueError("Docker repository action has no recoverable event channel")
        return RuntimeHandle("docker", info["Id"], {
            "event_token": event_token,
            "created_at": info["Created"],
            "timeout_seconds": self._settings.timeout_seconds,
        })

    def status(self, runtime_id):
        info = self._inspect(runtime_id)
        if info is None:
            return RuntimeStatus("MISSING")
        state = info["State"]
        if state["Status"] == "created":
            return RuntimeStatus("CREATED")
        if state.get("Running") or state["Status"] in {"paused", "restarting"}:
            return RuntimeStatus("RUNNING")
        code = state.get("ExitCode")
        error = "Container killed by OOM" if state.get("OOMKilled") else state.get("Error") or None
        return RuntimeStatus("SUCCEEDED" if code == 0 else "FAILED", code, error)

    def observe(self, handle, on_output, cancel_event: Event | None = None):
        current = self.status(handle.runtime_id)
        if current.state == "MISSING":
            return current
        if current.state == "CREATED":
            started = self._command(["start", handle.runtime_id])
            if started.exit_code != 0:
                raise ObservationPaused("Docker repository action start failed")
        timeout = handle.metadata.get("timeout_seconds", self._settings.timeout_seconds)
        if timeout is not None:
            created = datetime.fromisoformat(handle.metadata["created_at"].replace("Z", "+00:00"))
            timeout = max(0.01, timeout - (datetime.now(UTC) - created).total_seconds())
        try:
            result = self._command(["logs", "--follow", handle.runtime_id],
                on_output=on_output, cancel_event=cancel_event, timeout=timeout)
        except RunCancelled:
            self.cancel(handle.runtime_id)
            raise
        if result.timed_out:
            self.cancel(handle.runtime_id)
            return RuntimeStatus("FAILED", error="Repository action exceeded its configured timeout")
        current = self.status(handle.runtime_id)
        if result.exit_code != 0 and current.state != "MISSING":
            raise ObservationPaused("Docker repository action logs are unavailable")
        if current.state in {"CREATED", "RUNNING"}:
            raise ObservationPaused("Docker log observation stopped before the action completed")
        return current

    def cancel(self, runtime_id):
        if self.status(runtime_id).state in {"CREATED", "RUNNING"}:
            result = run_coroutine_sync(ProcessRunner().run(ProcessRequest(
                executable=self._settings.executable,
                args=["kill", runtime_id],
                cwd=self._config_root,
            )))
            if result.exit_code != 0 and self.status(runtime_id).state == "RUNNING":
                raise ObservationPaused("Could not cancel Docker repository action")

    def cleanup(self, runtime_id):
        current = self.status(runtime_id)
        if current.state == "RUNNING":
            raise ValueError("Cannot clean up a running repository action")
        if current.state != "MISSING":
            result = self._command(["rm", runtime_id])
            if result.exit_code != 0:
                raise ObservationPaused("Could not clean up Docker repository action")


def _container_name(execution_id: str, attempt: int) -> str:
    identity = hashlib.sha256(f"{execution_id}:{attempt}".encode("utf-8")).hexdigest()[:24]
    return "frog-repository-action-" + identity


def _valid_container_id(value: str) -> bool:
    return len(value) == 64 and all(character in "0123456789abcdef" for character in value)
