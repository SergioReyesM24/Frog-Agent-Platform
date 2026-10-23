"""Subprocess server used by the opt-in crash/restart integration test."""

import asyncio
import json
import os
import sys
from pathlib import Path
from threading import Event

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.domain import RunIdentity
from app.integrations.trackers.recovery import recovered_tracker_services
from app.run_registry import RunRegistry
from app.runtime.agent_runner import (
    AgentExecutionSpec,
    LocalRunnerContext,
    run_persisted_execution,
)
from app.runtime.docker_runner import DockerAgentRunner, DockerRunnerSettings
from app.runtime.recovery import RuntimeRecoveryWorker
from app.storage.persistence import RunStore
from app.storage.recovery import detect_interrupted_runs
from app.web.server import create_app


def main():
    import uvicorn

    mode, request_path, port = sys.argv[1:]
    request = json.loads(Path(request_path).read_text(encoding="utf-8"))
    config = request["configuration"]
    store = RunStore(config["database_path"])
    detect_interrupted_runs(store)
    spec = AgentExecutionSpec.model_validate_json(json.dumps(request["execution"]))
    local = LocalRunnerContext.model_validate_json(json.dumps(request["local"]))
    registry = RunRegistry()
    settings = DockerRunnerSettings(image=os.environ["FROG_AGENT_RUNNER_IMAGE"], timeout_seconds=40,
                                    control_plane_url=f"http://host.docker.internal:{port}")

    def backend(stop):
        runner = DockerAgentRunner(config, local.config_root, settings=settings, shutdown_event=stop, input_store=store)
        if mode == "launch" and request.get("fault") == "bootstrap-restart":
            runner.observe = lambda *args: os._exit(89)
        return runner

    class LaunchWorker:
        running = False

        def __init__(self):
            self.stopped = Event()

        async def run(self):
            self.running = True
            await asyncio.to_thread(self.execute)

        def execute(self):
            identity = RunIdentity(spec.work_item.source, spec.work_item.connection_id, spec.work_item.external_id)
            registry.start(identity)
            with recovered_tracker_services(config, spec, store) as services:
                if request.get("fault") == "pr-confirmation-lost":
                    store.save_execution_pull_request = lambda *args: os._exit(87)
                elif request.get("fault") == "report-confirmation-lost":
                    store.mark_runner_report_published = lambda *args: os._exit(88)
                run_persisted_execution(backend(self.stopped), spec, local, store,
                                        registry=registry, reporter=services.reporter,
                                        pull_request_publisher=services.publish_pull_request)

        def stop(self):
            self.stopped.set()

    worker = LaunchWorker() if mode == "launch" else RuntimeRecoveryWorker(
        store, registry, backend,
        lambda execution: recovered_tracker_services(config, execution, store),
    )
    uvicorn.run(create_app(registry, store, workers=(worker,)), host="0.0.0.0", port=int(port), log_level="warning")


if __name__ == "__main__":
    main()
