"""Thread-safe, in-memory snapshots of current and recent work-item runs."""

from collections import deque
from copy import deepcopy
from datetime import UTC, datetime
from threading import Event, Lock
from typing import Any

from app.domain import RunIdentity


class RunRegistry:
    """Keep active runs and the 20 most recently finished runs, newest first.

    Mutations return None. Reads return independent JSON-serializable snapshots;
    get() returns None for an unknown issue key and favors an active run.
    """

    _FIELDS = frozenset(
        {
            "execution_id",
            "repository",
            "base_branch",
            "base_commit_sha",
            "start_commit_sha",
            "expected_remote_head_sha",
            "branch",
            "workspace",
            "current_agent",
            "changed_files",
            "tests_status",
            "gate_status",
            "commit_sha",
            "push_status",
            "workflow_family",
            "parent_run_id",
            "group_id",
            "execution_kind",
        }
    )

    def __init__(self) -> None:
        self._lock = Lock()
        self._current: dict[RunIdentity, dict[str, Any]] = {}
        self._cancel_events: dict[RunIdentity, Event] = {}
        self._recent: deque[dict[str, Any]] = deque(maxlen=20)

    def start(
        self,
        issue_key: str | RunIdentity,
        *,
        source: str = "default",
        connection_id: str = "default",
        workflow_family: str | None = None,
        parent_run_id: int | None = None,
        group_id: str | None = None,
        execution_kind: str | None = None,
    ) -> None:
        """Start a RUNNING/QUEUED run and record its detection event."""
        identity = _identity(issue_key, source, connection_id)
        with self._lock:
            if identity in self._current:
                raise ValueError(f"Run already active: {identity.external_id}")
            timestamp = datetime.now(UTC).isoformat()
            run = {
                "source": identity.source,
                "connection_id": identity.connection_id,
                "external_id": identity.external_id,
                "issue_key": identity.external_id,
                "repository": None,
                "base_branch": None,
                "branch": None,
                "workspace": None,
                "status": "RUNNING",
                "phase": "QUEUED",
                "current_agent": None,
                "started_at": timestamp,
                "finished_at": None,
                "changed_files": [],
                "tests_status": None,
                "gate_status": None,
                "commit_sha": None,
                "push_status": None,
                "error": None,
                "cancellation_requested": False,
                "workflow_family": workflow_family,
                "parent_run_id": parent_run_id,
                "group_id": group_id,
                "execution_kind": execution_kind,
                "events": [{"timestamp": timestamp, "message": "Issue detected"}],
            }
            self._current[identity] = run
            self._cancel_events[identity] = Event()

    def update(
        self,
        issue_key: str | RunIdentity,
        phase: str,
        *,
        source: str = "default",
        connection_id: str = "default",
        **fields: Any,
    ) -> None:
        """Change the phase and any run detail fields on an active run."""
        if not isinstance(phase, str) or not phase:
            raise ValueError("phase must be a nonempty string")
        identity = _identity(issue_key, source, connection_id)
        unknown = fields.keys() - self._FIELDS
        if unknown:
            raise ValueError(f"Unknown run fields: {', '.join(sorted(unknown))}")
        for name, value in fields.items():
            if name == "changed_files":
                if not isinstance(value, list) or any(
                    not isinstance(path, str) for path in value
                ):
                    raise TypeError("changed_files must be a list of strings")
            elif name == "parent_run_id":
                if value is not None and (
                    isinstance(value, bool) or not isinstance(value, int)
                ):
                    raise TypeError("parent_run_id must be an integer or None")
            elif value is not None and not isinstance(value, str):
                raise TypeError(f"{name} must be a string or None")
        with self._lock:
            run = self._current[identity]
            run["phase"] = phase
            run.update(deepcopy(fields))

    def event(
        self,
        issue_key: str | RunIdentity,
        message: str,
        *,
        source: str = "default",
        connection_id: str = "default",
    ) -> None:
        """Append a UTC-timestamped message to an active run."""
        if not isinstance(message, str):
            raise TypeError("message must be a string")
        identity = _identity(issue_key, source, connection_id)
        with self._lock:
            self._current[identity]["events"].append(
                {
                    "timestamp": datetime.now(UTC).isoformat(),
                    "message": message,
                }
            )

    def finish(
        self,
        issue_key: str | RunIdentity,
        status: str,
        error: str | None = None,
        *,
        source: str = "default",
        connection_id: str = "default",
    ) -> None:
        """Finish an active run and retain its snapshot."""
        if status not in {
            "SUCCESS",
            "FAILED",
            "CANCELLED",
            "INTERRUPTED",
            "NEEDS_EVIDENCE",
            "RED_CONFIRMED",
            "PROTECTED_TEST_MODIFIED",
            "FIX_FAILED",
            "GREEN_CONFIRMED",
            "REGRESSION_FAILED",
            "FIX_VERIFIED",
            "REVIEWER_MODIFIED_FILES",
            "NEEDS_CHANGES",
            "REVIEW_FAILED",
            "REVIEW_APPROVED",
            "COMMIT_SUCCESS",
            "PUSH_SUCCESS",
            "BUG_COMPLETED",
        }:
            raise ValueError("Invalid run status")
        if error is not None and not isinstance(error, str):
            raise TypeError("error must be a string or None")
        with self._lock:
            identity = _identity(issue_key, source, connection_id)
            key = identity
            run = self._current.pop(key)
            self._cancel_events.pop(key, None)
            run["status"] = status
            run["phase"] = status
            run["error"] = error
            run["finished_at"] = datetime.now(UTC).isoformat()
            self._recent.appendleft(run)

    def cancellation_event(
        self,
        issue_key: str | RunIdentity,
        *,
        source: str = "default",
        connection_id: str = "default",
    ) -> Event | None:
        with self._lock:
            return self._cancel_events.get(_identity(issue_key, source, connection_id))

    def request_cancel(
        self,
        issue_key: str | RunIdentity,
        *,
        source: str = "default",
        connection_id: str = "default",
    ) -> bool:
        with self._lock:
            key = _identity(issue_key, source, connection_id)
            run = self._current.get(key)
            cancel_event = self._cancel_events.get(key)
            if run is None or cancel_event is None:
                return False
            if cancel_event.is_set():
                return True
            running_agent = any(
                step["type"] == "agent" and step["status"] == "RUNNING"
                for step in run.get("steps", [])
            )
            if run["status"] != "RUNNING" or not running_agent:
                return False
            self._mark_cancellation(run, cancel_event)
            return True

    def request_execution_cancel(self, identity: RunIdentity, execution_id: str) -> bool:
        """Cancel the observed attempt in any phase without targeting a newer attempt."""
        with self._lock:
            run = self._current.get(identity)
            cancel_event = self._cancel_events.get(identity)
            if (
                run is None or cancel_event is None or run["status"] != "RUNNING"
                or run.get("execution_id") != execution_id
            ):
                return False
            if not cancel_event.is_set():
                self._mark_cancellation(run, cancel_event)
            return True

    @staticmethod
    def _mark_cancellation(run: dict[str, Any], cancel_event: Event) -> None:
        cancel_event.set()
        run["cancellation_requested"] = True
        run["phase"] = "CANCELLING"
        run["events"].append({
            "timestamp": datetime.now(UTC).isoformat(),
            "message": "Cancellation requested",
        })

    def workflow_event(
        self,
        issue_key: str | RunIdentity,
        change: dict[str, Any],
        *,
        source: str = "default",
        connection_id: str = "default",
    ) -> None:
        """Apply one WorkflowEngine observer event without retaining captured text."""
        kind = change.get("kind")
        if kind not in {
            "workflow_started",
            "step_started",
            "agent_finished",
            "agent_activity",
            "step_finished",
            "workflow_finished",
        }:
            raise ValueError("Unknown workflow event")
        identity = _identity(issue_key, source, connection_id)
        with self._lock:
            run = self._current[identity]
            if kind == "workflow_started":
                if (
                    change.get("source", identity.source) != identity.source
                    or change.get("external_id", identity.external_id)
                    != identity.external_id
                    or change.get("connection_id", identity.connection_id)
                    != identity.connection_id
                ):
                    raise ValueError("Workflow event belongs to another work item")
                run.update(
                    source=identity.source,
                    connection_id=identity.connection_id,
                    external_id=identity.external_id,
                    issue_key=identity.external_id,
                    workflow_run_id=change["run_id"],
                    workflow_name=change["workflow"],
                    workflow_status=change["status"],
                    current_step=None,
                    steps=[],
                    **{
                        field: change[field]
                        for field in (
                            "workflow_family",
                            "parent_run_id",
                            "group_id",
                            "execution_kind",
                        )
                        if field in change
                    },
                )
                return
            if change["run_id"] != run.get("workflow_run_id"):
                raise ValueError("Workflow event belongs to another run")
            if kind in {"agent_finished", "agent_activity"}:
                return
            if kind == "step_started":
                run["current_step"] = change["step_id"]
                run["steps"].append(
                    {
                        "id": change["step_id"],
                        "type": change["type"],
                        "role": change.get("role"),
                        "status": change["status"],
                        "started_at": change.get("started_at", change["timestamp"]),
                        "finished_at": None,
                        "duration": None,
                        "backend": change.get("backend"),
                        "exit_code": None,
                    }
                )
            elif kind == "step_finished":
                step = next(
                    (
                        step
                        for step in reversed(run["steps"])
                        if step["id"] == change["step_id"]
                        and step["status"] == "RUNNING"
                    ),
                    None,
                )
                if step is None:
                    raise ValueError("No running step for workflow event")
                step.update(
                    status=change["status"],
                    finished_at=change.get("finished_at", change["timestamp"]),
                    duration=change.get("duration_seconds"),
                    exit_code=change.get("exit_code"),
                )
            else:
                run["workflow_status"] = change["status"]

    def list_runs(self) -> dict[str, list[dict[str, Any]]]:
        """Return current and recent run snapshots, each newest first."""
        with self._lock:
            return {
                "current": deepcopy(list(reversed(self._current.values()))),
                "recent": deepcopy(list(self._recent)),
            }

    def get(
        self,
        issue_key: str | RunIdentity,
        *,
        source: str = "default",
        connection_id: str = "default",
    ) -> dict[str, Any] | None:
        """Return the active or latest recent run for an issue, if retained."""
        with self._lock:
            identity = _identity(issue_key, source, connection_id)
            run = self._current.get(identity)
            if run is None:
                run = next(
                    (
                        recent
                        for recent in self._recent
                        if recent["external_id"] == identity.external_id
                        and recent.get("source") == identity.source
                        and recent.get("connection_id") == identity.connection_id
                    ),
                    None,
                )
            return deepcopy(run)


def _identity(value: str | RunIdentity, source: str, connection_id: str) -> RunIdentity:
    if isinstance(value, RunIdentity):
        return value
    return RunIdentity(source, connection_id, value)
