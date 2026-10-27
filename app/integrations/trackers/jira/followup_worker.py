"""Run durably queued bug follow-ups one at a time."""

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from app.storage.persistence import RunStore

LOGGER = logging.getLogger(__name__)


class BugFollowUpWorker:
    def __init__(
        self,
        store: RunStore,
        process: Callable[[dict[str, Any]], bool],
        *,
        source: str = "jira",
        connection_id: str = "default",
        can_process: Callable[[dict[str, Any]], bool] | None = None,
        interval_seconds: float = 1,
    ) -> None:
        if not isinstance(source, str) or not source.strip():
            raise ValueError("source must be nonempty")
        if not isinstance(connection_id, str) or not connection_id.strip():
            raise ValueError("connection_id must be nonempty")
        self._store = store
        self._process = process
        self._source = source
        self._connection_id = connection_id
        self._can_process = can_process or (lambda _job: True)
        self._interval_seconds = interval_seconds
        self._stop = asyncio.Event()
        self.running = False

    async def run(self) -> None:
        self.running = True
        try:
            while not self._stop.is_set():
                try:
                    job = await asyncio.to_thread(
                        self._store.claim_bug_followup,
                        self._connection_id,
                        source=self._source,
                    )
                except Exception:
                    LOGGER.exception("Could not claim a queued bug follow-up")
                    job = None
                if job is None:
                    try:
                        await asyncio.wait_for(
                            self._stop.wait(), timeout=self._interval_seconds
                        )
                    except TimeoutError:
                        pass
                    continue
                if not await self._wait_until_ready(job):
                    await asyncio.to_thread(self._store.defer_bug_followup, job["id"])
                    break
                await self._run_job(job)
        finally:
            self.running = False

    async def _run_job(self, job: dict[str, Any]) -> None:
        followup_id = job["id"]
        issue_key = job["issue_key"]
        try:
            success = await asyncio.to_thread(self._process, job)
            latest = await asyncio.to_thread(
                self._store.find_latest_run,
                self._source,
                issue_key,
                connection_id=self._connection_id,
            )
            run_id = (
                latest["id"]
                if latest is not None and latest["id"] != job["parent_run_id"]
                else None
            )
            await asyncio.to_thread(
                self._store.finish_bug_followup,
                followup_id,
                run_id=run_id,
                success=success,
                error=None if success else "Follow-up workflow did not complete",
            )
        except Exception as error:
            LOGGER.exception("Bug follow-up %s failed", followup_id)
            latest = await asyncio.to_thread(
                self._store.find_latest_run,
                self._source,
                issue_key,
                connection_id=self._connection_id,
            )
            run_id = (
                latest["id"]
                if latest is not None and latest["id"] != job["parent_run_id"]
                else None
            )
            await asyncio.to_thread(
                self._store.finish_bug_followup,
                followup_id,
                run_id=run_id,
                success=False,
                error=f"{type(error).__name__}: {error}",
            )

    async def _wait_until_ready(self, job: dict[str, Any]) -> bool:
        while not self._stop.is_set():
            try:
                if await asyncio.to_thread(self._can_process, job):
                    return True
            except Exception:
                LOGGER.exception(
                    "Could not check workspace readiness for bug follow-up %s",
                    job["id"],
                )
            try:
                await asyncio.wait_for(
                    self._stop.wait(), timeout=self._interval_seconds
                )
            except TimeoutError:
                pass
        return False

    def drain(self) -> None:
        self._stop.set()

    def stop(self) -> None:
        self._stop.set()
