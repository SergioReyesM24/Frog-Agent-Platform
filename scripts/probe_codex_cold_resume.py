"""Real Codex probe: resume using one rollout after destroying its container.

Uses the existing Azure smoke configuration and credentials by environment name.
No host directories, volumes, provider caches, or auth files are mounted.
"""

import argparse
import base64
import json
import os
import secrets
import subprocess
import uuid
from pathlib import Path

WORKER = r"""
import base64, gzip, json, os, subprocess, sys
from pathlib import Path
p = json.load(sys.stdin)
home = Path(os.environ["CODEX_HOME"])
home.mkdir(parents=True, exist_ok=True)
before = sorted(str(x.relative_to(home)) for x in home.rglob("*") if x.is_file())
repo = Path("/workspace/repo")
repo.mkdir()
subprocess.run(["git", "init", "-q", str(repo)], check=True)
if p.get("checkpoint"):
    target = home / "sessions" / "2000" / "01" / "01" / ("rollout-2000-01-01T00-00-00-" + p["session_id"] + ".jsonl")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(gzip.decompress(base64.b64decode(p["checkpoint"])))
args = ["codex", "exec"]
if p.get("session_id"):
    args.append("resume")
args += ["--dangerously-bypass-approvals-and-sandbox", "--json"]
for key, value in p["config"].items():
    args += ["-c", key + "=" + json.dumps(value)]
if p.get("session_id"):
    args.append(p["session_id"])
args.append("-")
result = subprocess.run(args, cwd=repo, input=p["prompt"], text=True,
                        capture_output=True, timeout=180)
events = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
sid = next((x["thread_id"] for x in events if x.get("type") == "thread.started"), None)
answers = [x["item"]["text"] for x in events if x.get("type") == "item.completed"
           and x.get("item", {}).get("type") == "agent_message"]
if result.returncode:
    print(json.dumps({"exit_code": result.returncode, "error": result.stderr[-3000:], "events": events}))
    sys.exit(1)
files = list((home / "sessions").rglob("*" + sid + ".jsonl"))
assert len(files) == 1, "Expected exactly one rollout for the provider session"
raw = files[0].read_bytes()
print(json.dumps({"session_id": sid, "answers": answers, "before": before,
    "inventory": sorted(str(x.relative_to(home)) for x in home.rglob("*") if x.is_file()),
    "relative_path": str(files[0].relative_to(home)), "size": len(raw),
    "checkpoint": base64.b64encode(gzip.compress(raw, mtime=0)).decode()}))
"""


def run_container(image, payload, names):
    name = "frog-cold-resume-probe-" + uuid.uuid4().hex[:12]
    args = [
        "docker",
        "create",
        "--name",
        name,
        "--interactive",
        "--read-only",
        "--tmpfs",
        "/workspace:rw,nosuid,nodev,exec,size=128m,uid=10001,gid=10001",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,size=128m",
        "--tmpfs",
        "/home/runner:rw,nosuid,nodev,size=128m,uid=10001,gid=10001",
    ]
    for variable in names:
        args += ["--env", variable]
    args += ["--entrypoint", "python", image, "-c", WORKER]
    created = subprocess.run(
        args, check=True, capture_output=True, text=True
    ).stdout.strip()
    try:
        result = subprocess.run(
            ["docker", "start", "--attach", "--interactive", created],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            timeout=220,
        )
        if result.returncode:
            raise RuntimeError(
                "Probe failed: " + result.stdout[-3500:] + result.stderr[-1000:]
            )
        return created, json.loads(result.stdout)
    finally:
        subprocess.run(
            ["docker", "rm", "--force", created], check=True, capture_output=True
        )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", default="frog-agent-runner:recreate-20261020")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if not os.environ.get("AZURE_OPENAI_API_KEY"):
        raise RuntimeError("Set AZURE_OPENAI_API_KEY in the process environment")
    nonce = "FROG_" + secrets.token_hex(16)
    config = {
        "model": "gpt-6-luna",
        "model_provider": "azure",
        "model_providers.azure.name": "Azure OpenAI",
        "model_providers.azure.base_url": "https://pruebatasacionpermisos.openai.azure.com/openai/v1",
        "model_providers.azure.env_key": "AZURE_OPENAI_API_KEY",
        "model_providers.azure.wire_api": "responses",
        "model_providers.azure.requires_openai_auth": False,
    }
    first_id, first = run_container(
        args.image,
        {
            "config": config,
            "prompt": f"Remember this verification nonce for our conversation: {nonce}. Do not use tools or write files. Reply only ACK.",
        },
        ["AZURE_OPENAI_API_KEY"],
    )
    # run_container has removed A before B is even created.
    assert (
        subprocess.run(["docker", "inspect", first_id], capture_output=True).returncode
        != 0
    )
    second_id, second = run_container(
        args.image,
        {
            "config": config,
            "session_id": first["session_id"],
            "relative_path": first["relative_path"],
            "checkpoint": first["checkpoint"],
            "prompt": "What verification nonce did I give you in the previous turn? Reply with that exact nonce only. Do not use tools.",
        },
        ["AZURE_OPENAI_API_KEY"],
    )
    assert first_id != second_id
    assert first["session_id"] == second["session_id"], (
        "Provider created a different thread"
    )
    assert not second["before"], (
        "Second container did not start with a clean CODEX_HOME"
    )
    assert any(nonce == answer.strip() for answer in second["answers"]), (
        "Previous context was not restored"
    )
    report = {
        "image": args.image,
        "container_a": first_id,
        "container_b": second_id,
        "container_a_removed_before_b": True,
        "both_removed": True,
        "provider_session_id": first["session_id"],
        "context_verified": True,
        "restored_files": [
            "sessions/2000/01/01/rollout-2000-01-01T00-00-00-"
            + first["session_id"]
            + ".jsonl"
        ],
        "first_home_inventory": first["inventory"],
        "second_home_initial_inventory": second["before"],
        "uncompressed_size": first["size"],
        "compressed_size": len(base64.b64decode(first["checkpoint"])),
    }
    rendered = json.dumps(report, indent=2)
    if args.report:
        args.report.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)


if __name__ == "__main__":
    main()
