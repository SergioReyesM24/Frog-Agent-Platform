"""HTTP boundary for repository actions; execution stays in the domain service."""

from collections.abc import Mapping, Sequence
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from app.repositories.actions import ActionTemplate, AnalysisType, RepositoryActions
from app.repositories.git.workspace import GitError
from app.web.configuration_admin import require_configuration_admin
from app.web.presentation import frontend_page


class LaunchAnalysis(BaseModel):
    model_config = ConfigDict(extra="forbid")
    repository: str
    action: str
    branch: str | None = None


class EditTemplate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: str
    repository: str | None = None
    template: ActionTemplate | None = None


def repository_actions_router(
    service: RepositoryActions | None,
    *,
    repository_catalog: Sequence[Mapping[str, Any]] | None = None,
    setup_available=True,
):
    router = APIRouter()

    def require_service():
        if service is None:
            raise HTTPException(
                503,
                "Configura repositorios y arranca la plataforma para ejecutar acciones",
            )
        return service

    def call(operation):
        try:
            return operation()
        except KeyError as error:
            raise HTTPException(404, str(error)) from error
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        except GitError as error:
            raise HTTPException(502, "No se pudo consultar Git. Comprueba conexión, permisos y rama.") from error

    def require_admin(request):
        path = getattr(request.app.state, "configuration_path", None)
        if path is not None:
            require_configuration_admin(path, request)

    @router.get("/api/repository-actions/branches")
    def branches(repository: str, request: Request):
        require_admin(request)
        return call(lambda: require_service().branches(repository))

    @router.post("/api/repository-actions/types", status_code=201)
    def create_type(body: AnalysisType, request: Request):
        require_admin(request)
        return call(lambda: require_service().save_analysis_type(body.model_dump()))

    @router.put("/api/repository-actions/types/{action}")
    def edit_type(action: str, body: AnalysisType, request: Request):
        require_admin(request)
        return call(lambda: require_service().save_analysis_type(body.model_dump(), action))

    @router.delete("/api/repository-actions/types/{action}", status_code=204)
    def delete_type(action: str, request: Request):
        require_admin(request)
        call(lambda: require_service().delete_analysis_type(action))

    @router.get("/repositories")
    def page():
        return frontend_page(setup_available=setup_available, section="repositories")

    @router.get("/api/repository-actions")
    def options():
        if service:
            return service.describe()
        repositories = repository_catalog or []
        return {
            "available": False,
            "reason": "remote_actions_not_configured" if repositories else "no_repositories_configured",
            "repositories": repositories,
            "templates": [],
            "agents": [],
        }

    @router.put("/api/repository-actions/templates")
    def save_template(body: EditTemplate, request: Request):
        require_admin(request)
        actions = require_service()
        return call(
            lambda: actions.save_template(
                body.action,
                body.template.model_dump() if body.template else None,
                body.repository,
            )
        )

    @router.get("/api/repository-actions/runs")
    def jobs(repository: str | None = None):
        return call(lambda: require_service().jobs(repository))

    @router.get("/api/repository-actions/runs/{job_id}")
    def job(job_id: str):
        return call(lambda: require_service().job(job_id))

    @router.post("/api/repository-actions/runs", status_code=202)
    def launch(body: LaunchAnalysis, request: Request):
        require_admin(request)
        return call(
            lambda: require_service().enqueue_analysis(body.repository, body.action, body.branch)
        )

    @router.post("/api/repository-actions/runs/{job_id}/corrections", status_code=202)
    def corrections(job_id: str, request: Request):
        require_admin(request)
        return call(lambda: require_service().enqueue_corrections(job_id))

    return router
