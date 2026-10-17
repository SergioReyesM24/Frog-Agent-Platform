"""Pure text composition shared by tracker-specific task reporters."""

from collections.abc import Mapping
from typing import Any

from app.domain import WorkItem, WorkKind


def format_failure(
    item: WorkItem, phase: str, code: str, details: str, *, run_id: int | None = None
) -> str:
    if item.kind is WorkKind.BUG:
        details = (
            f"Error: {code}\n"
            "El flujo de la incidencia se detuvo. Consulta los logs del run "
            f"{run_id} en el panel de ejecuciones del orquestador."
        )
    else:
        details = f"Error: {code}\n{details}"
    return f"Execution: FAILED\nPhase: {phase}\n{details}"


def format_bug_stage(status: str, phase: str, details: str) -> str:
    return f"Bug workflow: {status}\nPhase: {phase}\n{details}"


def format_investigation(decision: str, details: str) -> str:
    return f"Investigation: {decision}\n{details}"


def format_missing_evidence(missing: tuple[str, ...]) -> str:
    return (
        "La investigación se ha detenido porque faltan datos para confirmar la causa.\n"
        "Información necesaria: " + "; ".join(missing)
    )


def format_completion(report: str, commit: str) -> str:
    return f"Execution: SUCCESS\n{report}\nCommit: {commit}\nPush: SUCCESS"


def format_bug_completion(
    investigation: Mapping[str, Any], review_summary: str, commit: str
) -> str:
    hypothesis = investigation.get("hypothesis")
    if not isinstance(hypothesis, str) or not hypothesis.strip():
        hypothesis = "La investigación identificó una causa reproducible en el código."
    sections = [
        "Incidencia corregida y cambios publicados.",
        "",
        "Qué ocurría",
        hypothesis.strip(),
        "",
        "Qué se cambió",
        review_summary.strip(),
        "",
        "Comprobación",
        "La prueba de regresión pasa tras el cambio; también pasaron la suite completa y la revisión.",
    ]
    if investigation.get("missing_evidence"):
        sections.extend(
            [
                "",
                "La evidencia disponible no permite confirmar la petición real que originó el incidente; la causa se reprodujo y corrigió en el código.",
            ]
        )
    sections.extend(["", f"Commit: {commit}"])
    return "\n".join(sections)
