"""Sequential polling of ready Jira issues."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

LOGGER = logging.getLogger(__name__)


class JiraPoller:
    def __init__(
        self,
        interval: float,
        search: Callable[[], Awaitable[list[str]]],
        process: Callable[[str], Awaitable[None]],
        on_stop: Callable[[], None] | None = None,
    ):
        self.interval = interval
        self.search = search
        self.process = process
        self.on_stop = on_stop
        self.running = False
        self.last_poll: str | None = None
        self.last_ready_issues: list[str] = []
        self.current_issue: str | None = None
        self._stop = asyncio.Event()

    async def run(self) -> None:
        self.running = True
        try:
            while not self._stop.is_set():
                self.last_poll = datetime.now(UTC).isoformat()
                LOGGER.info("Jira poll started")
                try:
                    issues = await self.search()
                    self.last_ready_issues = issues
                    LOGGER.info(
                        "Found %s ready issues: %s",
                        len(issues),
                        ", ".join(issues) or "(none)",
                    )
                    for issue_key in issues:
                        if self._stop.is_set():
                            break
                        self.current_issue = issue_key
                        LOGGER.info("Starting %s", issue_key)
                        try:
                            await self.process(issue_key)
                        except Exception:
                            LOGGER.exception("Error processing %s", issue_key)
                        finally:
                            self.current_issue = None
                except Exception:
                    LOGGER.exception("Jira poll failed")
                if not self._stop.is_set():
                    LOGGER.info("Polling again in %s seconds", self.interval)
                    try:
                        await asyncio.wait_for(self._stop.wait(), timeout=self.interval)
                    except TimeoutError:
                        pass
        finally:
            self.running = False

    def drain(self) -> None:
        self._stop.set()

    def stop(self) -> None:
        self._stop.set()
        if self.on_stop is not None:
            self.on_stop()
