import sqlite3
from unittest.mock import patch

import pytest

from app.domain import WorkItem
from app.integrations.trackers.jira.client import JiraClient
from app.integrations.trackers.jira.task_reporting import JiraTaskReporter
from app.integrations.trackers.linear.client import LinearClient
from app.integrations.trackers.linear.task_reporting import LinearTaskReporter
from app.runtime.agent_runner import (
    AgentExecutionSpec,
    LocalRunnerContext,
    WorkItemInput,
    _workflow_version,
    run_persisted_execution,
)
from app.runtime.events import RunnerEvent
from app.runtime.reporting import delivery_marker
from app.storage.persistence import RunStore
from app.workflows.models import AgentStep, Workflow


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


@pytest.mark.parametrize("source", ["jira", "linear"])
def test_report_retry_after_store_confirmation_failure_does_not_duplicate_comment(
    tmp_path, source
):
    item = WorkItem(
        source=source,
        connection_id="test",
        external_id="TASK-1",
        type="Task",
        state="ready",
        title="Fix",
        description="Details",
        repository="backend",
        base_branch="main",
        branch="agent/TASK-1",
        workspace=tmp_path / "workspace",
        source_metadata={"linear": {"issue_id": "uuid-1"}} if source == "linear" else {},
    )
    workflow = Workflow(
        name="change",
        steps=[AgentStep(id="implement", type="agent", agent="implementer")],
    )
    spec = AgentExecutionSpec(
        schema_version=2,
        execution_id="execution-1",
        attempt=1,
        repository="backend",
        repository_url="https://example.invalid/repo.git",
        base_branch="main",
        base_commit_sha="a" * 40,
        start_commit_sha="a" * 40,
        expected_remote_head_sha=None,
        remote_head_observed=True,
        work_item=WorkItemInput.from_work_item(item),
        workflow_id=workflow.name,
        workflow_version=_workflow_version(workflow),
        workflow=workflow,
        test_command=["python", "-m", "pytest"],
        agent_provider={"implementer": "synthetic"},
    )
    local = LocalRunnerContext(
        config_path=tmp_path / "config.json",
        config_root=tmp_path,
        repository_path=tmp_path / "repo",
        workspace_root=tmp_path / "workspace",
        ticket_env_source=tmp_path / ".env.agent",
        repository_source=spec.repository_url,
        default_branch_prefix="agent",
        credential_source="none",
        command_timeout=30,
    )
    store = RunStore(tmp_path / "host.db")

    external_comments = []
    if source == "jira":
        client = JiraClient("https://jira.test", "test-token")

        def jira_request(path, method="GET", payload=None):
            if method == "POST":
                external_comments.append(payload["body"])
                return {}
            return {"comments": [{"body": body} for body in external_comments], "total": len(external_comments)}

        patcher = patch.object(JiraClient, "_request", side_effect=jira_request)
        reporter = JiraTaskReporter(client)
    else:
        client = LinearClient("test-token", connection_id="test")

        def linear_graphql(query, variables):
            if "mutation AgentCommentCreate" in query:
                body = variables["input"]["body"]
                external_comments.append(body)
                return {"commentCreate": {"success": True, "comment": {"id": "comment-1", "body": body}}}
            return {"issue": {"comments": {
                "nodes": [{"id": "comment-1", "body": body} for body in external_comments],
                "pageInfo": {"hasNextPage": False, "endCursor": None},
            }}}

        patcher = patch.object(LinearClient, "_graphql", side_effect=linear_graphql)
        reporter = LinearTaskReporter(client)

    mark_calls = 0
    mark_published = store.mark_runner_report_published

    def fail_first_confirmation(execution_id, sequence):
        nonlocal mark_calls
        mark_calls += 1
        if mark_calls == 1:
            raise sqlite3.OperationalError("temporary local confirmation failure")
        mark_published(execution_id, sequence)

    event = RunnerEvent(
        execution_id=spec.execution_id,
        sequence=1,
        type="task_report",
        payload={"operation": "completed", "report": "Tests PASS", "commit": "b" * 40},
    ).model_dump(mode="json")

    class ReportingRunner:
        runtime_backend = "docker"
        runtime_id = "container-id"

        def run(self, execution, _local, *, registry, event_handler):
            with pytest.raises(sqlite3.OperationalError, match="confirmation failure"):
                event_handler(event)
            event_handler(event)
            return True

    try:
        with patcher, patch.object(
            store, "mark_runner_report_published", side_effect=fail_first_confirmation
        ):
            assert run_persisted_execution(
                ReportingRunner(), spec, local, store, reporter=reporter
            )

        assert mark_calls == 2
        assert store.runner_report_published(spec.execution_id, 1)
        assert len(external_comments) == 1
        assert "Execution: SUCCESS" in external_comments[0]
        assert delivery_marker(f"{spec.execution_id}:1") in external_comments[0]
    finally:
        store.close()
        if source == "linear":
            client.close()
