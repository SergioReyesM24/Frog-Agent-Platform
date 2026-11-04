"""Bundled API documentation: independent of the running product configuration."""

import hashlib
import json
import re
import subprocess
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.openapi.utils import get_openapi

from app.native_tasks import NativeTaskRequest
from app.paths import PROJECT_ROOT
from app.web.configuration_admin import COOKIE
from app.web.presentation import frontend_page

CONTRACT_VERSION = "1"
_DOCUMENT = Path(__file__).with_suffix("") / "native-tasks.md"


@lru_cache(maxsize=1)
def repository_version() -> dict:
    build = PROJECT_ROOT / "app" / "build-info.json"
    if build.is_file():
        try:
            revision = json.loads(build.read_text(encoding="utf-8"))["source_revision"]
            if isinstance(revision, str) and re.fullmatch(r"[0-9a-f]{40}", revision):
                return {"revision": revision, "source": "export", "modified": False}
        except (OSError, ValueError, KeyError, TypeError):
            pass
    if (PROJECT_ROOT / ".git").exists():
        try:
            revision = subprocess.check_output(
                ["git", "-C", str(PROJECT_ROOT), "rev-parse", "HEAD"], timeout=2,
                stderr=subprocess.DEVNULL, text=True,
            ).strip()
            modified = bool(subprocess.check_output(
                ["git", "-C", str(PROJECT_ROOT), "status", "--porcelain", "--", "app", "frontend"],
                timeout=2, stderr=subprocess.DEVNULL,
            ))
            if re.fullmatch(r"[0-9a-f]{40}", revision):
                return {"revision": revision, "source": "git", "modified": modified}
        except (OSError, subprocess.SubprocessError):
            pass
    return {"revision": None, "source": "unavailable", "modified": None}


def documentation_router(*, setup_available: bool, native_enabled: bool,
                         task_runtime_backend: str | None = None) -> APIRouter:
    router = APIRouter()

    @router.get("/docs", include_in_schema=False)
    def documentation_page():
        return frontend_page(section="documentation", setup_available=setup_available)

    @router.get("/api/documentation/native-tasks", include_in_schema=False)
    def documentation():
        markdown = _DOCUMENT.read_text(encoding="utf-8")
        schema = NativeTaskRequest.model_json_schema()
        digest = hashlib.sha256((markdown + json.dumps(schema, sort_keys=True)).encode()).hexdigest()
        return {"contract_version": CONTRACT_VERSION, "repository": repository_version(),
                "document_sha256": digest, "markdown": markdown, "request_schema": schema,
                "native_enabled": native_enabled,
                "task_runtime_backend": task_runtime_backend}

    @router.get("/api/documentation/native-tasks/openapi.json", include_in_schema=False)
    def openapi(request: Request):
        paths = {"/frog/tasks", "/frog/tasks/options", "/frog/tasks/{task_id}",
                 "/frog/tasks/{task_id}/executions", "/frog/executions/{execution_id}",
                 "/frog/executions/{execution_id}/logs", "/frog/executions/{execution_id}/cancel"}
        if not native_enabled:
            raise HTTPException(409, "Enable native admission to export its installed OpenAPI routes")
        document = get_openapi(title="Frog Native Task API", version=CONTRACT_VERSION,
                               routes=request.app.routes)
        document["paths"] = {path: operations for path, operations in document["paths"].items()
                             if path in paths}
        document.setdefault("components", {})["securitySchemes"] = {
            "NativeBearer": {"type": "http", "scheme": "bearer"},
            "FrogSession": {"type": "apiKey", "in": "cookie", "name": COOKIE,
                            "description": "Frog session; writes require a matching Origin header."}}
        document["security"] = [{"NativeBearer": []}, {"FrogSession": []}]
        document["info"]["x-repository"] = repository_version()
        for path, operations in document["paths"].items():
            for method, operation in operations.items():
                if method == "post" and path.startswith("/frog/tasks"):
                    operation.setdefault("parameters", []).append({
                        "name": "Idempotency-Key", "in": "header", "required": True,
                        "schema": {"type": "string", "minLength": 1, "maxLength": 128}})
        return document

    return router
