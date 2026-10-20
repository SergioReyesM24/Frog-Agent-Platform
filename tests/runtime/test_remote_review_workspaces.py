"""Remote forge processors must never prepare Git on the control plane."""

import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from app.agents.submission import ReviewSubmission
from app.integrations.forges.bitbucket.client import PullRequestRef
from app.integrations.forges.bitbucket.review import BitbucketReviewProcessor
from app.integrations.forges.github.processor import GitHubReviewProcessor
from app.reviews.contracts import PullRequestIdentity
from app.reviews.execution import ReviewExecutionService
from app.reviews.runtime import ReviewWorkerResult
from app.run_registry import RunRegistry

from .test_review_runtime import _snapshot


@pytest.mark.parametrize("processor_class", [GitHubReviewProcessor, BitbucketReviewProcessor])
def test_remote_processor_starts_without_local_agent_cli(tmp_path, processor_class):
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps({"agents": {"reviewer": {"backend": "codex_cli"}}}))
    remote_execution = ReviewExecutionService(remote_execute=Mock())
    processor = processor_class(
        Mock(), Mock(), config_path, Mock(), RunRegistry(), {},
        review_execution=remote_execution,
    )
    assert processor.agents == {}

    # Local reviews must still reject a configured backend that is unavailable.
    with pytest.raises(ValueError, match="Unknown agent backend"):
        processor_class(Mock(), Mock(), config_path, Mock(), RunRegistry(), {})


@pytest.mark.parametrize("forge", ["github", "bitbucket"])
def test_remote_processor_publishes_without_local_checkout_or_git_diff(tmp_path, forge):
    snapshot = _snapshot()
    if forge == "bitbucket":
        snapshot = replace(snapshot, identity=PullRequestIdentity("bitbucket_pr", "https://bb.test", "PAY:repo", "17"))
    remote = Mock(return_value=ReviewWorkerResult(execution_id="review-remote", status="SUCCESS",
        base_sha=snapshot.base_sha, head_sha=snapshot.head_sha, publication_diff="verified remote diff",
        submission=ReviewSubmission(summary="Reviewed", findings=[], responses=[])))
    processor = object.__new__(GitHubReviewProcessor if forge == "github" else BitbucketReviewProcessor)
    processor.review_execution = ReviewExecutionService(remote_execute=remote)
    processor.workspace = Mock()
    processor.workspace.prepare.side_effect = AssertionError("Local checkout forbidden")
    processor.workspace.remove.side_effect = AssertionError("Local cleanup forbidden")
    processor.workspace.clone_url = "https://git.test/repo.git"
    processor.workspace.review_repository_url.return_value = processor.workspace.clone_url
    processor.registry = RunRegistry()
    processor.cancellation = None
    processor.agents = {}
    processor.store = Mock()
    processor.store.find_by_external_id.return_value = None
    processor.config_path = tmp_path / "config.json"
    processor.config = {"routing": {"default": "review.yaml"}}
    (tmp_path / "review.yaml").write_text("name: review\nsteps:\n  - id: review\n    type: agent\n    agent: reviewer\n")
    with patch("app.runtime.process_runner.ProcessRunner.run", new=AsyncMock(side_effect=AssertionError("Local process forbidden"))):
        if forge == "github":
            processor.provider = Mock()
            processor._run(snapshot)
            processor.provider.publish_snapshot.assert_called_once()
        else:
            processor.client = Mock(base_url="https://bb.test")
            context = SimpleNamespace(ref=PullRequestRef("PAY", "repo", 17, snapshot.url), details={
                "fromRef": {"latestCommit": snapshot.head_sha}, "toRef": {"latestCommit": snapshot.base_sha}})
            processor.client.pull_request_context.return_value = context
            with patch("app.integrations.forges.bitbucket.review.BitbucketReviewSource") as source, \
                 patch("app.integrations.forges.bitbucket.review.ReviewPublisher") as publisher:
                source.return_value.fetch_snapshot.return_value = snapshot
                processor._run(context, True, [])
                publisher.return_value.publish_snapshot.assert_called_once()
                published = publisher.return_value.publish_snapshot.call_args.args[0]
                assert published.diff == "verified remote diff"
    remote.assert_called_once()
    processor.workspace.prepare.assert_not_called()
    processor.workspace.remove.assert_not_called()
