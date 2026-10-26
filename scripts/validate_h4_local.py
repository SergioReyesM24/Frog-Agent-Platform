"""Run baseline, candidate and regression as distinct committed demo applications."""

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from app.demo_evaluation import SUITE, compare_demo_results, evaluate_demo
from app.environments import DemoEnvironmentObserver, DemoEnvironmentRequest
from app.storage.persistence import RunStore


def main():
    source = Path(__file__).resolve().parents[1] / "examples/h3-demo/server.py"
    code = source.read_text(encoding="utf-8")
    assert code.count('data["total"] = left + right') == 1
    variants = {"baseline": 'data["total"] = max(0, left) + max(0, right)',
                "candidate": 'data["total"] = left + right',
                "regression": 'data["total"] = left - right'}
    output = {"suite": SUITE, "evaluations": {}}
    with tempfile.TemporaryDirectory(prefix="frog-h4-") as temporary:
        root = Path(temporary)
        store = RunStore(root / "runs.db")
        try:
            for name, replacement in variants.items():
                checkout = root / name
                demo = checkout / "examples/h3-demo/server.py"
                demo.parent.mkdir(parents=True)
                demo.write_text(code.replace('data["total"] = left + right', replacement), encoding="utf-8")

                def git(*arguments, checkout=checkout):
                    return subprocess.check_output(["git", "-C", str(checkout), *arguments], text=True).strip()

                git("init", "-q")
                git("config", "user.name", "Frog controlled demo")
                git("config", "user.email", "demo@example.invalid")
                git("add", ".")
                git("commit", "-qm", f"controlled {name} fixture")
                sha = git("rev-parse", "HEAD")
                git("checkout", "--detach", "-q", sha)
                with socket.socket() as reservation:
                    reservation.bind(("127.0.0.1", 0))
                    port = reservation.getsockname()[1]
                environment = {key: os.environ[key] for key in ("SystemRoot", "WINDIR", "PATH", "TEMP", "TMP") if key in os.environ}
                environment["PYTHONDONTWRITEBYTECODE"] = "1"
                process = subprocess.Popen(
                    [sys.executable, str(demo), "--port", str(port)], cwd=checkout,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=environment,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                try:
                    observer = DemoEnvironmentObserver(store)
                    observer.ensure(name, DemoEnvironmentRequest(
                        repository="controlled-demo", expected_sha=sha,
                        endpoint=f"http://127.0.0.1:{port}/deployment",
                        cleanup_owner="validate_h4_local.py:finally", timeout_seconds=15, ttl_seconds=60,
                    ))
                    while observer.check(name)["snapshot"]["status"] == "PREPARING":
                        assert process.poll() is None, "demo exited before readiness"
                        time.sleep(0.1)
                    row = evaluate_demo(store, name, name)
                    expected = "PASS" if name == "candidate" else "FUNCTIONAL_FAILURE"
                    assert row["result"]["status"] == expected, row
                    output["evaluations"][name] = row
                    assert evaluate_demo(store, name, name) == row
                finally:
                    if process.poll() is None:
                        process.terminate()
                    process.wait(timeout=10)
            baseline, candidate, regression = (output["evaluations"][name] for name in variants)
            output["improvement"] = compare_demo_results(baseline, candidate)
            output["regression"] = compare_demo_results(candidate, regression)
            assert output["improvement"]["verdict"] == "IMPROVEMENT"
            assert output["regression"]["verdict"] == "REGRESSION"
            output["labeled_fixture_counts"] = {"correct_positive": 1, "correct_negative": 2,
                                                "false_positive": 0, "false_negative": 0}
        finally:
            store.close()
    output["cleanup"] = "PASS: three demo processes and temporary repositories/DB removed"
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
