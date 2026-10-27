"""Validate PostgreSQL-backed UI changes with a read-only ConfigMap in local kind.

Every kubectl call uses a private temporary kubeconfig. No EKS or AWS calls.
"""

import argparse
import hashlib
import json
import secrets
import socket
import subprocess
import tempfile
import time
from pathlib import Path

import httpx
import yaml
from cryptography.fernet import Fernet

from app.version import __version__


def run(arguments, input_text=None):
    result = subprocess.run(arguments, input=input_text, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    if result.returncode:
        raise RuntimeError(f"Local Kubernetes validation command failed ({arguments[0]}, {result.returncode}): {result.stderr[-1200:]}")
    return result.stdout.strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind", default="kind", help="path to a verified local kind executable")
    args = parser.parse_args()
    repository = Path(__file__).resolve().parents[1]
    cluster = "frog-h5-" + secrets.token_hex(4)
    image = f"frog-control-plane:{__version__}"
    result = {"runtime": "local kind / PostgreSQL 16", "checks": {}}
    with tempfile.TemporaryDirectory(prefix="frog-h5-kind-") as temporary:
        root = Path(temporary).resolve()
        assert root.name.startswith("frog-h5-kind-") and root.parent == Path(tempfile.gettempdir()).resolve()
        kubeconfig = root / "kubeconfig"
        kubectl = ["kubectl", "--kubeconfig", str(kubeconfig)]
        forward = None

        def apply(resources):
            run(kubectl + ["apply", "-f", "-"], yaml.safe_dump_all(resources))

        key = Fernet.generate_key().decode()
        admin = secrets.token_urlsafe(32)
        opaque = "h5-kubernetes-" + secrets.token_urlsafe(24)

        def secret(encryption_key):
            return {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "frog-control-plane", "namespace": "frog"},
                    "stringData": {"database-url": "postgresql+psycopg://frog@frog-postgres.frog.svc.cluster.local/frog_h5",
                                   "config-encryption-key": encryption_key, "admin-token": admin}}

        try:
            print("Creating isolated local kind cluster", flush=True)
            run([args.kind, "create", "cluster", "--name", cluster, "--image", "kindest/node:v1.34.0",
                 "--kubeconfig", str(kubeconfig), "--wait", "120s"])
            assert run(kubectl + ["config", "current-context"]) == f"kind-{cluster}"
            # Docker Desktop's containerd store can retain a multi-platform index
            # without every platform's blobs. Export only the node's platform.
            archive = root / "images.tar"
            run(["docker", "image", "save", "--platform=linux/amd64", "-o", str(archive), image, "postgres:16-alpine"])
            run([args.kind, "load", "image-archive", str(archive), "--name", cluster])
            run(kubectl + ["apply", "-f", str(repository / "deploy/kubernetes/namespace.yaml")])
            run(kubectl + ["apply", "-f", str(repository / "deploy/kubernetes/rbac.yaml")])
            deployment = yaml.safe_load((repository / "deploy/kubernetes/control-plane-deployment.yaml").read_text())
            deployment["spec"]["template"]["spec"]["containers"][0]["image"] = image
            seed = '{"workspace_root":"readonly-configmap-source"}'
            apply([
                secret(key),
                {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "frog-config", "namespace": "frog"},
                 "data": {"config.json": seed}},
                {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "frog-postgres", "namespace": "frog"},
                 "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "frog-postgres"}}, "template": {
                     "metadata": {"labels": {"app": "frog-postgres"}}, "spec": {"containers": [{
                         "name": "postgres", "image": "postgres:16-alpine", "imagePullPolicy": "IfNotPresent",
                         "env": [{"name": "POSTGRES_USER", "value": "frog"}, {"name": "POSTGRES_DB", "value": "frog_h5"},
                                 {"name": "POSTGRES_HOST_AUTH_METHOD", "value": "trust"}],
                         "resources": {"requests": {"cpu": "100m", "memory": "128Mi"},
                                       "limits": {"cpu": "1", "memory": "512Mi"}},
                     }]}}}},
                {"apiVersion": "v1", "kind": "Service", "metadata": {"name": "frog-postgres", "namespace": "frog"},
                 "spec": {"selector": {"app": "frog-postgres"}, "ports": [{"port": 5432, "targetPort": 5432}]}},
            ])
            run(kubectl + ["-n", "frog", "rollout", "status", "deployment/frog-postgres", "--timeout=90s"])
            apply([deployment])
            run(kubectl + ["apply", "-f", str(repository / "deploy/kubernetes/control-plane-service.yaml")])
            run(kubectl + ["-n", "frog", "rollout", "status", "deployment/frog", "--timeout=120s"])
            with socket.socket() as reservation:
                reservation.bind(("127.0.0.1", 0))
                port = reservation.getsockname()[1]
            forward = subprocess.Popen(kubectl + ["-n", "frog", "port-forward", "service/frog", f"{port}:8000"],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            base = f"http://127.0.0.1:{port}"
            with httpx.Client(base_url=base, trust_env=False, timeout=15) as client:
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline:
                    try:
                        if client.get("/api/health").status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    time.sleep(0.2)
                else:
                    raise AssertionError("Local Kubernetes API did not become reachable")
                assert client.get("/api/setup/options").status_code == 401
                assert client.post("/api/admin/login", json={"token": admin}).status_code == 200
                headers = {"Authorization": f"Bearer {admin}"}
                saved = client.put("/api/setup/credentials/KUBE_DEMO_API_KEY", headers=headers, json={"value": opaque})
                assert saved.status_code == 200 and opaque not in saved.text
                snapshot = client.get("/api/setup/configuration", headers=headers).json()
                configuration = {"workspace_root": "/var/lib/frog/workspaces", "agents": {"implementer": {"backend": "codex_cli"}},
                                 "repositories": {"demo": {"local_path": "/var/lib/frog/repositories/demo", "base_branch": "main",
                                                           "remote_url": "https://example.com/demo.git", "test_command": ["python", "-m", "pytest"]}},
                                 "agent_runner": {"backend": "kubernetes", "image": f"frog-agent-runner:{__version__}",
                                                  "control_plane_url": "http://frog.frog.svc.cluster.local:8000"}}
                saved = client.put("/api/setup/configuration", headers={**headers, "If-Match": str(snapshot["revision"])}, json=configuration)
                assert saved.status_code == 200, saved.text
                assert saved.json()["restart_required"]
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
            persisted = run(kubectl + ["-n", "frog", "get", "configmap", "frog-config", "-o", "json"])
            assert json.loads(persisted)["data"]["config.json"] == seed
            result["checks"]["authenticated_ui_write_without_modifying_readonly_configmap"] = "PASS"
            run(kubectl + ["-n", "frog", "rollout", "restart", "deployment/frog"])
            run(kubectl + ["-n", "frog", "rollout", "status", "deployment/frog", "--timeout=120s"])
            # port-forward follows one Pod; reconnect after the Recreate rollout.
            forward.terminate()
            forward.wait(timeout=10)
            forward = subprocess.Popen(kubectl + ["-n", "frog", "port-forward", "service/frog", f"{port}:8000"],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            time.sleep(1)
            with httpx.Client(base_url=base, trust_env=False, timeout=15) as client:
                current = client.get("/api/setup/configuration", headers=headers)
                assert current.status_code == 200, current.text
                assert current.json()["configuration"] == configuration
                assert current.json()["restart_required"] is False
                assert "KUBE_DEMO_API_KEY" in current.json()["credentials"] and opaque not in current.text
            result["checks"]["postgres_configuration_and_credentials_survive_pod_recreation"] = "PASS"
            permission = subprocess.run(kubectl + ["-n", "frog", "auth", "can-i", "get", "secrets",
                                                   "--as=system:serviceaccount:frog:frog-control-plane"], capture_output=True, text=True, check=False)
            assert permission.returncode == 1 and permission.stdout.strip() == "no"
            result["checks"]["control_plane_still_cannot_read_kubernetes_secrets"] = "PASS"
            # Prove a wrong external key cannot silently replace the original.
            wrong_key = Fernet.generate_key().decode()
            apply([secret(wrong_key)])
            run(kubectl + ["-n", "frog", "rollout", "restart", "deployment/frog"])
            deadline = time.monotonic() + 45
            failed = False
            while time.monotonic() < deadline:
                pod_info = json.loads(run(kubectl + ["-n", "frog", "get", "pods", "-l", "app=frog", "-o", "json"]))
                for pod in pod_info["items"]:
                    states = pod.get("status", {}).get("containerStatuses", [])
                    if any(item.get("restartCount", 0) > 0 for item in states):
                        failed = True
                        break
                if failed:
                    break
                time.sleep(0.5)
            assert failed, "Wrong encryption key did not fail startup"
            logs = run(kubectl + ["-n", "frog", "logs", "deployment/frog", "--previous", "--tail=30"])
            assert "incorrect" in logs.lower()
            assert all(value not in logs for value in (opaque, key, wrong_key, admin))
            apply([secret(key)])
            run(kubectl + ["-n", "frog", "rollout", "restart", "deployment/frog"])
            run(kubectl + ["-n", "frog", "rollout", "status", "deployment/frog", "--timeout=120s"])
            result["checks"]["wrong_key_rejected_original_key_restores_startup"] = "PASS"
            result["configmap_sha256"] = hashlib.sha256(seed.encode()).hexdigest()
        finally:
            if forward is not None and forward.poll() is None:
                forward.terminate()
                forward.wait(timeout=10)
            run([args.kind, "delete", "cluster", "--name", cluster, "--kubeconfig", str(kubeconfig)])
    result["checks"]["owned_local_cluster_and_kubeconfig_cleanup"] = "PASS"
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
