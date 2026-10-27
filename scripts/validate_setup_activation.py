import json
import os
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx


def main() -> None:
    root = Path("docs_local") / f"setup-apply-smoke-{uuid.uuid4().hex[:8]}"
    root.mkdir(parents=True)
    config = (root / "config.json").resolve()
    environment = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("FROG_", "JIRA_", "LINEAR_", "BITBUCKET_", "GITHUB_"))
    }
    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        port = reserve.getsockname()[1]
    environment.update(
        FROG_DATA_DIR=str((root / "data").resolve()),
        FROG_CONFIGURATION_MODE="database",
        FROG_ADMIN_TOKEN="synthetic-smoke-admin-000000000000000000000",
        ORCHESTRATOR_PORT=str(port),
    )
    headers = {"Authorization": "Bearer " + environment["FROG_ADMIN_TOKEN"]}
    configuration = {
        "workspace_root": str((root / "workspaces").resolve()),
        "agent_runner": {"backend": "local"},
        "agents": {"implementer": {"backend": "codex_cli"}},
        "repositories": {
            "demo": {
                "url": "https://git.example/demo.git",
                "local_path": str((root / "demo").resolve()),
                "base_branch": "main",
            }
        },
    }

    def wait_for(client, predicate):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise AssertionError("Control plane exited; inspect server.log")
            try:
                result = predicate(client)
                if result:
                    return result
            except httpx.RequestError:
                pass
            time.sleep(0.15)
        raise AssertionError("Control plane did not reach expected state")

    health_probes = 0

    def wait_for_activation(client, previous):
        nonlocal health_probes
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            # Unlike initial startup, activation must never lose the listener.
            assert client.get("/health").status_code == 200
            health_probes += 1
            response = client.get("/api/setup/activation")
            assert response.status_code == 200
            status = response.json()
            assert status["state"] != "failed", status
            if status["state"] == "active" and status["instance"] != previous:
                return
            time.sleep(0.05)
        raise AssertionError("Configuration did not activate")

    with (root / "server.log").open("w") as output:
        process = subprocess.Popen(
            [sys.executable, "-m", "app", "run", "--config", str(config)],
            env=environment,
            stdout=output,
            stderr=subprocess.STDOUT,
        )
        try:
            with httpx.Client(
                base_url=f"http://127.0.0.1:{port}", headers=headers, timeout=3
            ) as client:
                wait_for(
                    client,
                    lambda c: c.get("/api/setup/activation").json().get("instance"),
                )
                assert client.get("/api/setup/options").json()["config_exists"] is False
                for revision in (0, 1):
                    configuration["workspace_root"] = str(
                        (root / f"workspaces-{revision}").resolve()
                    )
                    response = client.put(
                        "/api/setup/configuration",
                        json=configuration,
                        headers={"If-Match": str(revision)},
                    )
                    assert response.status_code == 200, response.text
                    previous = client.get("/api/setup/activation").json()["instance"]
                    response = client.post("/api/setup/apply")
                    assert response.status_code == 200, response.text
                    wait_for_activation(client, previous)
                    assert (
                        client.get("/api/setup/managed").json()["restart_required"]
                        is False
                    )
                    assert (
                        client.get("/api/repository-actions").json()["available"]
                        is True
                    )
                    assert (
                        client.get("/api/setup/options").json()["workspace_root"]
                        == configuration["workspace_root"]
                    )
                server_log = (root / "server.log").read_text(encoding="utf-8")
                assert server_log.count("Started server process") == 1
                assert "Shutting down" not in server_log
                result = {
                    "status": "PASS",
                    "process_id": process.pid,
                    "applies": 2,
                    "same_process": process.poll() is None,
                    "listener_starts": 1,
                    "health_probes_during_activation": health_probes,
                    "first_setup": True,
                    "subsequent_edit": True,
                    "hosted_calls": 0,
                }
                (root / "result.json").write_text(json.dumps(result, indent=2))
                print(json.dumps({"evidence": str(root), **result}))
        finally:
            process.terminate()
            process.wait(timeout=15)


if __name__ == "__main__":
    main()
