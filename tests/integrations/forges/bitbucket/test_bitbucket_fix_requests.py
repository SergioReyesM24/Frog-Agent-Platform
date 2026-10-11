import tempfile
import unittest
from pathlib import Path

from app.integrations.forges.bitbucket.fix_requests import BitbucketFixRequests
from app.storage.persistence import RunStore


def resolved_comment(resolved_at: int, text: str | None = None):
    return {
        "id": 42,
        "threadResolved": True,
        "threadResolvedDate": resolved_at,
        "content": {
            "raw": text
            or "<!-- agent-review:v1:0123456789abcdef -->\n"
            "<!-- agent-review:v1:fix:0123456789abcdef -->"
        },
    }


class BitbucketFixRequestsTest(unittest.TestCase):
    def test_adapter_scopes_requests_and_retries_only_new_failed_occurrences(self):
        with tempfile.TemporaryDirectory() as directory:
            store = RunStore(Path(directory) / "runs.db")
            adapter = BitbucketFixRequests(store, "https://bitbucket.example/team")
            other_connection = BitbucketFixRequests(store, "https://other.example/team")

            comment = resolved_comment(1000)
            adapter.request_pr_fix("repo#1", comment)
            self.assertEqual(adapter.pending_pr_fixes("repo#1")[0]["comment"], comment)
            adapter.update_pr_fix("repo#1", 42, "DONE", retryable=False)
            adapter.request_pr_fix("repo#1", resolved_comment(2000))
            self.assertEqual(adapter.pending_pr_fixes("repo#1"), [])

            adapter.update_pr_fix("repo#1", 42, "DONE", retryable=True)
            adapter.request_pr_fix("repo#1", resolved_comment(2000))
            retried = adapter.pending_pr_fixes("repo#1")
            self.assertEqual(len(retried), 1)
            self.assertEqual(retried[0]["status"], "PENDING")
            self.assertEqual(retried[0]["occurrence_id"], "2000")

            other_connection.request_pr_fix("repo#1", resolved_comment(2000))
            self.assertEqual(len(other_connection.pending_pr_fixes("repo#1")), 1)
            self.assertEqual(len(adapter.pending_pr_fixes("repo#1")), 1)

    def test_unresolved_or_malformed_comments_are_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            adapter = BitbucketFixRequests(
                RunStore(Path(directory) / "runs.db"), "connection"
            )
            unresolved = resolved_comment(1000)
            unresolved["threadResolved"] = False
            adapter.request_pr_fix("repo#1", unresolved)
            adapter.request_pr_fix(
                "repo#1", resolved_comment(1000, "ordinary comment")
            )
            self.assertEqual(adapter.pending_pr_fixes("repo#1"), [])

