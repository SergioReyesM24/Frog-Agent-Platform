"""Real, restartable bootstrap listener for the opt-in Kubernetes E2E."""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import uvicorn

from app.configuration import load_configuration
from app.storage.persistence import open_run_store
from app.web.server import create_app

if __name__ == "__main__":
    database_url, port, *configuration_paths = sys.argv[1:]
    configuration = load_configuration(Path(configuration_paths[0])) if configuration_paths else {}
    store = open_run_store({**configuration, "database_url": database_url}, Path.cwd(), recover=False)
    try:
        options = {}
        if configuration_paths:
            from kubernetes import client, config

            from app.agents.conversations import AgentConversations
            from app.integrations.trackers.recovery import recovered_tracker_services
            from app.run_registry import RunRegistry
            from app.runtime.kubernetes_jobs import LABEL
            from app.runtime.kubernetes_runner import KubernetesAgentRunner
            from app.runtime.recovery import RuntimeRecoveryWorker

            configuration_path = Path(configuration_paths[0])
            registry = RunRegistry()

            def create_runner(stop):
                runner = KubernetesAgentRunner(
                    configuration,
                    configuration_path.parent,
                    input_store=store,
                    shutdown_event=stop,
                )
                capture_path = os.environ.get("FROG_KUBERNETES_E2E_LOG_CAPTURE_PATH")
                if capture_path:
                    config.load_kube_config()
                    original_cleanup = runner.cleanup

                    def cleanup_after_capture(runtime_id):
                        namespace, name = runtime_id.split("/", 1)
                        batch = client.BatchV1Api()
                        core = client.CoreV1Api()
                        job = batch.read_namespaced_job(name, namespace)
                        pods = core.list_namespaced_pod(
                            namespace, label_selector=f"job-name={name}"
                        ).items
                        if not pods:
                            raise AssertionError("Recovery Job has no Pod to inspect")
                        pod = pods[0]
                        logs = core.read_namespaced_pod_log(
                            pod.metadata.name, namespace, container="worker"
                        )
                        execution_id = (job.metadata.annotations or {})[
                            LABEL + "execution-id"
                        ]
                        container = job.spec.template.spec.containers[0]
                        capabilities = [
                            variable.value
                            for variable in container.env or []
                            if variable.name
                            in {"FROG_RUNTIME_TOKEN", "FROG_CHECKPOINT_TOKEN"}
                            and variable.value
                        ]
                        checkpoint = store.get_session_checkpoint(execution_id)
                        checkpoint_data = (
                            checkpoint["data"] if checkpoint is not None else None
                        )
                        record = {
                            "execution_id": execution_id,
                            "logs": logs,
                            "checkpoint_present": checkpoint_data is not None,
                            "checkpoint_in_logs": (
                                checkpoint_data in logs
                                if checkpoint_data is not None
                                else None
                            ),
                            "capability_in_logs": any(
                                capability in logs for capability in capabilities
                            ),
                        }
                        path = Path(capture_path)
                        path.parent.mkdir(parents=True, exist_ok=True)
                        with path.open("a", encoding="utf-8") as output:
                            output.write(json.dumps(record) + "\n")
                        original_cleanup(runtime_id)

                    runner.cleanup = cleanup_after_capture
                return runner

            worker = RuntimeRecoveryWorker(store, registry,
                create_runner,
                lambda execution: recovered_tracker_services(configuration, execution, store))
            options = {"registry": registry, "workers": (worker,),
                "conversations": AgentConversations(store, registry, configuration, configuration_path)}
        uvicorn.run(create_app(store=store, **options), host="0.0.0.0", port=int(port), log_level="warning")
    finally:
        store.close()
