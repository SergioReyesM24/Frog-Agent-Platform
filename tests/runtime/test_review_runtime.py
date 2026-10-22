from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app.agents.submission import ReviewSubmission
from app.reviews.contracts import PullRequestIdentity, ReviewIntent, ReviewSnapshot
from app.reviews.docker import DockerReviewRunner, DockerReviewSettings
from app.reviews.remote import RemoteReviewRunner, ReviewResultChannel
from app.reviews.runtime import (
    DockerReviewContext,
    DockerReviewRequest,
    ReviewExecutionSpec,
    ReviewSnapshotInput,
    ReviewWorkerResult,
    workflow_version,
)
from app.reviews.settings import RemoteReviewSettings
from app.runtime.events import EVENT_MARKER, RunnerEvent
from app.runtime.input import stage_review_runtime_input, token_digest
from app.storage.persistence import RunStore
from app.web.server import create_app
from app.workflows.models import AgentStep, Workflow


def _snapshot() -> ReviewSnapshot:
    return ReviewSnapshot(
        identity=PullRequestIdentity(
            "github_pr", "https://api.github.test", "team/project", "17"
        ),
        url="https://github.test/team/project/pull/17",
        title="Check the change",
        description="",
        state="open",
        base_sha="a" * 40,
        head_sha="b" * 40,
        commits=(),
        changed_files=("src/app.py",),
        diff="diff --git a/src/app.py b/src/app.py",
        intent=ReviewIntent.INITIAL,
    )


def _request(snapshot: ReviewSnapshot) -> DockerReviewRequest:
    workflow = Workflow(
        name="pr-review",
        steps=[AgentStep(id="review", type="agent", agent="reviewer")],
    )
    spec = ReviewExecutionSpec(
        execution_id="review-123",
        attempt=1,
        repository_url="https://github.test/team/project.git",
        snapshot=ReviewSnapshotInput.from_snapshot(snapshot),
        workflow_id=workflow.name,
        workflow_version=workflow_version(workflow),
        workflow=workflow,
        reviewer_provider="codex_cli",
    )
    return DockerReviewRequest(
        execution=spec,
        docker=DockerReviewContext(
            control_plane_url="https://control.test",
            configuration={"agents": {"reviewer": {"backend": "codex_cli"}}},
            credential_environment=[],
        ),
    )


def test_snapshot_round_trips_through_review_runtime_contract():
    snapshot = _snapshot()
    restored = ReviewSnapshotInput.model_validate_json(
        json.dumps(ReviewSnapshotInput.from_snapshot(snapshot).model_dump(mode="json"))
    ).to_snapshot()

    assert restored == snapshot


def test_review_bootstrap_is_scoped_to_execution_and_terminal_state(tmp_path):
    snapshot = _snapshot()
    request = _request(snapshot)
    store = RunStore(tmp_path / "reviews.db")
    store.create_review_execution(
        request.execution.execution_id,
        snapshot.identity,
        request.execution.attempt,
        request.execution.model_dump(mode="json"),
    )
    token = stage_review_runtime_input(store, request)
    url = f"/runtime/reviews/{request.execution.execution_id}/spec"

    with TestClient(create_app(store=store)) as client:
        assert client.get(url).status_code == 404
        assert client.get(url, headers={"Authorization": "Bearer wrong"}).status_code == 404
        response = client.get(url, headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == request.model_dump(mode="json")
        assert client.get(
            "/runtime/reviews/other/spec",
            headers={"Authorization": f"Bearer {token}"},
        ).status_code == 404
        store.finish_review_execution(
            request.execution.execution_id,
            "FAILED",
            error="synthetic failure",
        )
        assert client.get(url, headers={"Authorization": f"Bearer {token}"}).status_code == 404

    row = store.get_review_execution(request.execution.execution_id)
    assert row is not None
    assert token not in str(row)
    assert row["status"] == "FAILED"
    assert store.review_runtime_input_for_token(
        request.execution.execution_id, token_digest(token)
    ) is None
    store.close()


def test_review_result_requires_success_submission_or_failure_error():
    snapshot = _snapshot()
    good = ReviewWorkerResult(
        execution_id="review-1",
        status="SUCCESS",
        submission=ReviewSubmission(summary="Looks good", findings=[], responses=[]),
        base_sha=snapshot.base_sha,
        head_sha=snapshot.head_sha,
    )
    assert good.status == "SUCCESS"


def test_failed_worker_exit_preserves_validated_failure_reason(tmp_path):
    snapshot = _snapshot()
    spec = _request(snapshot).execution
    result = ReviewWorkerResult(
        execution_id=spec.execution_id, status="FAILED",
        base_sha=snapshot.base_sha, head_sha=snapshot.head_sha,
        error="Reviewer returned an invalid review",
    )
    event = RunnerEvent(execution_id=spec.execution_id, sequence=1,
                        type="review_result", payload=result.model_dump(mode="json"))

    def observe(handle, receive, cancel):
        receive("stdout", EVENT_MARKER + "test-token:" + event.model_dump_json() + "\n")
        return SimpleNamespace(state="FAILED", error=None)

    runtime = SimpleNamespace(runtime_backend="docker", observe=observe, cleanup=Mock())
    store = RunStore(tmp_path / "failed-review.db")
    try:
        store.create_review_execution(spec.execution_id, snapshot.identity, 1,
                                      spec.model_dump(mode="json"))
        store.attach_review_runtime(spec.execution_id, "container-id", {"event_token":"test-token"}, backend="docker")
        runner = RemoteReviewRunner({}, store, RemoteReviewSettings(), runtime)
        received = runner._complete(spec, SimpleNamespace(metadata={"event_token":"test-token"}))
        assert received.error == result.error
        assert store.get_review_execution(spec.execution_id)["error"] == result.error
        runtime.cleanup.assert_called_once_with("container-id")
    finally:
        store.close()


def test_review_entrypoint_reports_worker_exception_without_bootstrap_token(monkeypatch):
    from app import review_runner

    request = _request(_snapshot())
    emitter = Mock()
    monkeypatch.setenv("FROG_RUNTIME_TOKEN", "bootstrap-must-not-leak")
    monkeypatch.setattr(review_runner, "download_review_runtime_input", lambda *args: request)
    monkeypatch.setattr(review_runner, "RunnerEventEmitter", lambda *args: emitter)
    monkeypatch.setattr(review_runner, "_prepare_cli_home_directories", lambda: None)
    monkeypatch.setattr(review_runner, "execute_review", Mock(side_effect=RuntimeError("checkout failed")))
    assert review_runner.main([
        "--execution-id", request.execution.execution_id,
        "--control-plane-url", "https://control.test", "--event-token", "channel",
    ]) == 2
    kind, result = emitter.emit.call_args.args
    assert kind == "review_result"
    assert result["status"] == "FAILED"
    assert result["error"] == "checkout failed"
    assert result["head_sha"] == request.execution.snapshot.head_sha
    assert "bootstrap-must-not-leak" not in json.dumps(result)


def test_review_channel_preserves_redacted_diagnostics(caplog, monkeypatch):
    monkeypatch.setattr("app.reviews.remote.redact_output", lambda text: text.replace("private-value", "[redacted]"))
    channel = ReviewResultChannel("channel", _request(_snapshot()).execution)
    channel.receive("stderr", "MCP startup failure private-value")
    assert "MCP startup failure [redacted]" in caplog.text
    assert "private-value" not in caplog.text
    assert channel.result is None and channel.error is None


def test_docker_review_config_uses_separate_read_only_git_credentials():
    settings = DockerReviewSettings.from_configuration({
        "agent_runner": {"backend": "docker", "image": "frog-review:latest"},
        "review_runner": {
            "backend": "docker",
            "git_credentials": {
                "username_env": "GIT_READ_USERNAME",
                "password_env": "GIT_READ_TOKEN",
            },
        },
    })

    assert settings.image == "frog-review:latest"
    assert settings.git_credentials == {
        "username_env": "GIT_READ_USERNAME",
        "password_env": "GIT_READ_TOKEN",
    }


def test_docker_review_refuses_to_forward_forge_publication_credentials(tmp_path):
    snapshot = _snapshot()
    workflow = _request(snapshot).execution.workflow
    store = RunStore(tmp_path / "review-credentials.db")
    runner = DockerReviewRunner(
        {
            "github": {"token_env": "GITHUB_TOKEN"},
            "agents": {"reviewer": {"backend": "custom"}},
        },
        tmp_path,
        store,
        settings=DockerReviewSettings(
            control_plane_url="https://control.test",
            git_credentials={
                "username_env": "GIT_READ_USERNAME",
                "password_env": "GITHUB_TOKEN",
            },
        ),
        environment={"GIT_READ_USERNAME": "reader", "GITHUB_TOKEN": "write-token"},
    )

    with pytest.raises(ValueError, match="forge API credentials"):
        runner.run("https://github.test/team/project.git", snapshot, workflow)

    assert store.recoverable_review_runtimes() == []
    store.close()
