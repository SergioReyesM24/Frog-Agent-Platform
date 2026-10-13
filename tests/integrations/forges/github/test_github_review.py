import asyncio
import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from app.agents.backend import CommandCliBackend, CommandCliCapabilities
from app.integrations.forges.github.review import GitHubReviewProvider
from app.paths import PROJECT_ROOT
from app.reviews.contracts import CodeReviewPublisher, PullRequestIdentity, ReviewIntent
from app.reviews.execution import execute_pr_review
from app.runtime.execution import LocalExecutionBackend
from app.runtime.process_runner import ProcessRunner
from app.storage.persistence import RunStore
from app.workflows.models import WorkflowLoader


class FakeGitHub:
    def __init__(self):
        self.head = "b" * 40
        self.base = "a" * 40
        self.issue_comments = [
            {
                "id": 50,
                "body": "Could you explain this case?",
                "user": {"login": "maintainer"},
                "created_at": "2026-01-01T00:00:00Z",
                "updated_at": "2026-01-01T00:00:00Z",
            }
        ]
        self.review_comments = [
            {
                "id": 60,
                "body": "Inline discussion",
                "user": {"login": "maintainer"},
                "path": "src/payment.py",
                "line": 2,
                "created_at": "2026-01-02T00:00:00Z",
                "updated_at": "2026-01-02T00:00:00Z",
            }
        ]
        self.writes = []
        self.requests = []
        self.next_id = 100
        self.mutate_head_on_diff = False
        self.mutate_comments_on_diff: str | None = None

    def transport(self):
        return httpx.MockTransport(self.handle)

    def handle(self, request):
        self.requests.append(request)
        path = request.url.path
        if request.method == "GET" and path == "/user":
            return httpx.Response(200, json={"login": "sergi"})
        if request.method == "GET" and path.endswith("/pulls"):
            return httpx.Response(
                200,
                json=[
                    {
                        "number": 7,
                        "user": {"login": "maintainer"},
                        "requested_reviewers": [{"login": "sergi"}],
                    },
                    {
                        "number": 8,
                        "user": {"login": "another"},
                        "requested_reviewers": [{"login": "another"}],
                    },
                    {
                        "number": 9,
                        "user": {"login": "Sergi"},
                        "requested_reviewers": [],
                    },
                    {
                        "number": 10,
                        "user": {"login": "another"},
                        "requested_reviewers": [],
                    },
                ],
            )
        if request.method == "GET" and path.endswith("/pulls/7"):
            if request.headers.get("accept") == "application/vnd.github.diff":
                response = httpx.Response(200, text=self.diff())
                if self.mutate_head_on_diff:
                    self.head = "c" * 40
                self._mutate_comments(self.mutate_comments_on_diff)
                self.mutate_comments_on_diff = None
                return response
            return httpx.Response(200, json=self.pull())
        if request.method == "GET" and path.endswith("/pulls/7/commits"):
            return httpx.Response(
                200,
                json=[
                    {
                        "sha": self.head,
                        "commit": {
                            "message": "Update payment",
                            "author": {"name": "Sergi"},
                        },
                        "author": {"login": "sergi"},
                    }
                ],
            )
        if request.method == "GET" and path.endswith("/pulls/7/files"):
            return httpx.Response(200, json=[{"filename": "src/payment.py"}])
        if request.method == "GET" and path.endswith("/issues/7/comments"):
            return httpx.Response(200, json=self.issue_comments)
        if request.method == "GET" and path.endswith("/pulls/7/comments"):
            return httpx.Response(200, json=self.review_comments)
        if request.method in {"POST", "PATCH"}:
            payload = json.loads(request.content or b"{}")
            self.writes.append(
                (request.method, path, payload, request.headers.get("accept"))
            )
            if request.method == "PATCH":
                if "/issues/comments/" in path:
                    collection = self.issue_comments
                else:
                    collection = self.review_comments
                comment_id = int(path.rsplit("/", 1)[-1])
                row = next(value for value in collection if value["id"] == comment_id)
                row["body"] = payload["body"]
            else:
                is_reply = path.endswith("/replies")
                is_diff = "/pulls/7/comments" in path
                collection = self.review_comments if is_diff else self.issue_comments
                row = {
                    "id": self.next_id,
                    "body": payload["body"],
                    "user": {"login": "review-bot"},
                    "created_at": "2026-01-03T00:00:00Z",
                }
                self.next_id += 1
                if is_diff:
                    row.update(
                        {
                            "path": payload.get("path"),
                            "line": payload.get("line"),
                            "commit_id": payload.get("commit_id"),
                        }
                    )
                if is_reply:
                    row["in_reply_to_id"] = int(
                        path.split("/comments/")[1].split("/")[0]
                    )
                collection.append(row)
            return httpx.Response(200 if request.method == "PATCH" else 201, json=row)
        return httpx.Response(
            404, json={"message": f"Unexpected test request {request.method} {path}"}
        )

    def _mutate_comments(self, mutation: str | None):
        if mutation == "edit":
            self.issue_comments[0]["body"] = "Edited while review loaded"
            self.issue_comments[0]["updated_at"] = "2026-01-04T00:00:00Z"
        elif mutation == "touch":
            self.issue_comments[0]["updated_at"] = "2026-01-04T00:00:00Z"
        elif mutation == "delete":
            self.review_comments.pop()
        elif mutation == "add":
            self.issue_comments.append(
                {
                    "id": 70,
                    "body": "New concurrent comment",
                    "user": {"login": "maintainer"},
                    "created_at": "2026-01-03T00:00:00Z",
                    "updated_at": "2026-01-03T00:00:00Z",
                }
            )

    def pull(self):
        return {
            "number": 7,
            "html_url": "https://github.com/acme/payments/pull/7",
            "title": "Prevent overflow",
            "body": "Payment inputs need bounds.",
            "state": "open",
            "base": {"sha": self.base},
            "head": {"sha": self.head},
        }

    @staticmethod
    def diff():
        return (
            "diff --git a/src/payment.py b/src/payment.py\n"
            "--- a/src/payment.py\n"
            "+++ b/src/payment.py\n"
            "@@ -1,1 +1,2 @@\n"
            " keep\n"
            "+new payment validation\n"
        )


class GitHubReviewProviderTest(unittest.TestCase):
    def setUp(self):
        self.server = FakeGitHub()
        self.identity = PullRequestIdentity(
            "github_pr", "github-test", "acme/payments", "7"
        )
        self.provider = GitHubReviewProvider(
            "acme",
            "payments",
            "mock-token",
            base_url="https://api.github.test",
            connection_id="github-test",
            transport=self.server.transport(),
        )
        self.addCleanup(self.provider.close)

    def test_fetches_a_neutral_snapshot_with_commits_comments_and_exact_diff(self):
        snapshot = self.provider.fetch_snapshot(
            self.identity, intent=ReviewIntent.COMMENT_RESPONSE, new_comment_ids=("50",)
        )

        self.assertEqual(snapshot.identity, self.identity)
        self.assertEqual(snapshot.head_sha, self.server.head)
        self.assertEqual(snapshot.base_sha, self.server.base)
        self.assertEqual(snapshot.changed_files, ("src/payment.py",))
        self.assertEqual(snapshot.commits[0].author, "sergi")
        self.assertEqual({comment.id for comment in snapshot.new_comments}, {"50"})
        self.assertEqual(
            {comment.location for comment in snapshot.comments}, {"timeline", "diff"}
        )
        self.assertEqual(snapshot.diff, self.server.diff())
        self.assertTrue(
            all(
                request.headers.get("authorization") == "Bearer mock-token"
                for request in self.server.requests
            )
        )

    def test_discovers_open_pull_requests_authored_by_or_requested_from_authenticated_user(
        self,
    ):
        self.assertEqual(self.provider.reviewable_open_pull_requests(), ["7", "9"])
        self.assertEqual(
            self.provider.pull_request_revisions("7"),
            (self.server.base, self.server.head),
        )

    def test_enterprise_api_context_path_is_preserved(self):
        provider = GitHubReviewProvider(
            "acme",
            "payments",
            "mock-token",
            base_url="https://github.enterprise.test/api/v3",
            transport=self.server.transport(),
        )
        self.addCleanup(provider.close)

        provider.pull_request_revisions("7")

        self.assertEqual(
            self.server.requests[-1].url.path,
            "/api/v3/repos/acme/payments/pulls/7",
        )

    def test_neutral_publisher_uses_added_line_guard_and_provider_rest_endpoints(self):
        snapshot = self.provider.fetch_snapshot(
            self.identity, intent=ReviewIntent.COMMENT_RESPONSE, new_comment_ids=("50",)
        )
        review = {
            "summary": "The validation can overflow.",
            "findings": [
                {
                    "title": "Unbounded multiplication",
                    "category": "correctness",
                    "severity": "HIGH",
                    "confidence": 0.97,
                    "path": "src/payment.py",
                    "line": 2,
                    "evidence": ["The value is multiplied without a bound."],
                },
                {
                    "title": "Unchanged line finding",
                    "category": "correctness",
                    "severity": "MEDIUM",
                    "confidence": 0.95,
                    "path": "src/payment.py",
                    "line": 1,
                    "evidence": ["This is context, not an added line."],
                },
                {
                    "title": "Low severity is suppressed",
                    "category": "style",
                    "severity": "LOW",
                    "confidence": 1.0,
                },
            ],
            "responses": [],
        }

        CodeReviewPublisher().publish(snapshot, review, self.provider)

        diff_writes = [
            write for write in self.server.writes if "/pulls/7/comments" in write[1]
        ]
        self.assertEqual(len(diff_writes), 1)
        self.assertEqual(diff_writes[0][2]["line"], 2)
        self.assertEqual(diff_writes[0][2]["side"], "RIGHT")
        self.assertEqual(diff_writes[0][2]["commit_id"], self.server.head)
        timeline_bodies = [
            write[2]["body"]
            for write in self.server.writes
            if "/issues/7/comments" in write[1]
        ]
        self.assertTrue(
            any("Unchanged line finding" in body for body in timeline_bodies)
        )
        self.assertTrue(any("response-50" in body for body in timeline_bodies))
        self.assertTrue(any("rereview-" in body for body in timeline_bodies))
        self.assertFalse(any("Low severity" in body for body in timeline_bodies))

    def test_github_snapshot_uses_shared_workflow_and_fake_cli_before_publishing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "worktree"
            workspace.mkdir()
            _git("init", "-b", "main", cwd=workspace)
            _git("config", "user.email", "review@example.com", cwd=workspace)
            _git("config", "user.name", "Review Test", cwd=workspace)
            source = workspace / "src" / "payment.py"
            source.parent.mkdir()
            source.write_text(
                "def payment(amount):\n    return amount\n", encoding="utf-8"
            )
            _git("add", "src/payment.py", cwd=workspace)
            _git("commit", "-m", "base", cwd=workspace)
            self.server.base = _git("rev-parse", "HEAD", cwd=workspace)
            source.write_text(
                "def payment(amount):\n    if amount < 0:\n        raise ValueError\n    return amount\n",
                encoding="utf-8",
            )
            _git("commit", "-am", "validate payment", cwd=workspace)
            self.server.head = _git("rev-parse", "HEAD", cwd=workspace)
            prompt_path = root / "prompt.txt"
            script_path = root / "fake_cli.py"
            submission = {
                "kind": "review",
                "payload": {
                    "summary": "The new validation is useful.",
                    "findings": [],
                    "responses": [],
                },
            }
            script_path.write_text(
                "import json, pathlib, sys\n"
                f"pathlib.Path({str(prompt_path)!r}).write_text(sys.stdin.read(), encoding='utf-8')\n"
                f"print(json.dumps({submission!r}))\n",
                encoding="utf-8",
            )
            runner = ProcessRunner()
            backend = CommandCliBackend(
                LocalExecutionBackend(runner),
                [sys.executable, str(script_path)],
                capabilities=CommandCliCapabilities(
                    read_only=True, json_submissions=("review",)
                ),
            )
            store = RunStore(root / "runs.db")
            workflow = WorkflowLoader.load(
                PROJECT_ROOT / "workflows" / "pr-review.yaml"
            )
            snapshot = self.provider.fetch_snapshot(self.identity)

            execution = asyncio.run(
                execute_pr_review(
                    snapshot,
                    workspace,
                    workflow,
                    runner,
                    {"reviewer": backend},
                    store,
                )
            )
            CodeReviewPublisher().publish(snapshot, execution.submission, self.provider)

            self.assertEqual(execution.workflow_result.status, "SUCCESS")
            self.assertEqual(execution.item.source, "github_pr")
            self.assertEqual(execution.item.connection_id, "github-test")
            self.assertEqual(execution.item.external_id, "acme/payments#7")
            self.assertEqual(
                execution.submission.summary, submission["payload"]["summary"]
            )
            self.assertTrue(store.get_run(execution.workflow_result.run_id))
            prompt = prompt_path.read_text(encoding="utf-8")
            self.assertIn("acme/payments", prompt)
            self.assertIn(self.server.head, prompt)
            self.assertNotIn("bitbucket", prompt.lower())
            self.assertEqual(len(self.server.writes), 2)
            self.assertTrue(
                any(
                    "agent-review:v1:summary" in write[2]["body"]
                    for write in self.server.writes
                )
            )

    def test_stale_head_is_rejected_before_any_comment_write(self):
        snapshot = self.provider.fetch_snapshot(self.identity)
        self.server.head = "c" * 40

        with self.assertRaisesRegex(RuntimeError, "revision changed"):
            CodeReviewPublisher().publish(
                snapshot,
                {"summary": "Review", "findings": [], "responses": []},
                self.provider,
            )

        self.assertEqual(self.server.writes, [])

    def test_snapshot_rejects_revision_change_between_diff_reads(self):
        self.server.mutate_head_on_diff = True
        with self.assertRaisesRegex(RuntimeError, "while fetching"):
            self.provider.fetch_snapshot(self.identity)
        self.assertEqual(self.server.writes, [])

    def test_snapshot_rejects_comment_edit_delete_or_add_during_capture(self):
        for mutation in ("edit", "touch", "delete", "add"):
            with self.subTest(mutation=mutation):
                self.server.issue_comments = copy.deepcopy(FakeGitHub().issue_comments)
                self.server.review_comments = copy.deepcopy(
                    FakeGitHub().review_comments
                )
                self.server.mutate_comments_on_diff = mutation
                with self.assertRaisesRegex(RuntimeError, "comments changed while"):
                    self.provider.fetch_snapshot(self.identity)
                self.assertEqual(self.server.writes, [])

    def test_publisher_rejects_comment_edit_delete_or_add_before_writing(self):
        for mutation in ("edit", "touch", "delete", "add"):
            with self.subTest(mutation=mutation):
                self.server.issue_comments = copy.deepcopy(FakeGitHub().issue_comments)
                self.server.review_comments = copy.deepcopy(
                    FakeGitHub().review_comments
                )
                snapshot = self.provider.fetch_snapshot(self.identity)
                self.server._mutate_comments(mutation)

                with self.assertRaisesRegex(RuntimeError, "comments changed during"):
                    CodeReviewPublisher().publish(
                        snapshot,
                        {"summary": "Review", "findings": [], "responses": []},
                        self.provider,
                    )
                self.assertEqual(self.server.writes, [])

    def test_rejects_non_object_json_and_comment_id_types(self):
        with (
            patch.object(
                self.provider, "_request", return_value=httpx.Response(200, json=[])
            ),
            self.assertRaisesRegex(TypeError, "invalid object"),
        ):
            self.provider._json("GET", "/pulls/7")

        with self.assertRaisesRegex(TypeError, "without an ID"):
            self.provider._comment({"id": None}, location="timeline")

    def test_diff_comment_response_uses_github_thread_reply_endpoint(self):
        snapshot = self.provider.fetch_snapshot(
            self.identity, intent=ReviewIntent.COMMENT_RESPONSE, new_comment_ids=("60",)
        )

        CodeReviewPublisher().publish(
            snapshot,
            {
                "summary": "I checked the inline question.",
                "findings": [],
                "responses": [{"comment_id": "60", "text": "The bound is enforced."}],
            },
            self.provider,
        )

        reply = next(
            write for write in self.server.writes if write[1].endswith("/replies")
        )
        self.assertEqual(reply[1], "/repos/acme/payments/pulls/7/comments/60/replies")
        self.assertIn("response-60", reply[2]["body"])

    def test_generated_comments_are_updated_in_place_on_a_repeat_review(self):
        review = {
            "summary": "First pass.",
            "findings": [
                {
                    "title": "Unbounded multiplication",
                    "category": "correctness",
                    "severity": "HIGH",
                    "confidence": 0.97,
                    "path": "src/payment.py",
                    "line": 2,
                    "evidence": ["The value is multiplied without a bound."],
                }
            ],
            "responses": [],
        }
        publisher = CodeReviewPublisher()
        publisher.publish(
            self.provider.fetch_snapshot(self.identity), review, self.provider
        )
        self.server.writes.clear()
        review["summary"] = "Updated after a fresh review."

        publisher.publish(
            self.provider.fetch_snapshot(self.identity), review, self.provider
        )

        self.assertEqual(len(self.server.writes), 3)
        self.assertTrue(all(method == "PATCH" for method, *_ in self.server.writes))
        self.assertEqual(
            {path.rsplit("/", 1)[-1] for _, path, *_ in self.server.writes},
            {"100", "101", "102"},
        )


def _git(*arguments, cwd):
    result = subprocess.run(
        ["git", *arguments],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


if __name__ == "__main__":
    unittest.main()
