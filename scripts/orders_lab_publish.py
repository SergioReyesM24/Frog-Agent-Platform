"""Publish one historical orders-lab acceptance summary to its authorized PR."""

import argparse
import json
import os
from pathlib import Path

from app.integrations.forges.github.review import GitHubReviewProvider
from app.reviews.contracts import PullRequestIdentity
from scripts.orders_lab_evaluation import SUITE_HASH, markdown


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--result", required=True, type=Path)
    parser.add_argument("--deployment", required=True, type=Path)
    parser.add_argument("--pr", required=True, type=int)
    parser.add_argument("--token-env", default="GITHUB_TOKEN")
    args = parser.parse_args()
    result = json.loads(args.result.read_text(encoding="utf-8"))
    deployment = json.loads(args.deployment.read_text(encoding="utf-8"))
    if result.get("suite_hash") != SUITE_HASH or result.get("repository") != "SergioReyesM24/frog-orders-lab":
        raise ValueError("Not an orders-lab acceptance result")
    if deployment.get("sha") != result.get("sha") or deployment.get("state") != "READY":
        raise ValueError("Deployment receipt does not identify the evaluated commit")
    image = deployment["image"]
    if not deployment.get("pods") or any(pod["image_id"] != image for pod in deployment["pods"]):
        raise ValueError("Observed image does not match the immutable deployment image")
    token = os.environ.get(args.token_env)
    if not token:
        parser.error("Configured token is missing")
    with GitHubReviewProvider("SergioReyesM24", "frog-orders-lab", token) as provider:
        identity = PullRequestIdentity("github_pr", provider.connection_id, result["repository"], str(args.pr))
        snapshot = provider.fetch_snapshot(identity)
        provider.validate_snapshot(snapshot)
        marker = "orders-lab-" + result["sha"]
        stale = snapshot.head_sha != result["sha"]
        body = f"<!-- agent-review:v1:{marker} -->\n"
        if stale:
            body += "**STALE: HEAD ya no coincide con el commit evaluado.**\n\n"
        body += markdown(result)
        body += f"\nImagen desplegada: `{image}`\n\nHEAD consultado al publicar: `{snapshot.head_sha}`\n"
        body += "\nEKS `frog-dev`, `eu-west-1`. Evidencia detallada en los artefactos conservados por el operador.\n"
        comment = provider.upsert_comment(snapshot, marker, body)
        print(json.dumps({"comment_id": comment.id, "state": "STALE" if stale else result["status"], "sha": result["sha"]}))


if __name__ == "__main__":
    main()
