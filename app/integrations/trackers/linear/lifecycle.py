"""Linear's lifecycle labels and translation to Linear issue updates."""

import asyncio
from dataclasses import dataclass
from typing import Any

from app.domain import RunIdentity
from app.integrations.trackers.lifecycle import (
    CANCELLED_LABEL,
    DEFAULT_READY_LABEL,
    DONE_LABEL,
    FAILED_LABEL,
    PROCESSING_LABEL,
    TrackerState,
)
from app.integrations.trackers.linear.client import LinearClient


@dataclass(frozen=True)
class LinearIssueLabels:
    ready: str = DEFAULT_READY_LABEL
    processing: str = PROCESSING_LABEL
    done: str = DONE_LABEL
    failed: str = FAILED_LABEL
    cancelled: str = CANCELLED_LABEL

    @classmethod
    def from_settings(cls, settings: Any) -> "LinearIssueLabels":
        if not isinstance(settings, dict):
            raise TypeError("linear must be an object")
        labels = cls(
            ready=settings.get("ready_label", cls.ready),
            processing=settings.get("processing_label", cls.processing),
            done=settings.get("done_label", cls.done),
            failed=settings.get("failed_label", cls.failed),
            cancelled=settings.get("cancelled_label", cls.cancelled),
        )
        values = (
            labels.ready,
            labels.processing,
            labels.done,
            labels.failed,
            labels.cancelled,
        )
        if any(not isinstance(label, str) or not label.strip() for label in values):
            raise ValueError("Linear lifecycle labels must be nonempty strings")
        if len(set(values)) != len(values):
            raise ValueError("Linear lifecycle labels must be distinct")
        return labels


class LinearTrackerLifecycle:
    def __init__(
        self,
        client: LinearClient,
        team_id: str,
        labels: LinearIssueLabels,
    ) -> None:
        self.client = client
        self.team_id = team_id
        self.labels = labels

    async def transition(
        self,
        item: RunIdentity,
        expected: TrackerState,
        replacement: TrackerState,
    ) -> bool:
        self._validate_item(item)
        return await asyncio.to_thread(
            self.client.change_issue_label,
            item.external_id,
            self.team_id,
            self._label(expected),
            self._label(replacement),
        )

    def _validate_item(self, item: RunIdentity) -> None:
        if item.source != "linear" or item.connection_id != self.client.connection_id:
            raise ValueError(
                "Linear lifecycle received an item from another connection"
            )

    def _label(self, state: TrackerState) -> str:
        try:
            return {
                TrackerState.READY: self.labels.ready,
                TrackerState.PROCESSING: self.labels.processing,
                TrackerState.DONE: self.labels.done,
                TrackerState.FAILED: self.labels.failed,
                TrackerState.CANCELLED: self.labels.cancelled,
            }[state]
        except KeyError as error:
            raise ValueError(f"Linear does not support lifecycle state {state!r}") from error
