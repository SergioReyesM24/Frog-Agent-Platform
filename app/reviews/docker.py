"""Run provider-neutral PR reviews in disposable Docker containers."""

from __future__ import annotations

import json
import os
import re
import secrets
from datetime import UTC, datetime

from pydantic import Field

from app.reviews.remote import RemoteReviewRunner
from app.reviews.settings import RemoteReviewSettings
from app.runtime.docker_runner import DockerAgentRunner, DockerRunnerSettings
from app.runtime.process_runner import ProcessRequest, ProcessRunner
from app.runtime.task_runtime import ObservationPaused, RuntimeHandle


class DockerReviewSettings(RemoteReviewSettings):
    executable: str = Field(default="docker", min_length=1, pattern=r"\S")

    @classmethod
    def from_configuration(cls, configuration):
        common = configuration.get("agent_runner", {})
        review = configuration.get("review_runner", {})
        values = {key: common[key] for key in ("image", "executable", "control_plane_url", "timeout_seconds") if key in common}
        values.update({key: value for key, value in review.items() if key != "backend"})
        return cls.model_validate(values)


class DockerReviewRuntime:
    runtime_backend = "docker"

    def __init__(self, config_root, settings, environment=None, shutdown_event=None, process_runner=None):
        self._config_root = config_root.resolve()
        self._settings = settings
        self._environment = dict(os.environ if environment is None else environment)
        self._process_runner = process_runner or ProcessRunner(cancel_event=shutdown_event)
        self._lifecycle = DockerAgentRunner({}, config_root,
            settings=DockerRunnerSettings(image=settings.image, executable=settings.executable,
                control_plane_url=settings.control_plane_url, timeout_seconds=settings.timeout_seconds),
            shutdown_event=shutdown_event, process_runner=process_runner)

    def launch(self, request, issue_bootstrap_token):
        spec = request.execution
        existing = self.find(spec)
        if existing:
            return existing
        event_token = secrets.token_urlsafe(24)
        name = f"frog-review-{spec.execution_id[:20]}"
        try:
            runtime_id = self._create_container(name, spec.execution_id, event_token,
                                               issue_bootstrap_token(), request.docker.credential_environment)
        except Exception as error:
            existing = self.find(spec)
            if existing:
                return existing
            raise ObservationPaused("Could not create Docker review runtime") from error
        return RuntimeHandle("docker", runtime_id, {"event_token": event_token,
            "created_at": datetime.now(UTC).isoformat(), "timeout_seconds": self._settings.timeout_seconds})

    def find(self, spec):
        found = self._find_container(spec.execution_id)
        return RuntimeHandle("docker", *found) if found else None

    def status(self, runtime_id):
        return self._lifecycle.status(runtime_id)

    def observe(self, handle, on_output, cancel_event=None):
        return self._lifecycle.observe(handle, on_output, cancel_event)

    def cancel(self, runtime_id):
        self._lifecycle.cancel(runtime_id)

    def cleanup(self, runtime_id):
        self._lifecycle.cleanup(runtime_id)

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

    def _find_container(self, execution_id: str):
        name = f"frog-review-{execution_id[:20]}"
        inspected = self._run_docker(["inspect", name])
        if inspected.exit_code != 0:
            if "no such" in inspected.stderr.lower():
                return None
            raise ObservationPaused("Docker review inspect is unavailable")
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


class DockerReviewRunner(RemoteReviewRunner):
    def __init__(self, configuration, config_root, store, *, settings=None, environment=None,
                 process_runner=None, shutdown_event=None):
        settings = settings or DockerReviewSettings.from_configuration(configuration)
        runtime = DockerReviewRuntime(config_root, settings, environment, shutdown_event, process_runner)
        super().__init__(configuration, store, settings, runtime,
                         environment=environment, shutdown_event=shutdown_event)
