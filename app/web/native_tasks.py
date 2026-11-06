"""Authenticated HTTP routes for configured native task clients."""

import asyncio
import json
from collections.abc import Mapping

from fastapi import APIRouter, HTTPException, Request
from pydantic import ValidationError

from app.configuration import managed_configuration
from app.native_tasks import (
    NativeTaskAccessError,
    NativeTaskRequest,
    NativeTaskRequestError,
    NativeTasks,
    NativeTaskUnavailable,
)
from app.storage.persistence import (
    NativeTaskAttemptConflict,
    NativeTaskIdempotencyConflict,
)
from app.web.configuration_admin import COOKIE, require_configuration_admin


def require_native_client(request: Request, service: NativeTasks) -> None:
    authorization = request.headers.get("authorization", "")
    # The web application reuses its authenticated session. External clients
    # still use the native bearer; a bad bearer never falls back to a cookie.
    if not authorization and request.cookies.get(COOKIE):
        path = getattr(request.app.state, "configuration_path", None)
        if path is not None and managed_configuration(path):
            require_configuration_admin(path, request)
            return
    scheme, separator, token = authorization.partition(" ")
    if (
        not separator
        or scheme.casefold() != "bearer"
        or not token
        or any(character.isspace() for character in token)
        or not service.authenticate_token(token)
    ):
        raise HTTPException(
            status_code=401,
            detail="Bearer authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )


def require_native_execution_access(
    request: Request, service: NativeTasks | None, execution: Mapping[str, object]
) -> None:
    """Authenticate one native execution while leaving other sources untouched."""
    if execution.get("source") != "native_api":
        return
    if service is None:
        raise HTTPException(status_code=404, detail="Execution not found")
    require_native_client(request, service)
    if not service.can_access_execution(execution):
        raise HTTPException(status_code=403, detail="Execution access denied")


def _idempotency_key(request: Request) -> str:
    value = request.headers.get("idempotency-key", "").strip()
    if (
        not value
        or len(value) > 128
        or any(ord(character) < 0x20 or ord(character) > 0x7E for character in value)
    ):
        raise HTTPException(status_code=422, detail="Invalid Idempotency-Key")
    return value


def _request_body(payload: object) -> NativeTaskRequest:
    try:
        return NativeTaskRequest.model_validate(payload)
    except ValidationError as error:
        raise HTTPException(status_code=422, detail="Invalid native task request") from error


def _task_has_native_identity(task: Mapping[str, object]) -> bool:
    return task.get("source") == "native_api"


def _task_is_in_scope(task: Mapping[str, object], service: NativeTasks) -> bool:
    repository = task.get("repository")
    return (
        task.get("source") == "native_api"
        and task.get("connection_id") == service.scope
        and isinstance(repository, str)
        and repository in service.repositories
    )


def raise_native_task_error(error: Exception) -> None:
    if isinstance(error, NativeTaskAccessError):
        raise HTTPException(status_code=403, detail="Task access denied") from error
    if isinstance(error, NativeTaskRequestError):
        raise HTTPException(status_code=422, detail=str(error)) from error
    if isinstance(error, NativeTaskAttemptConflict):
        raise HTTPException(status_code=409, detail="Task attempt conflict") from error
    if isinstance(error, NativeTaskIdempotencyConflict):
        raise HTTPException(
            status_code=409, detail="Idempotency key conflicts with another request"
        ) from error
    if isinstance(error, NativeTaskUnavailable):
        raise HTTPException(
            status_code=503,
            detail="No se pudo preparar la tarea. Comprueba el acceso Git y la configuración del runtime antes de reintentar.",
        ) from error
    if isinstance(error, LookupError):
        raise HTTPException(status_code=404, detail="Task not found") from error
    raise error


async def _read_bounded_body(request: Request) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > 128 * 1024:
            raise HTTPException(status_code=413, detail="Request body is too large")
    return bytes(body)


def native_tasks_router(service: NativeTasks) -> APIRouter:
    """Build the opt-in native task API around its concrete control-plane service."""
    router = APIRouter()

    @router.get("/frog/tasks/options", summary="Consultar repositorios y workflows")
    @router.get("/api/tasks/options", include_in_schema=False)
    def admission_options(request: Request):
        require_native_client(request, service)
        return service.admission_options()

    @router.get("/frog/tasks", summary="Listar tareas")
    @router.get("/api/tasks", include_in_schema=False)
    def list_tasks(request: Request):
        require_native_client(request, service)
        return service.list_executions()

    @router.post("/frog/tasks", summary="Crear tarea y primera ejecución", status_code=202, openapi_extra={
        "requestBody": {"required": True, "content": {"application/json": {
            "schema": NativeTaskRequest.model_json_schema()}}}})
    @router.post("/api/tasks", status_code=202, include_in_schema=False)
    async def submit_task(request: Request):
        # Authenticate before decoding or validating client-controlled JSON.
        require_native_client(request, service)
        key = _idempotency_key(request)
        raw_body = await _read_bounded_body(request)
        try:
            payload = json.loads(raw_body)
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as error:
            raise HTTPException(status_code=422, detail="Invalid JSON request body") from error
        body = _request_body(payload)
        try:
            return await asyncio.to_thread(service.submit, body, key)
        except (
            NativeTaskAccessError,
            NativeTaskRequestError,
            NativeTaskIdempotencyConflict,
            NativeTaskUnavailable,
            LookupError,
        ) as error:
            raise_native_task_error(error)

    @router.get("/frog/tasks/{task_id}", summary="Consultar una tarea")
    @router.get("/api/tasks/{task_id}", include_in_schema=False)
    def get_task(task_id: str, request: Request):
        require_native_client(request, service)
        try:
            task = service.get_task(task_id)
        except (
            NativeTaskAccessError,
            NativeTaskRequestError,
            NativeTaskUnavailable,
            LookupError,
        ) as error:
            raise_native_task_error(error)
        if not isinstance(task, Mapping) or not _task_has_native_identity(task):
            raise HTTPException(status_code=404, detail="Task not found")
        if not _task_is_in_scope(task, service):
            raise HTTPException(status_code=403, detail="Task access denied")
        return task

    @router.post("/frog/tasks/{task_id}/executions", summary="Reintentar una tarea", status_code=202)
    @router.post("/api/tasks/{task_id}/executions", status_code=202, include_in_schema=False)
    async def retry_task(task_id: str, request: Request):
        require_native_client(request, service)
        key = _idempotency_key(request)
        raw_body = await _read_bounded_body(request)
        if raw_body.strip():
            try:
                payload = json.loads(raw_body)
            except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as error:
                raise HTTPException(status_code=422, detail="Invalid JSON request body") from error
            if payload != {}:
                raise HTTPException(status_code=422, detail="Retry request body must be empty")
        try:
            return await asyncio.to_thread(service.retry, task_id, key)
        except (
            NativeTaskAccessError,
            NativeTaskRequestError,
            NativeTaskAttemptConflict,
            NativeTaskIdempotencyConflict,
            NativeTaskUnavailable,
            LookupError,
        ) as error:
            raise_native_task_error(error)

    return router
