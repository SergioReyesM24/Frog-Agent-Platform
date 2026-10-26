"""Reproduce H3 with a real demo process from an immutable, detached checkout.

Run from the repository root: python -m scripts.validate_h3_local
No AWS, Docker, credentials, pipeline, evaluation, or external network required.
"""

import argparse
import json
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from app.environments import DemoEnvironmentObserver, DemoEnvironmentRequest
from app.storage.persistence import RunStore


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", default="HEAD", help="resolve once before starting the demo")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]

    def git(*arguments):
        return subprocess.check_output(["git", "-C", str(root), *arguments], text=True).strip()

    sha = git("rev-parse", "--verify", f"{args.revision}^{{commit}}")
    results = {"demo_sha": sha, "checks": {}}
    with tempfile.TemporaryDirectory(prefix="frog-h3-") as temporary:
        workspace = Path(temporary).resolve()
        checkout = workspace / "checkout"
        git("worktree", "add", "--detach", str(checkout), sha)
        process = None
        store = None
        try:
            with socket.socket() as reservation:
                reservation.bind(("127.0.0.1", 0))
                port = reservation.getsockname()[1]
            endpoint = f"http://127.0.0.1:{port}/deployment"
            with (workspace / "demo.log").open("wb") as log:
                process = subprocess.Popen(
                    [sys.executable, str(checkout / "examples/h3-demo/server.py"),
                     "--port", str(port), "--ready-after", "1"],
                    cwd=checkout, stdout=log, stderr=log,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            database = workspace / "runs.db"
            store = RunStore(database)
            observer = DemoEnvironmentObserver(store)
            request = DemoEnvironmentRequest(
                repository="Frog-Agent-Platform/examples/h3-demo", expected_sha=sha,
                endpoint=endpoint, cleanup_owner="validate_h3_local.py:finally",
                timeout_seconds=15, ttl_seconds=60,
            )
            initial = observer.ensure("local-demo", request)
            while True:
                if process.poll() is not None:
                    raise RuntimeError((workspace / "demo.log").read_text())
                row = observer.check("local-demo")
                if row["snapshot"]["status"] != "PREPARING":
                    break
                time.sleep(0.1)
            assert row["snapshot"]["status"] == "READY", row
            assert row["snapshot"]["deployed_sha"] == sha
            results["checks"]["readiness_sha"] = row

            # Reopen the actual durable store; the caller never starts another demo.
            store.close()
            store = RunStore(database)
            observer = DemoEnvironmentObserver(store)
            recovered = observer.ensure("local-demo", request)
            assert recovered == row
            assert process.poll() is None
            assert recovered["snapshot"]["deadline_at"] == initial["snapshot"]["deadline_at"]
            results["checks"]["restart_same_attempt"] = "PASS"

            wrong_sha = "0" * 40 if sha != "0" * 40 else "1" * 40
            observer.ensure("wrong-sha", request.model_copy(update={"expected_sha": wrong_sha}))
            mismatch = observer.check("wrong-sha")
            assert mismatch["snapshot"]["reason"] == "SHA_MISMATCH"
            results["checks"]["sha_mismatch"] = mismatch["snapshot"]

            observer.ensure("short-ttl", request.model_copy(update={"ttl_seconds": 1}))
            assert observer.check("short-ttl")["snapshot"]["status"] == "READY"
            time.sleep(1.05)
            expired = observer.check("short-ttl")
            assert expired["snapshot"]["status"] == "EXPIRED"
            results["checks"]["expiry"] = expired["snapshot"]

            # Mutating even an untracked file makes the real demo unverifiable.
            marker = checkout / "h3-dirty-probe"
            marker.write_text("invalidates deployed revision", encoding="utf-8")
            try:
                observer.ensure("dirty-demo", request)
                dirty = observer.check("dirty-demo")
                assert dirty["snapshot"]["reason"] == "UNVERIFIABLE_REVISION"
                results["checks"]["dirty_workspace"] = dirty["snapshot"]
            finally:
                marker.unlink()

            # The operator removes the process; Frog only observes its absence.
            process.terminate()
            process.wait(timeout=10)
            observer.ensure("stopped-demo", request.model_copy(update={"timeout_seconds": 1}))
            while True:
                timed_out = observer.check("stopped-demo")
                if timed_out["snapshot"]["status"] != "PREPARING":
                    break
                time.sleep(0.1)
            assert timed_out["snapshot"]["status"] == "TIMED_OUT"
            results["checks"]["timeout"] = timed_out["snapshot"]
        finally:
            if store is not None:
                store.close()
            if process is not None and process.poll() is None:
                process.terminate()
                process.wait(timeout=10)
            # Only this harness's verified temporary worktree is removed.
            assert checkout.resolve().parent == workspace and workspace.name.startswith("frog-h3-")
            git("worktree", "remove", str(checkout))
    results["checks"]["operator_cleanup"] = "PASS: demo stopped, worktree and temporary DB removed"
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
