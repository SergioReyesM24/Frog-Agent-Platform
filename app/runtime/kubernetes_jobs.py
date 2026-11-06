"""Kubernetes-specific Job construction and observation; no worker contracts here."""

from __future__ import annotations

import hashlib
import math
import time
from contextlib import contextmanager
from threading import Event, Lock
from typing import Literal

from kubernetes import client
from kubernetes.client.api_client import ApiClient
from kubernetes.client.configuration import Configuration
from kubernetes.client.exceptions import ApiException
from kubernetes.config.config_exception import ConfigException
from kubernetes.config.incluster_config import load_incluster_config
from kubernetes.config.kube_config import load_kube_config, new_client_from_config
from pydantic import BaseModel, ConfigDict, Field, model_validator
from urllib3.exceptions import HTTPError

from app.runtime.process_runner import RunCancelled
from app.runtime.task_runtime import ObservationPaused, RuntimeHandle, RuntimeStatus

LABEL = "frog.dev/"
REQUEST_TIMEOUT = (5, 15)


class SecretKeyReference(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(pattern=r"^[a-z0-9]([-a-z0-9.]*[a-z0-9])?$")
    key: str = Field(pattern=r"^[-._a-zA-Z0-9]+$")


class KubernetesJobSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    namespace: str = Field(default="frog-runners", pattern=r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")
    context: str | None = None
    node_selector: dict[str, str] = Field(default_factory=dict)
    max_concurrent_jobs: int = Field(default=4, ge=1)
    image_pull_policy: Literal["Always", "IfNotPresent", "Never"] = "IfNotPresent"
    image_pull_secrets: list[str] = Field(default_factory=list)
    secrets: dict[str, SecretKeyReference] = Field(default_factory=dict)
    requests: dict[str, str] = Field(default_factory=lambda: {
        "cpu": "250m", "memory": "512Mi", "ephemeral-storage": "1Gi",
    })
    limits: dict[str, str] = Field(default_factory=lambda: {
        "cpu": "2", "memory": "4Gi", "ephemeral-storage": "12Gi",
    })

    @model_validator(mode="after")
    def validate_resources(self):
        from kubernetes.utils.quantity import parse_quantity
        for values in (self.requests, self.limits):
            if values.keys() != {"cpu", "memory", "ephemeral-storage"}:
                raise ValueError("Kubernetes resources require cpu, memory and ephemeral-storage")
            if any(parse_quantity(value) <= 0 for value in values.values()):
                raise ValueError("Kubernetes resources must be positive")
        if any(parse_quantity(self.requests[key]) > parse_quantity(self.limits[key]) for key in self.requests):
            raise ValueError("Kubernetes requests must not exceed limits")
        from app.runtime.task_input import _validate_environment_name
        for name in self.secrets:
            _validate_environment_name(name, allow_package_credentials=True)
            if name.startswith("KUBERNETES_") or name in {"KUBECONFIG", "FROG_RUNTIME_TOKEN"}:
                raise ValueError("Kubernetes runner cannot import control-plane credentials")
        return self


def job_name(kind: str, execution_id: str, attempt: int) -> str:
    digest = hashlib.sha256(f"{execution_id}:{attempt}".encode()).hexdigest()[:32]
    return f"frog-{kind}-{digest}"


class KubernetesJobs:
    """Concrete API adapter shared by the two independent workload lifecycles.

    Jobs are retained until durable import succeeds. In particular there is no
    TTL: losing a finished Pod's logs would make restart recovery impossible.
    """

    _launch_lock = Lock()

    def __init__(self, settings: KubernetesJobSettings, *, batch_api=None, core_api=None,
                 shutdown_event: Event | None = None):
        self.settings = settings
        self._shutdown = shutdown_event or Event()
        if batch_api is None or core_api is None:
            # Dedicated clients avoid changing global SDK configuration in tests
            # or when another component uses a different context.
            if settings.context:
                api_client = new_client_from_config(context=settings.context)
            else:
                configuration = Configuration()
                try:
                    load_incluster_config(client_configuration=configuration)
                except ConfigException:
                    load_kube_config(client_configuration=configuration)
                api_client = ApiClient(configuration)
            batch_api = client.BatchV1Api(api_client)
            core_api = client.CoreV1Api(api_client)
        self.batch = batch_api
        self.core = core_api

    def _read(self, runtime_id):
        namespace, name = runtime_id.split("/", 1)
        try:
            return self.batch.read_namespaced_job(name, namespace, _request_timeout=REQUEST_TIMEOUT)
        except ApiException as error:
            if error.status == 404:
                return None
            raise ObservationPaused(f"Kubernetes Job query failed ({error.status})") from error
        except (HTTPError, OSError) as error:
            raise ObservationPaused("Kubernetes Job query unavailable") from error

    def find(self, kind, execution_id, attempt):
        runtime_id = f"{self.settings.namespace}/{job_name(kind, execution_id, attempt)}"
        job = self._read(runtime_id)
        if job is None:
            return None
        labels = job.metadata.labels or {}
        expected = {LABEL + "execution": hashlib.sha256(execution_id.encode()).hexdigest()[:40],
                    LABEL + "attempt": str(attempt), LABEL + "workload": kind}
        if any(labels.get(key) != value for key, value in expected.items()):
            raise ValueError("Named Kubernetes Job belongs to another execution")
        annotations = job.metadata.annotations or {}
        if annotations.get(LABEL + "execution-id") != execution_id or not annotations.get(LABEL + "event-token"):
            raise ValueError("Job has no valid recoverable event channel")
        return RuntimeHandle("kubernetes", runtime_id, {
            "namespace": job.metadata.namespace,
            "event_token": annotations[LABEL + "event-token"],
            "created_at": job.metadata.creation_timestamp.isoformat(),
            "timeout_seconds": job.spec.active_deadline_seconds,
            "checkpoint_delivery": annotations.get(LABEL + "checkpoint-delivery") == "http-v1",
        })

    @contextmanager
    def _admission(self, kind, execution_id, attempt):
        # Single-control-plane admission. The lock serializes count/create for
        # tasks and reviews; the cluster's retained active Jobs survive restart.
        while not self._shutdown.is_set():
            with self._launch_lock:
                existing = self.find(kind, execution_id, attempt)
                if existing:
                    yield existing
                    return
                try:
                    jobs = self.batch.list_namespaced_job(self.settings.namespace,
                        label_selector=LABEL + "managed=runner", _request_timeout=REQUEST_TIMEOUT).items
                except (ApiException, HTTPError, OSError) as error:
                    raise ObservationPaused("Kubernetes Job admission is unavailable") from error
                active = sum(not any(condition.status == "True" and condition.type in {"Complete", "Failed"}
                                     for condition in job.status.conditions or []) for job in jobs)
                if active < self.settings.max_concurrent_jobs:
                    yield None
                    return
            self._shutdown.wait(1)
        raise ObservationPaused("Server stopped before Kubernetes admission")

    def create(self, kind, execution_id, attempt, *, image, timeout_seconds,
                control_plane_url, event_token, issue_bootstrap_token, environment_names,
                issue_checkpoint_token=None):
        worker_modules = {
            "task": "app.runner",
            "review": "app.review_runner",
            "repository-action": "app.repository_action_runner",
        }
        worker_module = worker_modules.get(kind)
        if worker_module is None:
            raise ValueError("Unsupported Kubernetes runner workload")
        existing = self.find(kind, execution_id, attempt)
        if existing:
            return existing
        with self._admission(kind, execution_id, attempt) as adopted:
            if adopted:
                return adopted
            missing = set(environment_names) - self.settings.secrets.keys()
            if missing:
                raise ValueError("Missing Kubernetes Secret references: " + ", ".join(sorted(missing)))
            labels = {LABEL + "managed": "runner", LABEL + "workload": kind,
                      LABEL + "execution": hashlib.sha256(execution_id.encode()).hexdigest()[:40],
                      LABEL + "attempt": str(attempt)}
            env = [{"name": "PYTHONDONTWRITEBYTECODE", "value": "1"},
                   {"name": "FROG_RUNTIME_TOKEN", "value": issue_bootstrap_token()}]
            if issue_checkpoint_token is not None:
                checkpoint_token = issue_checkpoint_token()
                if checkpoint_token:
                    env.append({"name": "FROG_CHECKPOINT_TOKEN", "value": checkpoint_token})
            for name in sorted(set(environment_names)):
                reference = self.settings.secrets[name]
                env.append({"name": name, "valueFrom": {"secretKeyRef": reference.model_dump()}})
            name = job_name(kind, execution_id, attempt)
            directories = {"workspace": "/workspace", "tmp": "/tmp", "home": "/home/runner"}
            body = {
                "apiVersion": "batch/v1", "kind": "Job",
                "metadata": {"name": name, "namespace": self.settings.namespace, "labels": labels,
                             "annotations": {LABEL + "execution-id": execution_id, LABEL + "event-token": event_token}},
                "spec": {"backoffLimit": 0, "activeDeadlineSeconds": math.ceil(timeout_seconds),
                         "template": {"metadata": {"labels": labels}, "spec": {
                             "restartPolicy": "Never", "automountServiceAccountToken": False,
                             "securityContext": {"runAsNonRoot": True, "runAsUser": 10001,
                                                 "runAsGroup": 10001, "fsGroup": 10001,
                                                 "seccompProfile": {"type": "RuntimeDefault"}},
                             "imagePullSecrets": [{"name": item} for item in self.settings.image_pull_secrets],
                             "volumes": [{"name": key, "emptyDir": {}} for key in directories],
                             "containers": [{"name": "worker", "image": image,
                                 "imagePullPolicy": self.settings.image_pull_policy,
                                 "command": ["python", "-m", worker_module],
                                 "args": [f"--execution-id={execution_id}", f"--control-plane-url={control_plane_url}",
                                          f"--event-token={event_token}", "--cancel-file=/tmp/frog-runtime-cancel"], "env": env,
                                 "securityContext": {"allowPrivilegeEscalation": False,
                                                     "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}},
                                 "resources": {"requests": self.settings.requests, "limits": self.settings.limits},
                                 "volumeMounts": [{"name": key, "mountPath": value} for key, value in directories.items()],
                             }],
                         }}},
            }
            if self.settings.node_selector:
                body["spec"]["template"]["spec"]["nodeSelector"] = dict(
                    self.settings.node_selector
                )
            if kind == "task":
                body["metadata"]["annotations"][LABEL + "checkpoint-delivery"] = "http-v1"
                body["spec"].pop("activeDeadlineSeconds", None)
                worker_args = [f"--execution-id={execution_id}", f"--control-plane-url={control_plane_url}",
                               f"--event-token={event_token}", "--cancel-file=/tmp/frog-runtime-cancel"]
                if timeout_seconds is not None:
                    worker_args.append(f"--execution-timeout-seconds={timeout_seconds}")
                body["spec"]["template"]["spec"]["containers"][0]["args"] = worker_args
            try:
                self.batch.create_namespaced_job(self.settings.namespace, body, _request_timeout=REQUEST_TIMEOUT)
            except ApiException as error:
                # Includes uncertain responses: adopt rather than create another identity.
                existing = self.find(kind, execution_id, attempt)
                if existing:
                    return existing
                raise ObservationPaused(f"Kubernetes Job creation failed ({error.status})") from error
            except (HTTPError, OSError) as error:
                raise ObservationPaused("Kubernetes Job creation response unavailable; adoption required") from error
            handle = self.find(kind, execution_id, attempt)
            if handle is None:
                raise ObservationPaused("Kubernetes Job disappeared after creation")
            return handle

    def _pods(self, runtime_id, job):
        namespace, name = runtime_id.split("/", 1)
        pods = self.core.list_namespaced_pod(namespace, label_selector=f"job-name={name}",
                                             _request_timeout=REQUEST_TIMEOUT).items
        return [pod for pod in pods if any(owner.uid == job.metadata.uid and owner.controller
                for owner in (pod.metadata.owner_references or []))]

    def status(self, runtime_id):
        job = self._read(runtime_id)
        if job is None:
            return RuntimeStatus("MISSING", error="Kubernetes Job no longer exists")
        failure = next((condition for condition in job.status.conditions or []
                        if condition.status == "True" and condition.type in {"Failed", "FailureTarget"}), None)
        if failure is not None and failure.reason == "DeadlineExceeded":
            return RuntimeStatus("FAILED", error=f"{failure.reason}: {failure.message or ''}")
        for pod in self._pods(runtime_id, job):
            for container in pod.status.container_statuses or []:
                terminated = container.state.terminated
                if terminated and terminated.exit_code:
                    return RuntimeStatus("FAILED", terminated.exit_code,
                                         f"Kubernetes worker exited with code {terminated.exit_code}: {terminated.reason or 'Worker failed'} {terminated.message or ''}")
            if pod.status.phase == "Failed":
                return RuntimeStatus("FAILED", error=f"{pod.status.reason}: {pod.status.message or ''}")
        if failure is not None:
            return RuntimeStatus("FAILED", error=f"{failure.reason}: {failure.message or ''}")
        if job.status.succeeded:
            return RuntimeStatus("SUCCEEDED", 0)
        return RuntimeStatus("RUNNING" if job.status.active else "CREATED")

    def observe(self, handle, on_output, cancel_event=None):
        # Bounded log snapshots keep cancellation/shutdown responsive even for a
        # silent Pod. Each supervisor starts at byte zero; durable event sequence
        # deduplication owns replay across server restarts.
        offsets = {}
        while True:
            if self._shutdown.is_set():
                raise ObservationPaused("Server stopped observing Kubernetes")
            if cancel_event is not None and cancel_event.is_set():
                self.cancel(handle.runtime_id)
                raise RunCancelled("Kubernetes execution cancelled")
            current = self.status(handle.runtime_id)
            job = self._read(handle.runtime_id)
            if job is None:
                return RuntimeStatus("MISSING", error="Kubernetes Job no longer exists")
            for pod in self._pods(handle.runtime_id, job):
                # Pending Pods have no logs yet. Real API/log failures must not
                # finalize or clean up a runtime whose output was not imported.
                if not pod.status.container_statuses or not any(
                    row.state.running or row.state.terminated for row in pod.status.container_statuses
                ):
                    continue
                try:
                    logs = self.core.read_namespaced_pod_log(pod.metadata.name, job.metadata.namespace,
                        container="worker", _request_timeout=REQUEST_TIMEOUT)
                except ApiException as error:
                    raise ObservationPaused(f"Kubernetes logs unavailable ({error.status})") from error
                offset = offsets.get(pod.metadata.uid, 0)
                if len(logs) < offset:
                    raise ObservationPaused("Kubernetes logs were truncated before import")
                if len(logs) > offset:
                    on_output("stdout", logs[offset:])
                    offsets[pod.metadata.uid] = len(logs)
            if current.state in {"SUCCEEDED", "FAILED", "MISSING"}:
                return current
            self._shutdown.wait(1)

    def cancel(self, runtime_id):
        namespace, name = runtime_id.split("/", 1)
        try:
            self.batch.delete_namespaced_job(name, namespace, propagation_policy="Foreground",
                                             _request_timeout=REQUEST_TIMEOUT)
        except ApiException as error:
            if error.status != 404:
                raise ObservationPaused(f"Could not delete Kubernetes Job ({error.status})") from error
        deadline = time.monotonic() + 45
        while self._read(runtime_id) is not None:
            if time.monotonic() >= deadline:
                raise ObservationPaused("Kubernetes Job deletion is still pending")
            time.sleep(0.2)

    def cleanup(self, runtime_id):
        if self.status(runtime_id).state in {"CREATED", "RUNNING"}:
            raise ValueError("Cannot clean up a running Kubernetes Job")
        self.cancel(runtime_id)
