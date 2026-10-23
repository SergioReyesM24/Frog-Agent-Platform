from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from fastapi.testclient import TestClient

from app.run_registry import RunRegistry
from app.web.server import create_app


class _Presenter:
    def present(self, run: Mapping[str, Any]) -> Mapping[str, Any]:
        return {"display_url": f"https://tracker.invalid/{run['external_id']}"}


def test_core_server_composes_arbitrary_sources_without_source_rules():
    registry = RunRegistry()
    registry.start("LIN-4", source="linear", connection_id="team-a")
    registry.start("GH-9", source="github", connection_id="org-b")
    app = create_app(
        registry,
        presenters={
            ("linear", "team-a"): _Presenter(),
            ("github", "org-b"): _Presenter(),
        },
        default_scope=("linear", "team-a"),
    )

    with TestClient(app) as client:
        listed = client.get("/api/runs").json()
        linear = next(run for run in listed["current"] if run["source"] == "linear")
        github = next(run for run in listed["current"] if run["source"] == "github")
        assert client.get("/api/runs/LIN-4").status_code == 404
        assert client.get(
            "/api/runs/GH-9?source=github&connection_id=org-b"
        ).status_code == 404
        removed_action = client.post(
            "/api/runs/LIN-4/actions/acknowledge",
            json={"reason": "reviewed"},
        )

    assert linear["display_url"].endswith("/LIN-4")
    assert linear["available_actions"] == []
    assert github["display_url"].endswith("/GH-9")
    assert github["available_actions"] == []
    assert removed_action.status_code == 404


def test_repository_catalog_accepts_read_only_mapping_entries():
    app = create_app(
        repository_catalog=(MappingProxyType({"name": "service"}),),
    )

    with TestClient(app) as client:
        response = client.get("/api/repository-actions")

    assert response.status_code == 200
    assert response.json()["repositories"] == [{"name": "service"}]
