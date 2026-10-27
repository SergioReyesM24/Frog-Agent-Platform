"""Poll Linear issues carrying the configured ready label."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from app.domain import RunIdentity
from app.integrations.trackers.lifecycle import (
    DEFAULT_READY_LABEL,
    TrackerLifecycleService,
)
from app.integrations.trackers.linear.client import LinearClient
from app.integrations.trackers.linear.lifecycle import (
    LinearIssueLabels,
    LinearTrackerLifecycle,
)
from app.runtime.task_runtime import ObservationPaused
from app.storage.persistence import RunStore

LOGGER = logging.getLogger(__name__)
ProcessIssue = Callable[[str], Awaitable[bool | None]]


class LinearPoller:
    def __init__(
        self,
        interval: int,
        client: LinearClient,
        team_id: str,
        labels: LinearIssueLabels,
        project_id: str | None,
        store: RunStore,
        process: ProcessIssue,
        on_stop: Callable[[], None] | None = None,
    ) -> None:
        self.interval = interval
        self.client = client
        self.team_id = team_id
        self.labels = labels
        self.project_id = project_id
        self.store = store
        self.process = process
        self.on_stop = on_stop
        self.connection_id = client.connection_id
        self.lifecycle = TrackerLifecycleService(
            LinearTrackerLifecycle(client, team_id, labels)
        )
        self.running = False
        self.last_poll: str | None = None
        self.last_ready_issues: list[str] = []
        self.current_issue: str | None = None
        self._stop = asyncio.Event()
        self._draining = False
        self._cancelled = asyncio.Event()

    async def run(self) -> None:
        self.running = True
        try:
            while not self._stop.is_set():
                self.last_poll = datetime.now(UTC).isoformat()
                try:
                    await self._poll_once()
                except Exception:
                    LOGGER.exception("Linear issue polling failed")
                if not self._stop.is_set():
                    try:
                        await asyncio.wait_for(self._stop.wait(), timeout=self.interval)
                    except TimeoutError:
                        pass
        finally:
            self.running = False
            if not self._draining:
                self.client.close()

    async def _poll_once(self) -> None:
        issues = await asyncio.to_thread(
            self.client.ready_issue_ids,
            self.team_id,
            self.labels.ready,
            self.project_id,
        )
        self.last_ready_issues = issues
        for issue_id in issues:
            if self._stop.is_set():
                break
            self.current_issue = issue_id
            try:
                async def process_issue(issue_id: str = issue_id) -> bool | None:
                    try:
                        return await self.process(issue_id)
                    except ObservationPaused:
                        raise
                    except Exception:
                        LOGGER.exception("Could not process Linear issue %s", issue_id)
                        return False

                execution = await self.lifecycle.run(
                    RunIdentity("linear", self.connection_id, issue_id),
                    process_issue,
                    is_cancelled=self._cancelled.is_set,
                )
            except Exception:
                LOGGER.exception("Could not claim Linear issue %s", issue_id)
            else:
                if execution.claimed:
                    if execution.finalized:
                        self.store.mark_tracker_finalized(RunIdentity("linear", self.connection_id, issue_id))
                    # The ready label is the retry signal; the cursor records
                    # that this issue was attempted but never suppresses it.
                    self.store.set_poll_cursor(
                        "linear_issue",
                        issue_id,
                        True,
                        "attempted",
                        connection_id=self.connection_id,
                    )
            finally:
                self.current_issue = None

    def drain(self) -> None:
        self._draining = True
        self._stop.set()

    def stop(self) -> None:
        if self._draining and not self.running:
            self.client.close()
        self._draining = False
        self._cancelled.set()
        self._stop.set()
        if self.on_stop is not None:
            self.on_stop()


def validate_poll_config(settings: Any) -> tuple[str, str, str | None, int]:
    if not isinstance(settings, dict):
        raise TypeError("linear must be an object")
    team_id = settings.get("team_id")
    label = settings.get("ready_label", DEFAULT_READY_LABEL)
    project_id = settings.get("project_id")
    interval = settings.get("poll_interval_seconds", 30)
    if not isinstance(team_id, str) or not team_id.strip():
        raise ValueError("linear.team_id must be a nonempty team ID")
    if not isinstance(label, str) or not label.strip():
        raise ValueError("linear.ready_label must be a nonempty label")
    if project_id is not None and (
        not isinstance(project_id, str) or not project_id.strip()
    ):
        raise ValueError("linear.project_id must be a nonempty ID when configured")
    if isinstance(interval, bool) or not isinstance(interval, int) or interval < 5:
        raise ValueError("linear.poll_interval_seconds must be at least 5")
    return team_id, label, project_id, interval
