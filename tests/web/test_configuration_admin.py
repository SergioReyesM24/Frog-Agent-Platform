from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from app.agents.codex_cli import CodexCliSettings
from app.configuration import load_configuration
from app.product_configuration import (
    ProductConfiguration,
    initialize_product_configuration,
)
from app.web.server import create_app


@pytest.fixture
def admin(tmp_path):
    path = tmp_path / "config.json"
    initialize_product_configuration(path)
    token = (tmp_path / "data/admin-token").read_text()
    with TestClient(create_app(setup_path=path, setup_mode=True)) as client:
        yield path, token, client


def test_first_boot_requires_login_and_never_exposes_bootstrap_tokens(admin):
    _, token, client = admin
    assert client.get("/setup", follow_redirects=False).status_code == 303
    assert client.get("/api/setup/options").status_code == 401
    assert token not in client.get("/admin/login").text
    assert client.post("/api/admin/login", json={"token": "incorrect"}).status_code == 401
    response = client.post("/api/admin/login", json={"token": token})
    assert response.status_code == 200
    assert "HttpOnly" in response.headers["set-cookie"]
    assert "SameSite=strict" in response.headers["set-cookie"]
    assert token not in response.text
    assert client.get("/api/setup/options").status_code == 200


def test_cookie_requires_same_origin_for_changes_and_bearer_works_without_cookie(admin):
    path, token, client = admin
    client.post("/api/admin/login", json={"token": token})
    route = "/api/setup/credentials/OPENAI_API_KEY"
    for headers in ({}, {"origin": "http://attacker.invalid"}):
        assert client.put(route, json={"value": "credential-value"}, headers=headers).status_code == 403
    saved = client.put(route, json={"value": "credential-value"}, headers={"origin": "http://testserver"})
    assert saved.status_code == 200
    assert "credential-value" not in saved.text
    client.cookies.clear()
    assert client.get("/api/setup/managed", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    assert client.get("/api/setup/options").status_code == 401
    product = ProductConfiguration(path)
    try:
        assert product.secret("OPENAI_API_KEY") == "credential-value"
    finally:
        product.close()


def test_managed_form_saves_to_database_without_env_and_requires_restart(admin):
    path, token, client = admin
    body = {"backend": "codex_cli", "cli_authenticated": True, "workspace_root": "workspaces",
            "repository_name": "demo", "repository_url": "https://github.example/team/demo.git",
            "repository_local_path": "repositories/demo", "base_branch": "main", "repository_verified": True,
            "github_enabled": True, "github_verified": True, "github_owner": "team", "github_repository": "demo",
            "github_api_url": "https://api.github.com", "github_token": "demo-github-token",
            "api_key": "model-key-from-form", "codex_model": "configured-model"}
    with patch("app.web.setup.shutil.which", return_value="codex"):
        response = client.post("/api/setup/save", json=body, headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200, response.text
    assert response.json()["restart_required"] is True
    assert not path.exists() and not (path.parent / ".env").exists()
    assert "agents" not in load_configuration(path)  # pending until the next startup
    product = ProductConfiguration(path)
    try:
        assert product.describe()["configured"] is True
        product.activate()
        assert load_configuration(path)["agents"]["implementer"]["backend"] == "codex_cli"
        assert load_configuration(path)["codex_cli"]["model"] == "configured-model"
        assert product.secret("OPENAI_API_KEY") == "model-key-from-form"
    finally:
        product.close()


def test_malformed_oversized_and_reserved_credentials_are_rejected(admin):
    _, token, client = admin
    assert client.post("/api/admin/login", content="x" * 4097).status_code == 413
    assert client.post("/api/admin/login", content="bad json").status_code == 422
    headers = {"Authorization": f"Bearer {token}"}
    assert client.put("/api/setup/credentials/FROG_ADMIN_TOKEN", headers=headers,
                      json={"value": "another-admin-token"}).status_code == 422
    assert client.put("/api/setup/credentials/OPENAI_API_KEY", headers=headers,
                      json={"value": "x" * 32769}).status_code == 413


def test_logout_revokes_browser_session(admin):
    _, token, client = admin
    client.post("/api/admin/login", json={"token": token})
    assert client.post("/api/admin/logout", headers={"origin": "http://testserver"}).status_code == 200
    assert client.get("/api/setup/options").status_code == 401


def test_advanced_configuration_cannot_overwrite_a_newer_revision(admin):
    _, token, client = admin
    headers = {"Authorization": f"Bearer {token}"}
    snapshot = client.get("/api/setup/configuration", headers=headers).json()
    updated = {**snapshot["configuration"], "workspace_root": "updated"}
    assert client.put("/api/setup/configuration", headers=headers, json=updated).status_code == 428
    headers["If-Match"] = str(snapshot["revision"])
    assert client.put("/api/setup/configuration", headers=headers, json=updated).status_code == 200
    assert client.put("/api/setup/configuration", headers=headers, json=snapshot["configuration"]).status_code == 409
    assert client.get("/api/setup/configuration", headers=headers).json()["configuration"]["workspace_root"] == "updated"


def test_openai_model_and_api_key_verification_do_not_expose_credentials(admin):
    _, token, client = admin
    response = httpx.Response(200, json={"data": [{"id": "configured-model"}]},
                              request=httpx.Request("GET", "https://api.openai.com/v1/models"))
    headers = {"Authorization": f"Bearer {token}"}
    with (
        patch("app.web.setup._cli_version", return_value=(0, "codex-cli test", "")),
        patch("app.web.setup.httpx.get", return_value=response) as query,
    ):
        result = client.post("/api/setup/check-cli", headers=headers,
                             json={"backend": "codex_cli", "api_key": "test-provider-key", "codex_model": "configured-model"})
        assert result.status_code == 200 and result.json()["authenticated"] is True
        assert "test-provider-key" not in result.text
        assert query.call_args.kwargs["headers"]["Authorization"] == "Bearer test-provider-key"
        unavailable = client.post("/api/setup/check-cli", headers=headers,
                                  json={"backend": "codex_cli", "api_key": "test-provider-key", "codex_model": "missing-model"})
        assert unavailable.json()["authenticated"] is False
    settings = CodexCliSettings.from_configuration({"provider": "openai", "model": "configured-model"})
    assert 'model="configured-model"' in settings.config_overrides()


def test_claude_endpoint_and_credentials_are_managed_atomically(admin):
    path, token, client = admin
    body = {"backend": "claude_code", "claude_base_url": "https://gateway.example/claude", "claude_model": "my-model",
            "api_key": "private-gateway-key", "cli_authenticated": True, "workspace_root": "workspaces",
            "repository_name": "demo", "repository_url": "https://git.example/demo.git", "repository_local_path": "repositories/demo",
            "base_branch": "main", "repository_verified": True, "jira_enabled": True, "jira_verified": True,
            "jira_base_url": "https://jira.example", "jira_token": "private-jira-key", "jira_jql": "project = APP",
            "jira_bindings": [{"project_key": "APP", "component": "", "repository": "demo"}]}
    saved = client.post("/api/setup/save", headers={"Authorization": f"Bearer {token}"}, json=body)
    assert saved.status_code == 200, saved.text
    assert not path.exists() and not (path.parent / ".env").exists()
    product = ProductConfiguration(path)
    try:
        snapshot = product.editable_snapshot()
        assert snapshot["configuration"]["claude_code"] == {"base_url": "https://gateway.example/claude", "model": "my-model"}
        assert product.secret("ANTHROPIC_API_KEY") == "private-gateway-key"
        assert "private-gateway-key" not in str(product.store.get_product_configuration())
        product.activate()
        assert load_configuration(path)["claude_code"] == snapshot["configuration"]["claude_code"]
    finally:
        product.close()
