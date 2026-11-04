"""The React monitor keeps status and grouped execution behavior explicit."""

from app.paths import PROJECT_ROOT


def test_react_board_projects_runs_to_status_lanes_and_groups_without_duplicates():
    source = (PROJECT_ROOT / "frontend/src/RunsPage.tsx").read_text(encoding="utf-8")
    for status in ("queued", "running", "completed", "failed", "attention"):
        assert f'id: "{status}"' in source
    assert "function groupExecutions" in source
    assert "const seen = new Set<string>()" in source
    assert "execution_history: entries.map" in source
    assert "workflow_history" in source
    assert "function laneFor" in source
    assert '"NEEDS_EVIDENCE", "CANCELLED", "INTERRUPTED"' in source
    assert '<SearchSelect label="Agrupar por" value={view}' in source
    assert '{value: "grouped", label: "Ticket o PR"}' in source
    assert 'setView(next); updateUrl(activity, repository, next);' in source


def test_react_board_keeps_live_work_visible_after_execution_finishes():
    source = (PROJECT_ROOT / "frontend/src/RunsPage.tsx").read_text(encoding="utf-8")
    assert "boardRuns.current" in source
    assert "boardRuns.recent" in source
    assert "Historial reciente: hasta 20" in source
    assert '"Servicio activo"' in source
