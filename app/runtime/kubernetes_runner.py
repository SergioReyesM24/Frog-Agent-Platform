"""Complete task workflows in Kubernetes, using the existing HTTP bootstrap."""

import secrets
from typing import Literal

from pydantic import Field

from app.runtime.input import stage_runtime_input
from app.runtime.kubernetes_jobs import KubernetesJobs, KubernetesJobSettings
from app.runtime.task_input import RemoteTaskInput, RemoteTaskSettings


class KubernetesRunnerSettings(RemoteTaskSettings):
    backend: Literal["kubernetes"] = "kubernetes"
    control_plane_url: str = "http://frog.frog.svc.cluster.local:8000"
    timeout_seconds: float = Field(default=7200.0, gt=0, allow_inf_nan=False)
    kubernetes: KubernetesJobSettings = Field(default_factory=KubernetesJobSettings)


class KubernetesAgentRunner:
    runtime_backend = "kubernetes"
    runtime_id: str | None = None

    def __init__(self, configuration, config_root, *, settings=None, input_store=None,
                 shutdown_event=None, jobs=None):
        self._settings = settings or KubernetesRunnerSettings.from_configuration(configuration)
        self._store = input_store
        # Secret values never enter the server environment. The input builder
        # needs presence only, and serializes names rather than these sentinels.
        references = {name: "cluster-secret-reference" for name in self._settings.kubernetes.secrets}
        self._input = RemoteTaskInput(configuration, self._settings, references, shutdown_event)
        self._jobs = jobs or KubernetesJobs(self._settings.kubernetes, shutdown_event=shutdown_event)

    def validate(self, execution, local):
        names = self._input.validate(execution, local)
        forwarded = set(names + self._settings.environment + self._settings.ticket_environment)
        missing = forwarded - self._settings.kubernetes.secrets.keys()
        if missing:
            raise ValueError("Missing Kubernetes Secret references: " + ", ".join(sorted(missing)))
        return names

    def prepare_input(self, execution, local):
        """Validate Secret references without reading their values."""
        self.validate(execution, local)
        return self._input.prepare(execution, local)

    def launch(self, execution, local):
        self.validate(execution, local)
        existing = self.find(execution)
        if existing:
            return existing
        if self._store is None:
            raise ValueError("Kubernetes runtime requires a persisted input store")
        request = self._input.prepare(execution, local)
        runtime_token, checkpoint_token = stage_runtime_input(self._store, request)
        handle = self._jobs.create("task", execution.execution_id, execution.attempt,
            image=execution.runner_image or self._settings.image,
            timeout_seconds=self._settings.timeout_seconds,
            control_plane_url=self._settings.control_plane_url, event_token=secrets.token_urlsafe(24),
            issue_bootstrap_token=lambda: runtime_token,
            issue_checkpoint_token=lambda: checkpoint_token,
            environment_names=request.docker.credential_environment +
            request.docker.runtime_environment + request.docker.ticket_environment)

        self.runtime_id = handle.runtime_id
        return handle

    def find(self, execution):
        return self._jobs.find("task", execution.execution_id, execution.attempt)

    def status(self, runtime_id):
        return self._jobs.status(runtime_id)

    def observe(self, handle, on_output, cancel_event=None):
        return self._jobs.observe(handle, on_output, cancel_event)

    def cancel(self, runtime_id):
        self._jobs.cancel(runtime_id)

    def cleanup(self, runtime_id):
        self._jobs.cleanup(runtime_id)

    def run(self, execution, local, *, registry=None, event_handler=None):
        from app.runtime.task_runtime import run_standalone_task
        return run_standalone_task(self, execution, local, registry=registry, event_handler=event_handler)
