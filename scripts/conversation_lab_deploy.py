"""Operator deployment of a Frog-generated conversational lab revision to frog-dev.

This is an explicit lab command, not automatic Frog evaluation coordination.
Azure credentials must already exist in the application's dedicated Secret.
"""

import argparse
import io
import json
import re
import subprocess
import tarfile
import tempfile
from pathlib import Path

NAMESPACE = "frog-conversation-lab"
REPOSITORY = "https://github.com/SergioReyesM24/frog-conversation-lab"


def run(arguments, *, data=None, cwd=None):
    result = subprocess.run(arguments, input=data, capture_output=True, cwd=cwd, check=False)
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace")[-2000:])
    return result.stdout.decode().strip()


def aws(*arguments):
    return run(["aws", *arguments, "--profile", "frog-dev", "--region", "eu-west-1"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--slot", choices=["baseline", "candidate"], required=True)
    parser.add_argument("--kubeconfig", type=Path, required=True)
    parser.add_argument("--context", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--azure-base-url", required=True)
    parser.add_argument("--azure-model", required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"[a-f0-9]{40}", args.sha):
        parser.error("Use a complete commit SHA")
    if not args.azure_base_url.startswith("https://") or not args.azure_base_url.endswith("/openai/v1"):
        parser.error("Azure base URL must use HTTPS and end in /openai/v1")
    repo = args.repository.resolve()
    if run(["git", "remote", "get-url", "origin"], cwd=repo).removesuffix(".git") != REPOSITORY:
        raise ValueError("Only the authorized conversational lab repository can be deployed")
    if run(["git", "status", "--porcelain"], cwd=repo):
        raise ValueError("Application build source must be clean")
    sha = run(["git", "rev-parse", args.sha + "^{commit}"], cwd=repo)
    kube = ["kubectl", "--kubeconfig", str(args.kubeconfig.resolve()), "--context", args.context]
    cluster = json.loads(aws("eks", "describe-cluster", "--name", "frog-dev"))["cluster"]
    endpoint = run([*kube, "config", "view", "--minify", "-o", "jsonpath={.clusters[0].cluster.server}"])
    if cluster["status"] != "ACTIVE" or endpoint != cluster["endpoint"]:
        raise ValueError("Dedicated context must target the active frog-dev cluster")
    # Auto Mode has a node resolver rather than kube-dns Pods. Reuse the policy
    # installed by Frog's EKS publisher, which owns that provider-specific rule.
    dns = json.loads(run([*kube, "-n", "frog-runners", "get", "networkpolicy",
                          "runners-eks-dns", "-o", "json"]))
    dns_policy = {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
                  "metadata": {"name": "conversation-eks-dns", "namespace": NAMESPACE},
                  "spec": dns["spec"]}
    run([*kube, "apply", "-f", "-"], data=json.dumps(dns_policy).encode())
    # The operator provisions this Secret out of band; never read its values here.
    run([*kube, "-n", NAMESPACE, "get", "secret", "conversation-azure", "-o", "name"])
    account = json.loads(aws("sts", "get-caller-identity"))["Account"]
    registry = account + ".dkr.ecr.eu-west-1.amazonaws.com"
    repositories = json.loads(aws("ecr", "describe-repositories"))["repositories"]
    if not any(item["repositoryName"] == NAMESPACE for item in repositories):
        aws("ecr", "create-repository", "--repository-name", NAMESPACE,
            "--image-tag-mutability", "IMMUTABLE", "--image-scanning-configuration", "scanOnPush=true")
    password = aws("ecr", "get-login-password")
    run(["docker", "login", "--username", "AWS", "--password-stdin", registry], data=password.encode())
    # Include the build recipe version: a previous SHA tag lacked the build arg.
    build_tag = sha + "-revision-v1"
    tag = registry + "/" + NAMESPACE + ":" + build_tag
    images = json.loads(aws("ecr", "list-images", "--repository-name", NAMESPACE))["imageIds"]
    if not any(image.get("imageTag") == build_tag for image in images):
        archive = subprocess.check_output(["git", "archive", sha], cwd=repo)
        with tempfile.TemporaryDirectory(prefix="frog-conversation-build-") as directory:
            context = Path(directory)
            with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
                bundle.extractall(context, filter="data")
            (context / "REVISION").write_text(sha + "\n", encoding="utf-8")
            run(["docker", "build", "--platform", "linux/amd64", "--build-arg", "REVISION=" + sha, "--label",
                 "org.opencontainers.image.revision=" + sha, "--tag", tag, str(context)])
        run(["docker", "push", tag])
    digest = json.loads(aws("ecr", "describe-images", "--repository-name", NAMESPACE,
                            "--image-ids", "imageTag=" + build_tag))["imageDetails"][0]["imageDigest"]
    image = registry + "/" + NAMESPACE + "@" + digest
    name = "conversation-" + args.slot
    labels = {"app.kubernetes.io/part-of": NAMESPACE, "app": name}
    deployment = {
        "apiVersion": "apps/v1", "kind": "Deployment",
        "metadata": {"name": name, "namespace": NAMESPACE, "labels": labels},
        "spec": {"replicas": 1, "strategy": {"type": "Recreate"},
                 "selector": {"matchLabels": {"app": name}},
                 "template": {"metadata": {"labels": labels}, "spec": {
                     "automountServiceAccountToken": False,
                     "securityContext": {"runAsNonRoot": True, "runAsUser": 10001,
                                         "runAsGroup": 10001, "fsGroup": 10001,
                                         "seccompProfile": {"type": "RuntimeDefault"}},
                     "containers": [{"name": "conversation", "image": image,
                                     "ports": [{"containerPort": 8080}],
                                     "env": [{"name": "AZURE_OPENAI_BASE_URL", "value": args.azure_base_url},
                                             {"name": "AZURE_OPENAI_MODEL", "value": args.azure_model},
                                             {"name": "AZURE_OPENAI_API_KEY", "valueFrom": {"secretKeyRef": {
                                                 "name": "conversation-azure", "key": "api-key"}}}],
                                     "securityContext": {"allowPrivilegeEscalation": False,
                                                         "readOnlyRootFilesystem": True,
                                                         "capabilities": {"drop": ["ALL"]}},
                                     "resources": {"requests": {"cpu": "100m", "memory": "128Mi"},
                                                   "limits": {"cpu": "500m", "memory": "256Mi"}},
                                     "readinessProbe": {"httpGet": {"path": "/deployment", "port": 8080},
                                                        "periodSeconds": 3},
                                     "volumeMounts": [{"name": "data", "mountPath": "/data"},
                                                      {"name": "tmp", "mountPath": "/tmp"}]}],
                     "volumes": [{"name": "data", "emptyDir": {"sizeLimit": "32Mi"}},
                                 {"name": "tmp", "emptyDir": {"sizeLimit": "64Mi"}}]}}}}
    service = {"apiVersion": "v1", "kind": "Service", "metadata": {
        "name": name, "namespace": NAMESPACE, "labels": labels},
        "spec": {"type": "ClusterIP", "selector": {"app": name},
                 "ports": [{"port": 8080, "targetPort": 8080}]}}
    receipt = {"repository": REPOSITORY, "sha": sha, "image": image, "slot": args.slot,
               "cluster": "frog-dev", "region": "eu-west-1", "state": "APPLYING"}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    run([*kube, "apply", "-f", "-"], data=json.dumps({"apiVersion": "v1", "kind": "List",
                                                        "items": [deployment, service]}).encode())
    run([*kube, "-n", NAMESPACE, "rollout", "status", "deployment/" + name, "--timeout=300s"])
    pods = json.loads(run([*kube, "-n", NAMESPACE, "get", "pods", "-l", "app=" + name, "-o", "json"]))
    receipt.update(state="READY", pods=[{"uid": p["metadata"]["uid"],
                                        "image_id": p["status"]["containerStatuses"][0]["imageID"]}
                                       for p in pods["items"]])
    args.output.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    main()
