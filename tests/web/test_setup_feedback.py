import json
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from app.web.server import create_app


@pytest.fixture
def setup(tmp_path):
    path = tmp_path / "config.json"
    configuration = {"workspace_root": str(tmp_path / "workspaces"), "repositories": {
        name: {"local_path": str(tmp_path / name), "url": f"https://git.example/{name}.git", "base_branch": "main"}
        for name in ("frontend", "backend")}}
    path.write_text(json.dumps(configuration))
    with TestClient(create_app(setup_path=path, setup_mode=True), client=("127.0.0.1", 42000)) as client:
        yield path, client


def jira_payload():
    return {"backend": "codex_cli", "cli_authenticated": True, "repositories_managed": True,
            "jira_enabled": True, "jira_verified": True, "jira_base_url": "https://jira.example",
            "jira_token": "test-jira-token", "jira_jql": "project in (APP, WEB)", "jira_ready_label": "agent-ready"}


def test_jira_multiple_projects_and_components_roundtrip_and_explicit_removal(setup):
    path, client = setup
    rows = [{"project_key": "APP", "component": "API", "repository": "backend"},
            {"project_key": "APP", "component": "UI", "repository": "frontend"},
            {"project_key": "WEB", "component": "", "repository": "frontend"}]
    with patch("app.web.setup.shutil.which", return_value="codex"):
        saved = client.post("/api/setup/save", json={**jira_payload(), "jira_bindings": rows})
        assert saved.status_code == 200, saved.text
        assert client.get("/api/setup/options").json()["jira"]["bindings"] == rows
        projects = json.loads(path.read_text())["jira_projects"]
        assert projects == {"APP": {"component_repositories": {"API": "backend", "UI": "frontend"}},
                            "WEB": {"repository": "frontend"}}
        assert client.post("/api/setup/save", json={**jira_payload(), "jira_bindings": [rows[-1]]}).status_code == 200
    assert json.loads(path.read_text())["jira_projects"] == {"WEB": {"repository": "frontend"}}


@pytest.mark.parametrize("rows", [[],
    [{"project_key": "APP", "repository": "absent"}],
    [{"project_key": "APP", "repository": "backend"}, {"project_key": "APP", "repository": "frontend"}],
    [{"project_key": "APP", "component": "UI", "repository": "frontend"}] * 2,
])
def test_invalid_jira_bindings_leave_configuration_unchanged(setup, rows):
    path, client = setup
    before = path.read_bytes()
    with patch("app.web.setup.shutil.which", return_value="codex"):
        assert client.post("/api/setup/save", json={**jira_payload(), "jira_bindings": rows}).status_code == 400
    assert path.read_bytes() == before


def test_claude_custom_gateway_probe_and_persistence_keep_key_out_of_json(setup):
    path, client = setup
    endpoint = "https://models.example/anthropic"
    response = httpx.Response(200, json={"content": [{"type": "text", "text": "OK"}]},
                              request=httpx.Request("POST", endpoint + "/v1/messages"))
    body = {"backend": "claude_code", "claude_base_url": endpoint + "/", "claude_model": "gateway-model",
            "api_key": "gateway-secret", "cli_authenticated": True, **jira_payload()}
    body["backend"] = "claude_code"
    body["jira_project_key"] = "APP"
    body["jira_repository_name"] = "backend"
    with patch("app.web.setup.shutil.which", return_value="claude"), patch("app.web.setup._cli_version", return_value=(0, "claude test", "")), patch("app.web.setup.httpx.post", return_value=response) as probe:
        result = client.post("/api/setup/check-cli", json=body)
        assert result.status_code == 200 and result.json()["authenticated"]
        assert probe.call_args.args[0] == endpoint + "/v1/messages"
        assert probe.call_args.kwargs["json"]["model"] == "gateway-model"
        assert "gateway-secret" not in result.text
    with patch("app.web.setup.shutil.which", return_value="claude"):
        saved = client.post("/api/setup/save", json=body)
        assert saved.status_code == 200, saved.text
    configuration = json.loads(path.read_text())
    assert configuration["claude_code"] == {"base_url": endpoint, "model": "gateway-model"}
    assert "gateway-secret" not in path.read_text()
    assert "ANTHROPIC_API_KEY=gateway-secret" in (path.parent / ".env").read_text()
    assert client.get("/api/setup/options").json()["claude_code"] == configuration["claude_code"]


def test_bitbucket_opaque_identifiers_are_preserved_and_editable(setup):
    path, client = setup
    repository = {"id": "~some.user/api@v2", "project_key": "~some.user", "slug": "api@v2", "name": "api@v2",
                  "clone_url": "https://git.example/scm/~some.user/api.git", "default_branch": "main"}
    body = {"backend": "codex_cli", "cli_authenticated": True, "bitbucket_enabled": True,
            "bitbucket_verified": True, "bitbucket_base_url": "https://git.example", "bitbucket_username": "tester",
            "bitbucket_token": "test-token", "bitbucket_repositories": [repository], "bitbucket_available_repositories": [repository]}
    with patch("app.web.setup.shutil.which", return_value="codex"):
        saved = client.post("/api/setup/save", json=body)
    assert saved.status_code == 200, saved.text
    configuration = json.loads(path.read_text())
    assert configuration["bitbucket"]["repositories"][0]["project_key"] == "~some.user"
    name = next(name for name, repo in configuration["repositories"].items() if repo.get("forge") == "bitbucket")
    item = configuration["repositories"][name]
    saved = client.put("/api/setup/repositories", json={"name": name, "url": item["url"], "local_path": item["local_path"],
                                                       "base_branch": "main", "verified": True})
    assert saved.status_code == 200, saved.text
