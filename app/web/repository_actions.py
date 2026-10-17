"""HTTP boundary for repository actions; execution stays in the domain service."""

from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict

from app.repositories.actions import ActionTemplate, RepositoryActions
from app.web.presentation import platform_page


class LaunchAnalysis(BaseModel):
    model_config = ConfigDict(extra="forbid")
    repository: str
    action: str


class EditTemplate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: str
    repository: str | None = None
    template: ActionTemplate | None = None


def repository_actions_router(
    service: RepositoryActions | None, *, setup_available=True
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

    @router.get("/repositories")
    def page():
        return platform_page(
            Path(__file__).with_name("repositories.html"),
            section="repositories",
            setup_available=setup_available,
        )

    @router.get("/api/repository-actions")
    def options():
        return (
            service.describe()
            if service
            else {"available": False, "repositories": [], "templates": [], "agents": []}
        )

    @router.put("/api/repository-actions/templates")
    def save_template(body: EditTemplate):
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
    def launch(body: LaunchAnalysis):
        return call(
            lambda: require_service().enqueue_analysis(body.repository, body.action)
        )

    @router.post("/api/repository-actions/runs/{job_id}/corrections", status_code=202)
    def corrections(job_id: str):
        return call(lambda: require_service().enqueue_corrections(job_id))

    return router
