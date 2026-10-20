"""Real, restartable bootstrap listener for the opt-in Kubernetes E2E."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import uvicorn

from app.storage.persistence import open_run_store
from app.configuration import load_configuration
from app.web.server import create_app

if __name__ == "__main__":
    database_url, port, *configuration_paths = sys.argv[1:]
    configuration = load_configuration(Path(configuration_paths[0])) if configuration_paths else {}
    store = open_run_store({**configuration, "database_url": database_url}, Path.cwd(), recover=False)
    try:
        options = {}
        if configuration_paths:
            from app.agents.conversations import AgentConversations
            from app.integrations.trackers.recovery import recovered_tracker_services
            from app.run_registry import RunRegistry
            from app.runtime.kubernetes_runner import KubernetesAgentRunner
            from app.runtime.recovery import RuntimeRecoveryWorker

            configuration_path = Path(configuration_paths[0])
            registry = RunRegistry()
            worker = RuntimeRecoveryWorker(store, registry,
                lambda stop: KubernetesAgentRunner(configuration, configuration_path.parent,
                    input_store=store, shutdown_event=stop),
                lambda execution: recovered_tracker_services(configuration, execution, store))
            options = {"registry": registry, "workers": (worker,),
                "conversations": AgentConversations(store, registry, configuration, configuration_path)}
        uvicorn.run(create_app(store=store, **options), host="0.0.0.0", port=int(port), log_level="warning")
    finally:
        store.close()
