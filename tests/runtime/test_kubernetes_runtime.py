"""SDK fakes exercise lifecycle failures without requiring a cluster."""

import json
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from kubernetes import client
from kubernetes.client.exceptions import ApiException

from app.domain import RunIdentity
from app.repositories.action_runtime import (
    DockerRepositoryActionContext,
    DockerRepositoryActionRequest,
    RepositoryActionExecutionSpec,
)
from app.repositories.kubernetes_actions import (
    KubernetesRepositoryActionRuntime,
    KubernetesRepositoryActionSettings,
)
from app.reviews.kubernetes import KubernetesReviewRunner
from app.reviews.remote import ReviewResultChannel
from app.runtime.agent_runner import resume_persisted_execution
from app.runtime.events import EVENT_MARKER, RunnerEvent
from app.runtime.kubernetes_jobs import LABEL, KubernetesJobs, KubernetesJobSettings
from app.runtime.kubernetes_runner import (
    KubernetesAgentRunner,
    KubernetesRunnerSettings,
)
from app.runtime.process_runner import RunCancelled
from app.runtime.task_runtime import ObservationPaused, TaskRuntimeBackend
from app.storage.persistence import RunStore
from app.storage.recovery import detect_interrupted_runs

from . import test_runner_protocol
from .test_review_runtime import _request, _snapshot

execution_context = test_runner_protocol.execution_context


def prepare_store(path, item, spec):
    store = RunStore(path)
    item_id = store.save_work_item(item)
    store.create_task_execution(spec.execution_id, RunIdentity(item.source, item.connection_id, item.external_id),
        spec.attempt, spec.base_commit_sha, spec.model_dump(mode="json"), work_item_db_id=item_id)
    return store, item_id


class JobAPI:
    def __init__(self):
        self.jobs = {}
        self.creates = 0
        self.lost_response = False

    def read_namespaced_job(self, name, namespace, **kwargs):
        if (namespace, name) not in self.jobs:
            raise ApiException(status=404)
        return self.jobs[namespace, name]

    def list_namespaced_job(self, namespace, **kwargs):
        return SimpleNamespace(items=list(self.jobs.values()))

    def create_namespaced_job(self, namespace, body, **kwargs):
        self.creates += 1
        # Use real SDK objects, including defaults absent from an API response.
        job = client.ApiClient()._ApiClient__deserialize(body, "V1Job")
        job.metadata.creation_timestamp = datetime.now(UTC)
        job.metadata.uid = "job-uid"
        job.status = client.V1JobStatus(active=1)
        self.jobs[namespace, job.metadata.name] = job
        self.body = body
        if self.lost_response:
            raise ApiException(status=500)
        return job

    def delete_namespaced_job(self, name, namespace, **kwargs):
        self.jobs.pop((namespace, name), None)


@pytest.fixture
def jobs():
    batch = JobAPI()
    core = Mock()
    core.list_namespaced_pod.return_value = SimpleNamespace(items=[])
    return KubernetesJobs(KubernetesJobSettings(), batch_api=batch, core_api=core)


def launch(jobs, kind="task", identity="test-execution", attempt=1):
    options = {"issue_checkpoint_token": lambda: "checkpoint-token"} if kind == "task" else {}
    return jobs.create(kind, identity, attempt, image="runner:test", timeout_seconds=20.2,
        control_plane_url="http://control.test", event_token="event-token",
        issue_bootstrap_token=lambda: "bootstrap-token", environment_names=[], **options)


def pod(job, *, reason=None, exit_code=None):
    terminated = client.V1ContainerStateTerminated(exit_code=exit_code, reason=reason) if exit_code is not None else None
    return client.V1Pod(metadata=client.V1ObjectMeta(name="worker-pod", uid="pod-uid",
        owner_references=[client.V1OwnerReference(api_version="batch/v1", kind="Job", name=job.metadata.name,
                                                uid=job.metadata.uid, controller=True)]),
        status=client.V1PodStatus(phase="Failed" if exit_code else "Running",
            container_statuses=[client.V1ContainerStatus(name="worker", image="runner:test", image_id="id",
                ready=True, restart_count=0, state=client.V1ContainerState(terminated=terminated,
                    running=client.V1ContainerStateRunning() if exit_code is None else None))]))


def test_launch_adopts_after_create_response_loss_and_has_portable_identity(jobs):
    jobs.batch.lost_response = True
    handle = launch(jobs)
    assert handle == launch(jobs)
    assert jobs.batch.creates == 1
    assert "nodeSelector" not in jobs.batch.body["spec"]["template"]["spec"]
    assert handle.runtime_id.startswith("frog-runners/frog-task-")
    assert set(handle.metadata) == {
        "namespace", "event_token", "created_at", "timeout_seconds", "checkpoint_delivery"
    }
    assert jobs.find("review", "test-execution", 1) is None
    assert jobs.find("task", "test-execution", 2) is None


@pytest.mark.parametrize("kind", ["task", "review", "repository-action"])
def test_job_uses_configured_node_selector_and_adopts_same_job(jobs, kind):
    selector = {"frog.dev/network-profile": "runner-default-deny"}
    jobs.settings = KubernetesJobSettings(node_selector=selector)
    jobs.batch.lost_response = True

    handle = launch(jobs, kind=kind, identity=f"{kind}-selector-test")

    assert handle == launch(jobs, kind=kind, identity=f"{kind}-selector-test")
    assert jobs.batch.creates == 1
    assert (
        jobs.batch.body["spec"]["template"]["spec"]["nodeSelector"]
        == selector
    )


def test_repository_action_job_uses_its_own_worker_contract_and_secret_allowlist(jobs):
    from app.runtime.kubernetes_jobs import SecretKeyReference

    settings = KubernetesRepositoryActionSettings(
        image="runner:test",
        control_plane_url="http://control.test",
        timeout_seconds=30,
        kubernetes=KubernetesJobSettings(
            secrets={
                "OPENAI_API_KEY": SecretKeyReference(name="agent", key="api-key"),
                "GIT_READ_TOKEN": SecretKeyReference(name="git", key="read-token"),
            }
        ),
    )
    jobs.settings = settings.kubernetes
    runtime = KubernetesRepositoryActionRuntime(settings, jobs=jobs)
    spec = RepositoryActionExecutionSpec(
        execution_id="repository-action-test",
        action_id="action-test",
        attempt=1,
        repository="service",
        repository_url="https://example.test/service.git",
        action="code-review",
        prompt="Inspect the repository",
        agent="reviewer",
        timeout_minutes=5,
        base_branch="main",
        test_command=["python", "-m", "pytest"],
        agent_provider="codex_cli",
    )
    request = DockerRepositoryActionRequest(
        execution=spec,
        docker=DockerRepositoryActionContext(
            control_plane_url="http://control.test",
            configuration={},
            credential_environment=["OPENAI_API_KEY", "GIT_READ_TOKEN"],
        ),
    )
    handle = runtime.launch(request, lambda: "bootstrap-token")
    assert runtime.find(spec).runtime_id == handle.runtime_id
    container = jobs.batch.body["spec"]["template"]["spec"]["containers"][0]
    assert container["command"] == ["python", "-m", "app.repository_action_runner"]
    environment = {value["name"]: value for value in container["env"]}
    assert environment["OPENAI_API_KEY"]["valueFrom"]["secretKeyRef"]["key"] == "api-key"
    assert environment["GIT_READ_TOKEN"]["valueFrom"]["secretKeyRef"]["key"] == "read-token"
    assert "DATABASE_URL" not in environment
    assert jobs.find("review", spec.execution_id, spec.attempt) is None


def test_job_has_minimal_bootstrap_and_restricted_security(jobs):
    launch(jobs)
    body = jobs.batch.body
    spec = body["spec"]
    assert spec["backoffLimit"] == 0 and "activeDeadlineSeconds" not in spec
    template = spec["template"]["spec"]
    assert template["restartPolicy"] == "Never"
    assert template["automountServiceAccountToken"] is False
    assert template["securityContext"]["runAsUser"] == 10001
    container = template["containers"][0]
    assert container["securityContext"] == {"allowPrivilegeEscalation": False,
        "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}}
    assert {row["mountPath"] for row in container["volumeMounts"]} == {"/workspace", "/tmp", "/home/runner"}
    assert all("emptyDir" in row for row in template["volumes"])
    assert "execution_spec" not in json.dumps(body)
    assert {row["name"] for row in container["env"]} == {
        "PYTHONDONTWRITEBYTECODE", "FROG_RUNTIME_TOKEN", "FROG_CHECKPOINT_TOKEN"
    }
    assert container["args"][-1] == "--execution-timeout-seconds=20.2"
    assert jobs.batch.body["metadata"]["annotations"][LABEL + "checkpoint-delivery"] == "http-v1"
    assert container["resources"]["limits"]["ephemeral-storage"] == "12Gi"


@pytest.mark.parametrize("reason,code", [("OOMKilled", 137), ("Error", 1)])
def test_container_failures_are_readable_and_cleanup_is_idempotent(jobs, reason, code):
    handle = launch(jobs)
    job = next(iter(jobs.batch.jobs.values()))
    job.status.conditions = [client.V1JobCondition(type="Failed", status="True", reason="BackoffLimitExceeded")]
    jobs.core.list_namespaced_pod.return_value.items = [pod(job, reason=reason, exit_code=code)]
    status = jobs.status(handle.runtime_id)
    assert status.state == "FAILED" and status.exit_code == code and reason in status.error
    jobs.cleanup(handle.runtime_id)
    jobs.cleanup(handle.runtime_id)
    assert jobs.status(handle.runtime_id).state == "MISSING"


def test_deadline_failure_and_finished_logs_replay(jobs):
    handle = launch(jobs)
    job = next(iter(jobs.batch.jobs.values()))
    job.status.conditions = [client.V1JobCondition(type="Failed", status="True", reason="DeadlineExceeded")]
    jobs.core.list_namespaced_pod.return_value.items = [pod(job)]
    jobs.core.read_namespaced_pod_log.return_value = "final event\n"
    output = []
    assert jobs.observe(handle, lambda stream, chunk: output.append(chunk)).state == "FAILED"
    assert jobs.observe(handle, lambda stream, chunk: output.append(chunk)).state == "FAILED"
    assert output == ["final event\n", "final event\n"]


def test_log_failure_preserves_job_for_retry(jobs):
    handle = launch(jobs)
    job = next(iter(jobs.batch.jobs.values()))
    job.status.succeeded = 1
    jobs.core.list_namespaced_pod.return_value.items = [pod(job)]
    jobs.core.read_namespaced_pod_log.side_effect = ApiException(status=503)
    with pytest.raises(ObservationPaused):
        jobs.observe(handle, Mock())
    assert jobs.find("task", "test-execution", 1) is not None


def test_shutdown_detaches_but_explicit_cancel_deletes(jobs):
    handle = launch(jobs)
    jobs._shutdown.set()
    with pytest.raises(ObservationPaused):
        jobs.observe(handle, Mock())
    assert jobs.batch.jobs
    jobs._shutdown.clear()
    cancelled = Event()
    cancelled.set()
    with pytest.raises(RunCancelled):
        jobs.observe(handle, Mock(), cancelled)
    jobs.cleanup(handle.runtime_id)
    assert not jobs.batch.jobs


def test_named_job_identity_is_checked_before_adoption(jobs):
    launch(jobs)
    next(iter(jobs.batch.jobs.values())).metadata.labels[LABEL + "attempt"] = "2"
    with pytest.raises(ValueError, match="another execution"):
        jobs.find("task", "test-execution", 1)


def test_task_recovery_before_runtime_id_persistence(jobs, tmp_path, execution_context):
    item, spec, local = execution_context
    store, _ = prepare_store(tmp_path / "state.db", item, spec)
    store.update_task_execution_runtime(spec.execution_id, "kubernetes")
    runner = KubernetesAgentRunner({}, tmp_path, input_store=store, jobs=jobs)
    assert isinstance(runner, TaskRuntimeBackend)
    handle = runner.launch(spec, local)
    # Server died before attach; the new supervisor discovers the same Job.
    assert store.get_task_execution(spec.execution_id)["runtime_id"] is None
    detect_interrupted_runs(store)
    assert store.get_task_execution(spec.execution_id)["status"] == "QUEUED"
    job = next(iter(jobs.batch.jobs.values()))
    job.status.active, job.status.succeeded = 0, 1
    restarted = KubernetesAgentRunner({}, tmp_path, input_store=store, jobs=jobs)
    assert restarted.find(spec).runtime_id == handle.runtime_id
    assert resume_persisted_execution(restarted, spec, store)
    assert jobs.batch.creates == 1 and not jobs.batch.jobs
    row = store.get_task_execution(spec.execution_id)
    assert row["status"] == "SUCCESS" and row["runtime_cleaned_at"]
    store.close()


@pytest.mark.parametrize("credential", ["DATABASE_URL", "FROG_DATABASE_URL", "FROG_CONFIG_ENCRYPTION_KEY", "FROG_ADMIN_TOKEN", "JIRA_TOKEN", "LINEAR_API_KEY"])
def test_task_rejects_control_plane_secret_references(jobs, tmp_path, execution_context, credential):
    with pytest.raises(ValueError, match="control-plane credentials"):
        settings = KubernetesRunnerSettings(environment=[credential], kubernetes=KubernetesJobSettings(
            secrets={credential: {"name": "secret", "key": "value"}}))
        runner = KubernetesAgentRunner({}, tmp_path, settings=settings, jobs=jobs)
        runner.validate(execution_context[1], execution_context[2])
    assert jobs.batch.creates == 0


def test_kubernetes_task_credentials_use_secret_refs_without_host_values(jobs, tmp_path, execution_context):
    settings = KubernetesRunnerSettings(environment=["WORKFLOW_KEY"], kubernetes=KubernetesJobSettings(
        secrets={"WORKFLOW_KEY": {"name": "workflow", "key": "api-key"}}))
    jobs.settings = settings.kubernetes
    item, spec, local = execution_context
    store, _ = prepare_store(tmp_path / "state.db", item, spec)
    runner = KubernetesAgentRunner({}, tmp_path, settings=settings, jobs=jobs, input_store=store)
    runner.launch(spec, local)
    environment = jobs.batch.body["spec"]["template"]["spec"]["containers"][0]["env"]
    assert next(row for row in environment if row["name"] == "WORKFLOW_KEY") == {
        "name": "WORKFLOW_KEY", "valueFrom": {"secretKeyRef": {"name": "workflow", "key": "api-key"}}}
    assert "cluster-secret-reference" not in json.dumps(jobs.batch.body)
    store.close()


@pytest.mark.parametrize("pinned_image", ["repo-runner:v4", None])
def test_kubernetes_launch_uses_pinned_image_or_legacy_global_fallback(
    jobs, tmp_path, execution_context, pinned_image
):
    item, spec, local = execution_context
    spec = spec.model_copy(update={"runner_image": pinned_image})
    store, _ = prepare_store(tmp_path / "state.db", item, spec)
    settings = KubernetesRunnerSettings(image="global-runner:latest")
    runner = KubernetesAgentRunner(
        {}, tmp_path, settings=settings, jobs=jobs, input_store=store
    )

    runner.launch(spec, local)

    container = jobs.batch.body["spec"]["template"]["spec"]["containers"][0]
    assert container["image"] == (pinned_image or settings.image)
    store.close()


def test_review_channel_rejects_wrong_execution_or_revision():
    spec = _request(_snapshot()).execution
    channel = ReviewResultChannel("token", spec)
    event = RunnerEvent(execution_id=spec.execution_id, sequence=1, type="review_result", payload={
        "execution_id": spec.execution_id, "status": "SUCCESS", "base_sha": "c" * 40,
        "head_sha": spec.snapshot.head_sha, "submission": {"summary": "ok", "findings": [], "responses": []}})
    channel.receive("stdout", EVENT_MARKER + "token:" + event.model_dump_json() + "\n")
    assert channel.result is None and "revision" in channel.error


def test_review_restart_adopts_unattached_job_and_validates_result(jobs, tmp_path):
    request = _request(_snapshot())
    store = RunStore(tmp_path / "reviews.db")
    spec = request.execution
    store.create_review_execution(spec.execution_id, spec.snapshot.to_snapshot().identity, 1, spec.model_dump(mode="json"))
    store.mark_review_runtime_backend(spec.execution_id, "kubernetes")
    handle = launch(jobs, "review", spec.execution_id)
    job = next(iter(jobs.batch.jobs.values()))
    job.status.active, job.status.succeeded = 0, 1
    event = RunnerEvent(execution_id=spec.execution_id, sequence=1, type="review_result", payload={
        "execution_id": spec.execution_id, "status": "SUCCESS", "base_sha": spec.snapshot.base_sha,
        "head_sha": spec.snapshot.head_sha, "publication_diff": "verified diff",
        "submission": {"summary": "ok", "findings": [], "responses": []}})
    jobs.core.list_namespaced_pod.return_value.items = [pod(job, exit_code=0)]
    jobs.core.read_namespaced_pod_log.return_value = EVENT_MARKER + "event-token:" + event.model_dump_json() + "\n"
    runner = KubernetesReviewRunner({}, tmp_path, store, jobs=jobs)
    result = runner.recover(store.get_review_execution(spec.execution_id))
    assert result.status == "SUCCESS" and result.publication_diff == "verified diff"
    row = store.get_review_execution(spec.execution_id)
    assert row["runtime_id"] == handle.runtime_id and row["runtime_cleaned_at"]
    assert jobs.batch.creates == 1 and not jobs.batch.jobs
    store.close()


@pytest.mark.parametrize("failure", ["OOMKilled", "DeadlineExceeded", "MISSING"])
def test_task_runtime_failures_are_durable_and_cleaned(jobs, tmp_path, execution_context, failure):
    item, spec, local = execution_context
    store, _ = prepare_store(tmp_path / "state.db", item, spec)
    store.update_task_execution_runtime(spec.execution_id, "kubernetes")
    runner = KubernetesAgentRunner({}, tmp_path, input_store=store, jobs=jobs)
    handle = runner.launch(spec, local)
    store.attach_task_runtime(spec.execution_id, "kubernetes", handle.runtime_id, handle.metadata)
    job = next(iter(jobs.batch.jobs.values()))
    if failure == "MISSING":
        jobs.batch.jobs.clear()
    elif failure == "DeadlineExceeded":
        job.status.conditions = [client.V1JobCondition(type="Failed", status="True", reason=failure)]
    else:
        jobs.core.list_namespaced_pod.return_value.items = [pod(job, reason=failure, exit_code=137)]
        jobs.core.read_namespaced_pod_log.return_value = ""
    assert not resume_persisted_execution(runner, spec, store, reporter=Mock())
    row = store.get_task_execution(spec.execution_id)
    assert row["status"] == ("INTERRUPTED" if failure == "MISSING" else "FAILED")
    assert row["runtime_cleaned_at"]
    if failure != "MISSING":
        assert failure in row["error"]
    assert not jobs.batch.jobs
    store.close()


def test_admission_defers_bootstrap_until_capacity_is_available(jobs):
    jobs.settings.max_concurrent_jobs = 1
    launch(jobs, identity="first")
    first = next(iter(jobs.batch.jobs.values()))
    original_list = jobs.batch.list_namespaced_job
    bootstrap = Mock(return_value="token")
    polls = 0

    def list_jobs(*args, **kwargs):
        nonlocal polls
        polls += 1
        bootstrap.assert_not_called()
        if polls == 2:
            first.status.conditions = [client.V1JobCondition(type="Complete", status="True")]
        return original_list(*args, **kwargs)

    jobs.batch.list_namespaced_job = list_jobs
    jobs.create("task", "second", 1, image="runner:test", timeout_seconds=30,
        control_plane_url="http://control.test", event_token="channel",
        issue_bootstrap_token=bootstrap, environment_names=[])
    assert polls == 2
    bootstrap.assert_called_once()


def test_review_observation_pause_preserves_durable_running_job(jobs, tmp_path):
    request = _request(_snapshot())
    store = RunStore(tmp_path / "reviews.db")
    spec = request.execution
    store.create_review_execution(spec.execution_id, spec.snapshot.to_snapshot().identity, 1, spec.model_dump(mode="json"))
    store.mark_review_runtime_backend(spec.execution_id, "kubernetes")
    launch(jobs, "review", spec.execution_id)
    jobs._shutdown.set()
    runner = KubernetesReviewRunner({}, tmp_path, store, jobs=jobs)
    with pytest.raises(ObservationPaused):
        runner.recover(store.get_review_execution(spec.execution_id))
    assert store.get_review_execution(spec.execution_id)["status"] == "RUNNING"
    assert jobs.batch.jobs
    store.close()


def test_job_created_during_admission_is_adopted_without_reissuing_bootstrap(jobs):
    handle = launch(jobs)
    jobs.find = Mock(side_effect=[None, handle])
    bootstrap = Mock()
    adopted = jobs.create("task", "test-execution", 1, image="runner:test", timeout_seconds=30,
        control_plane_url="http://control.test", event_token="new-channel",
        issue_bootstrap_token=bootstrap, environment_names=[])
    assert adopted == handle and jobs.batch.creates == 1
    bootstrap.assert_not_called()


def test_admission_api_failure_preserves_queued_execution(jobs, tmp_path, execution_context):
    _, spec, local = execution_context
    store = RunStore(tmp_path / "state.db")
    jobs.batch.list_namespaced_job = Mock(side_effect=ApiException(status=503))
    runner = KubernetesAgentRunner({}, tmp_path, input_store=store, jobs=jobs)
    from app.runtime.agent_runner import run_persisted_execution
    with pytest.raises(ObservationPaused):
        run_persisted_execution(runner, spec, local, store)
    assert store.get_task_execution(spec.execution_id)["status"] == "QUEUED"
    assert not jobs.batch.jobs
    store.close()


def test_recovery_without_any_job_or_persisted_runtime_id_interrupts_attempt(jobs, tmp_path, execution_context):
    item, spec, _ = execution_context
    store, _ = prepare_store(tmp_path / "state.db", item, spec)
    store.update_task_execution_runtime(spec.execution_id, "kubernetes")
    runner = KubernetesAgentRunner({}, tmp_path, input_store=store, jobs=jobs)
    assert not resume_persisted_execution(runner, spec, store, reporter=Mock())
    row = store.get_task_execution(spec.execution_id)
    assert row["status"] == "INTERRUPTED" and row["runtime_cleaned_at"]
    assert jobs.batch.creates == 0
    store.close()


def test_native_preflight_uses_secret_references_without_server_credentials(execution_context, jobs, monkeypatch):
    from app.runtime.kubernetes_jobs import SecretKeyReference
    _item, spec, local = execution_context
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    spec = spec.model_copy(update={"repository_url": "https://example.test/repo.git",
        "agent_provider": {"implementer": "codex_cli"}})
    local = local.model_copy(update={"credential_source": "none"})
    settings = KubernetesRunnerSettings(kubernetes=KubernetesJobSettings(secrets={
        "OPENAI_API_KEY": SecretKeyReference(name="agent-secret", key="api-key"),
    }))
    runner = KubernetesAgentRunner({}, Path.cwd(), settings=settings, jobs=jobs)
    request = runner.prepare_input(spec, local)
    assert request.docker.credential_environment == ["OPENAI_API_KEY"]
    assert "cluster-secret-reference" not in request.model_dump_json()
    assert "agent-secret" not in request.model_dump_json()
    assert jobs.batch.creates == 0
    settings.environment.append("UNCONFIGURED_SECRET")
    with pytest.raises(ValueError, match="Missing Kubernetes Secret references"):
        runner.prepare_input(spec, local)
    assert jobs.batch.creates == 0


def test_package_index_credentials_use_kubernetes_secrets(
    jobs, tmp_path, execution_context
):
    names = ("ARTIFACTORY_USERNAME", "ARTIFACTORY_PASSWORD")
    config = {
        "python_package_indexes": [
            {
                "url": "https://packages.example.test/simple",
                "username_env": names[0],
                "password_env": names[1],
            }
        ]
    }
    settings = KubernetesRunnerSettings(
        kubernetes=KubernetesJobSettings(
            secrets={
                name: {"name": "python-index", "key": name.lower()} for name in names
            }
        )
    )
    jobs.settings = settings.kubernetes
    item, spec, local = execution_context
    store, _ = prepare_store(tmp_path / "state.db", item, spec)
    try:
        runner = KubernetesAgentRunner(
            config, tmp_path, settings=settings, jobs=jobs, input_store=store
        )
        runner.launch(spec, local)
        rows = jobs.batch.body["spec"]["template"]["spec"]["containers"][0]["env"]
        for name in names:
            row = next(row for row in rows if row["name"] == name)
            assert row["valueFrom"]["secretKeyRef"]["name"] == "python-index"
            assert "value" not in row
        assert "cluster-secret-reference" not in json.dumps(jobs.batch.body)
        missing = KubernetesAgentRunner(
            config, tmp_path, settings=KubernetesRunnerSettings(), jobs=jobs
        )
        with pytest.raises(ValueError, match="ARTIFACTORY_PASSWORD"):
            missing.validate(spec, local)
    finally:
        store.close()
