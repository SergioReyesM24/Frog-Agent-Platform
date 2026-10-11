"""Poll Linear issues carrying the configured ready label."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

from app.integrations.trackers.linear.client import LinearClient
from app.storage.persistence import RunStore

LOGGER = logging.getLogger(__name__)


class LinearPoller:
    def __init__(
        self,
        interval: int,
        client: LinearClient,
        team_id: str,
        label: str,
        project_id: str | None,
        store: RunStore,
        process,
        on_stop=None,
    ) -> None:
        self.interval = interval
        self.client = client
        self.team_id = team_id
        self.label = label
        self.project_id = project_id
        self.store = store
        self.process = process
        self.on_stop = on_stop
        self.connection_id = client.connection_id
        self.running = False
        self.last_poll: str | None = None
        self.last_ready_issues: list[str] = []
        self.current_issue: str | None = None
        self._stop = asyncio.Event()

    async def run(self) -> None:
        self.running = True
        try:
            while not self._stop.is_set():
                self.last_poll = datetime.now(timezone.utc).isoformat()
                try:
                    issues = await asyncio.to_thread(
                        self.client.ready_issue_ids,
                        self.team_id,
                        self.label,
                        self.project_id,
                    )
                    self.last_ready_issues = issues
                    processed = {
                        row["external_id"]
                        for row in self.store.list_poll_cursors(
                            "linear_issue", connection_id=self.connection_id
                        )
                    }
                    for issue_id in issues:
                        if self._stop.is_set():
                            break
                        if issue_id in processed:
                            continue
                        self.current_issue = issue_id
                        try:
                            await self.process(issue_id)
                        except Exception:
                            LOGGER.exception("Could not process Linear issue %s", issue_id)
                        finally:
                            self.store.set_poll_cursor(
                                "linear_issue",
                                issue_id,
                                True,
                                "attempted",
                                connection_id=self.connection_id,
                            )
                            self.current_issue = None
                except Exception:
                    LOGGER.exception("Linear issue polling failed")
                if not self._stop.is_set():
                    try:
                        await asyncio.wait_for(self._stop.wait(), timeout=self.interval)
                    except TimeoutError:
                        pass
        finally:
            self.running = False
            self.client.close()

    def stop(self) -> None:
        self._stop.set()
        if self.on_stop is not None:
            self.on_stop()


def validate_poll_config(settings: Any) -> tuple[str, str, str | None, int]:
    if not isinstance(settings, dict):
        raise TypeError("linear must be an object")
    team_id = settings.get("team_id")
    label = settings.get("ready_label", "agent-ready")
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
