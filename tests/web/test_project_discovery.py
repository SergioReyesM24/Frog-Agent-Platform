from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from app.integrations.trackers.jira.client import validate_poll_config
from app.integrations.trackers.jira.projects import project_jql
from app.integrations.trackers.linear.projects import discover_projects
from app.web.server import create_app


def test_jira_discovery_projects_return_names_and_use_existing_provider_auth(tmp_path):
    path = tmp_path / "config.json"
    path.write_text("{}")
    response = httpx.Response(
        200,
        json=[{"key": "APP", "name": "Application"}],
        request=httpx.Request("GET", "https://jira.example/rest/api/2/project"),
    )
    with (
        TestClient(create_app(setup_path=path), client=("127.0.0.1", 12345)) as client,
        patch(
            "app.integrations.trackers.jira.projects.httpx.get", return_value=response
        ) as get,
    ):
        result = client.post(
            "/api/setup/discover-projects",
            json={
                "provider": "jira",
                "base_url": "https://jira.example",
                "token": "project-token",
            },
        )
        assert result.status_code == 200
        assert result.json() == {"projects": [{"id": "APP", "name": "Application"}]}
        assert get.call_args.args[0] == "https://jira.example/rest/api/2/project"
        assert (
            get.call_args.kwargs["headers"]["Authorization"] == "Bearer project-token"
        )
        assert "project-token" not in result.text


def test_jira_discovery_error_does_not_expose_upstream_secrets(tmp_path):
    path = tmp_path / "config.json"
    path.write_text("{}")
    with (
        TestClient(create_app(setup_path=path), client=("127.0.0.1", 12345)) as client,
        patch(
            "app.integrations.trackers.jira.projects.httpx.get",
            side_effect=httpx.ConnectError("secret-upstream-token"),
        ),
    ):
        response = client.post(
            "/api/setup/discover-projects",
            json={
                "provider": "jira",
                "base_url": "https://jira.example",
                "token": "project-token",
            },
        )
        assert response.status_code == 400
        assert "secret-upstream-token" not in response.text


@pytest.mark.parametrize(
    "scheme,authorization",
    [("api_key", "sample-token"), ("bearer", "Bearer sample-token")],
)
def test_linear_projects_and_teams_paginate_independently(scheme, authorization):
    calls = []

    def respond(request):
        import json

        payload = json.loads(request.content)
        resource = "teams" if "teams(" in payload["query"] else "projects"
        after = payload["variables"]["after"]
        calls.append((resource, after))
        assert request.headers["Authorization"] == authorization
        return httpx.Response(
            200,
            json={
                "data": {
                    resource: {
                        "nodes": [
                            {
                                "id": f"{resource}-{after or 'first'}",
                                "name": "Display name",
                            }
                        ],
                        "pageInfo": {"hasNextPage": after is None, "endCursor": "next"},
                    }
                }
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(respond))
    with patch(
        "app.integrations.trackers.linear.projects.httpx.Client", return_value=client
    ):
        result = discover_projects(
            "https://linear.example/graphql", "sample-token", scheme
        )
    assert calls == [
        ("teams", None),
        ("teams", "next"),
        ("projects", None),
        ("projects", "next"),
    ]
    assert len(result["teams"]) == 2 and len(result["projects"]) == 2


def test_linear_rejects_partial_graphql_error_and_repeated_cursor():
    for payload in (
        {"errors": [{"message": "denied"}], "data": {"teams": {"nodes": []}}},
        {
            "data": {
                "teams": {
                    "nodes": [],
                    "pageInfo": {"hasNextPage": True, "endCursor": "same"},
                }
            }
        },
    ):
        client = httpx.Client(
            transport=httpx.MockTransport(
                lambda request, data=payload: httpx.Response(200, json=data)
            )
        )
        with (
            patch(
                "app.integrations.trackers.linear.projects.httpx.Client",
                return_value=client,
            ),
            pytest.raises(ValueError),
        ):
            discover_projects(
                "https://linear.example/graphql", "sample-token", "api_key"
            )


def test_automatic_jql_is_deterministic_deduplicated_and_rejects_injection():
    assert project_jql(["WEB", "APP", "WEB"]) == "project in (APP, WEB)"
    for projects in ([], ["APP) OR project = OTHER"]):
        with pytest.raises(ValueError):
            project_jql(projects)


def test_jira_runtime_derives_automatic_scope_after_advanced_binding_changes():
    config = {
        "jira": {"jql_mode": "projects", "jql": "project = OLD"},
        "jira_projects": {"NEW": {"repository": "demo"}},
    }
    assert validate_poll_config(config)[1] == "project in (NEW)"
    config["jira"]["jql_mode"] = "custom"
    assert validate_poll_config(config)[1] == "project = OLD"
