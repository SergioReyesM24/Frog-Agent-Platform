"""Recover review containers started before a control-plane restart."""

from __future__ import annotations

import asyncio
import logging
from threading import Event

from app.reviews.remote import RemoteReviewRunner
from app.storage.persistence import RunStore

LOGGER = logging.getLogger(__name__)


class ReviewRuntimeRecoveryWorker:
    """Replay the startup snapshot; later pollers consume the stored result."""

    def __init__(self, store: RunStore, runner: RemoteReviewRunner, *, shutdown_event: Event) -> None:
        self._store = store
        self._runner = runner
        self._stop = shutdown_event
        self._pending = store.recoverable_review_runtimes()
        self._draining = Event()
        self.running = False

    async def run(self) -> None:
        self.running = True
        try:
            await asyncio.gather(*(self._recover(row) for row in self._pending))
            while not self._stop.is_set() and not self._draining.is_set():
                await asyncio.sleep(0.5)
        finally:
            self.running = False

    async def _recover(self, row: dict) -> None:
        while not self._stop.is_set():
            try:
                await asyncio.to_thread(self._runner.recover, row)
                return
            except Exception:
                LOGGER.exception(
                    "Could not recover PR review runtime %s", row["execution_id"]
                )
                for _ in range(10):
                    if self._stop.is_set():
                        return
                    await asyncio.sleep(0.5)

    def drain(self) -> None:
        self._draining.set()

    def stop(self) -> None:
        self._stop.set()
