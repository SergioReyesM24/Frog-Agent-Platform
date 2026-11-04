"""Authenticated manual entry point for PR-linked evaluations."""

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from app.evaluations.models import EvaluationEnvironment, EvaluationAutomation
from app.configuration import BOOTSTRAP_FIELDS, ConfigurationConflict
from app.product_configuration import ProductConfiguration
from app.evaluations.service import EvaluationRequest
from app.evaluations.deployments import DeploymentNotification
from app.web.configuration_admin import require_configuration_admin


class EvaluationConfiguration(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    repository: str = Field(min_length=1, max_length=200)
    environment: str = Field(pattern=r"^[A-Za-z0-9_-]{1,100}$")
    target: EvaluationEnvironment
    automation: EvaluationAutomation
    credential: str | None = Field(default=None, max_length=16384)


def change_evaluations_router(service):
    router = APIRouter(prefix="/api/change-evaluations")

    def call(request, operation):
        path = getattr(request.app.state, "configuration_path", None)
        if path is None:
            raise HTTPException(503, "La administración de esta instalación no está disponible")
        require_configuration_admin(path, request)
        if service is None:
            raise HTTPException(503, "Configura repositorios para evaluar cambios")
        try:
            return operation()
        except HTTPException:
            raise
        except KeyError as error:
            raise HTTPException(404, str(error)) from error
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        except Exception as error:
            raise HTTPException(502, "No se pudo consultar la PR o guardar la evaluación. Comprueba acceso y permisos.") from error

    @router.get("/configuration")
    def configuration(repository: str, request: Request):
        def read():
            product = ProductConfiguration(request.app.state.configuration_path)
            try:
                snapshot = product.editable_snapshot()
                config = snapshot["configuration"]
                if repository not in config.get("repositories", {}):
                    raise KeyError("Repositorio no encontrado")
                settings = config["repositories"][repository].get("evaluation", {})
                credentials = product.editable_environment()
                return {"revision": snapshot["revision"], "settings": settings,
                    "agents": list(config.get("agents", {})),
                    "credential_configured": {name: bool(credentials.get(value.get("ci", {}).get("token_env")))
                        for name, value in settings.get("environments", {}).items() if value.get("ci")}}
            finally:
                product.close()
        return call(request, read)

    @router.put("/configuration")
    def save_configuration(body: EvaluationConfiguration, request: Request):
        def save():
            revision = request.headers.get("if-match", "")
            if not revision.isdecimal():
                raise HTTPException(428, "Recarga la configuración antes de guardar")
            product = ProductConfiguration(request.app.state.configuration_path)
            try:
                config = {k: v for k, v in product.editable_configuration().items() if k not in BOOTSTRAP_FIELDS}
                if body.repository not in config.get("repositories", {}):
                    raise KeyError("Repositorio no encontrado")
                repository = config["repositories"][body.repository]
                settings = dict(repository.get("evaluation", {}))
                settings["environments"] = {**settings.get("environments", {}),
                    body.environment: body.target.model_dump(exclude_none=True)}
                settings["automation"] = body.automation.model_dump(exclude_none=True)
                repository["evaluation"] = settings
                updates = {}
                if body.credential:
                    if body.target.ci is None:
                        raise ValueError("La credencial solo pertenece al modo CI")
                    updates[body.target.ci.token_env] = body.credential
                product.save(config, updates, expected_revision=int(revision))
                return {"saved": True, "activation_required": True}
            except ConfigurationConflict as error:
                raise HTTPException(409, "La configuración cambió; recarga antes de guardar") from error
            finally:
                product.close()
        return call(request, save)

    @router.post("/deployments", status_code=202)
    def deployment(body: DeploymentNotification, request: Request):
        if service is None:
            raise HTTPException(503, "El servicio de evaluaciones no está disponible")
        authorization = request.headers.get("authorization", "")
        token = authorization[7:] if authorization.startswith("Bearer ") else ""
        try:
            return service.notify_deployment(body, token)
        except PermissionError as error:
            raise HTTPException(401, str(error)) from error
        except ValueError as error:
            raise HTTPException(400, str(error)) from error

    @router.get("/options")
    def options(repository: str, request: Request):
        return call(request, lambda: service.options(repository))

    @router.get("/preview")
    def preview(repository: str, pull_request: int, request: Request):
        if pull_request < 1:
            raise HTTPException(400, "Selecciona un número de PR válido")
        return call(request, lambda: service.preview(repository, pull_request))

    @router.get("")
    def history(repository: str, request: Request):
        return call(request, lambda: service.history(repository))

    @router.post("", status_code=202)
    def launch(body: EvaluationRequest, request: Request):
        return call(request, lambda: service.request(body))

    @router.get("/tasks/{execution_id}")
    def task(execution_id: str, request: Request):
        def present():
            value = service.for_execution(execution_id)
            if value["evaluation"]:
                value["evaluation"] = service.detail(value["evaluation"]["id"])
            return value
        return call(request, present)

    @router.post("/tasks/{execution_id}", status_code=202)
    def evaluate_task(execution_id: str, request: Request, environment: str | None = None):
        return call(request, lambda: service.ensure_for_execution(execution_id, environment))

    @router.get("/{evaluation_id}")
    def detail(evaluation_id: str, request: Request):
        return call(request, lambda: service.detail(evaluation_id))

    @router.get("/{evaluation_id}/screenshots")
    def screenshots(evaluation_id: str, request: Request):
        def read():
            if service.store.get(evaluation_id) is None:
                raise KeyError("Evaluación no encontrada")
            return service.screenshots.list(evaluation_id)
        return call(request, read)

    @router.get("/{evaluation_id}/screenshots/{identifier}")
    def screenshot(evaluation_id: str, identifier: str, request: Request, download: bool = False):
        def read():
            if service.store.get(evaluation_id) is None:
                raise KeyError("Evaluación no encontrada")
            row = service.screenshots.get(evaluation_id, identifier)
            if row is None:
                raise KeyError("Captura no encontrada")
            from datetime import UTC, datetime
            if row["content"] is None or row["expires_at"] <= datetime.now(UTC).isoformat():
                raise HTTPException(410, "La captura ha caducado; se conserva su referencia histórica")
            return Response(row["content"], media_type="image/png", headers={
                "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'; sandbox",
                "Content-Disposition": ("attachment" if download else "inline") + '; filename="captura-' + row["id"] + '.png"',
            })
        return call(request, read)

    return router
