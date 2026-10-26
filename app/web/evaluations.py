"""Read-only local dashboard for informational demo acceptance evidence."""

import html
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse

from app.storage.persistence import RunStore


def evaluation_router(store: RunStore) -> APIRouter:
    def require_local(request: Request):
        if request.client is None or request.client.host not in {"127.0.0.1", "::1"}:
            raise HTTPException(403, "Demo evaluation evidence is local-only")

    router = APIRouter(dependencies=[Depends(require_local)])

    def view(row):
        environment = store.get_environment_observation(row["request"]["observation_id"])
        return {**row, "policy": "informational", "historical": True,
                "environment_expired": environment is None or time.time() >= environment["snapshot"]["expires_at"],
                "approval_granted": False}

    @router.get("/api/evaluations")
    def evaluations():
        return [view(row) for row in store.list_demo_evaluations()]

    @router.get("/api/evaluations/{evaluation_id}")
    def evaluation(evaluation_id: str):
        row = store.get_demo_evaluation(evaluation_id)
        if row is None:
            raise HTTPException(404, "Unknown evaluation")
        return view(row)

    @router.get("/evaluations", response_class=HTMLResponse)
    def dashboard():
        rows = store.list_demo_evaluations()
        entries = "".join(
            f'<tr><td><a href="/api/evaluations/{html.escape(row["id"], quote=True)}">'
            f'{html.escape(row["id"])}</a></td>'
            f'<td>{html.escape((row["result"] or {}).get("status", "PENDING"))}</td>'
            f'<td><code>{html.escape(row["request"]["expected_sha"])}</code></td>'
            f'<td>{(row["result"] or {}).get("passed", 0)}/{(row["result"] or {}).get("total", 4)}</td>'
            f'<td>{"Caducado" if view(row)["environment_expired"] else "Consultar entorno antes de usar"}</td></tr>'
            for row in rows
        )
        return ('<!doctype html><html lang="es"><meta charset="utf-8">'
                '<title>Evaluaciones de la demo</title>'
                '<style>body{font:16px system-ui;margin:3rem}table{border-collapse:collapse}'
                'td,th{padding:.8rem;text-align:left;border-bottom:1px solid #ddd}code{font-size:12px}</style>'
                '<a href="/runs">Volver a ejecuciones</a><h1>Evaluaciones de la demo</h1>'
                '<p>Resultados históricos e informativos por SHA. No conceden aprobación ni bloquean merges.</p>'
                '<p>Abre un intento para consultar su evidencia JSON.</p>'
                '<table><thead><tr><th>Intento</th><th>Resultado</th><th>Revisión evaluada</th>'
                f'<th>Casos aprobados</th><th>Entorno</th></tr></thead><tbody>{entries}</tbody></table></html>')

    return router
