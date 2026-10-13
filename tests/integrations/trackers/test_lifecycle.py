import asyncio

import pytest

from app.domain import RunIdentity
from app.integrations.trackers.lifecycle import (
    TrackerLifecycleService,
    TrackerState,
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
