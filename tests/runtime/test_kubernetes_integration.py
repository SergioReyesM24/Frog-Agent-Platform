"""Opt-in real Jobs, workers, PostgreSQL, Git and control-plane restart.

Set FROG_KUBERNETES_IMAGE and FROG_KUBERNETES_HOST_IP. The latter is the host
address reachable from Pods (Docker Desktop: host.docker.internal's address
inside a container). Services expose fixture listeners only inside the cluster.
kubectl is used solely for a test PostgreSQL port-forward, never by a runtime.
"""

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import httpx
import pytest
from kubernetes import client, config

from app.domain import RunIdentity
from app.repositories.kubernetes_actions import (
    KubernetesRepositoryActionRuntime,
    KubernetesRepositoryActionSettings,
)
from app.repositories.remote_action import RemoteRepositoryActionRunner
from app.repositories.git.workspace import GitWorkspace
from app.reviews.contracts import PullRequestIdentity
from app.reviews.kubernetes import KubernetesReviewRunner, KubernetesReviewSettings
from app.reviews.publication import PublishedPullRequest, ensure_execution_pull_request
from app.runtime.agent_runner import _workflow_version, resume_persisted_execution
from app.runtime.kubernetes_jobs import LABEL, KubernetesJobs, KubernetesJobSettings
from app.runtime.kubernetes_runner import (
    KubernetesAgentRunner,
    KubernetesRunnerSettings,
)
from app.storage.persistence import open_run_store
from app.workflows.models import AgentStep, CommandStep, Workflow

from . import test_runner_protocol
from .test_docker_review_integration import _free_port, _git, _stop_process
from .test_review_runtime import _snapshot

execution_context = test_runner_protocol.execution_context

pytestmark = pytest.mark.skipif(
    not os.environ.get("FROG_KUBERNETES_IMAGE"), reason="set FROG_KUBERNETES_IMAGE for real Kubernetes E2E",
)


def wait_until(check, timeout=120):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if value := check():
            return value
        time.sleep(0.2)
    raise AssertionError("Kubernetes fixture did not reach its expected state")


@pytest.fixture
def cluster(tmp_path):
    config.load_kube_config()
    core = client.CoreV1Api()
    batch = client.BatchV1Api()
    namespace = "frog-e2e-" + uuid4().hex[:10]
    core.create_namespace(client.V1Namespace(metadata=client.V1ObjectMeta(name=namespace)))
    processes = []
    host_ip = os.environ["FROG_KUBERNETES_HOST_IP"]
    try:
        # PostgreSQL is deliberately disposable here; production uses an
        # externally operated PostgreSQL service and its existing backups.
        core.create_namespaced_pod(namespace, {"apiVersion": "v1", "kind": "Pod",
            "metadata": {"name": "postgres", "labels": {"app": "postgres"}},
            "spec": {"containers": [{"name": "postgres", "image": "postgres:16-alpine",
                "env": [{"name": "POSTGRES_USER", "value": "frog"},
                        {"name": "POSTGRES_PASSWORD", "value": "frog"},
                        {"name": "POSTGRES_DB", "value": "frog"}],
                "readinessProbe": {"exec": {"command": ["pg_isready", "-U", "frog"]}}}]}})
        core.create_namespaced_service(namespace, {"apiVersion": "v1", "kind": "Service",
            "metadata": {"name": "postgres"}, "spec": {"selector": {"app": "postgres"},
            "ports": [{"port": 5432, "targetPort": 5432}]}})
        wait_until(lambda: all(row.ready for row in core.read_namespaced_pod("postgres", namespace).status.container_statuses or [])
                   and core.read_namespaced_pod("postgres", namespace).status.phase == "Running")
        pg_port = _free_port()
        forwarding = subprocess.Popen(["kubectl", "-n", namespace, "port-forward", "service/postgres", f"{pg_port}:5432"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        processes.append(forwarding)

        def port_ready():
            try:
                with socket.create_connection(("127.0.0.1", pg_port), timeout=0.1):
                    return True
            except OSError:
                return False

        wait_until(port_ready, 20)
        database_url = f"postgresql+psycopg://frog:frog@127.0.0.1:{pg_port}/frog"
        store = open_run_store({"database_url": database_url}, tmp_path, recover=False)
        control_port, git_port = _free_port(), _free_port()
        # ClusterIP routes only to the temporary fixture listeners. No ingress,
        # NodePort, public dashboard, or host workspace mount is involved.
        core.create_namespaced_service(namespace, {"apiVersion": "v1", "kind": "Service",
            "metadata": {"name": "fixtures"}, "spec": {"ports": [
                {"name": "http", "port": 8000, "targetPort": control_port},
                {"name": "git", "port": 9418, "targetPort": git_port}]}})
        core.create_namespaced_endpoints(namespace, {"apiVersion": "v1", "kind": "Endpoints",
            "metadata": {"name": "fixtures"}, "subsets": [{"addresses": [{"ip": host_ip}],
                "ports": [{"name": "http", "port": control_port}, {"name": "git", "port": git_port}]}]})
        git_root = tmp_path / "git"
        git_root.mkdir()
        bare = git_root / "repo.git"
        seed = tmp_path / "seed"
        seed.mkdir()
        _git(["init", "--bare", "--initial-branch=main", str(bare)])
        _git(["config", "daemon.receivepack", "true"], bare)
        _git(["init", "--initial-branch=main"], seed)
        _git(["config", "user.name", "Kubernetes E2E"], seed)
        _git(["config", "user.email", "test@example.invalid"], seed)
        (seed / "README.md").write_text("base\n")
        (seed / "requirements.txt").write_text("")
        (seed / ".gitignore").write_text(".venv/\n")
        _git(["add", "."], seed)
        _git(["commit", "-m", "base"], seed)
        base = _git(["rev-parse", "HEAD"], seed)
        _git(["remote", "add", "origin", str(bare)], seed)
        _git(["push", "origin", "main"], seed)
        (seed / "README.md").write_text("review head\n")
        _git(["commit", "-am", "head"], seed)
        head = _git(["rev-parse", "HEAD"], seed)
        _git(["push", "origin", "HEAD:review-head"], seed)
        daemon = subprocess.Popen(["git", "daemon", "--reuseaddr", "--export-all", "--enable=receive-pack",
            f"--base-path={git_root}", "--listen=0.0.0.0", f"--port={git_port}"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        processes.append(daemon)
        listener_log = (tmp_path / "bootstrap.log").open("w")

        def start_server(configuration_path=None):
            process = subprocess.Popen([sys.executable, str(Path(__file__).with_name("kubernetes_bootstrap_server.py")),
                database_url, str(control_port), *([str(configuration_path)] if configuration_path else [])], stdout=listener_log, stderr=listener_log)
            processes.append(process)

            def ready():
                assert process.poll() is None, (tmp_path / "bootstrap.log").read_text()
                try:
                    return httpx.get(f"http://127.0.0.1:{control_port}/", timeout=1).status_code == 200
                except httpx.TransportError:
                    return False

            wait_until(ready, 20)
            return process

        server = start_server()
        settings = KubernetesJobSettings(namespace=namespace)
        jobs = KubernetesJobs(settings, batch_api=batch, core_api=core)
        fixture = SimpleNamespace(core=core, batch=batch, namespace=namespace, store=store, jobs=jobs,
            settings=settings, base=base, head=head, bare=bare, server=server, start_server=start_server,
            http_url=f"http://127.0.0.1:{control_port}",
            url=f"http://fixtures.{namespace}.svc.cluster.local:8000",
            repository_url=f"git://fixtures.{namespace}.svc.cluster.local:9418/repo.git")
        yield fixture
        assert not batch.list_namespaced_job(namespace, label_selector=LABEL + "managed=runner").items
        assert not core.list_namespaced_pod(namespace, label_selector=LABEL + "managed=runner").items
        store.close()
        listener_log.close()
    finally:
        for process in reversed(processes):
            _stop_process(process)
        core.delete_namespace(namespace)


@pytest.mark.parametrize("finished_offline", [False, True])
def test_task_real_job_restart_adoption_events_push_and_cleanup(cluster, tmp_path, execution_context, finished_offline):
    item, original, local = execution_context
    workflow = Workflow(name="kubernetes-task", steps=[AgentStep(id="implement", type="agent", agent="implementer"),
        CommandStep(id="tests", type="command", command="repository_tests")])
    spec = original.model_copy(update={"execution_id": uuid4().hex, "repository_url": cluster.repository_url,
        "base_commit_sha": cluster.base, "start_commit_sha": cluster.base,
        "expected_remote_head_sha": None, "remote_head_observed": True,
        "workflow": workflow, "workflow_id": workflow.name,
        "workflow_version": _workflow_version(workflow), "test_command": ["python", "-c", "from pathlib import Path; assert Path('kubernetes.txt').read_text() == 'job result'"]})
    configuration = {"agents": {"implementer": {"backend": "synthetic"}}, "cli_backends": {"synthetic": {
        "argv": ["python", "-c", "import time; from pathlib import Path; time.sleep(8); Path('kubernetes.txt').write_text('job result')"],
        "credential_environment": []}}}
    item_id = cluster.store.save_work_item(item)
    cluster.store.create_task_execution(spec.execution_id, RunIdentity(item.source, item.connection_id, item.external_id),
        spec.attempt, spec.base_commit_sha, spec.model_dump(mode="json"), work_item_db_id=item_id)
    cluster.store.update_task_execution_runtime(spec.execution_id, "kubernetes")
    settings = KubernetesRunnerSettings(image=os.environ["FROG_KUBERNETES_IMAGE"], control_plane_url=cluster.url,
        timeout_seconds=90, kubernetes=cluster.settings)
    runner = KubernetesAgentRunner(configuration, tmp_path, settings=settings, input_store=cluster.store, jobs=cluster.jobs)
    handle = runner.launch(spec, local)
    # Deliberately leave runtime_id unpersisted, then crash the real listener.
    def worker_started():
        pods = cluster.core.list_namespaced_pod(cluster.namespace, label_selector=LABEL + "managed=runner").items
        if pods and pods[0].status.phase in {"Failed", "Succeeded"}:
            raise AssertionError(cluster.core.read_namespaced_pod_log(pods[0].metadata.name, cluster.namespace))
        if not pods or pods[0].status.phase != "Running":
            return False
        logs = cluster.core.read_namespaced_pod_log(pods[0].metadata.name, cluster.namespace)
        return "step_started" in logs

    wait_until(worker_started)
    cluster.server.kill()
    cluster.server.wait(timeout=10)
    if finished_offline:
        wait_until(lambda: runner.status(handle.runtime_id).state in {"SUCCEEDED", "FAILED"})
    cluster.start_server()
    restarted = KubernetesAgentRunner(configuration, tmp_path, settings=settings, input_store=cluster.store, jobs=cluster.jobs)
    assert restarted.find(spec).runtime_id == handle.runtime_id
    reporter = Mock()
    publisher = Mock()
    publisher.ensure_pull_request.return_value = PublishedPullRequest(
        PullRequestIdentity("github_pr", "synthetic-github", "team/repo", "1"),
        "https://github.invalid/team/repo/pull/1", False)
    succeeded = resume_persisted_execution(restarted, spec, cluster.store, reporter=reporter,
        pull_request_publisher=lambda execution_id: ensure_execution_pull_request(
            cluster.store, execution_id, publisher, "backend"))
    assert succeeded, json.dumps([cluster.store.get_run_logs(run["id"]) for run in cluster.store.list_runs()])
    row = cluster.store.get_task_execution(spec.execution_id)
    assert row["runtime_id"] == handle.runtime_id and row["status"] == "SUCCESS" and row["runtime_cleaned_at"]
    assert row["validation_status"] == "PASS"
    assert row["publication_status"] == "PUSHED"
    assert row["pull_request"]["url"] == "https://github.invalid/team/repo/pull/1"
    assert row["pull_request"]["draft"] is False
    ensure_execution_pull_request(cluster.store, spec.execution_id, publisher, "backend")
    publisher.ensure_pull_request.assert_called_once()
    assert _git(["--git-dir", str(cluster.bare), "show", "agent/TASK-1:kubernetes.txt"]) == "job result"
    assert len(cluster.store.list_runs()) == 1 and not cluster.store.incomplete_runs()
    reporter.completed.assert_called_once()
    assert runner.find(spec) is None


def test_review_real_job_returns_revision_bound_submission_and_diff(cluster, tmp_path):
    snapshot = _snapshot()
    from dataclasses import replace
    snapshot = replace(snapshot, base_sha=cluster.base, head_sha=cluster.head)
    workflow = Workflow(name="pr-review", steps=[AgentStep(id="review", type="agent", agent="reviewer")])
    payload = {"kind": "review", "payload": {"summary": "Kubernetes review complete", "findings": [], "responses": []}}
    configuration = {"agents": {"reviewer": {"backend": "synthetic"}}, "cli_backends": {"synthetic": {
        "argv": ["python", "-c", f"import json; print(json.dumps({payload!r}))"], "read_only": True,
        "repository_checks": True, "json_submissions": ["review"], "credential_environment": []}}}
    runner = KubernetesReviewRunner(configuration, tmp_path, cluster.store, jobs=cluster.jobs,
        settings=KubernetesReviewSettings(image=os.environ["FROG_KUBERNETES_IMAGE"], control_plane_url=cluster.url,
            timeout_seconds=90, kubernetes=cluster.settings))
    # Synthetic fixture Git is deliberately unauthenticated git://. Production
    # HTTPS URL validation is exercised separately and is never disabled there.
    with patch("app.reviews.remote._validate_repository_url"):
        result = runner.run(cluster.repository_url, snapshot, workflow)
    assert result.status == "SUCCESS" and result.submission.summary == "Kubernetes review complete"
    assert (result.base_sha, result.head_sha) == (cluster.base, cluster.head)
    assert "+review head" in result.publication_diff
    row = cluster.store.get_review_execution(result.execution_id)
    assert row["runtime_backend"] == "kubernetes" and row["runtime_cleaned_at"]


def test_repository_action_real_job_persists_report_and_cleans_runtime(cluster, tmp_path):
    configuration = {
        "workspace_root": str(tmp_path / "worktrees"),
        "agents": {"reviewer": {"backend": "synthetic"}},
        "cli_backends": {"synthetic": {
            "argv": ["python", "-c", "print('# Kubernetes repository action report')"],
            "read_only": True,
            "credential_environment": [],
        }},
        "repositories": {"service": {
            "url": cluster.repository_url,
            "local_path": str(tmp_path / "repository"),
            "base_branch": "main",
            "test_command": ["python", "-m", "pytest"],
        }},
    }
    settings = KubernetesRepositoryActionSettings(
        image=os.environ["FROG_KUBERNETES_IMAGE"],
        control_plane_url=cluster.url,
        timeout_seconds=90,
        kubernetes=cluster.settings,
    )
    runtime = KubernetesRepositoryActionRuntime(settings, jobs=cluster.jobs)
    runner = RemoteRepositoryActionRunner(
        configuration,
        cluster.store,
        settings,
        runtime,
        environment={},
    )
    repository = SimpleNamespace(
        git=GitWorkspace(
            tmp_path / "repository",
            "main",
            tmp_path / "worktrees",
            cluster.repository_url,
        ),
        test_command=["python", "-m", "pytest"],
    )
    job = {
        "id": uuid4().hex,
        "repository": "service",
        "action": "code-review",
        "prompt": "Inspect the repository and report one concise result.",
        "agent": "reviewer",
        "timeout_minutes": 2,
        "base_branch": "main",
        "base_sha": None,
        "attempt": 1,
    }
    result = runner.run(job, None, repository)
    row = cluster.store.get_repository_action_execution(result.execution_id)
    assert result.status == "SUCCESS"
    assert "Kubernetes repository action report" in result.report
    assert result.base_sha == cluster.base
    assert row["status"] == "SUCCESS" and row["runtime_cleaned_at"]
    assert row["result"]["report"] == result.report
    assert cluster.jobs.find("repository-action", result.execution_id, 1) is None


@pytest.mark.skipif(not os.environ.get("FROG_CONTROL_PLANE_IMAGE"), reason="set FROG_CONTROL_PLANE_IMAGE for deployment smoke")
def test_production_control_plane_image_restarts_with_postgresql_and_no_agent_clis(cluster, execution_context):
    import yaml
    from kubernetes import utils

    core, namespace = cluster.core, cluster.namespace
    # Apply the real RBAC/deployment/service templates to this isolated fixture
    # namespace, using its disposable PostgreSQL rather than production Secrets.
    root = Path(__file__).resolve().parents[2] / "deploy/kubernetes"
    for document in yaml.safe_load_all((root / "rbac.yaml").read_text()):
        document["metadata"]["namespace"] = namespace
        for subject in document.get("subjects", []):
            subject["namespace"] = namespace
        utils.create_from_dict(core.api_client, document, namespace=namespace)
    authorization = client.AuthorizationV1Api()
    for group, resource, verb, allowed in [("batch", "jobs", "create", True),
                                           ("", "pods/log", "get", True),
                                           ("", "secrets", "get", False)]:
        review = authorization.create_subject_access_review({"apiVersion": "authorization.k8s.io/v1",
            "kind": "SubjectAccessReview", "spec": {
                "user": f"system:serviceaccount:{namespace}:frog-control-plane",
                "resourceAttributes": {"namespace": namespace, "group": group, "resource": resource, "verb": verb}}})
        assert review.status.allowed is allowed
    policy = yaml.safe_load((root / "network-policy.yaml").read_text())
    policy["metadata"]["namespace"] = namespace
    client.NetworkingV1Api().create_namespaced_network_policy(namespace, policy, dry_run="All")
    service = yaml.safe_load((root / "control-plane-service.yaml").read_text())
    service["metadata"]["namespace"] = namespace
    core.create_namespaced_service(namespace, service)
    configuration = {"database_url_env": "DATABASE_URL", "workspace_root": "/var/lib/frog/workspaces",
        "repositories": {"test": {"url": "https://example.invalid/repo.git", "base_branch": "main"}},
        "agent_runner": {"backend": "kubernetes", "kubernetes": {"namespace": namespace}},
        "review_runner": {"backend": "kubernetes"}}
    core.create_namespaced_config_map(namespace, {"metadata": {"name": "frog-config"},
        "data": {"config.json": json.dumps(configuration)}})
    core.create_namespaced_secret(namespace, {"metadata": {"name": "frog-control-plane"},
        "stringData": {"database-url": "postgresql+psycopg://frog:frog@postgres:5432/frog"}})
    deployment = yaml.safe_load((root / "control-plane-deployment.yaml").read_text())
    deployment["metadata"]["namespace"] = namespace
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    container["image"] = os.environ["FROG_CONTROL_PLANE_IMAGE"]
    container["command"] = ["python", "-c", ("import shutil,runpy,sys; "
        "assert all(shutil.which(name) is None for name in ('codex','claude','node')); "
        "sys.argv=['app','run','--config','/etc/frog/config.json']; runpy.run_module('app',run_name='__main__')")]
    container["args"] = []
    apps = client.AppsV1Api()
    apps.create_namespaced_deployment(namespace, deployment)

    def running_server():
        pods = core.list_namespaced_pod(namespace, label_selector="app=frog").items
        if pods and all(row.ready for row in pods[0].status.container_statuses or []):
            return pods[0] if pods[0].status.phase == "Running" else None
        return None

    first = wait_until(running_server)
    item = execution_context[0]
    item_id = cluster.store.save_work_item(item)
    run_id = cluster.store.start_workflow(item_id, "postgres-restart-proof")
    cluster.store.finish_workflow(run_id, "SUCCESS")
    core.delete_namespaced_pod(first.metadata.name, namespace)
    wait_until(lambda: (pod if (pod := running_server()) and pod.metadata.uid != first.metadata.uid else None))
    port = _free_port()
    forwarding = subprocess.Popen(["kubectl", "-n", namespace, "port-forward", "service/frog", f"{port}:8000"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        def stored_history():
            try:
                response = httpx.get(f"http://127.0.0.1:{port}/api/runs", timeout=1)
                return response if response.status_code == 200 else None
            except httpx.TransportError:
                return None
        response = wait_until(stored_history, 20)
        assert "postgres-restart-proof" in response.text
        assert cluster.store.get_run(run_id)["status"] == "SUCCESS"
    finally:
        _stop_process(forwarding)
