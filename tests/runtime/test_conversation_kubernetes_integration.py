"""Real Codex Jobs + PostgreSQL, including follow-up recovery after HTTP restart."""

import asyncio
import json
import os
import secrets
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest

from app.agents.conversations import AgentConversations
from app.domain import RunIdentity
from app.reviews.contracts import PullRequestIdentity
from app.reviews.publication import PublishedPullRequest, ensure_execution_pull_request
from app.runtime.agent_runner import (
    WorkItemInput,
    _workflow_version,
    run_persisted_execution,
)
from app.runtime.kubernetes_jobs import LABEL
from app.runtime.kubernetes_runner import KubernetesAgentRunner
from app.workflows.models import AgentStep, CommandStep, Workflow

from . import test_kubernetes_integration, test_runner_protocol
from .test_docker_review_integration import _git

cluster = test_kubernetes_integration.cluster
wait_until = test_kubernetes_integration.wait_until
execution_context = test_runner_protocol.execution_context

pytestmark = pytest.mark.skipif(
    not os.getenv("FROG_CODEX_KUBERNETES_E2E"),
    reason="set FROG_CODEX_KUBERNETES_E2E, FROG_KUBERNETES_IMAGE and FROG_KUBERNETES_HOST_IP",
)


@pytest.mark.parametrize("finished_offline", [False, True])
def test_codex_new_job_same_conversation_and_recovery(
    cluster, tmp_path, execution_context, finished_offline, monkeypatch
):
    key = os.environ["AZURE_OPENAI_API_KEY"]
    cluster.core.create_namespaced_secret(
        cluster.namespace,
        {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {"name": "probe-codex"},
            "type": "Opaque",
            "stringData": {"azure-key": key},
        },
    )
    cluster.store.checkpoint_retention_count = 0
    configuration = {
        "agents": {"implementer": {"backend": "codex_cli"}},
        "agent_sessions": {"checkpoint_retention_count": 0},
        "codex_cli": {
            "provider": "azure",
            "model": "gpt-6-luna",
            "base_url": "https://pruebatasacionpermisos.openai.azure.com/openai/v1",
        },
        "agent_runner": {
            "backend": "kubernetes",
            "image": os.environ["FROG_KUBERNETES_IMAGE"],
            "control_plane_url": cluster.url,
            "timeout_seconds": 240.0,
            "kubernetes": {
                "namespace": cluster.namespace,
                "image_pull_policy": os.environ.get("FROG_KUBERNETES_IMAGE_PULL_POLICY", "Never"),
                "secrets": {
                    "AZURE_OPENAI_API_KEY": {"name": "probe-codex", "key": "azure-key"}
                },
            },
        },
    }
    item, original, local = execution_context
    nonce = "FROG_KUBE_" + secrets.token_hex(12)
    item.description = f"Remember this nonce for our conversation: {nonce}. Never write it into a file. Create kube-change.txt containing first. Do not commit."
    workflow = Workflow(
        name="conversation-kubernetes",
        steps=[
            CommandStep(id="setup", type="command", command="repository_setup"),
            AgentStep(id="implement", type="agent", agent="implementer"),
            CommandStep(id="tests", type="command", command="repository_tests"),
        ],
    )
    spec = original.model_copy(
        update={
            "execution_id": str(uuid4()),
            "repository_url": cluster.repository_url,
            "base_commit_sha": cluster.base,
            "start_commit_sha": cluster.base,
            "expected_remote_head_sha": None,
            "remote_head_observed": True,
            "workflow": workflow,
            "workflow_id": workflow.name,
            "workflow_version": _workflow_version(workflow),
            "work_item": WorkItemInput.from_work_item(item),
            "branch_name": "agent/TASK-1",
            "agent_provider": {"implementer": "codex_cli"},
            "test_command": [
                "python",
                "-c",
                "from pathlib import Path; assert Path('kube-change.txt').is_file()",
            ],
        }
    )
    runner = KubernetesAgentRunner(configuration, tmp_path, input_store=cluster.store)
    runtime_logs = {}
    checkpoint_log_checks = {}
    capability_log_checks = {}

    def capture_runtime_logs(runtime_id, cleanup):
        namespace, name = runtime_id.split("/", 1)
        job = cluster.batch.read_namespaced_job(name, namespace)
        pod = wait_until(lambda: next(iter(cluster.core.list_namespaced_pod(
            namespace, label_selector=f"job-name={name}"
        ).items), None))
        logs = cluster.core.read_namespaced_pod_log(
            pod.metadata.name, namespace, container="worker"
        )
        execution_id = (job.metadata.annotations or {})[LABEL + "execution-id"]
        container = job.spec.template.spec.containers[0]
        capabilities = [
            variable.value
            for variable in container.env or []
            if variable.name in {"FROG_RUNTIME_TOKEN", "FROG_CHECKPOINT_TOKEN"}
            and variable.value
        ]
        if any(capability in logs for capability in capabilities):
            raise AssertionError("Runtime capability leaked into Kubernetes Pod logs")
        runtime_logs[execution_id] = logs
        checkpoint_row = cluster.store.get_session_checkpoint(execution_id)
        if checkpoint_row is not None:
            checkpoint_log_checks[execution_id] = checkpoint_row["data"] not in logs
        capability_log_checks[execution_id] = not any(
            capability in logs for capability in capabilities
        )
        cleanup(runtime_id)

    initial_cleanup = runner.cleanup
    runner.cleanup = lambda runtime_id: capture_runtime_logs(runtime_id, initial_cleanup)

    publisher = Mock()
    publisher.ensure_pull_request.return_value = PublishedPullRequest(
        PullRequestIdentity("github_pr", "fixture", "owner/repo", "1"),
        "https://github.invalid/owner/repo/pull/1",
        False,
    )
    publish = lambda eid: ensure_execution_pull_request(
        cluster.store, eid, publisher, "backend"
    )
    assert run_persisted_execution(
        runner,
        spec,
        local,
        cluster.store,
        reporter=Mock(),
        pull_request_publisher=publish,
    )
    initial = cluster.store.get_task_execution(spec.execution_id)
    cluster.store.mark_tracker_finalized(
        RunIdentity(item.source, item.connection_id, item.external_id)
    )
    assert initial["runtime_cleaned_at"]
    assert not cluster.batch.list_namespaced_job(
        cluster.namespace, label_selector=LABEL + "managed=runner"
    ).items
    service = AgentConversations(
        cluster.store, None, configuration, tmp_path / "config.json"
    )
    service._execute = (
        Mock()
    )  # Reserve via product operation; simulate a supervisor crash after launch below.
    sid = cluster.store.conversation_for_execution(spec.execution_id)
    provider_session_id = service.snapshot(sid)["provider_session_id"]

    async def reserve():
        turn = await service.submit(
            sid,
            "Run python to sleep for 12 seconds, then write the nonce from our first turn into kube-resumed.txt. Keep kube-change.txt. Do not commit.",
        )
        await asyncio.gather(*service._tasks)
        return turn

    eid = asyncio.run(reserve())["execution_id"]
    from app.runtime.agent_runner import AgentExecutionSpec, DockerRunnerContext

    followup = AgentExecutionSpec.model_validate_json(
        json.dumps(cluster.store.get_task_execution(eid)["spec"])
    )
    context = DockerRunnerContext.model_validate(
        cluster.store.get_agent_conversation(sid)["runtime_policy"]
    )
    handle = runner.launch(followup, context)
    cluster.store.attach_task_runtime(
        eid, handle.backend, handle.runtime_id, handle.metadata
    )

    def started():
        pods = cluster.core.list_namespaced_pod(
            cluster.namespace, label_selector=LABEL + "managed=runner"
        ).items
        if not pods or pods[0].status.phase != "Running":
            return False
        return "RUNNING_AGENT" in cluster.core.read_namespaced_pod_log(
            pods[0].metadata.name, cluster.namespace
        )

    wait_until(started)
    # The real bootstrap/control-plane listener stops; the Job continues alone.
    cluster.server.kill()
    cluster.server.wait(timeout=10)
    offline_logs = ""
    if finished_offline:
        def waiting_for_checkpoint_ack():
            pods = cluster.core.list_namespaced_pod(
                cluster.namespace, label_selector=LABEL + "managed=runner"
            ).items
            if not pods:
                return False
            logs = cluster.core.read_namespaced_pod_log(
                pods[0].metadata.name, cluster.namespace, container="worker"
            )
            return "Checkpoint delivery retry" in logs

        wait_until(waiting_for_checkpoint_ack, 180)
        offline_logs = cluster.core.read_namespaced_pod_log(
            cluster.core.list_namespaced_pod(
                cluster.namespace, label_selector=LABEL + "managed=runner"
            ).items[0].metadata.name,
            cluster.namespace,
            container="worker",
        )
        assert runner.status(handle.runtime_id).state == "RUNNING"
        assert cluster.store.get_session_checkpoint(eid) is None
    restarted = KubernetesAgentRunner(
        configuration, tmp_path, input_store=cluster.store
    )
    assert restarted.find(followup).runtime_id == handle.runtime_id
    assert (
        len(
            cluster.batch.list_namespaced_job(
                cluster.namespace, label_selector=LABEL + "managed=runner"
            ).items
        )
        == 1
    )
    configuration_path = tmp_path / "config.json"
    configuration_path.write_text(json.dumps(configuration))
    capture_path = tmp_path / "recovered-pod-logs.jsonl"
    monkeypatch.setenv("FROG_KUBERNETES_E2E_LOG_CAPTURE_PATH", str(capture_path))
    cluster.start_server(configuration_path)
    # A new OS process runs the real RuntimeRecoveryWorker automatically.
    # The parent neither observes nor finalizes this execution.
    wait_until(lambda: cluster.store.get_task_execution(eid)["runtime_cleaned_at"], 240)
    final = cluster.store.get_task_execution(eid)
    assert (
        final["runtime_id"] == handle.runtime_id
        and final["runtime_id"] != initial["runtime_id"]
    )
    assert final["runtime_cleaned_at"] and final["status"] == "SUCCESS"
    assert final["result_branch"] == initial["result_branch"]
    assert final["result_commit_sha"] != initial["result_commit_sha"]
    _git(["merge-base", "--is-ancestor", initial["result_commit_sha"], final["result_commit_sha"]], cluster.bare)
    assert service.snapshot(sid)["provider_session_id"] == provider_session_id
    assert len(service.snapshot(sid)["messages"]) == 4
    durable_view = httpx.get(f"{cluster.http_url}/api/agent-sessions/{sid}").json()
    assert len(durable_view["messages"]) == 4
    assert durable_view["resume_available"]
    with httpx.stream("GET", f"{cluster.http_url}/api/agent-sessions/{sid}/events", timeout=15) as events:
        assert events.status_code == 200
        first_snapshot = next(line[6:] for line in events.iter_lines() if line.startswith("data: "))
        assert len(json.loads(first_snapshot)["messages"]) == 4
    assert cluster.store.get_session_checkpoint(eid)
    assert cluster.store.conversation_checkpoint_usage(sid)["count"] == 1
    assert cluster.store.get_session_checkpoint(initial["execution_id"]) is None
    assert (
        _git(["show", "agent/TASK-1:kube-resumed.txt"], cluster.bare).strip() == nonce
    )
    assert publisher.ensure_pull_request.call_count == 1
    assert not local.repository_path.exists() and not local.workspace_root.exists()
    wait_until(lambda: not cluster.core.list_namespaced_pod(
        cluster.namespace, label_selector=LABEL + "managed=runner"
    ).items)
    recovery_captures = [
        json.loads(line)
        for line in capture_path.read_text(encoding="utf-8").splitlines()
    ]
    capture_path.unlink()
    for capture in recovery_captures:
        runtime_logs[capture["execution_id"]] = capture["logs"]
        checkpoint_log_checks[capture["execution_id"]] = (
            capture["checkpoint_present"] and not capture["checkpoint_in_logs"]
        )
        capability_log_checks[capture["execution_id"]] = not capture[
            "capability_in_logs"
        ]
    assert len(runtime_logs) == 2, "Expected Pod logs captured before each Job cleanup"
    assert len(checkpoint_log_checks) == 2 and all(
        checkpoint_log_checks.values()
    ), "Checkpoint payload leaked into Kubernetes Pod logs or was not durable"
    assert all(capability_log_checks.values()), "Runtime capability leaked into Kubernetes Pod logs"
    proof_path = (
        Path(os.environ["FROG_CONVERSATION_PROOF_DIR"])
        if os.environ.get("FROG_CONVERSATION_PROOF_DIR")
        else tmp_path
    )
    (
        proof_path / f"agent-conversations-kubernetes-recovery-{finished_offline}.json"
    ).write_text(
        json.dumps(
            {
                "session_id": sid,
                "provider_session_id": provider_session_id,
                "initial_runtime_id": initial["runtime_id"],
                "followup_runtime_id": final["runtime_id"],
                "adopted_same_job": True,
                "finished_offline": finished_offline,
                "context_verified": True,
                "checkpoint_persisted": True,
                "pod_logs_checkpoint_free": True,
                "finished_offline_waited_for_ack": not finished_offline or bool(offline_logs),
                "provider_version": cluster.store.get_session_checkpoint(eid)["provider_version"],
                "retained_checkpoints": cluster.store.conversation_checkpoint_usage(sid)["count"],
                "jobs_and_pods_cleaned": True,
            },
            indent=2,
        )
    )
