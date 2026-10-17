"""Translate task outcomes into Jira comments and completion reports."""

from collections.abc import Mapping
from typing import Any

from app.domain import WorkItem, WorkKind
from app.integrations.trackers.jira.client import JiraClient


class JiraTaskReporter:
    def __init__(self, client: JiraClient, *, delivery_key: str | None = None) -> None:
        self._client = client
        self._delivery_key = delivery_key

    def for_delivery(self, key: str) -> "JiraTaskReporter":
        return JiraTaskReporter(self._client, delivery_key=key)

    def comment(self, item: WorkItem, body: str) -> None:
        if self._delivery_key is None:
            self._client.comment_on_issue(item.external_id, body)
        else:
            self._client.ensure_comment(item.external_id, body, self._delivery_key)

    def failed(
        self,
        item: WorkItem,
        phase: str,
        code: str,
        details: str,
        *,
        run_id: int | None = None,
    ) -> None:
        if item.kind is WorkKind.BUG:
            details = (
                f"Error: {code}\n"
                "El flujo de la incidencia se detuvo. Consulta los logs del run "
                f"{run_id} en el panel de ejecuciones del orquestador."
            )
        else:
            details = f"Error: {code}\n{details}"
        self.comment(item, f"Execution: FAILED\nPhase: {phase}\n{details}")

    def bug_stage(
        self, item: WorkItem, status: str, phase: str, details: str
    ) -> None:
        self.comment(item, f"Bug workflow: {status}\nPhase: {phase}\n{details}")

    def investigation(self, item: WorkItem, decision: str, details: str) -> None:
        self.comment(item, f"Investigation: {decision}\n{details}")

    def needs_evidence(self, item: WorkItem, missing: tuple[str, ...]) -> None:
        self.comment(
            item,
            "La investigación se ha detenido porque faltan datos para confirmar la causa.\n"
            "Información necesaria: "
            + "; ".join(missing),
        )

    def completed(self, item: WorkItem, report: str, commit: str) -> None:
        self.comment(item, f"Execution: SUCCESS\n{report}\nCommit: {commit}\nPush: SUCCESS")

    def bug_completed(
        self,
        item: WorkItem,
        investigation: Mapping[str, Any],
        review_summary: str,
        commit: str,
    ) -> None:
        self.comment(item, _bug_completion_comment(investigation, review_summary, commit))


def _bug_completion_comment(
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
        (
            "La prueba de regresión pasa tras el cambio; también pasaron la suite completa "
            "y la revisión."
        ),
    ]
    if investigation.get("missing_evidence"):
        sections.extend(
            [
                "",
                (
                    "La evidencia disponible no permite confirmar la petición real que "
                    "originó el incidente; la causa se reprodujo y corrigió en el código."
                ),
            ]
        )
    sections.extend(["", f"Commit: {commit}"])
    return "\n".join(sections)
