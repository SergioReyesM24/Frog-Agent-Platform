import json
import os
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from app.__main__ import _serve_application, run_application
from app.product_configuration import (
    ProductConfiguration,
    initialize_product_configuration,
)
from app.run_registry import RunRegistry
from app.web.server import create_app


def test_legacy_boot_loads_file_credentials_without_overriding_deployment_environment(
    tmp_path,
):
    path = tmp_path / "config.json"
    path.write_text("{}")
    environment_file = tmp_path / ".env"
    environment_file.write_text(
        "SETUP_TEST_VALUE=first\nSETUP_TEST_EXTERNAL=file-value\n"
    )
    observed = []

    def serve(*_):
        observed.append(
            (os.environ["SETUP_TEST_VALUE"], os.environ["SETUP_TEST_EXTERNAL"])
        )
        environment_file.write_text(
            "SETUP_TEST_VALUE=second\nSETUP_TEST_EXTERNAL=changed-file-value\n"
        )
        return False

    with (
        patch.dict(os.environ, {"SETUP_TEST_EXTERNAL": "deployment-value"}),
        patch(
            "app.product_configuration.initialize_product_configuration",
            return_value=False,
        ),
        patch("app.__main__.run_server", side_effect=serve),
    ):
        os.environ.pop("SETUP_TEST_VALUE", None)
        run_application(path)
    assert observed == [("first", "deployment-value")]


def test_unified_startup_keeps_saved_draft_in_setup_until_explicit_apply(tmp_path):
    path = tmp_path / "config.json"
    initialize_product_configuration(path)

    def configure(_path):
        product = ProductConfiguration(path)
        try:
            product.save(
                {
                    "workspace_root": str(tmp_path / "workspaces"),
                    "agents": {"implementer": {"backend": "codex_cli"}},
                    "repositories": {
                        "demo": {
                            "url": "https://git.example/demo.git",
                            "local_path": str(tmp_path / "demo"),
                            "base_branch": "main",
                        }
                    },
                },
                {},
            )
        finally:
            product.close()
        return False

    with (
        patch("app.__main__.run_setup", side_effect=configure) as setup,
        patch("app.__main__.run_server", return_value=False) as serve,
    ):
        run_application(path)
    setup.assert_called_once_with(path)
    serve.assert_not_called()
    product = ProductConfiguration(path)
    try:
        assert (
            product.editable_configuration()["repositories"]["demo"]["base_branch"]
            == "main"
        )
        assert product.describe()["activation_required"] is True
        assert product.describe()["active_configured"] is False
    finally:
        product.close()


def test_serve_application_keeps_listener_and_explicitly_requires_managed_sql_for_live_activation(
    tmp_path,
):
    path = tmp_path / "config.json"
    path.write_text("{}")
    application = create_app(setup_path=path, setup_mode=True)
    application.state.build_configuration = lambda: create_app(
        setup_path=path, setup_mode=True
    )

    def run():
        with TestClient(
            server.call_args.args[0].app, client=("127.0.0.1", 12345)
        ) as client:
            instance = client.get("/api/setup/activation").json()["instance"]
            response = client.post("/api/setup/apply")
            assert response.status_code == 409
            assert client.get("/api/setup/activation").json()["instance"] == instance
            assert server.return_value.should_exit is False

    with patch("uvicorn.Server") as server:
        server.return_value.should_exit = False
        server.return_value.run.side_effect = run
        assert _serve_application(application, 8123) is False
        configuration = server.call_args.args[0]
        assert configuration.workers == 1
        assert configuration.host == "127.0.0.1"
        assert configuration.port == 8123


def test_apply_requires_admin_same_origin_configured_state_and_accepts_waiting_work(
    tmp_path,
):
    path = tmp_path / "config.json"
    initialize_product_configuration(path)
    token = (tmp_path / "data/admin-token").read_text()
    registry = RunRegistry()
    application = create_app(registry, setup_path=path, setup_mode=True)
    request_apply = Mock()
    application.state.request_configuration_apply = request_apply
    application.state.configuration_instance = "before"
    with TestClient(application) as client:
        assert client.post("/api/setup/apply").status_code == 401
        client.post("/api/admin/login", json={"token": token})
        assert (
            client.post(
                "/api/setup/apply", headers={"origin": "https://attacker.example"}
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/setup/apply", headers={"origin": "http://testserver"}
            ).status_code
            == 409
        )
        registry.start("DEMO-1")
        product = ProductConfiguration(path)
        try:
            product.save(
                {
                    "workspace_root": str(tmp_path / "workspaces"),
                    "agents": {"implementer": {"backend": "codex_cli"}},
                    "repositories": {
                        "demo": {
                            "url": "https://git.example/demo.git",
                            "local_path": str(tmp_path / "demo"),
                            "base_branch": "main",
                        }
                    },
                },
                {},
            )
            revision = product.describe()["revision"]
        finally:
            product.close()
        response = client.post(
            "/api/setup/apply", headers={"origin": "http://testserver"}
        )
        assert response.status_code == 200
        assert registry.list_runs()["current"][0]["issue_key"] == "DEMO-1"
    request_apply.assert_called_once_with(revision)


def test_setup_options_opens_constant_number_of_stores_for_large_catalog(tmp_path):
    path = tmp_path / "config.json"
    initialize_product_configuration(path)
    product = ProductConfiguration(path)
    try:
        product.save(
            {
                "workspace_root": str(tmp_path / "workspaces"),
                "repositories": {
                    f"repo-{index}": {
                        "url": f"https://git.example/repo-{index}.git",
                        "local_path": str(tmp_path / f"repo-{index}"),
                        "base_branch": "main",
                        "credentials": {
                            "username_env": "GIT_USER",
                            "password_env": "GIT_TOKEN",
                        },
                    }
                    for index in range(500)
                },
            },
            {"GIT_USER": "sample-user", "GIT_TOKEN": "sample-private-token"},
        )
        token = product.admin_token()
    finally:
        product.close()
    with (
        TestClient(create_app(setup_path=path, setup_mode=True)) as client,
        patch(
            "app.web.setup.ProductConfiguration", wraps=ProductConfiguration
        ) as opens,
    ):
        response = client.get(
            "/api/setup/options", headers={"Authorization": f"Bearer {token}"}
        )
        assert response.status_code == 200
        assert len(response.json()["repositories"]) == 500
        assert all(
            repo["credentials_configured"] for repo in response.json()["repositories"]
        )
        assert opens.call_count == 2
        assert "sample-private-token" not in response.text


def test_auto_jql_uses_only_the_saved_project_bindings(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "repositories": {
                    "demo": {
                        "url": "https://git.example/demo.git",
                        "local_path": str(tmp_path / "demo"),
                        "base_branch": "main",
                    }
                }
            }
        )
    )
    with (
        TestClient(
            create_app(setup_path=path, setup_mode=True), client=("127.0.0.1", 12345)
        ) as client,
        patch("app.web.setup.shutil.which", return_value="codex"),
    ):
        response = client.post(
            "/api/setup/save",
            json={
                "backend": "codex_cli",
                "cli_authenticated": True,
                "repositories_managed": True,
                "workspace_root": str(tmp_path / "workspaces"),
                "jira_enabled": True,
                "jira_verified": True,
                "jira_base_url": "https://jira.example",
                "jira_token": "test-token",
                "jira_jql_mode": "projects",
                "jira_jql": "project = UNRELATED",
                "jira_bindings": [
                    {"project_key": key, "repository": "demo"} for key in ("WEB", "APP")
                ],
            },
        )
        assert response.status_code == 200, response.text
    assert json.loads(path.read_text())["jira"]["jql"] == "project in (APP, WEB)"
