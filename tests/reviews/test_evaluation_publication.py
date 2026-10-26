from unittest.mock import patch

import httpx
import pytest

from app.integrations.forges.github.review import GitHubReviewProvider
from app.reviews.contracts import PullRequestIdentity
from app.reviews.evaluation_publication import publish_demo_evaluation
from app.storage.persistence import RunStore
from tests.integrations.forges.github.test_github_review import FakeGitHub


def test_github_comment_adopts_lost_response_and_invalidates_changed_head(tmp_path):
    store = RunStore(tmp_path / "runs.db")
    remote = FakeGitHub()
    identity = PullRequestIdentity("github_pr", "github-test", "acme/payments", "7")
    store.ensure_demo_evaluation("acceptance", {
        "repository": "acme/payments", "expected_sha": remote.head, "suite": "demo-sum-v1",
    })
    store.finish_demo_evaluation("acceptance", {"status": "PASS", "passed": 4, "total": 4})
    provider = GitHubReviewProvider("acme", "payments", "mock-token",
                                    base_url="https://api.github.test", connection_id="github-test",
                                    transport=remote.transport())
    original = provider.upsert_comment

    def write_then_lose_ack(*args, **kwargs):
        original(*args, **kwargs)
        raise httpx.ReadTimeout("response lost after external success")

    try:
        with (
            patch.object(provider, "upsert_comment", side_effect=write_then_lose_ack),
            pytest.raises(httpx.ReadTimeout),
        ):
            publish_demo_evaluation(store, "acceptance", identity, provider, provider, "http://127.0.0.1:8000")
        publish_demo_evaluation(store, "acceptance", identity, provider, provider, "http://127.0.0.1:8000")
        generated = [row for row in remote.issue_comments if "evaluation-acceptance" in row["body"]]
        assert len(generated) == 1
        assert "PASS (informational; no approval granted)" in generated[0]["body"]
        assert "/api/evaluations/acceptance" in generated[0]["body"]
        remote.head = "c" * 40
        publish_demo_evaluation(store, "acceptance", identity, provider, provider, "http://127.0.0.1:8000")
        assert "STALE" in generated[0]["body"]
        assert sum(write[0] == "POST" for write in remote.writes) == 1
        assert sum(write[0] == "PATCH" for write in remote.writes) == 2
        assert all("/issues/" in write[1] for write in remote.writes)
    finally:
        provider.close()
        store.close()
