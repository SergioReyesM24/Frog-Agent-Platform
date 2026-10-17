from unittest.mock import patch

import pytest

from app.integrations.trackers.jira.client import JiraClient
from app.integrations.trackers.linear.client import LinearClient
from app.runtime.reporting import delivery_marker


@pytest.mark.parametrize("already_published", [False, True])
def test_jira_reconciles_delivery_marker_across_comment_pages(already_published):
    marker = delivery_marker("execution:17")
    pages = [
        {"comments": [{"body": "Unrelated"}], "total": 2},
        {"comments": [{"body": "Report\n" + marker if already_published else "Other"}], "total": 2},
    ]
    client = JiraClient("https://jira.test", "test-token")
    with patch.object(JiraClient, "_request", side_effect=pages) as request, \
         patch.object(JiraClient, "comment_on_issue") as publish:
        client.ensure_comment("TASK-1", "Report", "execution:17")
        assert request.call_count == 2
        if already_published:
            publish.assert_not_called()
        else:
            publish.assert_called_once_with("TASK-1", "Report\n" + marker)


@pytest.mark.parametrize("already_published", [False, True])
def test_linear_reconciles_delivery_marker_across_comment_pages(already_published):
    marker = delivery_marker("execution:17")
    pages = [{"issue": {"comments": {
        "nodes": [{"id": "comment", "body": body}],
        "pageInfo": {"hasNextPage": more, "endCursor": "next" if more else None},
    }}} for body, more in [("Unrelated", True), ("Report\n" + marker if already_published else "Other", False)]]
    with LinearClient("test-token", connection_id="test") as client, \
         patch.object(LinearClient, "_graphql", side_effect=pages) as request, \
         patch.object(LinearClient, "create_comment") as publish:
        client.ensure_comment("issue-uuid", "Report", "execution:17")
        assert request.call_count == 2
        if already_published:
            publish.assert_not_called()
        else:
            publish.assert_called_once_with("issue-uuid", "Report\n" + marker)
