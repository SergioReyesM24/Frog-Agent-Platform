from unittest.mock import Mock

import pytest

from app.domain import WorkItem, WorkKind
from app.integrations.trackers.jira.task_reporting import JiraTaskReporter
from app.integrations.trackers.linear.task_reporting import LinearTaskReporter


@pytest.fixture
def work_item(tmp_path):
    return WorkItem(
        source="jira",
        connection_id="default",
        external_id="ABC-1",
        type="issue",
        state="In Progress",
        title="Broken behavior",
        description="",
        repository="repo",
        branch="agent/abc-1",
        workspace=tmp_path,
        kind=WorkKind.BUG,
        source_metadata={"linear": {"issue_id": "linear-uuid"}},
    )


def test_jira_and_linear_reporters_use_the_same_common_format(work_item):
    jira_client, linear_client = Mock(), Mock()
    jira = JiraTaskReporter(jira_client)
    linear = LinearTaskReporter(linear_client)

    jira.failed(work_item, "test", "TEST_FAILED", "details", run_id=42)
    linear.failed(work_item, "test", "TEST_FAILED", "details", run_id=42)
    assert jira_client.comment_on_issue.call_args.args[1] == linear_client.create_comment.call_args.args[1]

    jira.bug_stage(work_item, "RUNNING", "investigation", "details")
    linear.bug_stage(work_item, "RUNNING", "investigation", "details")
    assert jira_client.comment_on_issue.call_args.args[1] == linear_client.create_comment.call_args.args[1]

    jira.investigation(work_item, "FIX", "details")
    linear.investigation(work_item, "FIX", "details")
    assert jira_client.comment_on_issue.call_args.args[1] == linear_client.create_comment.call_args.args[1]

    jira.needs_evidence(work_item, ("logs", "steps"))
    linear.needs_evidence(work_item, ("logs", "steps"))
    assert jira_client.comment_on_issue.call_args.args[1] == linear_client.create_comment.call_args.args[1]

    jira.completed(work_item, "All checks passed", "abc123")
    linear.completed(work_item, "All checks passed", "abc123")
    assert jira_client.comment_on_issue.call_args.args[1] == linear_client.create_comment.call_args.args[1]

    investigation = {"hypothesis": "Null value", "missing_evidence": ["request"]}
    jira.bug_completed(work_item, investigation, "Guard input", "abc123")
    linear.bug_completed(work_item, investigation, "Guard input", "abc123")
    assert jira_client.comment_on_issue.call_args.args[1] == linear_client.create_comment.call_args.args[1]


def test_delivery_idempotence_stays_in_each_tracker_client(work_item):
    jira_client, linear_client = Mock(), Mock()
    JiraTaskReporter(jira_client, delivery_key="delivery-1").completed(
        work_item, "done", "abc123"
    )
    LinearTaskReporter(linear_client, delivery_key="delivery-1").completed(
        work_item, "done", "abc123"
    )

    jira_client.ensure_comment.assert_called_once()
    linear_client.ensure_comment.assert_called_once()
    assert jira_client.ensure_comment.call_args.args[2] == "delivery-1"
    assert linear_client.ensure_comment.call_args.args[2] == "delivery-1"
