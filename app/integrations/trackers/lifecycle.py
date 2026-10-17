"""Provider-neutral coordination for tracker issue lifecycles."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import Enum
from typing import Generic, Protocol, TypeVar

from app.runtime.task_runtime import ObservationPaused

from app.domain import RunIdentity

LOGGER = logging.getLogger(__name__)

DEFAULT_READY_LABEL = "agent-ready"
PROCESSING_LABEL = "agent-processing"
DONE_LABEL = "agent-done"
FAILED_LABEL = "agent-failed"
CANCELLED_LABEL = "agent-cancelled"


class TrackerState(str, Enum):
    READY = "ready"
    PROCESSING = "processing"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"
    NEEDS_EVIDENCE = "needs_evidence"
    RED_CONFIRMED = "red_confirmed"


_TERMINAL_STATES = frozenset(
    {
        TrackerState.DONE,
        TrackerState.FAILED,
        TrackerState.CANCELLED,
        TrackerState.NEEDS_EVIDENCE,
        TrackerState.RED_CONFIRMED,
    }
)


class TrackerLifecycle(Protocol):
    """Change state only when the provider item still has the expected state."""

    async def transition(
        self,
        item: RunIdentity,
        expected: TrackerState,
        replacement: TrackerState,
    ) -> bool: ...


ResultT = TypeVar("ResultT")


@dataclass(frozen=True)
class LifecycleExecution(Generic[ResultT]):
    claimed: bool
    result: ResultT | None = None
    state: TrackerState | None = None
    finalized: bool = False


class TrackerLifecycleService:
    """Claim, execute, and finalize work through a tracker lifecycle adapter."""

    def __init__(self, tracker: TrackerLifecycle) -> None:
        self._tracker = tracker

    async def run(
        self,
        item: RunIdentity,
        operation: Callable[[], Awaitable[ResultT]],
        *,
        outcome_for_result: Callable[[ResultT], TrackerState | None] | None = None,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> LifecycleExecution[ResultT]:
        """Claim READY before running and publish one terminal state afterward.

        A literal ``False`` signals failure; ``None`` remains a successful result
        for tracker callbacks that do not return a value.
        """
        if not await self.execution_started(item):
            return LifecycleExecution(claimed=False)

        try:
            result = await operation()
        except ObservationPaused:
            raise
        except asyncio.CancelledError:
            await self._finish(item, TrackerState.CANCELLED)
            raise
        except Exception:
            failure_state = (
                TrackerState.CANCELLED
                if is_cancelled is not None and is_cancelled()
                else TrackerState.FAILED
            )
            await self._finish(item, failure_state)
            raise

        try:
            state = TrackerState.CANCELLED if is_cancelled and is_cancelled() else None
            if state is None and outcome_for_result is not None:
                state = outcome_for_result(result)
            if state is None:
                state = TrackerState.FAILED if result is False else TrackerState.DONE
            self._validate_terminal_state(state)
        except Exception:
            await self._finish(item, TrackerState.FAILED)
            raise

        finalized = await self._finish(item, state)
        return LifecycleExecution(claimed=True, result=result, state=state, finalized=finalized)

    async def execution_started(self, item: RunIdentity) -> bool:
        claimed = await self._tracker.transition(
            item, TrackerState.READY, TrackerState.PROCESSING
        )
        if claimed:
            LOGGER.info(
                "Tracker item %s moved to lifecycle state %s",
                item.external_id,
                TrackerState.PROCESSING.value,
            )
        return claimed

    async def execution_finished(
        self, item: RunIdentity, state: TrackerState
    ) -> bool:
        self._validate_terminal_state(state)
        return await self._tracker.transition(item, TrackerState.PROCESSING, state)

    async def _finish(self, item: RunIdentity, state: TrackerState) -> bool:
        try:
            changed = await self.execution_finished(item, state)
        except Exception:
            LOGGER.exception(
                "Could not set tracker item %s to lifecycle state %s",
                item.external_id,
                state.value,
            )
            return False
        if not changed:
            LOGGER.warning(
                "Tracker item %s no longer has lifecycle state %s; not changing it",
                item.external_id,
                TrackerState.PROCESSING.value,
            )
        else:
            LOGGER.info(
                "Tracker item %s moved to lifecycle state %s",
                item.external_id,
                state.value,
            )
        return changed

    @staticmethod
    def _validate_terminal_state(state: TrackerState) -> None:
        if state not in _TERMINAL_STATES:
            raise ValueError(f"{state!r} is not a terminal tracker state")
