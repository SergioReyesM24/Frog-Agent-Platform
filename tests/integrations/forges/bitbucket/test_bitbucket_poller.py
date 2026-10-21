import asyncio
import tempfile
import unittest
from pathlib import Path

from app.integrations.forges.bitbucket.client import (
    BitbucketCredentials,
    PullRequestContext,
    PullRequestRef,
)
from app.integrations.forges.bitbucket.poller import BitbucketPoller
from app.storage.persistence import RunStore


class FakeBitbucketClient:
    base_url = "https://bb"

    def __init__(self):
        self.credentials = BitbucketCredentials("reviewer", "token")
        self.ref = PullRequestRef("PAY", "payments-api", 42, "https://bb/pr/42")
        self.assigned = [self.ref]
        self.context = PullRequestContext(
            self.ref,
            {"state": "OPEN", "fromRef": {"latestCommit": "a" * 40}},
            [],
            [],
            [],
        )

    async def current_user_slug_async(self):
        return "reviewer"

    async def assigned_open_pull_requests_async(self):
        return list(self.assigned)

    def pull_request_ref(self, external_id):
        self.assert_external_id = external_id
        return self.ref

    async def pull_request_activity_async(self, ref):
        return self.context


class BitbucketPollerTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db_path = Path(directory.name) / "poller.db"
        self.store = RunStore(self.db_path)
        self.client = FakeBitbucketClient()
        self.processed = []

        async def process(context, initial, new_comments):
            self.processed.append((context, initial, new_comments))

        self.poller = BitbucketPoller(60, self.client, self.store, process)
        self.poller._user_slug = "reviewer"

    async def test_configured_repository_scope_skips_unselected_pull_requests(self):
        poller = BitbucketPoller(
            60,
            self.client,
            self.store,
            self.poller.process,
            repositories={"CORE/platform-service"},
        )
        self.set_cursor(
            "bitbucket_pr", self.client.ref.external_id, True, "0:0"
        )

        await poller._poll_once()

        self.assertEqual(self.processed, [])
        self.assertEqual(poller.tracked_pull_requests, [])

    def get_cursor(self, source, external_id):
        return self.store.get_poll_cursor(
            source, external_id, connection_id=self.client.base_url
        )

    def set_cursor(self, source, external_id, initialized, cursor):
        self.store.set_poll_cursor(
            source,
            external_id,
            initialized,
            cursor,
            connection_id=self.client.base_url,
        )

    async def test_initial_review_runs_once_and_new_root_comment_does_not_rerun(self):
        await self.poller._poll_once()
        self.assertEqual(len(self.processed), 1)
        self.assertTrue(self.processed[-1][1])
        cursor = self.get_cursor("bitbucket_pr", self.client.ref.external_id)
        self.assertEqual(cursor["cursor"], "0:0")

        self.client.context = PullRequestContext(
            self.client.ref,
            {"state": "OPEN", "fromRef": {"latestCommit": "b" * 40}},
            [{"id": 18, "createdDate": 1000, "action": "COMMITED"}],
            [],
            [],
        )
        await self.poller._poll_once()
        self.assertEqual(len(self.processed), 1)
        self.assertEqual(
            self.get_cursor("bitbucket_pr", self.client.ref.external_id)[
                "cursor"
            ],
            "1000:18",
        )

        self.client.context = PullRequestContext(
            self.client.ref,
            {"state": "OPEN", "fromRef": {"latestCommit": "c" * 40}},
            [
                {"id": 18, "createdDate": 1000, "action": "COMMITED"},
                {
                    "id": 15,
                    "createdDate": 2000,
                    "comment": {
                        "id": 30,
                        "createdDate": 2000,
                        "text": "¿Podemos mantener este comportamiento?",
                        "author": {"slug": "developer"},
                    },
                },
            ],
            [],
            [],
        )
        await self.poller._poll_once()
        self.assertEqual(len(self.processed), 1)
        await self.poller._poll_once()
        self.assertEqual(len(self.processed), 1)

    async def test_legacy_cursor_advances_past_newer_lower_id_root_comment(self):
        external_id = self.client.ref.external_id
        self.set_cursor("bitbucket_pr", external_id, True, "1424292")
        self.client.context = PullRequestContext(
            self.client.ref,
            {"state": "OPEN", "fromRef": {"latestCommit": "b" * 40}},
            [
                {
                    "id": 1424292,
                    "createdDate": 1790413968667,
                    "action": "RESCOPED",
                },
                {
                    "id": 1424259,
                    "createdDate": 1790416304190,
                    "comment": {
                        "id": 77239,
                        "createdDate": 1790416304190,
                        "text": "ya",
                        "author": {"slug": "developer"},
                    },
                },
            ],
            [],
            [],
        )

        await self.poller._poll_once()

        self.assertEqual(self.processed, [])
        self.assertEqual(
            self.get_cursor("bitbucket_pr", external_id)["cursor"],
            "1790416304190:1424259",
        )

    async def test_nested_reply_and_new_root_comment_do_not_trigger_review(self):
        external_id = self.client.ref.external_id
        self.set_cursor("bitbucket_pr", external_id, True, "3000:18")
        self.client.context = PullRequestContext(
            self.client.ref,
            {"state": "OPEN", "fromRef": {"latestCommit": "b" * 40}},
            [
                {
                    "id": 15,
                    "createdDate": 2000,
                    "comment": {
                        "id": 30,
                        "createdDate": 2000,
                        "text": "Root comment",
                        "author": {"slug": "reviewer"},
                        "comments": [
                            {
                                "id": 31,
                                "createdDate": 4000,
                                "text": "Human reply",
                                "author": {"slug": "developer"},
                            }
                        ],
                    },
                },
                {"id": 18, "createdDate": 3000, "action": "APPROVED"},
            ],
            [],
            [],
        )

        await self.poller._poll_once()

        self.assertEqual(self.processed, [])
        self.assertEqual(
            self.get_cursor("bitbucket_pr", external_id)["cursor"],
            "3000:18",
        )

        self.client.context = PullRequestContext(
            self.client.ref,
            {"state": "OPEN", "fromRef": {"latestCommit": "c" * 40}},
            [
                *self.client.context.activities,
                {
                    "id": 19,
                    "createdDate": 5000,
                    "comment": {
                        "id": 32,
                        "createdDate": 5000,
                        "text": "New root comment",
                        "author": {"slug": "developer"},
                    },
                },
            ],
            [],
            [],
        )

        await self.poller._poll_once()

        self.assertEqual(self.processed, [])
        self.assertEqual(
            self.get_cursor("bitbucket_pr", external_id)["cursor"],
            "5000:19",
        )
        await self.poller._poll_once()
        self.assertEqual(self.processed, [])

    async def test_ignores_self_and_generated_comments_but_advances_cursor(self):
        self.client.context = PullRequestContext(
            self.client.ref,
            {"state": "OPEN", "fromRef": {"latestCommit": "a" * 40}},
            [
                {
                    "id": 2,
                    "createdDate": 1000,
                    "comment": {
                        "id": 20,
                        "createdDate": 1000,
                        "text": "Comentario propio",
                        "author": {"slug": "reviewer"},
                    },
                },
                {
                    "id": 3,
                    "createdDate": 2000,
                    "comment": {
                        "id": 30,
                        "createdDate": 2000,
                        "text": "<!-- codex-review:v1:summary -->\nRevisado",
                        "author": {"slug": "reviewer"},
                    },
                },
                {
                    "id": 4,
                    "createdDate": 3000,
                    "comment": {
                        "id": 40,
                        "createdDate": 3000,
                        "text": "<!-- agent-review:v1:summary -->\nRevisado",
                        "author": {"slug": "reviewer"},
                    },
                },
            ],
            [],
            [],
        )
        await self.poller._poll_once()
        self.assertEqual(len(self.processed), 1)
        self.assertEqual(
            self.get_cursor("bitbucket_pr", self.client.ref.external_id)[
                "cursor"
            ],
            "3000:4",
        )

    async def test_retries_failed_publication_and_follows_pr_after_unassignment(self):
        calls = 0

        async def process(context, initial, new_comments):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("temporary publish failure")

        self.poller.process = process
        with self.assertLogs("app.integrations.forges.bitbucket.poller", level="ERROR"):
            await self.poller._poll_once()
        self.assertIsNone(
            self.get_cursor("bitbucket_pr", self.client.ref.external_id)
        )

        self.poller.process = lambda *args: asyncio.sleep(0)
        await self.poller._poll_once()
        self.client.assigned = []
        self.client.context = PullRequestContext(
            self.client.ref,
            {"state": "OPEN", "fromRef": {"latestCommit": "b" * 40}},
            [
                {
                    "id": 5,
                    "createdDate": 2000,
                    "comment": {
                        "id": 50,
                        "createdDate": 2000,
                        "text": "Otra cuestión",
                        "author": {"slug": "developer"},
                    },
                }
            ],
            [],
            [],
        )
        await self.poller._poll_once()
        self.assertEqual(self.client.assert_external_id, self.client.ref.external_id)

    async def test_closed_pr_is_removed_from_comment_tracking(self):
        self.set_cursor(
            "bitbucket_pr", self.client.ref.external_id, True, "2"
        )
        self.client.assigned = []
        self.client.context = PullRequestContext(
            self.client.ref, {"state": "MERGED"}, [], [], []
        )
        await self.poller._poll_once()
        self.assertIsNone(
            self.get_cursor("bitbucket_pr", self.client.ref.external_id)
        )

    def request_comment(self, comment_id=30, resolved_at=2000):
        return {
            "id": comment_id,
            "createdDate": 100,
            "text": "<!-- agent-review:v1:rereview-0-0 -->\nPulsa Resolver",
            "author": {"slug": "reviewer"},
            "threadResolved": True,
            "threadResolvedDate": resolved_at,
        }

    async def test_resolution_of_old_bot_comment_triggers_once_across_restart(self):
        await self.poller._poll_once()
        comment = self.request_comment()
        self.client.context.activities.append(
            {"id": 1, "createdDate": 100, "comment": comment}
        )
        await self.poller._poll_once()
        self.assertEqual(len(self.processed), 2)
        self.assertFalse(self.processed[-1][1])
        self.assertEqual(self.processed[-1][2], [])

        reopened = RunStore(self.db_path)
        poller = BitbucketPoller(60, self.client, reopened, self.poller.process)
        await poller._poll_once()
        self.assertEqual(len(self.processed), 2)

        comment["threadResolvedDate"] = 3000
        await poller._poll_once()
        self.assertEqual(len(self.processed), 3)

    async def test_only_resolved_request_comments_trigger_review(self):
        await self.poller._poll_once()
        for index, fields in enumerate(
            [
                {"threadResolved": False},
                {"text": "<!-- agent-review:v1:summary -->\nReview"},
                {"text": "Human comment"},
                {"threadResolvedDate": None},
                {"threadResolvedDate": True},
                {"parent": {"id": 42}},
            ]
        ):
            self.client.context.activities.append(
                {
                    "id": index + 1,
                    "createdDate": 100,
                    "comment": {**self.request_comment(), **fields},
                }
            )
        # Existing human comments have already been seen by the activity cursor.
        self.set_cursor(
            "bitbucket_pr", self.client.ref.external_id, True, "1000:99"
        )
        await self.poller._poll_once()
        self.assertEqual(len(self.processed), 1)

    async def test_failed_requested_review_retries_until_publication_succeeds(self):
        await self.poller._poll_once()
        request = self.request_comment(resolved_at=2000)
        self.client.context.activities.append(
            {"id": 1, "createdDate": 100, "comment": request}
        )

        async def fail(*args):
            raise RuntimeError("Publication failed")

        process = self.poller.process
        self.poller.process = fail
        with self.assertLogs("app.integrations.forges.bitbucket.poller", level="ERROR"):
            await self.poller._poll_once()
        self.assertEqual(
            self.get_cursor(
                "bitbucket_pr_rereview", self.client.ref.external_id
            )["cursor"],
            "0:0",
        )
        self.poller.process = process
        await self.poller._poll_once()
        await self.poller._poll_once()
        self.assertEqual(len(self.processed), 2)

        request["threadResolvedDate"] = 3000
        await self.poller._poll_once()
        self.assertEqual(len(self.processed), 3)
        await self.poller._poll_once()
        self.assertEqual(len(self.processed), 3)

    async def test_failed_initial_review_keeps_cursor_pending_for_retry(self):
        async def fail(*args):
            raise RuntimeError("Review failed")

        process = self.poller.process
        self.poller.process = fail
        with self.assertLogs("app.integrations.forges.bitbucket.poller", level="ERROR"):
            await self.poller._poll_once()
        self.assertIsNone(self.get_cursor("bitbucket_pr", self.client.ref.external_id))

        self.poller.process = process
        await self.poller._poll_once()
        self.assertEqual(len(self.processed), 1)
        self.assertEqual(
            self.get_cursor("bitbucket_pr", self.client.ref.external_id)["cursor"],
            "0:0",
        )
        await self.poller._poll_once()
        self.assertEqual(len(self.processed), 1)

    async def test_request_arriving_during_review_is_kept_for_next_poll(self):
        await self.poller._poll_once()
        comment = self.request_comment()
        self.client.context.activities.append(
            {"id": 1, "createdDate": 100, "comment": comment}
        )
        process = self.poller.process

        async def receive_another_request(context, initial, comments):
            await process(context, initial, comments)
            comment["threadResolvedDate"] = 3000

        self.poller.process = receive_another_request
        await self.poller._poll_once()
        self.poller.process = process
        await self.poller._poll_once()
        self.assertEqual(len(self.processed), 3)
        await self.poller._poll_once()
        self.assertEqual(len(self.processed), 3)

    async def test_closing_pr_removes_request_cursor(self):
        await self.poller._poll_once()
        self.client.context.details["state"] = "MERGED"
        await self.poller._poll_once()
        self.assertIsNone(
            self.get_cursor(
                "bitbucket_pr_rereview", self.client.ref.external_id
            )
        )


if __name__ == "__main__":
    unittest.main()
