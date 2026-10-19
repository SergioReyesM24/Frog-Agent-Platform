"""Opt-in end-to-end test for the isolated PR review worker."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest

from app.reviews.contracts import PullRequestIdentity, ReviewIntent, ReviewSnapshot
from app.reviews.docker import DockerReviewRunner, DockerReviewSettings
from app.reviews.runtime import ReviewSnapshotInput, workflow_version
from app.storage.persistence import RunStore
from app.workflows.models import AgentStep, Workflow

pytestmark = pytest.mark.skipif(
    not os.environ.get("FROG_AGENT_RUNNER_IMAGE"),
    reason="set FROG_AGENT_RUNNER_IMAGE to run the real Docker review integration",
)


def _git(args: list[str], cwd: Path | None = None) -> str:
    result = subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    )
    return result.stdout.strip()


def _free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("0.0.0.0", 0))
        return int(listener.getsockname()[1])


def _stop_process(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)


def test_review_spec_runs_read_only_in_docker_and_returns_structured_submission(tmp_path):
    from unittest.mock import patch

    import uvicorn

    from app.web.server import create_app

    bare_root = tmp_path / "git"
    bare_root.mkdir()
    remote = bare_root / "repo.git"
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(["init", "--bare", "--initial-branch=main", str(remote)])
    _git(["init", "--initial-branch=main"], cwd=seed)
    _git(["config", "user.name", "Review E2E"], cwd=seed)
    _git(["config", "user.email", "review@example.invalid"], cwd=seed)
    (seed / "README.md").write_text("base\n", encoding="utf-8")
    _git(["add", "README.md"], cwd=seed)
    _git(["commit", "-m", "base"], cwd=seed)
    base_sha = _git(["rev-parse", "HEAD"], cwd=seed)
    _git(["remote", "add", "origin", str(remote)], cwd=seed)
    _git(["push", "origin", "main"], cwd=seed)
    (seed / "README.md").write_text("reviewed change\n", encoding="utf-8")
    _git(["add", "README.md"], cwd=seed)
    _git(["commit", "-m", "change"], cwd=seed)
    head_sha = _git(["rev-parse", "HEAD"], cwd=seed)
    _git(["push", "origin", "HEAD:review-head"], cwd=seed)

    git_port = _free_port()
    daemon = subprocess.Popen(
        ["git", "daemon", "--reuseaddr", "--export-all", f"--base-path={bare_root}",
         "--listen=0.0.0.0", f"--port={git_port}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if daemon.poll() is not None:
                raise RuntimeError("Temporary Git daemon exited")
            try:
                with socket.create_connection(("127.0.0.1", git_port), timeout=0.1):
                    break
            except OSError:
                time.sleep(0.05)
        else:
            raise RuntimeError("Temporary Git daemon did not become ready")

        store = RunStore(tmp_path / "reviews.db")
        control_port = _free_port()
        app_server = uvicorn.Server(
            uvicorn.Config(create_app(store=store), host="0.0.0.0", port=control_port,
                           log_level="warning")
        )
        server_thread = threading.Thread(target=app_server.run, daemon=True)
        server_thread.start()
        deadline = time.monotonic() + 10
        while not app_server.started and time.monotonic() < deadline:
            time.sleep(0.05)
        assert app_server.started
        try:
            workflow = Workflow(
                name="pr-review",
                steps=[AgentStep(id="review", type="agent", agent="reviewer")],
            )
            response = {"kind": "review", "payload": {
                "summary": "Container review complete", "findings": [], "responses": []
            }}
            command = f"import json; print(json.dumps({json.dumps(response)}))"
            config = {
                "agents": {"reviewer": {"backend": "synthetic_review"}},
                "cli_backends": {"synthetic_review": {
                    "argv": ["python", "-c", command],
                    "read_only": True,
                    "repository_checks": True,
                    "json_submissions": ["review"],
                    "credential_environment": [],
                }},
            }
            snapshot = ReviewSnapshot(
                identity=PullRequestIdentity("github_pr", "github-e2e", "owner/repo", "1"),
                url="https://github.invalid/owner/repo/pull/1",
                title="Container review",
                description="",
                state="open",
                base_sha=base_sha,
                head_sha=head_sha,
                commits=(),
                changed_files=("README.md",),
                diff="diff --git a/README.md b/README.md",
                intent=ReviewIntent.INITIAL,
            )
            runner = DockerReviewRunner(
                config,
                tmp_path,
                store,
                settings=DockerReviewSettings(
                    image=os.environ["FROG_AGENT_RUNNER_IMAGE"],
                    control_plane_url=f"http://host.docker.internal:{control_port}",
                    timeout_seconds=90,
                ),
            )
            with patch("app.reviews.remote._validate_repository_url"):
                result = runner.run(
                    f"git://host.docker.internal:{git_port}/repo.git",
                    snapshot,
                    workflow,
                )
            assert result.status == "SUCCESS"
            assert result.submission is not None
            assert result.submission.summary == "Container review complete"
            row = store.latest_review_execution(
                snapshot.identity,
                snapshot_input=ReviewSnapshotInput.from_snapshot(snapshot).model_dump(mode="json"),
                workflow_version=workflow_version(workflow),
                repository_url=f"git://host.docker.internal:{git_port}/repo.git",
            )
            assert row is not None and row["runtime_cleaned_at"] is not None
            leftovers = subprocess.check_output(
                ["docker", "ps", "-aq", "--filter", f"label=frog-review.execution={result.execution_id}"],
                text=True,
            )
            assert not leftovers.strip()
        finally:
            app_server.should_exit = True
            server_thread.join(timeout=10)
            store.close()
    finally:
        _stop_process(daemon)
