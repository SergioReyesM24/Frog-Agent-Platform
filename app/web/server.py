"""Local API for health, workflow views, and injected run capabilities."""

import asyncio
import re
from collections.abc import Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict

from app.domain import RunIdentity
from app.run_registry import RunRegistry
from app.storage.persistence import RunStore
from app.web.contracts import (
    LifecycleWorker,
    RunAction,
    RunPresenter,
    ServerActionError,
    WorkerStatus,
    WorkspaceActions,
)
from app.web.presentation import frontend_page


class SumRequest(BaseModel):
    """Two integer operands accepted by the sum endpoint."""

    model_config = ConfigDict(extra="forbid", strict=True)

    a: int
    b: int


def _registry_run(snapshot: dict[str, Any]) -> dict[str, Any]:
    run = dict(snapshot)
    gate_failure = (
        snapshot.get("gate_status")
        if snapshot.get("gate_status")
        in {
            "PROTECTED_TEST_MODIFIED",
            "FIX_FAILED",
            "REGRESSION_FAILED",
            "REVIEWER_MODIFIED_FILES",
            "NEEDS_CHANGES",
            "REVIEW_FAILED",
        }
        else None
    )
    run["error"] = (
        "Execution cancelled"
        if snapshot["status"] == "CANCELLED"
        else gate_failure
        if gate_failure is not None
        else "Run failed"
        if snapshot["error"]
        else None
    )
    run["events"] = [
        {
            "timestamp": event["timestamp"],
            "message": "Issue detected"
            if event["message"] == "Issue detected"
            else "Activity recorded",
        }
        for event in snapshot["events"]
    ]
    return run




def _stored_run(
    snapshot: dict[str, Any],
) -> dict[str, Any]:
    source = snapshot["source"]
    external_id = snapshot["external_id"]
    connection_id = snapshot.get("connection_id", "default")
    gate_status = snapshot.get("gate_status")
    gate_failures = {
        "PROTECTED_TEST_MODIFIED",
        "FIX_FAILED",
        "REGRESSION_FAILED",
        "REVIEWER_MODIFIED_FILES",
        "NEEDS_CHANGES",
        "REVIEW_FAILED",
    }
    test_failures = {
        "PROTECTED_TEST_MODIFIED",
        "FIX_FAILED",
        "REGRESSION_FAILED",
    }
    review_gates = {
        "REVIEWER_MODIFIED_FILES",
        "NEEDS_CHANGES",
        "REVIEW_FAILED",
        "REVIEW_APPROVED",
        "COMMIT_SUCCESS",
        "PUSH_SUCCESS",
        "BUG_COMPLETED",
    }
    tests_status = (
        "RED"
        if gate_status == "RED_CONFIRMED"
        else "PASS"
        if gate_status
        in {
            "GREEN_CONFIRMED",
            "FIX_VERIFIED",
            "REVIEW_APPROVED",
            "COMMIT_SUCCESS",
            "PUSH_SUCCESS",
            "BUG_COMPLETED",
        }
        or gate_status in review_gates
        else "FAILED"
        if gate_status in test_failures
        else None
    )
    run = {
        "issue_key": external_id,
        "source": source,
        "connection_id": connection_id,
        "external_id": external_id,
        "workflow_run_id": snapshot["id"],
        "workflow_name": snapshot["workflow_name"],
        "workflow_family": snapshot.get("workflow_family"),
        "parent_run_id": snapshot.get("parent_run_id"),
        "group_id": snapshot.get("group_id"),
        "execution_kind": snapshot.get("execution_kind"),
        "workflow_status": snapshot["status"],
        "gate_status": gate_status,
        "current_step": snapshot["current_step"],
        "status": gate_status or snapshot["status"],
        "phase": gate_status
        or (
            snapshot["current_step"]
            if snapshot["status"] == "RUNNING" and snapshot["current_step"]
            else snapshot["status"]
        ),
        "repository": snapshot["repository"],
        "base_branch": snapshot["base_branch"],
        "branch": snapshot["branch"],
        "workspace": snapshot["workspace"],
        "changed_files": [],
        "started_at": snapshot["started_at"],
        "finished_at": snapshot["finished_at"],
        "tests_status": tests_status,
        "commit_sha": None,
        "push_status": None,
        "error_detail": None,
        "error": gate_status if gate_status in gate_failures else None,
    }
    execution = snapshot.get("execution")
    if isinstance(execution, dict):
        run.update(_execution_details(execution))
    if "steps" in snapshot:
        backends = {
            agent["step_run_id"]: agent["backend"]
            for agent in snapshot.get("agent_runs", [])
        }
        roles = {
            agent["step_run_id"]: agent["role"]
            for agent in snapshot.get("agent_runs", [])
        }
        run["steps"] = [
            {
                "id": step["step_id"],
                "type": step["step_type"],
                "role": roles.get(step["id"]),
                "status": step["status"],
                "started_at": step["started_at"],
                "finished_at": step["finished_at"],
                "duration": (
                    (
                        datetime.fromisoformat(step["finished_at"])
                        - datetime.fromisoformat(step["started_at"])
                    ).total_seconds()
                    if step["finished_at"]
                    else None
                ),
                "backend": backends.get(step["id"]),
                "exit_code": step["exit_code"],
            }
            for step in snapshot["steps"]
        ]
        for step in reversed(run["steps"]):
            if step["id"] == "tests":
                run["tests_status"] = step["status"]
                break
        messages = {
            "workflow_started": "Workflow started",
            "step_started": "Step started",
            "step_finished": "Step finished",
            "workflow_finished": "Workflow finished",
            "tests_started": "Tests started",
            "tests_completed": "Tests completed",
            "tests_failed": "Tests failed",
            "changes_reviewed": "Changes reviewed",
            "review_published": "Review comment published",
            "commit_created": "Commit created",
            "push_completed": "Push completed",
            "push_failed": "Push failed",
            "lifecycle_failed": "Lifecycle failed",
            "investigation_completed": "Investigation completed",
            "regression_test_protected": "RED confirmed",
            "regression_test_protections_reset": "Regression-test protections reset",
            "bug_review_completed": "Bug review completed",
        }
        run["events"] = []
        for event in snapshot.get("events", []):
            kind = event["type"]
            payload = event["payload"]
            if (
                kind not in messages
                or not isinstance(payload, dict)
                or (
                    payload.get("run_id") not in (None, snapshot["id"])
                )
                or event["created_at"] < snapshot["started_at"]
            ):
                continue
            message = messages[kind]
            run["events"].append({"timestamp": event["created_at"], "message": message})
            if kind == "changes_reviewed":
                files = payload.get("files")
                if isinstance(files, list) and all(
                    isinstance(path, str) for path in files
                ):
                    run["changed_files"] = files
            elif kind == "commit_created":
                sha = payload.get("commit_sha", payload.get("sha"))
                if isinstance(sha, str) and re.fullmatch(r"[0-9a-fA-F]{7,64}", sha):
                    run["commit_sha"] = sha
            elif kind in {"push_completed", "push_failed"}:
                run["push_status"] = "SUCCESS" if kind == "push_completed" else "FAILED"
                detail = payload.get("detail")
                if kind == "push_failed" and isinstance(detail, str):
                    run["error_detail"] = detail[:4000]
            elif (
                kind == "regression_test_protected"
                and payload.get("verification") == "RED"
            ):
                run["status"] = "RED_CONFIRMED"
                run["phase"] = "RED_CONFIRMED"
                run["tests_status"] = "RED"
            if kind in {"push_failed", "lifecycle_failed"}:
                run["status"] = "FAILED"
                run["phase"] = "FAILED"
                code = payload.get("code")
                run["error"] = (
                    code
                    if isinstance(code, str) and re.fullmatch(r"[A-Z_]{1,40}", code)
                    else "LIFECYCLE_FAILED"
                )
            elif kind in {"tests_started", "tests_completed", "tests_failed"}:
                status = payload.get("status")
                run["tests_status"] = (
                    status
                    if isinstance(status, str)
                    and status in {"RUNNING", "SUCCESS", "FAILED"}
                    else "RUNNING"
                    if kind == "tests_started"
                    else "FAILED"
                    if kind == "tests_failed"
                    else "SUCCESS"
                )
    return run


def _execution_details(execution: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "execution_id": execution["execution_id"],
        "execution_status": execution["status"],
        "pull_request": execution.get("pull_request"),
        **{key: execution.get(key) for key in (
            "validation_status", "publication_status", "runtime_backend", "runtime_id",
            "base_commit_sha",
        )},
    }


def create_app(
    registry: RunRegistry | None = None,
    store: RunStore | None = None,
    *,
    workers: Sequence[LifecycleWorker] = (),
    presenters: Mapping[tuple[str, str], RunPresenter] | None = None,
    workspace_actions: Mapping[tuple[str, str], WorkspaceActions] | None = None,
    run_actions: Mapping[str, RunAction] | None = None,
    status_providers: Mapping[str, WorkerStatus] | None = None,
    routers: Sequence[APIRouter] = (),
    default_scope: tuple[str, str] = ("default", "default"),
    setup_path: Path | None = None,
    setup_mode: bool = False,
    repository_actions=None,
    repository_catalog: Sequence[Mapping[str, Any]] | None = None,
    conversations=None,
) -> FastAPI:
    """Compose the provider-neutral local API around explicit capabilities."""
    workers = tuple(workers) + (
        (repository_actions,) if repository_actions is not None else ()
    )
    if conversations is not None:
        workers += (conversations,)
    presenters = dict(presenters or {})
    workspace_actions = dict(workspace_actions or {})
    run_actions = dict(run_actions or {})
    status_providers = dict(status_providers or {})

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        for operations in workspace_actions.values():
            await operations.cleanup_expired()
        tasks = [asyncio.create_task(worker.run()) for worker in workers]
        cleanup_task = (
            asyncio.create_task(cleanup_workspaces()) if workspace_actions else None
        )
        try:
            yield
        finally:
            for worker in workers:
                worker.stop()
            await asyncio.gather(*tasks)
            if cleanup_task is not None:
                cleanup_task.cancel()
                await asyncio.gather(cleanup_task, return_exceptions=True)

    async def cleanup_workspaces() -> None:
        while True:
            await asyncio.sleep(3600)
            for operations in workspace_actions.values():
                await operations.cleanup_expired()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    if store is not None:
        from app.web.runtime import runtime_router

        app.include_router(runtime_router(store))
    if conversations is not None:
        from app.web.conversations import conversation_router

        app.include_router(conversation_router(conversations))
    from app.web.repository_actions import repository_actions_router

    app.include_router(
        repository_actions_router(
            repository_actions,
            repository_catalog=list(repository_catalog or ()),
            setup_available=setup_path is not None,
        )
    )
    app.mount(
        "/ui-assets",
        StaticFiles(directory=Path(__file__).with_name("ui")),
        name="platform-assets",
    )
    frontend_assets = Path(__file__).with_name("static") / "assets"
    if frontend_assets.is_dir():
        app.mount("/assets", StaticFiles(directory=frontend_assets), name="frontend-assets")
    if setup_path is not None:
        from app.web.setup import create_setup_router

        app.include_router(create_setup_router(setup_path, repository_actions))
    for router in routers:
        app.include_router(router)

    def apply_presenter(run: dict[str, Any]) -> dict[str, Any]:
        source = str(run["source"])
        connection_id = str(run.get("connection_id", "default"))
        presenter = presenters.get((source, connection_id))
        presented = {**run, **dict(presenter.present(run))} if presenter else run
        if (
            store is not None
            and not presented.get("execution_id")
            and presented.get("status") in {"QUEUED", "RUNNING"}
        ):
            external_id = presented.get("external_id", presented.get("issue_key"))
            if isinstance(external_id, str) and external_id:
                execution = store.find_latest_task_execution(
                    source, external_id, connection_id=connection_id
                )
                if execution is not None and execution.get("status") in {"QUEUED", "RUNNING"}:
                    presented.update(_execution_details(execution))
        if store is not None and presented.get("execution_id"):
            execution = store.get_task_execution(presented["execution_id"])
            if execution is not None:
                presented.update(_execution_details(execution))
        if repository_actions is not None:
            presented.update(repository_actions.present_run(presented))
        identity = identity_for(
            str(presented.get("external_id", presented.get("issue_key", ""))),
            str(source),
            str(connection_id),
        )
        presented["available_actions"] = [
            name
            for name, action in run_actions.items()
            if action.available(identity, presented)
        ]
        if (
            registry is not None
            and presented.get("status") == "RUNNING"
            and not presented.get("cancellation_requested")
            and any(
                step.get("type") == "agent" and step.get("status") == "RUNNING"
                for step in presented.get("steps", [])
            )
        ):
            presented["available_actions"].append("cancel")
        return presented

    def present_stored_run(snapshot: dict[str, Any]) -> dict[str, Any]:
        run = _stored_run(snapshot)
        presenter = presenters.get(
            (str(run["source"]), str(run.get("connection_id", "default")))
        )
        provider_projection = getattr(presenter, "present_stored_run", None)
        if callable(provider_projection):
            run.update(provider_projection(snapshot, run))
        return apply_presenter(run)

    def identity_for(external_id: str, source: str, connection_id: str) -> RunIdentity:
        try:
            return RunIdentity(source, connection_id, external_id)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error

    @app.get("/", response_class=HTMLResponse)
    def dashboard(request: Request) -> HTMLResponse:
        if (
            setup_path is not None
            and (setup_mode or not setup_path.exists())
            and "issue" not in request.query_params
        ):
            return frontend_page(setup_available=True, section="setup")
        return run_monitor()

    @app.get("/runs", response_class=HTMLResponse)
    def run_monitor() -> HTMLResponse:
        return frontend_page(setup_available=setup_path is not None, section="runs")

    @app.get("/api/health")
    @app.get("/health")
    def health() -> dict[str, str]:
        return {
            "status": "ok"
            if workers and all(worker.running for worker in workers)
            else "stopped"
        }

    @app.post("/api/sum")
    def sum_integers(body: SumRequest) -> dict[str, int]:
        return {"result": body.a + body.b}

    @app.get("/api/runs")
    def list_runs() -> dict[str, list[dict[str, Any]]]:
        runs = (
            registry.list_runs()
            if registry is not None
            else {"current": [], "recent": []}
        )
        runs = {
            group: [apply_presenter(_registry_run(run)) for run in snapshots]
            for group, snapshots in runs.items()
        }
        if store is None:
            return runs

        known_ids = {
            run.get("workflow_run_id") for run in runs["current"] + runs["recent"]
        }
        stored_workflows = []
        for row in store.list_runs(20):
            snapshot = store.get_run(row["id"])
            if snapshot is not None:
                stored_workflows.append(present_stored_run(snapshot))

        grouped: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        for run in stored_workflows:
            group_id = run.get("execution_id") or run.get("group_id")
            if isinstance(group_id, str) and group_id:
                key = (
                    run["source"],
                    run.get("connection_id", "default"),
                    group_id,
                )
                grouped.setdefault(key, []).append(run)

        active_runs = runs["current"] + runs["recent"]
        attached: set[int] = set()
        grouped_cards: list[dict[str, Any]] = []
        for parent in active_runs:
            group_id = parent.get("execution_id") or parent.get("group_id")
            if not isinstance(group_id, str) or not group_id:
                continue
            key = (
                parent["source"],
                parent.get("connection_id", "default"),
                group_id,
            )
            history = grouped.get(key, [])
            parent_run_id = parent.get("workflow_run_id")
            if not history and parent_run_id is not None:
                history = [
                    item for item in stored_workflows
                    if item.get("source") == key[0]
                    and item.get("connection_id", "default") == key[1]
                    and item.get("parent_run_id") == parent_run_id
                ]
            if not history:
                continue
            history.sort(key=lambda item: item["started_at"])
            parent["workflow_history"] = [
                _workflow_summary(item) for item in history
            ]
            if parent.get("display_name"):
                parent["workflow_name"] = parent["display_name"]
            attached.update(item["workflow_run_id"] for item in history)

        for key, history in grouped.items():
            if any(item["workflow_run_id"] in known_ids for item in history):
                continue
            history.sort(key=lambda item: item["started_at"])
            latest = history[-1]
            first = history[0]
            grouped_cards.append(
                {
                    **latest,
                    "workflow_name": latest.get("display_name", latest["workflow_name"]),
                    "workflow_history": [_workflow_summary(item) for item in history],
                    "status": "HISTORIAL",
                    "phase": "HISTORIAL",
                    "started_at": first["started_at"],
                    "finished_at": latest["finished_at"],
                }
            )
            attached.update(item["workflow_run_id"] for item in history)

        historical = [
            item for item in stored_workflows
            if item["workflow_run_id"] not in known_ids
            and item["workflow_run_id"] not in attached
        ]
        recent = runs["recent"] + historical + grouped_cards
        runs["recent"] = sorted(
            recent,
            key=lambda item: item.get("finished_at") or item["started_at"],
            reverse=True,
        )[:20]
        return runs

    def get_run(
        external_id: str,
        source: str = default_scope[0],
        connection_id: str = default_scope[1],
        run_id: int | None = None,
    ) -> dict[str, Any]:
        identity = identity_for(external_id, source, connection_id)
        operations = workspace_actions.get((source, connection_id))

        def decorate(run: dict[str, Any]) -> dict[str, Any]:
            if operations is not None:
                run["workspace_retention"] = operations.snapshot(external_id)
            return apply_presenter(run)

        if run_id is not None:
            if store is not None:
                stored = store.get_run(run_id)
                if (
                    stored is not None
                    and stored["source"] == source
                    and stored.get("connection_id", "default") == connection_id
                    and stored["external_id"] == external_id
                ):
                    return decorate(present_stored_run(stored))
            if registry is not None:
                snapshots = registry.list_runs()
                found = next(
                    (
                        item for group in snapshots.values() for item in group
                        if item.get("workflow_run_id") == run_id
                        and item.get("external_id", item.get("issue_key")) == external_id
                        and item.get("source") == source
                        and item.get("connection_id", "default") == connection_id
                    ),
                    None,
                )
                if found is not None:
                    return decorate(_registry_run(found))
            raise HTTPException(status_code=404, detail="Run not found")

        run = registry.get(identity) if registry is not None else None
        if run is not None:
            return decorate(_registry_run(run))
        if store is not None:
            stored = store.find_latest_run(
                source, external_id, connection_id=connection_id
            )
            if stored is not None:
                return decorate(present_stored_run(stored))
        raise HTTPException(status_code=404, detail="Run not found")

    @app.get("/api/executions/{execution_id}")
    def get_execution(execution_id: str) -> dict[str, Any]:
        if store is None:
            raise HTTPException(status_code=404, detail="Execution not found")
        history = store.get_task_execution_history(execution_id)
        if history is None:
            raise HTTPException(status_code=404, detail="Execution not found")
        execution = history["execution"]
        workflows = [present_stored_run(workflow) for workflow in history["workflows"]]
        latest = workflows[-1] if workflows else {}
        identity = RunIdentity(
            execution["source"], execution["connection_id"], execution["work_item_id"]
        )
        operations = workspace_actions.get((identity.source, identity.connection_id))
        if operations is not None and execution["runtime_backend"] == "local":
            latest["workspace_retention"] = operations.snapshot(identity.external_id)
        active = registry.get(identity) if registry is not None else None
        can_cancel = (
            execution["status"] in {"QUEUED", "RUNNING"}
            and active is not None
            and any(
                step.get("type") == "agent" and step.get("status") == "RUNNING"
                for step in active.get("steps", [])
            )
        )
        return {
            **latest,
            **_execution_details(execution),
            "agent_session_id": store.conversation_for_execution(execution_id),
            "execution_id": execution_id,
            "status": execution["status"],
            "workflow_status": latest.get("workflow_status"),
            "started_at": execution.get("started_at") or latest.get("started_at"),
            "finished_at": execution.get("finished_at") or latest.get("finished_at"),
            "workflows": workflows,
            "available_actions": ["cancel"] if can_cancel else [],
        }

    @app.get("/api/executions/{execution_id}/logs")
    def get_execution_logs(execution_id: str) -> dict[str, Any]:
        if store is None:
            raise HTTPException(status_code=404, detail="Execution not found")
        steps = store.get_task_execution_logs(execution_id)
        if steps is None:
            raise HTTPException(status_code=404, detail="Execution not found")
        return {"execution_id": execution_id, "steps": steps}

    @app.post("/api/executions/{execution_id}/cancel")
    def cancel_execution(execution_id: str) -> dict[str, str]:
        if store is None or registry is None:
            raise HTTPException(status_code=404, detail="Execution not found")
        execution = store.get_task_execution(execution_id)
        if execution is None:
            raise HTTPException(status_code=404, detail="Execution not found")
        identity = RunIdentity(
            execution["source"], execution["connection_id"], execution["work_item_id"]
        )
        if not registry.request_cancel(identity):
            raise HTTPException(status_code=409, detail="No agent process is running")
        return {"status": "CANCELLING"}

    @app.get("/api/workspaces")
    def list_retained_workspaces(
        source: str | None = None, connection_id: str | None = None
    ) -> list[dict[str, Any]]:
        selected = [
            operations for (item_source, item_connection), operations in workspace_actions.items()
            if (source is None or source == item_source)
            and (connection_id is None or connection_id == item_connection)
        ]
        return [
            snapshot
            for operations in selected
            for snapshot in operations.list_snapshots()
        ]

    def retention_for(source: str, connection_id: str) -> WorkspaceActions:
        operations = workspace_actions.get((source, connection_id))
        if operations is None:
            raise HTTPException(status_code=404, detail="Retained workspace not found")
        return operations

    def apply_workspace_action(
        callback: Callable[[], None], status: str
    ) -> dict[str, str]:
        try:
            callback()
            return {"status": status}
        except ServerActionError as error:
            raise HTTPException(status_code=error.status_code, detail=error.detail) from error

    @app.post("/api/workspaces/{external_id}/pin")
    def pin_workspace(
        external_id: str, source: str = default_scope[0],
        connection_id: str = default_scope[1],
    ) -> dict[str, str]:
        operations = retention_for(source, connection_id)
        return apply_workspace_action(
            lambda: operations.set_pinned(external_id, True), "PINNED"
        )

    @app.post("/api/workspaces/{external_id}/unpin")
    def unpin_workspace(
        external_id: str, source: str = default_scope[0],
        connection_id: str = default_scope[1],
    ) -> dict[str, str]:
        operations = retention_for(source, connection_id)
        return apply_workspace_action(
            lambda: operations.set_pinned(external_id, False), "UNPINNED"
        )

    @app.post("/api/workspaces/{external_id}/delete")
    def delete_workspace(
        external_id: str, source: str = default_scope[0],
        connection_id: str = default_scope[1], discard_changes: bool = False,
    ) -> dict[str, str]:
        operations = retention_for(source, connection_id)
        return apply_workspace_action(
            lambda: operations.delete_now(external_id, discard_changes=discard_changes),
            "DELETED",
        )

    @app.post("/api/workspaces/{external_id}/sessions/{backend}/open")
    def open_workspace_session(
        external_id: str, backend: str, source: str = default_scope[0],
        connection_id: str = default_scope[1],
    ) -> dict[str, str]:
        operations = retention_for(source, connection_id)
        return apply_workspace_action(
            lambda: operations.open_session(external_id, backend), "OPENED"
        )

    @app.post("/api/runs/{external_id:path}/actions/{action_name}")
    async def execute_run_action(
        external_id: str, action_name: str, request: Request,
        source: str = default_scope[0], connection_id: str = default_scope[1],
        run_id: int | None = None,
    ) -> dict[str, Any]:
        action = run_actions.get(action_name)
        if action is None:
            raise HTTPException(status_code=404, detail="Run action not found")
        identity = identity_for(external_id, source, connection_id)
        run = get_run(external_id, source, connection_id, run_id)
        if not action.available(identity, run):
            raise HTTPException(status_code=404, detail="Run action not available")
        try:
            payload = await request.json()
            if not isinstance(payload, Mapping):
                payload = {}
            return dict(action.execute(identity, run, payload))
        except ServerActionError as error:
            raise HTTPException(status_code=error.status_code, detail=error.detail) from error

    @app.post("/api/runs/{external_id:path}/cancel")
    def cancel_run(
        external_id: str, source: str = default_scope[0],
        connection_id: str = default_scope[1],
    ) -> dict[str, str]:
        identity = identity_for(external_id, source, connection_id)
        if registry is None or not registry.request_cancel(identity):
            raise HTTPException(
                status_code=409,
                detail="No agent process is running for this work item",
            )
        return {"status": "CANCELLING"}

    @app.get("/api/runs/{external_id:path}/logs")
    def get_run_logs(
        external_id: str, source: str = default_scope[0],
        connection_id: str = default_scope[1], run_id: int | None = None,
    ) -> dict[str, Any]:
        if store is None:
            raise HTTPException(status_code=404, detail="Run not found")
        run = (
            store.get_run(run_id)
            if run_id is not None
            else store.find_latest_run(source, external_id, connection_id=connection_id)
        )
        if (
            run is None or run["source"] != source
            or run.get("connection_id", "default") != connection_id
            or run["external_id"] != external_id
        ):
            raise HTTPException(status_code=404, detail="Run not found")
        return {"workflow_run_id": run["id"], "steps": store.get_run_logs(run["id"])}

    # Keep the path-capturing detail route after its more specific run routes.
    app.add_api_route("/api/runs/{external_id:path}", get_run, methods=["GET"])

    @app.get("/status")
    def status() -> dict[str, Any]:
        result: dict[str, Any] = {"poller_running": any(w.running for w in workers)}
        for provider in status_providers.values():
            result.update(provider.snapshot())
        return result

    return app


def _workflow_summary(run: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "workflow_run_id": run["workflow_run_id"],
        "workflow_name": run["workflow_name"],
        "status": run["status"],
        "started_at": run["started_at"],
        "finished_at": run["finished_at"],
        "steps": run.get("steps", []),
    }
