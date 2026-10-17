import json
from unittest.mock import Mock, patch

import httpx
import pytest

from app.domain import RunIdentity
from app.integrations.forges.github.review import GitHubReviewProvider
from app.integrations.forges.bitbucket.client import BitbucketClient, BitbucketCredentials
from app.reviews.publication import ensure_execution_pull_request, plan_pull_request
from app.runtime.events import RunnerEvent
from app.storage.persistence import RunStore


@pytest.fixture
def publication_store(tmp_path):
    store = RunStore(tmp_path / "publication.db")
    spec = {"base_branch": "main", "branch_name": "agent/TASK-1", "work_item": {
        "external_id": "TASK-1", "title": "Fix", "description": "Fix the issue", "kind": "change",
    }}
    store.create_task_execution("exec", RunIdentity("linear", "test", "TASK-1"), 1, "a" * 40, spec)
    store.update_task_execution("exec", "RUNNING")
    yield store
    store.close()


def outcome(store, validation, publication):
    store.apply_runner_event(RunnerEvent(execution_id="exec", sequence=1, type="registry", payload={
        "operation": "update", "fields": {"tests_status": validation, "push_status": publication,
                                           "branch": "agent/TASK-1", "commit_sha": "b" * 40},
    }).model_dump(mode="json"))


@pytest.mark.parametrize("validation,push,expected", [
    ("PASS", "SUCCESS", False), ("FAILED", "SUCCESS", True), ("FAILED", "FAILED", None),
])
def test_core_policy_separates_validation_and_publication(publication_store, validation, push, expected):
    from app.reviews.contracts import PullRequestIdentity
    from app.reviews.publication import PublishedPullRequest

    outcome(publication_store, validation, push)
    publisher = Mock()
    publisher.ensure_pull_request.return_value = PublishedPullRequest(
        PullRequestIdentity("github_pr", "test", "owner/repo", "1"), "https://github.test/pull/1", bool(expected))
    result = ensure_execution_pull_request(publication_store, "exec", publisher, "owner/repo")
    if expected is None:
        assert result is None
        publisher.ensure_pull_request.assert_not_called()
    else:
        assert publisher.ensure_pull_request.call_args.args[-1] is expected
        ensure_execution_pull_request(publication_store, "exec", publisher, "owner/repo")
        assert publisher.ensure_pull_request.call_count == 1


def test_github_adopts_remote_pr_after_database_confirmation_is_lost(publication_store):
    outcome(publication_store, "PASS", "SUCCESS")
    pulls = []
    posts = []

    def api(request):
        if request.method == "GET":
            return httpx.Response(200, json=pulls)
        payload = json.loads(request.content)
        posts.append(payload)
        pull = {"number": 17, "html_url": "https://github.test/owner/repo/pull/17", "draft": payload["draft"],
                "head": {"ref": payload["head"], "repo": {"full_name": "owner/repo"}}, "base": {"ref": payload["base"]}}
        pulls.append(pull)
        return httpx.Response(201, json=pull)

    with GitHubReviewProvider("owner", "repo", "test-token", transport=httpx.MockTransport(api)) as publisher:
        with patch.object(publication_store, "save_execution_pull_request", side_effect=OSError("DB unavailable")):
            with pytest.raises(OSError):
                ensure_execution_pull_request(publication_store, "exec", publisher, "owner/repo")
        assert publication_store.get_task_execution("exec")["pull_request"] is None
        result = ensure_execution_pull_request(publication_store, "exec", publisher, "owner/repo")
    assert len(posts) == 1
    assert result.identity.pull_request_id == "17"
    assert publication_store.get_task_execution("exec")["pull_request"]["url"] == result.url


def test_bug_policy_blocks_pr_even_if_failed_changes_were_pushed(publication_store):
    outcome(publication_store, "FAILED", "SUCCESS")
    execution = publication_store.get_task_execution("exec")
    execution["spec"]["work_item"]["kind"] = "bug"
    assert plan_pull_request(execution) is None


def test_bitbucket_ensures_draft_and_adopts_existing_branch_pair(monkeypatch):
    pulls = []
    posts = []
    real_client = httpx.Client

    def api(request):
        if request.url.path.endswith("application-properties"):
            return httpx.Response(200, json={"version": "9.2.0"})
        if request.method == "GET":
            return httpx.Response(200, json={"values": pulls, "isLastPage": True})
        payload = json.loads(request.content)
        posts.append(payload)
        pull = {**payload, "id": 7, "links": {"self": [{"href": "https://bitbucket.test/projects/APP/repos/repo/pull-requests/7"}]}}
        pulls.append(pull)
        return httpx.Response(201, json=pull)

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(api), **kwargs))
    publisher = BitbucketClient("https://bitbucket.test", BitbucketCredentials("user", "test-token"))
    first = publisher.ensure_pull_request("APP/repo", "main", "agent/TASK-1", "Fix", "Details", True)
    second = publisher.ensure_pull_request("APP/repo", "main", "agent/TASK-1", "Fix", "Details", True)
    assert first == second
    assert len(posts) == 1
    assert first.draft
