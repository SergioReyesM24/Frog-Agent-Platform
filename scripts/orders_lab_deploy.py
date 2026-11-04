"""Deploy a clean orders-lab revision to the existing frog-dev EKS cluster.

This operator command owns only frog-orders-lab workloads and its ECR repository.
It never changes Frog, Terraform, the global kubeconfig, or shared databases.
"""

import argparse
import io
import json
import re
import subprocess
import tarfile
import tempfile
from pathlib import Path

NAMESPACE = "frog-orders-lab"
OWNER = {"app.kubernetes.io/part-of": NAMESPACE}


def run(arguments, *, data=None, cwd=None):
    result = subprocess.run(arguments, input=data, capture_output=True, cwd=cwd, check=False)
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace")[-4000:])
    return result.stdout.decode().strip()


def aws(*arguments):
    return run(["aws", *arguments, "--profile", "frog-dev", "--region", "eu-west-1"])


def resources(slot, image):
    name = "orders-" + slot
    labels = {**OWNER, "app": name}
    return [
        {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": NAMESPACE, "labels": OWNER}},
        {"apiVersion": "v1", "kind": "ResourceQuota", "metadata": {"name": "lab-budget", "namespace": NAMESPACE, "labels": OWNER},
         "spec": {"hard": {"requests.cpu": "1", "requests.memory": "1Gi", "limits.cpu": "2", "limits.memory": "2Gi", "pods": "6", "services.loadbalancers": "0"}}},
        {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy", "metadata": {"name": "orders-isolation", "namespace": NAMESPACE, "labels": OWNER},
         "spec": {"podSelector": {}, "policyTypes": ["Ingress", "Egress"], "egress": [],
                  "ingress": [{"from": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "frog"}}},
                                         {"podSelector": {"matchLabels": {"role": "evaluator"}}}],
                               "ports": [{"port": 8080, "protocol": "TCP"}]}]}},
        {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": name, "namespace": NAMESPACE, "labels": labels},
         "spec": {"replicas": 1, "strategy": {"type": "Recreate"}, "selector": {"matchLabels": {"app": name}},
                  "template": {"metadata": {"labels": labels}, "spec": {
                      "automountServiceAccountToken": False,
                      "securityContext": {"runAsNonRoot": True, "runAsUser": 10001, "runAsGroup": 10001, "fsGroup": 10001, "seccompProfile": {"type": "RuntimeDefault"}},
                      "containers": [{"name": "orders", "image": image, "ports": [{"containerPort": 8080}],
                                      "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}},
                                      "resources": {"requests": {"cpu": "50m", "memory": "64Mi"}, "limits": {"cpu": "250m", "memory": "128Mi"}},
                                      "readinessProbe": {"httpGet": {"path": "/deployment", "port": 8080}, "periodSeconds": 3},
                                      "volumeMounts": [{"name": "data", "mountPath": "/data"}]}],
                      "volumes": [{"name": "data", "emptyDir": {"sizeLimit": "32Mi"}}]}}}},
        {"apiVersion": "v1", "kind": "Service", "metadata": {"name": name, "namespace": NAMESPACE, "labels": labels},
         "spec": {"type": "ClusterIP", "selector": {"app": name}, "ports": [{"port": 8080, "targetPort": 8080}]}},
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["deploy", "cleanup"])
    parser.add_argument("--repository", type=Path)
    parser.add_argument("--sha")
    parser.add_argument("--slot", required=True, choices=["baseline", "candidate", "regression"])
    parser.add_argument("--kubeconfig", type=Path, required=True)
    parser.add_argument("--context", required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    kube = ["kubectl", "--kubeconfig", str(args.kubeconfig.resolve()), "--context", args.context]
    identity = json.loads(aws("sts", "get-caller-identity", "--output", "json"))
    cluster = json.loads(aws("eks", "describe-cluster", "--name", "frog-dev", "--output", "json"))["cluster"]
    selected = run([*kube, "config", "view", "--minify", "-o", "jsonpath={.clusters[0].cluster.server}"])
    if selected.rstrip("/") != cluster["endpoint"].rstrip("/") or cluster["status"] != "ACTIVE":
        raise ValueError("Dedicated context must target the active frog-dev cluster")
    name = "orders-" + args.slot
    if args.operation == "cleanup":
        for kind in ("deployment", "service"):
            value = run([*kube, "-n", NAMESPACE, "get", kind, name, "--ignore-not-found", "-o", "json"])
            if value:
                if json.loads(value)["metadata"].get("labels", {}).get("app.kubernetes.io/part-of") != NAMESPACE:
                    raise ValueError("Refusing to delete a resource not owned by the lab")
                run([*kube, "-n", NAMESPACE, "delete", kind, name, "--wait=true"])
        print("Removed slot workloads; evidence, namespace, quota, policy and ECR retained")
        return
    if args.repository is None or not re.fullmatch(r"[a-f0-9]{40}", args.sha or ""):
        parser.error("deploy requires --repository and a complete --sha")
    repo = args.repository.resolve()
    if run(["git", "status", "--porcelain"], cwd=repo):
        raise ValueError("Build source must be clean, including untracked files")
    sha = run(["git", "rev-parse", args.sha + "^{commit}"], cwd=repo)
    remote = run(["git", "remote", "get-url", "origin"], cwd=repo)
    if remote.removesuffix(".git") != "https://github.com/SergioReyesM24/frog-orders-lab":
        raise ValueError("This command builds only the authorized orders-lab repository")
    args.evidence.mkdir(parents=True, exist_ok=True)
    receipt_path = args.evidence / (args.slot + "-deployment.json")
    receipt = {"slot": args.slot, "repository": "SergioReyesM24/frog-orders-lab", "sha": sha,
               "cluster": "frog-dev", "region": "eu-west-1", "namespace": NAMESPACE, "service": name,
               "state": "PREPARING", "database": "ephemeral per Pod"}
    receipt_path.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    repositories = json.loads(aws("ecr", "describe-repositories", "--output", "json"))["repositories"]
    if not any(item["repositoryName"] == NAMESPACE for item in repositories):
        aws("ecr", "create-repository", "--repository-name", NAMESPACE, "--image-tag-mutability", "IMMUTABLE",
            "--image-scanning-configuration", "scanOnPush=true")
    registry = identity["Account"] + ".dkr.ecr.eu-west-1.amazonaws.com"
    password = aws("ecr", "get-login-password")
    run(["docker", "login", "--username", "AWS", "--password-stdin", registry], data=password.encode())
    tag = registry + "/" + NAMESPACE + ":" + sha
    images = json.loads(aws("ecr", "list-images", "--repository-name", NAMESPACE, "--output", "json"))["imageIds"]
    existing = next((item for item in images if item.get("imageTag") == sha), None)
    if existing is None:
        archive = subprocess.check_output(["git", "archive", sha], cwd=repo)
        with tempfile.TemporaryDirectory(prefix="frog-orders-build-") as directory:
            context = Path(directory)
            with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
                bundle.extractall(context, filter="data")
            (context / "REVISION").write_text(sha + "\n", encoding="utf-8")
            run(["docker", "build", "--platform", "linux/amd64", "--label", "org.opencontainers.image.revision=" + sha,
                 "--tag", tag, str(context)])
        run(["docker", "push", tag])
    digest = json.loads(aws("ecr", "describe-images", "--repository-name", NAMESPACE, "--image-ids", "imageTag=" + sha,
                            "--output", "json"))["imageDetails"][0]["imageDigest"]
    image = registry + "/" + NAMESPACE + "@" + digest
    manifest = {"apiVersion": "v1", "kind": "List", "items": resources(args.slot, image)}
    receipt.update(image=image, state="APPLYING")
    receipt_path.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    run([*kube, "apply", "-f", "-"], data=json.dumps(manifest).encode())
    run([*kube, "-n", NAMESPACE, "rollout", "status", "deployment/" + name, "--timeout=300s"])
    pods = json.loads(run([*kube, "-n", NAMESPACE, "get", "pods", "-l", "app=" + name, "-o", "json"]))
    receipt.update(state="READY", pods=[{"uid": pod["metadata"]["uid"],
                                        "image_id": pod["status"]["containerStatuses"][0]["imageID"]} for pod in pods["items"]])
    receipt_path.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    main()
