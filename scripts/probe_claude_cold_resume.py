"""Independent real Claude experiment. Never mount a host home or credentials file.

Only projects/<cwd-key>/<session-id>.jsonl is a candidate, not a claim of support.
Without a successful nonce roundtrip this script reports blocked/failed, never PASS.
"""

import argparse
import json
import os
import secrets
import subprocess
from pathlib import Path
from uuid import uuid4

WORKER = r"""
import base64, gzip, json, os, subprocess, sys
from pathlib import Path
p = json.load(sys.stdin)
home = Path.home()
repo = Path('/workspace/repo')
repo.mkdir(parents=True)
before = [str(x.relative_to(home)) for x in home.rglob('*') if x.is_file()]
version = subprocess.run(['claude', '--version'], capture_output=True, text=True, timeout=20).stdout.strip()
if p.get('checkpoint'):
    target = home / '.claude' / 'projects' / '-workspace-repo' / (p['session_id'] + '.jsonl')
    target.parent.mkdir(parents=True)
    target.write_bytes(gzip.decompress(base64.b64decode(p['checkpoint'])))
args = ['claude', '--print', '--output-format', 'json', '--tools', '', '--permission-mode', 'acceptEdits']
args += ['--resume' if p.get('checkpoint') else '--session-id', p['session_id']]
r = subprocess.run(args, input=p['prompt'], cwd=repo, capture_output=True, text=True, timeout=180)
try:
    result = json.loads(r.stdout)
except ValueError:
    result = {}
inventory = sorted(str(x.relative_to(home)) for x in home.rglob('*') if x.is_file())
if r.returncode or result.get('is_error'):
    text = (r.stdout + r.stderr).lower()
    reason = 'authentication_unavailable' if any(x in text for x in ('login', 'log in', 'api key', 'authentication', 'not logged')) else 'provider_execution_failed'
    print(json.dumps(dict(ok=False, reason=reason, exit_code=r.returncode, provider_version=version, before=before, inventory=inventory)))
else:
    files = list((home / '.claude' / 'projects').glob('*/' + p['session_id'] + '.jsonl'))
    if len(files) != 1:
        print(json.dumps(dict(ok=False, reason='candidate_transcript_not_found', provider_version=version, inventory=inventory)))
    else:
        raw = files[0].read_bytes()
        assert not any(os.environ.get(n) and os.environ[n].encode() in raw for n in ('ANTHROPIC_API_KEY', 'CLAUDE_CODE_OAUTH_TOKEN'))
        print(json.dumps(dict(ok=True, provider_version=version, before=before, inventory=inventory,
            session_id=result.get('session_id'), answer=result.get('result', ''), size=len(raw),
            checkpoint=base64.b64encode(gzip.compress(raw, mtime=0)).decode())))
"""


def run_container(image, payload):
    name = "frog-claude-probe-" + uuid4().hex[:12]
    args = ["docker", "create", "--name", name, "--interactive", "--read-only"]
    for path in ["/workspace", "/tmp", "/home/runner"]:
        args += [
            "--tmpfs",
            path + ":rw,nosuid,nodev,exec,size=128m,uid=10001,gid=10001",
        ]
    for key in ["ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"]:
        if os.environ.get(key):
            args += ["--env", key]
    args += ["--entrypoint", "python", image, "-c", WORKER]
    cid = subprocess.run(
        args, check=True, capture_output=True, text=True
    ).stdout.strip()
    try:
        result = subprocess.run(
            ["docker", "start", "--attach", "--interactive", cid],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            timeout=240,
        )
        if result.returncode:
            raise RuntimeError(
                "Claude probe worker failed; output withheld to protect transcripts"
            )
        return cid, json.loads(result.stdout)
    finally:
        subprocess.run(
            ["docker", "rm", "--force", cid], check=True, capture_output=True
        )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    nonce = "FROG_CLAUDE_" + secrets.token_hex(16)
    sid = str(uuid4())
    a, first = run_container(
        args.image,
        dict(
            session_id=sid,
            prompt=f"Remember this nonce: {nonce}. Do not use tools or write files. Reply only ACK.",
        ),
    )
    report = dict(
        image=args.image,
        container_a=a,
        container_a_removed=True,
        provider_version=first.get("provider_version"),
        status="blocked",
        reason=first.get("reason"),
        first_home_inventory=first.get("inventory"),
        first_home_initial_inventory=first.get("before"),
        context_verified=False,
    )
    if first["ok"]:
        assert first["session_id"] == sid
        assert (
            subprocess.run(["docker", "inspect", a], capture_output=True).returncode
            != 0
        )
        b, second = run_container(
            args.image,
            dict(
                session_id=sid,
                checkpoint=first["checkpoint"],
                prompt="What nonce did I give you in the previous turn? Reply with that nonce only. No tools.",
            ),
        )
        verified = (
            second["ok"]
            and second["session_id"] == sid
            and second["answer"].strip() == nonce
            and not second["before"]
        )
        report.update(
            container_b=b,
            container_b_removed=True,
            container_a_removed_before_b=True,
            status="passed" if verified else "failed",
            reason=None if verified else second.get("reason", "context_not_restored"),
            context_verified=verified,
            restored_files=[".claude/projects/-workspace-repo/" + sid + ".jsonl"],
        )
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
