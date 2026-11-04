"""Launch complete AgentRunner workflows in disposable Linux containers."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from typing import Any, Literal

from pydantic import Field, field_validator

from app.run_registry import RunRegistry
from app.runtime.agent_runner import (
    AgentExecutionSpec,
    DockerRunnerContext,
    LocalRunnerContext,
)
from app.runtime.async_bridge import run_coroutine_sync
from app.runtime.process_runner import (
    ProcessCancelled,
    ProcessRequest,
    ProcessResult,
    ProcessRunner,
    RunCancelled,
)
from app.runtime.redaction import redact_output
from app.runtime.task_runtime import ObservationPaused, RuntimeHandle, RuntimeStatus
from app.storage.persistence import RunStore

LOGGER = logging.getLogger(__name__)
_ENVIRONMENT_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


from app.runtime.task_input import (
    RemoteTaskInput,
    RemoteTaskSettings,
    _json_mapping,
)


class DockerRunnerSettings(RemoteTaskSettings):
    backend: Literal["docker"] = "docker"
    executable: str = "docker"
    cpus: float = Field(default=2.0, gt=0, allow_inf_nan=False)
    memory: str = Field(default="4g", min_length=1, max_length=16)
    pids_limit: int = Field(default=256, gt=0)

    @field_validator("memory")
    @classmethod
    def validate_memory_limit(cls, value: str) -> str:
        if not re.fullmatch(r"[1-9][0-9]*(?:b|k|m|g|kb|mb|gb)?", value, re.IGNORECASE):
            raise ValueError("Docker memory must be a positive byte count with an optional b/k/m/g unit")
        return value


class DockerAgentRunner:
    """Run a full task in a named, disposable Linux container.

    The worker keeps a disposable SQLite journal in its tmpfs. Workflow history
    is returned over the runner event channel and committed by the control plane.
    Repository clones and worktrees disappear with the container.
    """

    runtime_backend = "docker"

    def __init__(
        self,
        configuration: Mapping[str, Any],
        config_root: Path,
        *,
        settings: DockerRunnerSettings | None = None,
        process_runner: ProcessRunner | None = None,
        shutdown_event=None,
        environment: Mapping[str, str] | None = None,
        input_store: RunStore | None = None,
    ) -> None:
        self._configuration = _json_mapping(configuration)
        self._config_root = config_root.resolve()
        self._settings = settings or DockerRunnerSettings.from_configuration(
            configuration
        )
        self._settings.validate_environment_names()
        if not self._settings.executable.strip():
            raise ValueError("Docker executable must be nonempty")
        self._environment = dict(os.environ if environment is None else environment)
        self._input_store = input_store
        self._process_runner = process_runner or ProcessRunner(
            cancel_event=shutdown_event
        )
        self._shutdown_event = shutdown_event
        self.runtime_id: str | None = None
        self._database_configuration = {"database_path": "/tmp/orchestrator.db"}
        self._database_environment: list[str] = []
        self._task_input = RemoteTaskInput(configuration, self._settings, self._environment, shutdown_event)

    def validate(self, execution, local):
        return self._task_input.validate(execution, local)

    def prepare_input(self, execution, local):
        """Validate and snapshot portable input before durable admission."""
        return self._task_input.prepare(execution, local)

    def _command(self, args, *, env=None, on_output=None, cancel_event=None, timeout=None):
        try:
            return run_coroutine_sync(self._process_runner.run(ProcessRequest(
                executable=self._settings.executable, args=args, cwd=self._config_root,
                env=env, on_output=on_output, cancel_event=cancel_event, timeout_seconds=timeout,
            )))
        except RunCancelled:
            raise
        except ProcessCancelled as error:
            raise ObservationPaused("Server stopped observing Docker") from error

    def launch(self, execution: AgentExecutionSpec, local: LocalRunnerContext | DockerRunnerContext) -> RuntimeHandle:
        credential_names = self.validate(execution, local)
        if self._input_store is None:
            raise ValueError("Docker runtime requires a persisted input store")
        existing = self.find(execution)
        if existing is not None:
            return existing
        token = secrets.token_urlsafe(24)
        request = self._task_input.prepare(execution, local)
        context = request.docker
        image = execution.runner_image or self._settings.image
        from app.runtime.input import stage_runtime_input

        runtime_token, checkpoint_token = stage_runtime_input(self._input_store, request)
        args = self._docker_create_arguments(_container_name(execution), context)
        if checkpoint_token:
            args.extend(["--env", "FROG_CHECKPOINT_TOKEN"])
        args.extend([
            "--label", f"frog-agent.execution={execution.execution_id}",
            "--label", f"frog-agent.attempt={execution.attempt}",
            "--label", f"frog-agent.event-token={token}",
            "--label", "frog-agent.checkpoint-delivery=http-v1",
            "--env", "FROG_RUNTIME_TOKEN", image,
            f"--event-token={token}", "--cancel-file=/tmp/frog-agent-runner-cancel",
            f"--execution-id={execution.execution_id}",
            f"--control-plane-url={self._settings.control_plane_url}",
        ])
        if self._settings.timeout_seconds is not None:
            args.append(f"--execution-timeout-seconds={self._settings.timeout_seconds}")
        environment = os.environ.copy()
        for name in credential_names + self._settings.environment + self._settings.ticket_environment:
            if name in self._environment:
                environment[name] = self._environment[name]
            else:
                environment.pop(name, None)
        environment["FROG_RUNTIME_TOKEN"] = runtime_token
        if checkpoint_token:
            environment["FROG_CHECKPOINT_TOKEN"] = checkpoint_token
        else:
            environment.pop("FROG_CHECKPOINT_TOKEN", None)
        result = self._command(args, env=environment)
        if result.exit_code != 0:
            # A previous launch may have created the named runtime before the host crashed.
            existing = self.find(execution)
            if existing is not None:
                return existing
            from app.repositories.git.workspace import GitError
            raise GitError("runtime", result.stderr[-4000:] or "Docker create failed")
        runtime_id = result.stdout.strip()
        if not re.fullmatch(r"[0-9a-f]{64}", runtime_id):
            raise ValueError("Docker create returned an invalid container ID")
        self.runtime_id = runtime_id
        return RuntimeHandle("docker", runtime_id, {
            "event_token": token, "created_at": datetime.now(UTC).isoformat(),
            "timeout_seconds": self._settings.timeout_seconds,
            "checkpoint_delivery": True,
        })

    def _inspect(self, runtime_id: str) -> dict | None:
        result = self._command(["inspect", "--type", "container", runtime_id])
        if result.exit_code != 0:
            if "no such" in result.stderr.lower():
                return None
            raise ObservationPaused("Docker inspect unavailable: " + result.stderr[-1000:])
        rows = json.loads(result.stdout)
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            raise ObservationPaused("Docker inspect returned invalid runtime state")
        return rows[0]

    def find(self, execution: AgentExecutionSpec) -> RuntimeHandle | None:
        info = self._inspect(_container_name(execution))
        if info is None:
            return None
        labels = info.get("Config", {}).get("Labels", {})
        if labels.get("frog-agent.execution") != execution.execution_id or labels.get("frog-agent.attempt") != str(execution.attempt):
            raise ValueError("Named Docker container belongs to another execution")
        token = labels.get("frog-agent.event-token")
        if not isinstance(token, str) or not token:
            raise ValueError("Docker container has no recoverable event channel")
        return RuntimeHandle("docker", info["Id"], {
            "event_token": token,
            "created_at": info["Created"],
            "checkpoint_delivery": labels.get("frog-agent.checkpoint-delivery") == "http-v1",
        })

    def status(self, runtime_id: str) -> RuntimeStatus:
        info = self._inspect(runtime_id)
        if info is None:
            return RuntimeStatus("MISSING")
        state = info["State"]
        if state["Status"] == "created":
            return RuntimeStatus("CREATED")
        if state.get("Running") or state["Status"] in {"paused", "restarting"}:
            return RuntimeStatus("RUNNING")
        code = state.get("ExitCode")
        return RuntimeStatus("SUCCEEDED" if code == 0 else "FAILED", code,
                             "Container killed by OOM" if state.get("OOMKilled") else state.get("Error") or None)

    def observe(self, handle: RuntimeHandle, on_output: Callable[[str, str], None],
                cancel_event: Event | None = None) -> RuntimeStatus:
        self.runtime_id = handle.runtime_id
        try:
            current = self.status(handle.runtime_id)
            if current.state == "MISSING":
                return current
            if current.state == "CREATED":
                started = self._command(["start", handle.runtime_id])
                if started.exit_code != 0:
                    raise ObservationPaused("Docker start failed: " + started.stderr[-1000:])
            timeout = (
                None
                if handle.metadata.get("checkpoint_delivery")
                else handle.metadata.get("timeout_seconds", self._settings.timeout_seconds)
            )
            if timeout is not None:
                created = datetime.fromisoformat(handle.metadata["created_at"])
                timeout = max(0.01, timeout - (datetime.now(UTC) - created).total_seconds())
            result = self._command(["logs", "--follow", handle.runtime_id],
                                   on_output=on_output, cancel_event=cancel_event, timeout=timeout)
            if result.timed_out:
                self.cancel(handle.runtime_id)
                return RuntimeStatus("FAILED", error="AgentRunner Docker container exceeded its configured timeout")
            current = self.status(handle.runtime_id)
            if result.exit_code != 0 and current.state != "MISSING":
                # Container exit codes come from inspect; a logs failure means
                # its durable output may still need importing before cleanup.
                raise ObservationPaused("Docker logs unavailable: " + result.stderr[-1000:])
            if current.state in {"CREATED", "RUNNING"}:
                raise ObservationPaused("Docker log observation stopped before the runtime completed")
            if current.state == "FAILED" and not current.error:
                # Bootstrap can fail before an authenticated event channel exists.
                # Preserve bounded, redacted diagnostics before cleanup removes logs.
                detail = redact_output(result.stderr).strip()[-4000:]
                return RuntimeStatus("FAILED", current.exit_code,
                                     detail or f"Docker container exited with code {current.exit_code}")
            return current
        except RunCancelled:
            self.cancel(handle.runtime_id)
            raise
        except ProcessCancelled as error:
            raise ObservationPaused("Server stopped observing its Docker runtime") from error

    def cancel(self, runtime_id: str) -> None:
        if self.status(runtime_id).state in {"CREATED", "RUNNING"}:
            # A separate runner must remain usable after the supervisor's shutdown event.
            result = run_coroutine_sync(ProcessRunner().run(ProcessRequest(
                executable=self._settings.executable, args=["kill", runtime_id], cwd=self._config_root,
            )))
            if result.exit_code != 0 and self.status(runtime_id).state == "RUNNING":
                raise RuntimeError("Could not cancel Docker runtime")

    def cleanup(self, runtime_id: str) -> None:
        current = self.status(runtime_id)
        if current.state == "RUNNING":
            raise ValueError("Cannot clean up a running task runtime")
        if current.state != "MISSING":
            result = self._command(["rm", runtime_id])
            if result.exit_code != 0:
                raise ObservationPaused("Could not clean up Docker runtime")

    def run(self, execution: AgentExecutionSpec, local: LocalRunnerContext, *,
            registry: RunRegistry | None = None, event_handler: Any | None = None) -> bool:
        from app.runtime.task_runtime import run_standalone_task
        return run_standalone_task(self, execution, local, registry=registry, event_handler=event_handler)

    def _docker_create_arguments(self, container_name: str, context: DockerRunnerContext) -> list[str]:
        args = [
            "create", "--init", "--read-only", "--name", container_name,
            "--add-host", "host.docker.internal:host-gateway",
            "--tmpfs", "/workspace:rw,nosuid,nodev,exec,size=8g,uid=10001,gid=10001",
            "--tmpfs", "/tmp:rw,nosuid,nodev,size=1g",
            "--tmpfs", "/home/runner:rw,nosuid,nodev,size=512m,uid=10001,gid=10001",
            "--cpus", str(self._settings.cpus),
            "--memory", self._settings.memory,
            "--pids-limit", str(self._settings.pids_limit),
            "--env", "PYTHONDONTWRITEBYTECODE=1",
        ]
        for name in dict.fromkeys(context.credential_environment + context.runtime_environment + context.ticket_environment):
            args.extend(["--env", name])
        return args


def create_docker_agent_runner(
    configuration: Mapping[str, Any],
    config_root: Path,
    *,
    shutdown_event=None,
    input_store: RunStore | None = None,
    control_plane_url: str | None = None,
) -> DockerAgentRunner:
    settings = DockerRunnerSettings.from_configuration(configuration)
    if control_plane_url is not None and "control_plane_url" not in configuration.get("agent_runner", {}):
        settings = settings.model_copy(update={"control_plane_url": control_plane_url})
    return DockerAgentRunner(
        configuration,
        config_root,
        settings=settings,
        shutdown_event=shutdown_event,
        input_store=input_store,
    )


def _container_name(execution: AgentExecutionSpec) -> str:
    identity = f"{execution.execution_id}:{execution.attempt}"
    return "frog-agent-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]


def check_docker_agent_cli(settings: DockerRunnerSettings, cli: str, config_root: Path) -> tuple[int, str, str]:
    """Inspect an installed runner CLI without network, credentials or agent work."""
    if cli not in {"codex", "claude"}:
        raise ValueError("Unsupported runner CLI probe")
    name = "frog-cli-probe-" + secrets.token_hex(12)
    runner = ProcessRunner()

    def command(arguments: list[str]) -> ProcessResult:
        return run_coroutine_sync(runner.run(ProcessRequest(
            executable=settings.executable, args=arguments, cwd=config_root, timeout_seconds=15,
        )))

    try:
        result = command([
            "run", "--rm", "--name", name, "--network", "none", "--read-only",
            "--cpus", "1", "--memory", "512m", "--pids-limit", "128",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
            "--tmpfs", "/tmp:rw,nosuid,nodev,size=64m", "--entrypoint", cli,
            settings.image, "--version",
        ])
        return result.exit_code if result.exit_code is not None else 1, result.stdout[:120], result.stderr[:120]
    except OSError:
        return 1, "", "Docker executable unavailable"
    finally:
        # The Docker client timing out does not guarantee its container stopped.
        try:
            removed = command(["rm", "--force", name])
            if removed.exit_code != 0 and "No such container" not in removed.stderr:
                LOGGER.warning("Could not confirm cleanup of CLI probe %s", name)
        except OSError:
            LOGGER.warning("Docker unavailable while cleaning CLI probe %s", name)
