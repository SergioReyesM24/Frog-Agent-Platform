"""Activate SQL product revisions while retaining the HTTP listener."""

import asyncio
import logging
import subprocess
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Request
from sqlalchemy.exc import SQLAlchemyError
from starlette.responses import JSONResponse

from app.product_configuration import ProductConfiguration
from app.web.configuration_admin import require_configuration_admin
from app.web.server import create_app

LOGGER = logging.getLogger(__name__)
_ACTIVATION_ERRORS = (
    OSError,
    RuntimeError,
    ValueError,
    TypeError,
    KeyError,
    SQLAlchemyError,
    subprocess.SubprocessError,
)


class ConfigurationApplication:
    """One control-plane composition at a time, after its work has drained."""

    def __init__(self, initial: FastAPI):
        self.current = initial
        self.path = initial.state.configuration_path
        self.build = initial.state.build_configuration
        self._context: AbstractAsyncContextManager[Any] | None = None
        self._change: asyncio.Task | None = None
        self._writers = 0
        self._writers_idle = asyncio.Event()
        self._writers_idle.set()
        self._requests: dict[FastAPI, int] = {}
        self._idle: dict[FastAPI, asyncio.Event] = {}
        self._instance = uuid4().hex
        self._status: dict[str, Any] = {
            "state": "active",
            "revision": None,
            "message": "Configuración activa.",
        }
        self.application = FastAPI(
            lifespan=self.lifespan, docs_url=None, redoc_url=None, openapi_url=None
        )
        self.application.mount("/", self)
        self._attach(initial)

    def _attach(self, application: FastAPI):
        application.state.configuration_retiring = False
        application.state.configuration_instance = self._instance
        application.state.activation_status = self.status
        application.state.request_configuration_apply = self.request_apply

    def status(self):
        return {**self._status, "instance": self._instance}

    def request_apply(self, revision: int):
        if self._change is not None and not self._change.done():
            return
        self._status = {
            "state": "waiting",
            "revision": revision,
            "message": "Esperando a que terminen las tareas actuales. La web sigue disponible.",
        }
        self._change = asyncio.create_task(self._apply(revision))

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        writes = scope.get("method", "GET") not in {"GET", "HEAD", "OPTIONS"}
        # Existing workers must still deliver checkpoints/comments and users must
        # still be able to cancel work or authenticate while admission is paused.
        delivery = (
            path.startswith("/runtime/") or path == "/api/resume-mcp/jira-comment"
        )
        control = path in {"/api/setup/apply", "/api/admin/login", "/api/admin/logout"}
        cancellation = path.startswith("/api/executions/") and path.endswith("/cancel")
        admission = writes and not (delivery or control or cancellation)
        if admission and self._status["state"] in {"waiting", "applying"}:
            if path.startswith("/api/setup/"):
                require_configuration_admin(self.path, Request(scope, receive=receive))
            response = JSONResponse(
                {
                    "detail": "Configuración pendiente de activación; reintenta cuando termine."
                },
                status_code=409 if path.startswith("/api/setup/") else 503,
                headers={"Retry-After": "2"},
            )
            await response(scope, receive, send)
            return
        if admission:
            self._writers += 1
            self._writers_idle.clear()
        application = self.current
        self._requests[application] = self._requests.get(application, 0) + 1
        idle = self._idle.setdefault(application, asyncio.Event())
        idle.clear()
        try:
            await application(scope, receive, send)
        finally:
            self._requests[application] -= 1
            if not self._requests[application]:
                idle.set()
            if admission:
                self._writers -= 1
                if not self._writers:
                    self._writers_idle.set()

    async def _start(self, application: FastAPI):
        context = application.router.lifespan_context(application)
        try:
            await context.__aenter__()
        except BaseException:
            close = getattr(application.state, "close_configuration_resources", None)
            if close is not None:
                close()
            raise
        retired = self.current, self._context
        self._context = context
        self.current = application
        self._attach(application)
        if retired[1] is not None:
            retired[0].state.configuration_retiring = True
        return retired

    async def _release(self, retired):
        application, context = retired
        if context is None:
            return
        idle = self._idle.get(application)
        if idle is not None:
            await idle.wait()
        try:
            await context.__aexit__(None, None, None)
        except _ACTIVATION_ERRORS as error:
            # Retiring an old composition cannot roll back a ready replacement.
            LOGGER.error(
                "Retired configuration cleanup failed error_type=%s",
                type(error).__name__,
            )
        self._requests.pop(application, None)
        self._idle.pop(application, None)

    async def _retire(self):
        context, self._context = self._context, None
        if context is not None:
            await self._release((self.current, context))

    async def _apply(self, revision: int):
        try:
            await self._writers_idle.wait()
            await self.current.state.drain_configuration()
            self._status = {
                **self._status,
                "state": "applying",
                "message": "Activando la configuración guardada.",
            }
            product = ProductConfiguration(self.path)
            try:
                with product.activation(revision):
                    application = await asyncio.to_thread(self.build)
                    retired = await self._start(application)
            finally:
                product.close()
            await self._release(retired)
            self._instance = uuid4().hex
            self.current.state.configuration_instance = self._instance
            self._status = {
                "state": "active",
                "revision": revision,
                "message": "Configuración aplicada.",
            }
        except _ACTIVATION_ERRORS as error:
            LOGGER.error(
                "Configuration activation failed error_type=%s", type(error).__name__
            )
            # Rebuild restored workers, or retain administration if the SQL
            # recovery could not be confirmed. Never reuse drained instances.
            try:
                if isinstance(error, SQLAlchemyError):
                    # SQL rollback could not be confirmed. Do not start workers
                    # against an uncertain active revision; retain administration.
                    retired = await self._start(
                        create_app(setup_path=self.path, setup_mode=True)
                    )
                else:
                    retired = await self._start(await asyncio.to_thread(self.build))
            except _ACTIVATION_ERRORS as recovery_error:
                LOGGER.error(
                    "Configuration recovery failed error_type=%s",
                    type(recovery_error).__name__,
                )
                retired = await self._start(
                    create_app(setup_path=self.path, setup_mode=True)
                )
            await self._release(retired)
            self._status = {
                "state": "failed",
                "revision": revision,
                "message": "Error de base de datos durante la activación. Revisa la BD y la revisión activa antes de reintentar; no se ha reanudado trabajo."
                if isinstance(error, SQLAlchemyError)
                else "No se pudo activar la revisión. Se conserva el borrador; revisa la configuración antes de reintentar.",
            }

    @asynccontextmanager
    async def lifespan(self, _application):
        await self._start(self.current)
        try:
            yield
        finally:
            if self._change is not None and not self._change.done():
                if self._status["state"] == "waiting":
                    self._change.cancel()
                await asyncio.gather(self._change, return_exceptions=True)
            await self._retire()
