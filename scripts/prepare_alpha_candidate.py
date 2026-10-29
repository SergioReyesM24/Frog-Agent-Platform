"""Export a reviewable source candidate without private history or pilot evidence.

Only reads selected committed Git blobs. Never reads working credentials or
rewrites the private repository. The destination must be a new directory.
"""

import argparse
import hashlib
import json
import subprocess
from pathlib import Path

ROOT_FILES = {
    "AGENTS.md", "LICENSE", "THIRD_PARTY_NOTICES.md", "CONTRIBUTING.md", "SECURITY.md",
    "CODE_OF_CONDUCT.md", "CHANGELOG.md", ".gitignore", ".dockerignore", "compose.yaml",
    "Dockerfile", "Dockerfile.runner", "Dockerfile.control-plane", "requirements.txt",
    "requirements-control-plane.txt", "requirements-docker.lock", "mypy.ini",
    "config.example.json", "config.native-api.example.json",
}
DIRECTORIES = ("app/", "tests/", "typings/", "prompts/", "workflows/", "frontend/", "licenses/", "deploy/kubernetes/")
GUIDES = {"docs/guides/alpha-quickstart.md", "docs/guides/product-configuration.md", "docs/architecture/product-configuration.md", "docs/guides/repository-actions.md"}
PUBLIC_GUIDES = {"docs/public/native-tasks-api.md": "docs/guides/native-tasks-api.md",
                 "docs/public/kubernetes.md": "docs/guides/kubernetes.md"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    destination = args.destination.resolve()
    if destination.exists() or destination == root or root.is_relative_to(destination):
        raise ValueError("Candidate destination must be a new directory outside the source's ancestors")

    def git(*arguments):
        return subprocess.check_output(["git", "-C", str(root), *arguments])

    revision = git("rev-parse", "HEAD").decode().strip()
    paths = git("ls-tree", "-r", "--name-only", "HEAD").decode().splitlines()
    selected = [p for p in paths if p in ROOT_FILES or p in GUIDES or p in PUBLIC_GUIDES or p.startswith(DIRECTORIES)]
    destination.mkdir(parents=True)
    manifest = {}
    for name in selected:
        content = git("show", f"HEAD:{name}")
        exported_name = PUBLIC_GUIDES.get(name, name)
        target = destination / exported_name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        manifest[exported_name] = hashlib.sha256(content).hexdigest()
    # Included under app/ so container images retain the matching source identity
    # even when the clean export deliberately omits .git and private history.
    build_info = json.dumps({"source_revision": revision}, indent=2) + "\n"
    (destination / "app" / "build-info.json").write_text(build_info, encoding="utf-8")
    manifest["app/build-info.json"] = hashlib.sha256((destination / "app/build-info.json").read_bytes()).hexdigest()
    (destination / "README.md").write_text(
        "# Frog Agent Platform — review candidate\n\n"
        "Self-hosted developer preview, 0.1.0-alpha.1, MIT core. Unpublished.\n\n"
        "Install: `docker compose up --build -d`; open http://127.0.0.1:8000/setup. "
        "Read docs/guides/alpha-quickstart.md and docs/guides/product-configuration.md. "
        "The validated first-install host is Docker Desktop on Windows with Linux containers.\n\n"
        "Native tasks, workflows, tests and configured forge publication use existing adapters. "
        "Controlled demo evaluation is informational. No autonomous planning or automatic merges, "
        "HA, enterprise SSO or universal stack support is promised.\n\n"
        "This export deliberately excludes private history, operational configuration, cloud infrastructure "
        "and pilot evidence. Public guides are curated separately from historical private reports. "
        "External onboarding, final content/rights review, private security reporting, "
        "public repository/registry destination and publication approval remain release gates. "
        "Do not treat this directory as an approved public release.\n",
        encoding="utf-8",
    )
    manifest["README.md"] = hashlib.sha256((destination / "README.md").read_bytes()).hexdigest()
    (destination / "SOURCE_MANIFEST.json").write_text(json.dumps({"source_revision": revision, "sha256": manifest}, indent=2) + "\n")
    print(json.dumps({"source_revision": revision, "files": len(manifest), "destination": str(destination),
                      "status": "REVIEW_ONLY_NOT_APPROVED_FOR_PUBLICATION"}, indent=2))


if __name__ == "__main__":
    main()
