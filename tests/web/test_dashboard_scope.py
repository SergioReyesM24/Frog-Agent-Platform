"""Monitor links retain the work item and the active board filters."""

from app.paths import PROJECT_ROOT


def test_react_monitor_preserves_source_connection_and_filters_in_detail_links():
    source = (PROJECT_ROOT / "frontend/src/RunsPage.tsx").read_text(encoding="utf-8")
    for parameter in ("execution_id", "source", "connection_id", "activity", "repository", "view"):
        assert f'query.set("{parameter}"' in source
    assert 'query.set("issue"' not in source
    assert "function requestUrl" in source
    assert 'window.history.replaceState(null, "", url)' in source
    assert "const runId = run.execution_id;" in source
    assert "encodeURIComponent(runId)" in source


def test_react_monitor_scopes_workspaces_and_actions_to_current_execution():
    source = (PROJECT_ROOT / "frontend/src/RunsPage.tsx").read_text(encoding="utf-8")
    assert 'matchesActivity(workspace, activity)' in source
    assert 'run.source || "default"' in source
    assert 'run.connection_id || "default"' in source
    assert 'query.set("discard_changes", "true")' in source
    assert "/api/workspaces/${" in source
    assert "/api/executions/${" in source
