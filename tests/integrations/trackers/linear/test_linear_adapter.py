import json
import tempfile
import unittest
from pathlib import Path

import httpx

from app.domain import WorkKind
from app.integrations.trackers.linear import (
    LinearApiError,
    LinearClient,
    LinearRepositoryBinding,
    LinearRepositoryCatalog,
    LinearTaskReporter,
    LinearWorkSource,
)


class FakeLinear:
    def __init__(self):
        self.requests = []
        self.comment_pages = 0
        self.fail_graphql = False

    def transport(self):
        return httpx.MockTransport(self.handle)

    def handle(self, request):
        payload = json.loads(request.content)
        self.requests.append((request, payload))
        query = payload["query"]
        if self.fail_graphql:
            return httpx.Response(
                200, json={"errors": [{"message": "permission denied"}]}
            )
        if "AgentIssue" in query:
            cursor = payload["variables"].get("cursor")
            self.comment_pages += 1
            return httpx.Response(
                200,
                json={"data": {"issue": self.issue(cursor)}},
            )
        if "AgentCommentCreate" in query:
            return httpx.Response(
                200,
                json={
                    "data": {
                        "commentCreate": {
                            "success": True,
                            "comment": {
                                "id": "comment-new",
                                "body": payload["variables"]["input"]["body"],
                            },
                        }
                    }
                },
            )
        return httpx.Response(400)

    @staticmethod
    def issue(cursor):
        return {
            "id": "issue-uuid",
            "identifier": "ENG-42",
            "title": "Bound payment amount",
            "description": "Reject values outside the supported range.",
            "url": "https://linear.app/acme/issue/ENG-42",
            "team": {"id": "team-uuid", "name": "Engineering", "key": "ENG"},
            "project": {"id": "project-uuid", "name": "Payments"},
            "state": {"id": "state-uuid", "name": "Todo", "type": "unstarted"},
            "labels": {"nodes": [{"id": "label-uuid", "name": "Bug"}]},
            "comments": {
                "nodes": (
                    [
                        {
                            "id": "comment-1",
                            "body": "Please add a boundary test.",
                            "user": {"name": "Lee"},
                        }
                    ]
                    if cursor is None
                    else [
                        {
                            "id": "comment-2",
                            "body": "No floating point values.",
                            "user": {"name": "Sam"},
                        }
                    ]
                ),
                "pageInfo": {
                    "hasNextPage": cursor is None,
                    "endCursor": "cursor-1" if cursor is None else None,
                },
            },
        }


class LinearAdapterTest(unittest.TestCase):
    def setUp(self):
        self.server = FakeLinear()
        self.client = LinearClient(
            "mock-linear-key",
            connection_id="acme-prod",
            transport=self.server.transport(),
        )

    def tearDown(self):
        self.client.close()

    def test_fetches_issue_and_all_comment_pages_with_api_key_auth(self):
        issue = self.client.fetch_issue("ENG-42")

        self.assertEqual(issue.id, "issue-uuid")
        self.assertEqual(issue.identifier, "ENG-42")
        self.assertEqual(
            issue.description, "Reject values outside the supported range."
        )
        self.assertEqual(
            [comment.id for comment in issue.comments], ["comment-1", "comment-2"]
        )
        self.assertEqual(self.server.comment_pages, 2)
        self.assertEqual(
            self.server.requests[0][0].headers["authorization"], "mock-linear-key"
        )
        self.assertEqual(
            self.server.requests[1][1]["variables"],
            {"id": "ENG-42", "cursor": "cursor-1"},
        )

    def test_maps_issue_using_explicit_team_and_project_ids(self):
        source = LinearWorkSource(
            self.client,
            LinearRepositoryCatalog(
                [
                    LinearRepositoryBinding(
                        team_id="team-uuid",
                        project_id="project-uuid",
                        repository="payments",
                        base_branch="main",
                        evidence_source="payments-logs",
                    )
                ]
            ),
        )

        with tempfile.TemporaryDirectory() as temporary:
            item = source.fetch_work_item(
                "ENG-42", workspace=Path(temporary) / "ENG-42"
            )

        self.assertEqual(item.source, "linear")
        self.assertEqual(item.connection_id, "acme-prod")
        self.assertEqual(item.external_id, "ENG-42")
        self.assertEqual(item.repository, "payments")
        self.assertEqual(item.base_branch, "main")
        self.assertEqual(item.kind, WorkKind.BUG)
        self.assertEqual(
            item.comments, ("Please add a boundary test.", "No floating point values.")
        )
        self.assertEqual(item.source_metadata["linear"]["issue_id"], "issue-uuid")
        self.assertEqual(
            item.source_metadata["linear"]["evidence_source"], "payments-logs"
        )

    def test_same_global_endpoint_can_scope_equal_identifiers_to_distinct_workspaces(
        self,
    ):
        other = LinearClient(
            "other-key",
            connection_id="acme-staging",
            transport=self.server.transport(),
        )
        try:
            catalog = LinearRepositoryCatalog(
                [
                    LinearRepositoryBinding("team-uuid", "payments", "project-uuid"),
                ]
            )
            with tempfile.TemporaryDirectory() as temporary:
                first = LinearWorkSource(self.client, catalog).fetch_work_item(
                    "ENG-42", workspace=Path(temporary) / "one"
                )
                second = LinearWorkSource(other, catalog).fetch_work_item(
                    "ENG-42", workspace=Path(temporary) / "two"
                )
            self.assertEqual(first.external_id, second.external_id)
            self.assertEqual(first.connection_id, "acme-prod")
            self.assertEqual(second.connection_id, "acme-staging")
            self.assertNotEqual(first.connection_id, second.connection_id)
        finally:
            other.close()

    def test_reporter_publishes_outcome_using_linear_issue_uuid(self):
        source = LinearWorkSource(
            self.client,
            LinearRepositoryCatalog(
                [LinearRepositoryBinding("team-uuid", "payments", "project-uuid")]
            ),
        )
        with tempfile.TemporaryDirectory() as temporary:
            item = source.fetch_work_item(
                "ENG-42", workspace=Path(temporary) / "ENG-42"
            )
        LinearTaskReporter(self.client).completed(
            item, "Implemented the guard.", "abc123"
        )

        _request, payload = self.server.requests[-1]
        self.assertEqual(payload["variables"]["input"]["issueId"], "issue-uuid")
        self.assertIn("Execution: SUCCESS", payload["variables"]["input"]["body"])
        self.assertIn("Commit: abc123", payload["variables"]["input"]["body"])

    def test_graphql_errors_are_not_treated_as_successful_issue_data(self):
        self.server.fail_graphql = True
        with self.assertRaisesRegex(LinearApiError, "GraphQL error"):
            self.client.fetch_issue("ENG-42")


if __name__ == "__main__":
    unittest.main()
