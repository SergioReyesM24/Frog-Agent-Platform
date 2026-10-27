"""Validate a clean Compose install, encrypted UI settings and a native Docker task.

Uses only temporary demo data and synthetic agent work. No cloud APIs or model calls.
"""

import json
import secrets
import socket
import subprocess
import tempfile
import time
from pathlib import Path

import httpx

from app.version import RUNNER_IMAGE
from tests.runtime.test_native_docker_integration import (
    _start_git_remote,
    _stop_process,
)


def command(arguments: list[str], *, input_text: str | None = None) -> str:
    result = subprocess.run(arguments, input=input_text, capture_output=True, text=True, check=False)
    if result.returncode:
        raise RuntimeError(f"Validation command failed: {arguments[0]} ({result.returncode})\n{result.stderr[-2000:]}")
    return result.stdout.strip()


def main():
    root = Path(__file__).resolve().parents[1]
    project = "frog-h5-check-" + secrets.token_hex(4)
    result = {"project": project, "checks": {}}
    with tempfile.TemporaryDirectory(prefix="frog-h5-compose-") as temporary:
        workspace = Path(temporary).resolve()
        assert workspace.name.startswith("frog-h5-compose-") and workspace.parent == Path(tempfile.gettempdir()).resolve()
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        override = workspace / "compose.override.yaml"
        override.write_text(f'services:\n  app:\n    ports: !override\n      - "127.0.0.1:{port}:8000"\n', encoding="utf-8")
        compose = ["docker", "compose", "-f", str(root / "compose.yaml"), "-f", str(override), "-p", project]
        daemon = None
        execution_id = None
        admin_token = native_token = key_hash = ""
        try:
            command(compose + ["build"])
            command(compose + ["up", "-d", "--no-build"])
            app_id = command(compose + ["ps", "-q", "app"])
            assert app_id

            def in_app(code: str) -> str:
                return command(["docker", "exec", app_id, "python", "-c", code])

            base = f"http://127.0.0.1:{port}"
            with httpx.Client(base_url=base, trust_env=False, timeout=15) as client:
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    try:
                        if client.get("/api/health").status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    time.sleep(0.2)
                else:
                    raise AssertionError("Clean Compose server did not become ready")
                assert client.get("/api/setup/options").status_code == 401
                admin_token = in_app("from pathlib import Path; print(Path('/var/lib/frog/admin-token').read_text())")
                key_hash = in_app("from pathlib import Path; import hashlib; print(hashlib.sha256(Path('/var/lib/frog/configuration.key').read_bytes()).hexdigest())")
                assert client.post("/api/admin/login", json={"token": admin_token}).status_code == 200
                headers = {"Authorization": f"Bearer {admin_token}"}
                checked = client.post("/api/setup/check-cli", headers=headers, json={"backend": "codex_cli"})
                # API key absent is expected; Docker version inspection must still succeed.
                assert checked.status_code == 400 and "api_key" in checked.text
                result["checks"]["clean_install_admin_and_runner_cli"] = "PASS"

                opaque = "h5-test-opaque-" + secrets.token_urlsafe(24)
                native_token = secrets.token_urlsafe(32)
                for name, value in {"OPENAI_API_KEY": opaque, "FROG_NATIVE_API_TOKEN": native_token}.items():
                    saved = client.put(f"/api/setup/credentials/{name}", headers=headers, json={"value": value})
                    assert saved.status_code == 200, saved.text
                    assert value not in saved.text
                _, daemon, git_port = _start_git_remote(workspace)
                configuration = {
                    "workspace_root": "/var/lib/frog/workspaces",
                    "repositories": {"demo": {
                        "local_path": "/var/lib/frog/repositories/demo",
                        "url": f"git://host.docker.internal:{git_port}/repo.git", "base_branch": "main",
                        "test_command": ["python", "-c", "from pathlib import Path; assert Path('h5-result.txt').read_text() == 'H5 completed\\n'"],
                    }},
                    "native_api": {"token_env": "FROG_NATIVE_API_TOKEN", "scope": "h5-demo", "repositories": ["demo"]},
                    "routing": {"default": "workflows/simple-change.yaml", "by_source_and_type": {
                        "native_api": {"change": "workflows/simple-change.yaml"}}},
                    "agents": {"implementer": {"backend": "synthetic_h5"}},
                    "cli_backends": {"synthetic_h5": {"argv": ["python", "-c",
                        ("import os; from pathlib import Path; "
                        "assert not {'FROG_CONFIG_ENCRYPTION_KEY','FROG_ADMIN_TOKEN','FROG_DATABASE_URL','FROG_CONFIGURATION_MODE','FROG_NATIVE_API_TOKEN','OPENAI_API_KEY'} & os.environ.keys(); "
                        "Path('h5-result.txt').write_text('H5 completed\\n'); print('Synthetic H5 change complete')")], "credential_environment": []}},
                    "agent_runner": {"backend": "docker", "image": RUNNER_IMAGE,
                                     "control_plane_url": f"http://host.docker.internal:{port}", "timeout_seconds": 90},
                }
                revision = client.get("/api/setup/configuration", headers=headers).json()["revision"]
                saved = client.put("/api/setup/configuration", headers={**headers, "If-Match": str(revision)}, json=configuration)
                assert saved.status_code == 200, saved.text
                assert saved.json()["restart_required"] is True
                queried = client.get("/api/setup/configuration", headers=headers)
                assert queried.json()["configuration"] == configuration
                assert opaque not in queried.text and native_token not in queried.text
                applied = client.post("/api/setup/apply", headers=headers)
                assert applied.status_code == 200, applied.text
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    assert client.get("/health").status_code == 200
                    status = client.get("/api/setup/activation", headers=headers).json()
                    assert status["state"] != "failed", status
                    if status["state"] == "active":
                        break
                    time.sleep(.2)
                else:
                    raise AssertionError("UI activation did not complete")
                result["checks"]["ui_activation_without_listener_restart"] = "PASS"
                command(compose + ["restart", "app"])
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    try:
                        response = client.get("/api/setup/managed", headers=headers)
                        if response.status_code == 200 and not response.json()["restart_required"]:
                            break
                    except httpx.HTTPError:
                        pass
                    time.sleep(0.2)
                else:
                    raise AssertionError("Restart did not activate durable settings")
                assert in_app("from pathlib import Path; import hashlib; print(hashlib.sha256(Path('/var/lib/frog/configuration.key').read_bytes()).hexdigest())") == key_hash
                assert in_app("from pathlib import Path; print(Path('/opt/frog-agent/config.json').exists() or Path('/opt/frog-agent/.env').exists())") == "False"
                result["checks"]["database_persistence_restart_without_env"] = "PASS"
                native_headers = {"Authorization": f"Bearer {native_token}", "Idempotency-Key": "h5-clean-install"}
                body = {"title": "H5 synthetic change", "instructions": "Write the controlled result and run its test.",
                        "repository": "demo", "workflow": "change"}
                admitted = client.post("/api/tasks", headers=native_headers, json=body)
                assert admitted.status_code == 202, admitted.text
                execution_id = admitted.json()["execution_id"]
                deadline = time.monotonic() + 150
                while time.monotonic() < deadline:
                    execution = client.get(f"/api/executions/{execution_id}", headers=native_headers).json()
                    if execution.get("status") in {"SUCCESS", "FAILED", "CANCELLED", "INTERRUPTED"}:
                        break
                    time.sleep(0.3)
                assert execution["status"] == "SUCCESS", {key: execution.get(key) for key in ("status", "error", "validation_status")}
                assert execution["validation_status"] == "PASS"
                replay = client.post("/api/tasks", headers=native_headers, json=body)
                assert replay.status_code == 202 and replay.json()["execution_id"] == execution_id
                result["checks"]["native_api_synthetic_agent_tests_and_replay"] = "PASS"
                result["execution_id"] = execution_id
                # Check at-rest storage without exporting the DB or any credential values.
                encrypted = command(["docker", "exec", "-i", app_id, "python", "-c",
                    ("import sys,json; from pathlib import Path; "
                    "values=[value.encode() for value in json.load(sys.stdin)]; "
                    "values.append(Path('/var/lib/frog/configuration.key').read_bytes()); "
                    "data=Path('/var/lib/frog/orchestrator.db').read_bytes(); "
                    "print(all(value not in data for value in values))")], input_text=json.dumps([opaque, native_token, admin_token]))
                assert encrypted == "True"
                result["checks"]["no_plaintext_credentials_or_key_in_database"] = "PASS"
                logs = command(compose + ["logs", "--no-log-prefix", "app"])
                assert all(secret not in logs for secret in (opaque, native_token, admin_token))
                result["checks"]["no_credentials_in_responses_or_server_logs"] = "PASS"
                result["runner_image_id"] = command(["docker", "image", "inspect", RUNNER_IMAGE, "--format", "{{.Id}}"])
        finally:
            try:
                if execution_id is not None:
                    owned = command(["docker", "ps", "-aq", "--filter", f"label=frog-agent.execution={execution_id}"])
                    if owned:
                        command(["docker", "rm", "-f", *owned.splitlines()])
            finally:
                try:
                    command(compose + ["down", "--volumes"])
                finally:
                    if daemon is not None:
                        _stop_process(daemon)
    result["checks"]["owned_resource_cleanup"] = "PASS"
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
