"""Kubernetes adapter for the existing isolated review worker."""

import secrets

from pydantic import Field

from app.reviews.remote import RemoteReviewRunner
from app.reviews.settings import RemoteReviewSettings
from app.runtime.kubernetes_jobs import KubernetesJobs, KubernetesJobSettings


class KubernetesReviewSettings(RemoteReviewSettings):
    control_plane_url: str = "http://frog.frog.svc.cluster.local:8000"
    timeout_seconds: float = Field(default=7200.0, gt=0, allow_inf_nan=False)
    kubernetes: KubernetesJobSettings = Field(default_factory=KubernetesJobSettings)

    @classmethod
    def from_configuration(cls, configuration):
        common = configuration.get("agent_runner", {})
        review = configuration.get("review_runner", {})
        values = {key: common[key] for key in ("image", "control_plane_url", "timeout_seconds", "kubernetes") if key in common}
        values.update({key: value for key, value in review.items() if key != "backend"})
        return cls.model_validate(values)


class KubernetesReviewRuntime:
    runtime_backend = "kubernetes"

    def __init__(self, settings, *, jobs=None, shutdown_event=None):
        self._settings = settings
        self._jobs = jobs or KubernetesJobs(settings.kubernetes, shutdown_event=shutdown_event)

    def launch(self, request, issue_bootstrap_token):
        spec = request.execution
        return self._jobs.create("review", spec.execution_id, spec.attempt,
            image=self._settings.image, timeout_seconds=self._settings.timeout_seconds,
            control_plane_url=self._settings.control_plane_url,
            event_token=secrets.token_urlsafe(24), issue_bootstrap_token=issue_bootstrap_token,
            environment_names=request.docker.credential_environment)

    def find(self, spec):
        return self._jobs.find("review", spec.execution_id, spec.attempt)

    def status(self, runtime_id):
        return self._jobs.status(runtime_id)

    def observe(self, handle, on_output, cancel_event=None):
        return self._jobs.observe(handle, on_output, cancel_event)

    def cancel(self, runtime_id):
        self._jobs.cancel(runtime_id)

    def cleanup(self, runtime_id):
        self._jobs.cleanup(runtime_id)


class KubernetesReviewRunner(RemoteReviewRunner):
    def __init__(self, configuration, config_root, store, *, settings=None,
                 shutdown_event=None, jobs=None):
        settings = settings or KubernetesReviewSettings.from_configuration(configuration)
        runtime = KubernetesReviewRuntime(settings, jobs=jobs, shutdown_event=shutdown_event)
        references = {name: "cluster-secret-reference" for name in settings.kubernetes.secrets}
        super().__init__(configuration, store, settings, runtime,
                         environment=references, shutdown_event=shutdown_event)
