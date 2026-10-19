import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from app.integrations.forges.bitbucket.client import PullRequestContext, PullRequestRef
from app.integrations.forges.bitbucket.forge import BitbucketReviewSource
from app.integrations.forges.bitbucket.review import (
    BitbucketReviewProcessor,
    ReviewPublisher,
    _parse_review,
)
from app.reviews.contracts import PullRequestIdentity, ReviewIntent
from app.reviews.execution import review_work_item


class FakeCommentClient:
    def __init__(self):
        self.base_url = "https://bitbucket.invalid"
        self.context = None
        self.created = []
        self.updated = []
        self.comments_by_id = {}
        self.roots = []
        self.next_id = 1

    def comments(self, ref):
        return list(self.roots)

    def pull_request_context(self, ref):
        return self.context

    def pull_request_ref(self, external_id):
        return self.context.ref

    def add_comment(
        self,
        ref,
        text,
        *,
        comment_id=None,
        version=None,
        anchor=None,
        parent_comment_id=None,
    ):
        if comment_id is not None:
            value = self.comments_by_id[comment_id]
            value.update(
                {"version": (version or 0) + 1, "text": text, "anchor": anchor}
            )
            self.updated.append(value)
            return value

        value = {
            "id": self.next_id,
            "version": 1,
            "text": text,
            "anchor": anchor,
            "parent": {"id": parent_comment_id} if parent_comment_id else None,
            "comments": [],
        }
        self.next_id += 1
        self.created.append(value)
        self.comments_by_id[value["id"]] = value
        if parent_comment_id is None:
            self.roots.append(value)
        else:
            self.comments_by_id[parent_comment_id]["comments"].append(value)
        return value

    def add_existing(self, comment_id):
        comment = {"id": comment_id, "text": "human comment", "comments": []}
        self.comments_by_id[comment_id] = comment
        self.roots.append(comment)


class BitbucketReviewPublisherTest(unittest.TestCase):
    def setUp(self):
        self.client = FakeCommentClient()
        self.publisher = ReviewPublisher(
            self.client, added_lines={"src/payment.py": frozenset({22})}
        )
        self.context = PullRequestContext(
            PullRequestRef("PAY", "payments-api", 42, "https://bb/pr/42"),
            {
                "state": "OPEN",
                "fromRef": {"latestCommit": "a" * 40},
                "toRef": {"latestCommit": "b" * 40},
            },
            [],
            [],
            [],
        )
        self.client.context = self.context
        self.context.changes.append({"path": {"toString": "src/payment.py"}})

    def test_cancelled_run_finishes_with_its_bitbucket_connection_scope(self):
        connection_id = "https://bb.example"
        ref = PullRequestRef("PAY", "payments-api", 42, "https://bb/pr/42")
        context = SimpleNamespace(ref=ref)
        registry = Mock()
        registry.cancellation_event.return_value = threading.Event()
        registry.cancellation_event.return_value.set()
        registry.get.return_value = {"status": "RUNNING"}
        processor = object.__new__(BitbucketReviewProcessor)
        processor.client = SimpleNamespace(base_url=connection_id)
        processor.registry = registry
        processor.workspace = Mock()
        from app.reviews.execution import ReviewExecutionService
        processor.review_execution = ReviewExecutionService()
        processor.cancellation = None

        processor._run(context, True, [])

        registry.finish.assert_called_once_with(
            ref.external_id,
            "CANCELLED",
            "Cancelled by user",
            source="bitbucket_pr",
            connection_id=connection_id,
        )
        processor.workspace.remove.assert_called_once_with(ref)

    def test_source_builds_neutral_snapshot_from_scoped_identity(self):
        context = PullRequestContext(
            self.context.ref,
            {
                "state": "OPEN",
                "fromRef": {"latestCommit": "b" * 40},
                "toRef": {"latestCommit": "a" * 40},
            },
            [],
            [{"id": "b" * 40, "message": "change", "author": {"name": "A"}}],
            [{"path": {"toString": "src/payment.py"}}],
        )
        request = {
            "id": 9,
            "text": "<!-- agent-review:v1:rereview-old --> request",
            "threadResolved": True,
            "threadResolvedDate": 1234,
            "comments": [],
        }
        human = {"id": 10, "text": "Please check this", "comments": []}

        class SourceClient:
            base_url = "https://bb.example"

            def pull_request_ref(self, external_id):
                self.external_id = external_id
                return context.ref

            def pull_request_context(self, ref):
                return context

            def comments(self, ref):
                return [request, human]

        client = SourceClient()
        snapshot = BitbucketReviewSource(client).fetch_snapshot(
            PullRequestIdentity(
                "bitbucket_pr", client.base_url, "PAY:payments-api", "42"
            ),
            intent=ReviewIntent.COMMENT_RESPONSE,
            new_comment_ids=("10",),
        )

        self.assertEqual(client.external_id, "PAY:payments-api#42")
        self.assertEqual(snapshot.identity.connection_id, client.base_url)
        self.assertEqual((snapshot.base_sha, snapshot.head_sha), ("a" * 40, "b" * 40))
        self.assertEqual(snapshot.changed_files, ("src/payment.py",))
        self.assertEqual(
            tuple(comment.id for comment in snapshot.new_comments), ("10",)
        )
        self.assertEqual(snapshot.rereview_occurrence, "1234-9")

    def test_snapshot_publisher_revalidates_revision_before_writing(self):
        identity = PullRequestIdentity(
            "bitbucket_pr", self.client.base_url, "PAY:payments-api", "42"
        )
        snapshot = BitbucketReviewSource(self.client).fetch_snapshot(identity)
        self.client.context.details["fromRef"]["latestCommit"] = "c" * 40

        with self.assertRaisesRegex(RuntimeError, "revision changed"):
            ReviewPublisher(self.client).publish_snapshot(
                snapshot,
                {"summary": "Review", "findings": [], "responses": []},
            )

        self.assertEqual(self.client.created, [])

    def test_snapshot_publisher_rejects_comment_changes_before_writing(self):
        identity = PullRequestIdentity(
            "bitbucket_pr", self.client.base_url, "PAY:payments-api", "42"
        )
        snapshot = BitbucketReviewSource(self.client).fetch_snapshot(identity)
        self.client.add_existing(71)

        with self.assertRaisesRegex(RuntimeError, "comments changed"):
            ReviewPublisher(self.client).publish_snapshot(
                snapshot,
                {"summary": "Review", "findings": [], "responses": []},
            )

        self.assertEqual(self.client.created, [])

    def test_work_item_review_context_contains_nested_replies(self):
        context = PullRequestContext(
            self.context.ref,
            {
                "fromRef": {"latestCommit": "a" * 40},
                "toRef": {"latestCommit": "b" * 40},
            },
            [
                {
                    "id": 10,
                    "createdDate": 100,
                    "comment": {
                        "id": 84,
                        "createdDate": 100,
                        "text": "Question",
                        "author": {"displayName": "Author"},
                        "comments": [
                            {
                                "id": 85,
                                "createdDate": 200,
                                "text": "Nested answer",
                                "author": {"displayName": "Reviewer"},
                            }
                        ],
                    },
                }
            ],
            [],
            [],
        )
        self.client.context = context
        self.client.roots = [context.activities[0]["comment"]]
        snapshot = BitbucketReviewSource(self.client).fetch_snapshot(
            PullRequestIdentity(
                "bitbucket_pr",
                self.client.base_url,
                "PAY:payments-api",
                "42",
            ),
            intent=ReviewIntent.COMMENT_RESPONSE,
            new_comment_ids=("84",),
        )
        item = review_work_item(snapshot, Path("workspace"))
        review_context = item.source_metadata["review_context"]

        self.assertEqual(
            [comment["text"] for comment in review_context["comments"]],
            ["Question", "Nested answer"],
        )
        self.assertEqual(
            [comment["text"] for comment in review_context["new_comments"]],
            ["Question"],
        )
        self.assertEqual(review_context["new_comment_ids"], ["84"])

    def test_initial_review_posts_stable_summary_and_material_inline_finding(self):
        review = {
            "summary": "El cambio está bien encaminado.",
            "findings": [
                {
                    "title": "El importe puede desbordarse",
                    "category": "corrección",
                    "severity": "HIGH",
                    "confidence": 0.94,
                    "path": "src/payment.py",
                    "line": 22,
                    "evidence": ["El valor se multiplica sin validarlo."],
                    "impact": "Una entrada grande puede producir un total incorrecto.",
                    "suggestion": "Valida el rango antes de multiplicar.",
                },
                {
                    "title": "Minor naming suggestion",
                    "category": "maintainability",
                    "severity": "LOW",
                    "confidence": 0.99,
                    "evidence": [],
                },
            ],
            "responses": [],
        }
        self.publisher.publish(self.context, review, True, [])
        self.assertEqual(len(self.client.created), 3)
        summary, finding, request = self.client.created
        self.assertIn("Pulsa «Resolver»", request["text"])
        self.assertIn("agent-review:v1:summary", summary["text"])
        self.assertNotIn("codex", summary["text"])
        self.assertIn("Revisión automática de código", summary["text"])
        self.assertIn("Commit revisado", summary["text"])
        self.assertIn(
            "El importe puede desbordarse — importancia: alta", summary["text"]
        )
        self.assertEqual(finding["anchor"]["path"]["components"], ["src", "payment.py"])
        self.assertEqual(finding["anchor"]["fromHash"], "b" * 40)
        self.assertEqual(finding["anchor"]["toHash"], "a" * 40)
        self.assertIn("El importe puede desbordarse", finding["text"])
        self.assertNotIn("Confianza", finding["text"])
        self.assertIn("`src/payment.py:22`", finding["text"])
        self.assertIn("El valor se multiplica sin validarlo", finding["text"])
        self.assertIn(
            "Una entrada grande puede producir un total incorrecto.", finding["text"]
        )
        self.assertIn(
            "Se podría corregir así: Valida el rango antes de multiplicar.",
            finding["text"],
        )
        self.assertIn("Importancia: Alta.", finding["text"])
        self.assertIn("agent-review:v1:fix:", finding["text"])
        self.assertTrue(
            finding["text"].endswith(
                "**Para aplicar esta mejora automáticamente, pulsa «Resolver» en este comentario.**"
            )
        )

        self.publisher.publish(self.context, review, True, [])
        self.assertEqual(len(self.client.created), 3)
        self.assertEqual(len(self.client.updated), 3)

    def test_comment_run_posts_an_idempotent_reply_in_the_thread(self):
        self.client.add_existing(84)
        comment = {"id": 84, "text": "¿Qué pasa si el saldo no existe?"}
        review = {
            "summary": "Responded to the new question.",
            "findings": [],
            "responses": [
                {"comment_id": 84, "text": "La validación actual lo rechaza."}
            ],
        }
        self.publisher.publish(self.context, review, False, [comment])
        self.assertEqual(len(self.client.created), 2)
        reply = self.client.created[0]
        self.assertEqual(reply["parent"], {"id": 84})
        self.assertIn("agent-review:v1:response-84", reply["text"])
        self.assertIn(reply, self.client.comments_by_id[84]["comments"])

        self.publisher.publish(self.context, review, False, [comment])
        self.assertEqual(len(self.client.created), 2)
        self.assertEqual(len(self.client.updated), 2)

    def test_legacy_review_marker_is_reused_with_the_new_marker(self):
        existing = {
            "id": 7,
            "version": 1,
            "text": "<!-- codex-review:v1:summary -->\nOld review",
            "comments": [],
        }
        self.client.roots.append(existing)
        self.client.comments_by_id[7] = existing
        review = {"summary": "Current review", "findings": [], "responses": []}

        self.publisher.publish(self.context, review, True, [])

        self.assertEqual(len(self.client.created), 1)
        self.assertEqual(len(self.client.updated), 1)
        self.assertIn("agent-review:v1:summary", existing["text"])
        self.assertNotIn("codex", existing["text"])

    def test_summary_without_findings_is_in_spanish(self):
        review = {"summary": "El cambio es correcto.", "findings": [], "responses": []}
        self.publisher.publish(self.context, review, True, [])
        self.assertIn("Sin hallazgos relevantes.", self.client.created[0]["text"])

    def test_rereview_updates_summary_and_leaves_new_idempotent_request(self):
        review = {"summary": "Initial review", "findings": [], "responses": []}
        self.publisher.publish(self.context, review, True, [])
        summary, request = self.client.created
        self.assertIn("Pulsa «Resolver»", request["text"])
        self.assertIsNone(request["parent"])
        self.assertIsNone(request["anchor"])
        request.update(threadResolved=True, threadResolvedDate=2000)
        review["summary"] = "El problema anterior sigue pendiente."

        self.publisher.publish(self.context, review, False, [])

        self.assertIn(review["summary"], summary["text"])
        self.assertTrue(request["threadResolved"])
        self.assertEqual(len(self.client.created), 3)
        new_request = self.client.created[-1]
        self.assertIn("Pulsa «Resolver»", new_request["text"])
        self.assertNotEqual(new_request["id"], request["id"])
        self.publisher.publish(self.context, review, False, [])
        self.assertEqual(len(self.client.created), 3)

    def test_requested_review_mode_does_not_require_a_comment_response(self):
        context = PullRequestContext(
            self.context.ref,
            {
                "fromRef": {"latestCommit": "a" * 40},
                "toRef": {"latestCommit": "b" * 40},
            },
            [],
            [],
            [],
        )
        self.client.context = context
        snapshot = BitbucketReviewSource(self.client).fetch_snapshot(
            PullRequestIdentity(
                "bitbucket_pr",
                self.client.base_url,
                "PAY:payments-api",
                "42",
            ),
            intent=ReviewIntent.REREVIEW,
        )
        item = review_work_item(snapshot, Path("workspace"))
        self.assertEqual(item.source_metadata["review_context"]["mode"], "rereview")
        self.assertEqual(item.source_metadata["review_context"]["new_comment_ids"], [])

    def test_comment_run_without_response_posts_idempotent_summary_reply(self):
        review = {
            "summary": "No he encontrado una corrección verificable.",
            "findings": [],
            "responses": [],
        }
        comments = [{"id": 84}, {"id": 85}]
        self.client.add_existing(84)
        self.client.add_existing(85)

        self.publisher.publish(self.context, review, False, comments)

        self.assertEqual(len(self.client.created), 2)
        reply = self.client.created[0]
        self.assertEqual(reply["parent"], {"id": 85})
        self.assertIn("a raíz de tu comentario", reply["text"])
        self.assertIn(review["summary"], reply["text"])

        self.publisher.publish(self.context, review, False, comments)

        self.assertEqual(len(self.client.created), 2)
        self.assertEqual(len(self.client.updated), 2)

    def test_comment_run_may_reply_to_only_some_new_comments(self):
        review = {
            "summary": "Reviewed the change.",
            "findings": [],
            "responses": [{"comment_id": 84, "text": "The code rejects that case."}],
        }
        self.client.add_existing(84)
        self.client.add_existing(85)
        self.publisher.publish(self.context, review, False, [{"id": 84}, {"id": 85}])
        self.assertEqual(len(self.client.created), 2)
        self.assertEqual(self.client.created[0]["parent"], {"id": 84})

    def test_rejects_response_for_a_comment_outside_the_new_comment_set(self):
        review = {
            "summary": "Reviewed the change.",
            "findings": [],
            "responses": [{"comment_id": 99, "text": "Reply"}],
        }
        with self.assertRaisesRegex(ValueError, r"unexpected IDs: \[99\]"):
            self.publisher.publish(self.context, review, False, [{"id": 84}])
        self.assertEqual(self.client.created, [])

    def test_rejects_multiple_comment_responses(self):
        review = {
            "summary": "Reviewed the change.",
            "findings": [],
            "responses": [
                {"comment_id": 84, "text": "First reply"},
                {"comment_id": 85, "text": "Second reply"},
            ],
        }
        with self.assertRaisesRegex(ValueError, "at most one comment response"):
            self.publisher.publish(
                self.context, review, False, [{"id": 84}, {"id": 85}]
            )
        self.assertEqual(self.client.created, [])

    def test_parses_strict_structured_agent_output(self):
        result = _parse_review(
            '{"summary":"ok","findings":[],"responses":[{"comment_id":4,"text":"ack"}]}'
        )
        self.assertEqual(result["responses"][0]["comment_id"], 4)
        for output in (
            "not json",
            '{"summary":"missing arrays"}',
            '{"summary":"bad","findings":[{"severity":"HIGH","confidence":2}],"responses":[]}',
            '{"summary":"bad","findings":[{"title":"x","category":"bug","severity":"HIGH","confidence":0.9,"line":true}],"responses":[]}',
            '{"summary":"bad","findings":[{"title":"x","category":"bug","severity":"HIGH","confidence":0.9,"impact":[]}],"responses":[]}',
            '{"summary":"ok","findings":[],"responses":[{"comment_id":4,"text":"one"},{"comment_id":5,"text":"two"}]}',
        ):
            with (
                self.subTest(output=output),
                self.assertRaises((TypeError, ValueError)),
            ):
                _parse_review(output)


if __name__ == "__main__":
    unittest.main()
