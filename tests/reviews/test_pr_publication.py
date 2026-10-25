import json
from unittest.mock import Mock, patch

import httpx
import pytest

from app.domain import RunIdentity
from app.integrations.forges.bitbucket.client import (
    BitbucketClient,
    BitbucketCredentials,
)
from app.integrations.forges.github.review import GitHubReviewProvider
from app.reviews.publication import ensure_execution_pull_request, plan_pull_request
from app.runtime.events import RunnerEvent
from app.storage.persistence import RunStore


@pytest.fixture
def publication_store(tmp_path):
    store = RunStore(tmp_path / "publication.db")
    spec = {"base_branch": "main", "branch_name": "agent/TASK-1", "repository": "service",
            "repository_url": "https://bitbucket.test/scm/APP/repo.git", "work_item": {
        "external_id": "TASK-1", "title": "Fix", "description": "Fix the issue", "kind": "change",
    }}
    store.create_task_execution("exec", RunIdentity("linear", "test", "TASK-1"), 1, "a" * 40, spec)
    store.update_task_execution("exec", "RUNNING")
    yield store
    store.close()


def outcome(store, validation, publication, sequence=1):
    store.apply_runner_event(RunnerEvent(execution_id="exec", sequence=sequence, type="registry", payload={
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
        with (
            patch.object(publication_store, "save_execution_pull_request", side_effect=OSError("DB unavailable")),
            pytest.raises(OSError),
        ):
            ensure_execution_pull_request(publication_store, "exec", publisher, "owner/repo")
        assert publication_store.get_task_execution("exec")["pull_request"] is None
        result = ensure_execution_pull_request(publication_store, "exec", publisher, "owner/repo")
    assert len(posts) == 1
    assert result.identity.pull_request_id == "17"
    assert publication_store.get_task_execution("exec")["pull_request"]["url"] == result.url


def test_bitbucket_adopts_remote_pr_after_database_confirmation_is_lost(publication_store, monkeypatch):
    outcome(publication_store, "PASS", "SUCCESS")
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
        pull = {**payload, "id": 17, "links": {"self": [{
            "href": "https://bitbucket.test/projects/APP/repos/repo/pull-requests/17"
        }]}}
        pulls.append(pull)
        return httpx.Response(201, json=pull)

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(api), **kwargs))
    publisher = BitbucketClient("https://bitbucket.test", BitbucketCredentials("user", "test-token"))
    with (
        patch.object(publication_store, "save_execution_pull_request", side_effect=OSError("DB unavailable")),
        pytest.raises(OSError),
    ):
        ensure_execution_pull_request(publication_store, "exec", publisher, "APP/repo")
    assert publication_store.get_task_execution("exec")["pull_request"] is None

    result = ensure_execution_pull_request(publication_store, "exec", publisher, "APP/repo")
    assert len(posts) == 1
    assert result.identity.pull_request_id == "17"
    assert result.identity.connection_id == "https://bitbucket.test"
    assert publication_store.get_task_execution("exec")["pull_request"]["url"] == result.url


def test_review_pr_id_is_scoped_to_connection_and_survives_store_reopen(tmp_path):
    from app.reviews.contracts import PullRequestIdentity

    path = tmp_path / "review-identities.db"
    first_identity = PullRequestIdentity("github_pr", "github-one", "owner/repo", "17")
    second_identity = PullRequestIdentity("github_pr", "github-two", "owner/repo", "17")
    snapshot = {"head_sha": "a" * 40, "base_sha": "b" * 40}
    store = RunStore(path)
    store.create_review_execution("review-one", first_identity, 1, {
        "snapshot": snapshot, "workflow_version": "v1", "repository_url": "https://github.test/owner/repo.git",
    })
    store.create_review_execution("review-two", second_identity, 1, {
        "snapshot": snapshot, "workflow_version": "v1", "repository_url": "https://github.test/owner/repo.git",
    })
    store.close()

    reopened = RunStore(path)
    try:
        query = {"snapshot_input": snapshot, "workflow_version": "v1",
                 "repository_url": "https://github.test/owner/repo.git"}
        first = reopened.latest_review_execution(first_identity, **query)
        second = reopened.latest_review_execution(second_identity, **query)
        assert first["execution_id"] == "review-one"
        assert first["connection_id"] == "github-one"
        assert second["execution_id"] == "review-two"
        assert second["connection_id"] == "github-two"
    finally:
        reopened.close()


def test_configured_bitbucket_repository_overrides_github_fallback(publication_store, monkeypatch):
    from app.integrations.forges.publication import publish_configured_pull_request

    outcome(publication_store, "PASS", "SUCCESS")
    requests = []
    real_client = httpx.Client

    def api(request):
        requests.append(request)
        if request.url.path.endswith("application-properties"):
            return httpx.Response(200, json={"version": "9.2.0"})
        if request.method == "GET":
            return httpx.Response(200, json={"values": [], "isLastPage": True})
        payload = json.loads(request.content)
        pull = {**payload, "id": 23, "links": {"self": [{
            "href": "https://bitbucket.test/projects/APP/repos/repo/pull-requests/23"
        }]}}
        return httpx.Response(201, json=pull)

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(api), **kwargs))
    monkeypatch.setenv("BITBUCKET_USERNAME", "user")
    monkeypatch.setenv("BITBUCKET_API_TOKEN", "test-token")
    configuration = {
        "repositories": {"service": {"pull_request": {
            "provider": "bitbucket", "base_url": "https://bitbucket.test",
            "project": "APP", "repository": "repo",
        }}},
        "github": {"owner": "fallback", "repository": "repo", "token_env": "MISSING_GITHUB_TOKEN"},
    }

    publish_configured_pull_request(configuration, publication_store, "exec")

    saved = publication_store.get_task_execution("exec")["pull_request"]
    assert saved["identity"] == {
        "source": "bitbucket_pr", "connection_id": "https://bitbucket.test",
        "repository_id": "APP/repo", "pull_request_id": "23",
    }
    assert requests and all(request.url.host == "bitbucket.test" for request in requests)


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


def test_persisted_draft_is_promoted_once_when_validation_passes(publication_store):
    from dataclasses import replace

    from app.reviews.contracts import PullRequestIdentity
    from app.reviews.publication import PublishedPullRequest

    outcome(publication_store, "FAILED", "SUCCESS")
    draft = PublishedPullRequest(PullRequestIdentity("github_pr", "test", "owner/repo", "7"),
                                 "https://github.test/pull/7", True)
    publisher = Mock()
    publisher.ensure_pull_request.return_value = draft
    assert ensure_execution_pull_request(publication_store, "exec", publisher, "owner/repo") == draft
    outcome(publication_store, "PASS", "SUCCESS", sequence=2)
    publisher.ensure_pull_request.return_value = replace(draft, draft=False)
    ready = ensure_execution_pull_request(publication_store, "exec", publisher, "owner/repo")
    assert not ready.draft
    assert publisher.ensure_pull_request.call_args.args[-1] is False
    assert publication_store.get_task_execution("exec")["pull_request"]["draft"] is False
    assert ensure_execution_pull_request(publication_store, "exec", publisher, "owner/repo") == ready
    outcome(publication_store, "FAILED", "SUCCESS", sequence=3)
    assert ensure_execution_pull_request(publication_store, "exec", publisher, "owner/repo") == ready
    assert publisher.ensure_pull_request.call_count == 2


@pytest.mark.parametrize("base_url,graphql_path", [
    ("https://api.github.test", "/graphql"),
    ("https://github.test/api/v3", "/api/graphql"),
])
@pytest.mark.parametrize("lost_confirmation", [False, True])
def test_github_promotes_existing_draft_and_adopts_ready_after_retry(base_url, graphql_path, lost_confirmation):
    pull = {"number": 7, "node_id": "PR_node_7", "draft": True, "html_url": "https://github.test/pull/7",
            "head": {"ref": "agent/TASK-1", "repo": {"full_name": "owner/repo"}}, "base": {"ref": "main"}}
    promotions = []

    def api(request):
        if request.method == "GET":
            return httpx.Response(200, json=[pull])
        assert request.url.path == graphql_path
        assert json.loads(request.content)["variables"] == {"id": "PR_node_7"}
        promotions.append(request)
        pull["draft"] = False
        if lost_confirmation:
            raise httpx.ReadError("Response lost", request=request)
        return httpx.Response(200, json={"data": {"markPullRequestReadyForReview": {
            "pullRequest": {"id": "PR_node_7", "isDraft": False}}}})

    with GitHubReviewProvider("owner", "repo", "test-token", base_url=base_url,
                              transport=httpx.MockTransport(api)) as publisher:
        if lost_confirmation:
            with pytest.raises(httpx.ReadError):
                publisher.ensure_pull_request("owner/repo", "main", "agent/TASK-1", "Fix", "Details", False)
        ready = publisher.ensure_pull_request("owner/repo", "main", "agent/TASK-1", "Fix", "Details", False)
        assert not ready.draft
        # A subsequent failed validation preserves a PR already marked ready.
        assert publisher.ensure_pull_request("owner/repo", "main", "agent/TASK-1", "Fix", "Details", True) == ready
    assert len(promotions) == 1


@pytest.mark.parametrize("lost_confirmation", [False, True])
def test_bitbucket_promotes_same_pr_with_version_and_preserves_ready(monkeypatch, lost_confirmation):
    pull = {"id": 7, "version": 3, "draft": True,
            "fromRef": {"id": "refs/heads/agent/TASK-1"}, "toRef": {"id": "refs/heads/main"},
            "links": {"self": [{"href": "https://bitbucket.test/pull/7"}]}}
    promotions = []
    real_client = httpx.Client

    def api(request):
        if request.method == "GET":
            return httpx.Response(200, json={"values": [pull], "isLastPage": True})
        assert request.method == "PUT"
        assert request.url.path.endswith("/pull-requests/7")
        assert json.loads(request.content) == {"version": 3, "draft": False}
        promotions.append(request)
        pull.update(draft=False, version=4)
        if lost_confirmation:
            raise httpx.ReadError("Response lost", request=request)
        return httpx.Response(200, json=pull)

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(api), **kwargs))
    publisher = BitbucketClient("https://bitbucket.test", BitbucketCredentials("user", "test-token"))
    if lost_confirmation:
        from app.integrations.forges.bitbucket.client import BitbucketError
        with pytest.raises(BitbucketError, match="Response lost"):
            publisher.ensure_pull_request("APP/repo", "main", "agent/TASK-1", "Fix", "Details", False)
    ready = publisher.ensure_pull_request("APP/repo", "main", "agent/TASK-1", "Fix", "Details", False)
    assert not ready.draft
    assert publisher.ensure_pull_request("APP/repo", "main", "agent/TASK-1", "Fix", "Details", True) == ready
    assert len(promotions) == 1
