import asyncio

from app.integrations.forges.github.poller import GitHubPoller
from app.reviews.contracts import ReviewIntent, ReviewSnapshot
from app.storage.persistence import RunStore


class Provider:
    owner = "acme"
    repository = "payments"
    connection_id = "github-test"
    head_sha = "b" * 40

    def reviewable_open_pull_requests(self):
        return ["7"]

    def pull_request_revisions(self, number):
        assert number == "7"
        return "a" * 40, self.head_sha

    def fetch_snapshot(
        self, identity, *, intent=ReviewIntent.INITIAL, new_comment_ids=()
    ):
        return ReviewSnapshot(
            identity=identity,
            url="https://github.com/acme/payments/pull/7",
            title="Change",
            description="",
            state="open",
            base_sha="a" * 40,
            head_sha=self.head_sha,
            commits=(),
            changed_files=(),
            diff="",
            intent=intent,
            comments=(),
            new_comments=(),
        )

    def close(self):
        pass


def test_github_poller_runs_once_per_pr_revision_and_comment_cursor(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    provider = Provider()
    reviewed = []

    async def process(snapshot):
        reviewed.append(
            (snapshot.identity.pull_request_id, snapshot.intent, snapshot.new_comments)
        )

    poller = GitHubPoller(60, provider, store, process)
    asyncio.run(poller._poll_once())
    asyncio.run(poller._poll_once())

    assert reviewed == [("7", ReviewIntent.INITIAL, ())]
    cursor = store.get_poll_cursor(
        "github_pr_poll",
        "acme/payments#7",
        connection_id="github-test",
    )
    assert cursor["initialized"]


def test_github_poller_consumes_failed_review_until_pr_changes(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    provider = Provider()
    attempts = []

    async def fail(snapshot):
        attempts.append(snapshot.head_sha)
        raise RuntimeError("review failed")

    poller = GitHubPoller(60, provider, store, fail)
    asyncio.run(poller._poll_once())
    asyncio.run(poller._poll_once())

    assert attempts == ["b" * 40]

    provider.head_sha = "c" * 40
    asyncio.run(poller._poll_once())

    assert attempts == ["b" * 40, "c" * 40]
