from collections.abc import Mapping
from typing import Any

from fastapi.testclient import TestClient

from app.run_registry import RunRegistry
from app.web.server import create_app


def test_divide_endpoint_returns_quotient_for_float_operands():
    with TestClient(create_app()) as client:
        response = client.post(
            "/api/divide", json={"dividend": 7.5, "divisor": 2.5}
        )

    assert response.status_code == 200
    assert response.json() == {"result": 3.0}


def test_divide_endpoint_rejects_zero_divisor_and_non_finite_operands():
    with TestClient(create_app()) as client:
        zero_divisor = client.post(
            "/api/divide", json={"dividend": 1.0, "divisor": 0.0}
        )
        non_finite = client.post(
            "/api/divide", content='{"dividend": NaN, "divisor": 1.0}',
            headers={"content-type": "application/json"},
        )

    assert zero_divisor.status_code == 400
    assert zero_divisor.json() == {"detail": "Divisor must not be zero"}
    assert non_finite.status_code == 422


class _Action:
    def __init__(self) -> None:
        self.calls = []

    def available(self, identity, run: Mapping[str, Any]) -> bool:
        return (
            identity.source == "linear"
            and identity.connection_id == "team-a"
            and run["status"] == "RUNNING"
        )

    def execute(self, identity, run, payload):
        self.calls.append((identity, payload))
        return {"status": "accepted", "source": identity.source}


class _Presenter:
    def present(self, run: Mapping[str, Any]) -> Mapping[str, Any]:
        return {"display_url": f"https://tracker.invalid/{run['external_id']}"}


def test_core_server_composes_arbitrary_sources_without_source_rules():
    registry = RunRegistry()
    registry.start("LIN-4", source="linear", connection_id="team-a")
    registry.start("GH-9", source="github", connection_id="org-b")
    action = _Action()
    app = create_app(
        registry,
        presenters={
            ("linear", "team-a"): _Presenter(),
            ("github", "org-b"): _Presenter(),
        },
        run_actions={"acknowledge": action},
        default_scope=("linear", "team-a"),
    )

    with TestClient(app) as client:
        linear = client.get("/api/runs/LIN-4").json()
        github = client.get(
            "/api/runs/GH-9?source=github&connection_id=org-b"
        ).json()
        accepted = client.post(
            "/api/runs/LIN-4/actions/acknowledge",
            json={"reason": "reviewed"},
        )
        forbidden_scope = client.post(
            "/api/runs/GH-9/actions/acknowledge?source=github&connection_id=org-b",
            json={"reason": "wrong scope"},
        )

    assert linear["display_url"].endswith("/LIN-4")
    assert linear["available_actions"] == ["acknowledge"]
    assert github["display_url"].endswith("/GH-9")
    assert github["available_actions"] == []
    assert accepted.json() == {"status": "accepted", "source": "linear"}
    assert forbidden_scope.status_code == 404
    assert len(action.calls) == 1
    assert action.calls[0][0].source == "linear"
    assert action.calls[0][0].connection_id == "team-a"
    assert action.calls[0][1] == {"reason": "reviewed"}
