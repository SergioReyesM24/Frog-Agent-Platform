import asyncio
import json

import httpx

from app.integrations.trackers.linear.client import LinearClient
from app.integrations.trackers.linear.poller import (
    LinearIssueLabels,
    LinearPoller,
)
from app.storage.persistence import RunStore


def test_linear_ready_issue_query_uses_team_project_and_label_filters():
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "data": {
                    "issues": {
                        "nodes": [{"id": "issue-1"}],
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                    }
                }
            },
        )

    client = LinearClient(
        "test-token",
        connection_id="workspace-1",
        transport=httpx.MockTransport(handle),
    )
    try:
        assert client.ready_issue_ids("team-1", "agent-ready", "project-1") == [
            "issue-1"
        ]
    finally:
        client.close()

    payload = json.loads(requests[0].content)
    assert payload["variables"]["filter"] == {
        "team": {"id": {"eq": "team-1"}},
        "project": {"id": {"eq": "project-1"}},
        "labels": {"name": {"eq": "agent-ready"}},
    }
    assert "IssueFilter!" in payload["query"]


def test_linear_poller_retries_an_attempted_issue_when_ready_label_is_readded(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    issue_labels = {"issue-1": "agent-ready", "issue-2": "agent-ready"}

    class Client:
        connection_id = "workspace-1"

        def ready_issue_ids(self, team_id, label, project_id):
            assert (team_id, label, project_id) == ("team-1", "agent-ready", None)
            return [
                issue_id
                for issue_id, current_label in issue_labels.items()
                if current_label == label
            ]

        def change_issue_label(self, issue_id, team_id, expected, replacement):
            transitions.append((issue_id, expected, replacement))
            if issue_labels[issue_id] != expected:
                return False
            issue_labels[issue_id] = replacement
            return True

        def close(self):
            pass

    calls = []
    transitions = []

    async def process(issue_id):
        calls.append(issue_id)
        return issue_id == "issue-1"

    poller = LinearPoller(
        30,
        Client(),
        "team-1",
        LinearIssueLabels(),
        None,
        store,
        process,
    )
    asyncio.run(poller._poll_once())
    asyncio.run(poller._poll_once())

    assert calls == ["issue-1", "issue-2"]
    assert issue_labels == {"issue-1": "agent-done", "issue-2": "agent-failed"}

    # Re-adding the ready label is an explicit retry, even though this issue
    # already has a durable poll cursor from its failed attempt.
    issue_labels["issue-2"] = "agent-ready"
    asyncio.run(poller._poll_once())

    assert calls == ["issue-1", "issue-2", "issue-2"]
    assert transitions == [
        ("issue-1", "agent-ready", "agent-processing"),
        ("issue-1", "agent-processing", "agent-done"),
        ("issue-2", "agent-ready", "agent-processing"),
        ("issue-2", "agent-processing", "agent-failed"),
        ("issue-2", "agent-ready", "agent-processing"),
        ("issue-2", "agent-processing", "agent-failed"),
    ]


def test_linear_issue_labels_validate_unique_nonempty_values():
    labels = LinearIssueLabels.from_settings(
        {"ready_label": "ready", "done_label": "complete"}
    )

    assert labels.ready == "ready"
    assert labels.done == "complete"
    assert labels.processing == "agent-processing"

    try:
        LinearIssueLabels.from_settings(
            {"ready_label": "same", "done_label": "same"}
        )
    except ValueError as error:
        assert "distinct" in str(error)
    else:
        raise AssertionError("duplicate lifecycle labels should be rejected")


def test_linear_client_replaces_only_the_requested_label():
    requests = []

    def handle(request):
        payload = json.loads(request.content)
        requests.append(payload)
        query = payload["query"]
        if "AgentIssueLabels" in query:
            data = {
                "issue": {
                    "id": "issue-1",
                    "labels": {"nodes": [{"id": "ready-id", "name": "agent-ready"}]},
                }
            }
        elif "AgentFindLabel" in query:
            data = {"issueLabels": {"nodes": []}}
        elif "AgentCreateLabel" in query:
            data = {
                "issueLabelCreate": {
                    "success": True,
                    "issueLabel": {
                        "id": "processing-id",
                        "name": "agent-processing",
                    },
                }
            }
        elif "AgentUpdateIssueLabels" in query:
            data = {"issueUpdate": {"success": True, "issue": {"id": "issue-1"}}}
        else:
            raise AssertionError(f"Unexpected Linear request: {query}")
        return httpx.Response(200, json={"data": data})

    client = LinearClient(
        "test-token",
        connection_id="workspace-1",
        transport=httpx.MockTransport(handle),
    )
    try:
        assert client.change_issue_label(
            "issue-1", "team-1", "agent-ready", "agent-processing"
        )
    finally:
        client.close()

    update = requests[-1]["variables"]
    assert update["id"] == "issue-1"
    assert update["input"] == {
        "addedLabelIds": ["processing-id"],
        "removedLabelIds": ["ready-id"],
    }
    creation = next(
        request for request in requests if "AgentCreateLabel" in request["query"]
    )
    assert creation["variables"]["input"] == {
        "name": "agent-processing",
        "teamId": "team-1",
    }
