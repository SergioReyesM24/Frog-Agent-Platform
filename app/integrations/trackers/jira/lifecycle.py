"""Jira's mapping from semantic lifecycle states to issue labels."""

from app.domain import RunIdentity
from app.integrations.trackers.jira.client import (
    NEEDS_EVIDENCE_LABEL,
    RED_CONFIRMED_LABEL,
    JiraClient,
)
from app.integrations.trackers.lifecycle import (
    CANCELLED_LABEL,
    DEFAULT_READY_LABEL,
    DONE_LABEL,
    FAILED_LABEL,
    PROCESSING_LABEL,
    TrackerState,
)


_STATE_LABELS = {
    TrackerState.READY: DEFAULT_READY_LABEL,
    TrackerState.PROCESSING: PROCESSING_LABEL,
    TrackerState.DONE: DONE_LABEL,
    TrackerState.FAILED: FAILED_LABEL,
    TrackerState.CANCELLED: CANCELLED_LABEL,
    TrackerState.NEEDS_EVIDENCE: NEEDS_EVIDENCE_LABEL,
    TrackerState.RED_CONFIRMED: RED_CONFIRMED_LABEL,
}


class JiraTrackerLifecycle:
    def __init__(
        self, client: JiraClient, ready_label: str = DEFAULT_READY_LABEL
    ) -> None:
        self.client = client
        self.ready_label = ready_label

    async def transition(
        self,
        item: RunIdentity,
        expected: TrackerState,
        replacement: TrackerState,
    ) -> bool:
        self._validate_item(item)
        expected_label = self._label(expected)
        replacement_label = self._label(replacement)
        if expected is TrackerState.READY:
            expected_label = self.ready_label
        if replacement is TrackerState.READY:
            replacement_label = self.ready_label
        return await self.client.change_issue_label_async(
            item.external_id, expected_label, replacement_label
        )

    def _validate_item(self, item: RunIdentity) -> None:
        if item.source != "jira" or item.connection_id != self.client.connection_id:
            raise ValueError("Jira lifecycle received an item from another connection")

    @staticmethod
    def _label(state: TrackerState) -> str:
        try:
            return _STATE_LABELS[state]
        except KeyError as error:
            raise ValueError(f"Jira does not support lifecycle state {state!r}") from error
