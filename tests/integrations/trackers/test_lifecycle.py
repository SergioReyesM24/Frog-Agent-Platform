import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from app.domain import RunIdentity
from app.integrations.trackers.jira.lifecycle import JiraTrackerLifecycle
from app.integrations.trackers.lifecycle import (
    TrackerLifecycleService,
    TrackerState,
)
from app.integrations.trackers.linear.lifecycle import (
    LinearIssueLabels,
    LinearTrackerLifecycle,
)

ITEM = RunIdentity("linear", "workspace-1", "issue-1")


class RecordingTracker:
    def __init__(self, *, claim: bool = True) -> None:
        self.claim = claim
        self.transitions = []

    async def transition(self, item, expected, replacement):
        self.transitions.append((item, expected, replacement))
        return self.claim if expected is TrackerState.READY else True


def test_lifecycle_service_claims_runs_and_completes_once():
    tracker = RecordingTracker()
    service = TrackerLifecycleService(tracker)

    async def operation():
        return True

    execution = asyncio.run(service.run(ITEM, operation))

    assert execution.claimed is True
    assert execution.result is True
    assert execution.state is TrackerState.DONE
    assert [row[1:] for row in tracker.transitions] == [
        (TrackerState.READY, TrackerState.PROCESSING),
        (TrackerState.PROCESSING, TrackerState.DONE),
    ]


def test_lifecycle_service_does_not_run_unclaimed_work():
    tracker = RecordingTracker(claim=False)
    service = TrackerLifecycleService(tracker)
    calls = []

    async def operation():
        calls.append("ran")
        return True

    execution = asyncio.run(service.run(ITEM, operation))

    assert execution.claimed is False
    assert execution.state is None
    assert calls == []
    assert len(tracker.transitions) == 1


def test_lifecycle_service_marks_false_results_failed():
    tracker = RecordingTracker()
    service = TrackerLifecycleService(tracker)

    async def operation():
        return False

    execution = asyncio.run(service.run(ITEM, operation))

    assert execution.state is TrackerState.FAILED
    assert tracker.transitions[-1][2] is TrackerState.FAILED


def test_lifecycle_service_marks_exceptions_failed_and_reraises():
    tracker = RecordingTracker()
    service = TrackerLifecycleService(tracker)

    async def operation():
        raise RuntimeError("workflow failed")

    with pytest.raises(RuntimeError, match="workflow failed"):
        asyncio.run(service.run(ITEM, operation))

    assert tracker.transitions[-1][2] is TrackerState.FAILED


def test_lifecycle_service_uses_semantic_terminal_outcomes():
    tracker = RecordingTracker()
    service = TrackerLifecycleService(tracker)

    async def operation():
        return "needs evidence"

    execution = asyncio.run(
        service.run(
            ITEM,
            operation,
            outcome_for_result=lambda _: TrackerState.NEEDS_EVIDENCE,
        )
    )

    assert execution.state is TrackerState.NEEDS_EVIDENCE
    assert tracker.transitions[-1][2] is TrackerState.NEEDS_EVIDENCE


def test_lifecycle_service_marks_stopped_work_cancelled():
    tracker = RecordingTracker()
    service = TrackerLifecycleService(tracker)

    async def operation():
        return True

    execution = asyncio.run(
        service.run(ITEM, operation, is_cancelled=lambda: True)
    )

    assert execution.state is TrackerState.CANCELLED
    assert tracker.transitions[-1][2] is TrackerState.CANCELLED


@pytest.mark.parametrize(
    ("source", "adapter_factory", "transition_method"),
    [
        (
            "jira",
            lambda client: JiraTrackerLifecycle(client),
            "change_issue_label_async",
        ),
        (
            "linear",
            lambda client: LinearTrackerLifecycle(
                client, "team-1", LinearIssueLabels()
            ),
            "change_issue_label",
        ),
    ],
)
def test_tracker_lifecycle_rejects_same_external_id_from_another_connection(
    source, adapter_factory, transition_method
):
    client = Mock(connection_id="workspace-1")
    setattr(client, transition_method, AsyncMock() if source == "jira" else Mock())
    lifecycle = adapter_factory(client)
    item = RunIdentity(source, "workspace-2", "same-issue-id")

    with pytest.raises(ValueError, match="another connection"):
        asyncio.run(
            lifecycle.transition(item, TrackerState.READY, TrackerState.PROCESSING)
        )

    getattr(client, transition_method).assert_not_called()
