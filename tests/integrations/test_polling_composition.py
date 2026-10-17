import json
import os
from unittest.mock import Mock, patch

from app.__main__ import _require_agent_cli_availability, run_server


def test_repository_only_server_exposes_actions_without_tracker_credentials(tmp_path):
    from fastapi.testclient import TestClient

    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps({
        "workspace_root": str(tmp_path / "workspaces"),
        "database_path": str(tmp_path / "runs.db"),
        "repositories": {"service": {"local_path": str(tmp_path / "clone"),
            "url": "https://github.com/acme/service.git", "base_branch": "main"}},
        "agents": {"reviewer": {"backend": "codex_cli"}},
    }), encoding="utf-8")
    with patch("uvicorn.run") as serve:
        run_server(config_path, None)
    app = serve.call_args.args[0]
    with TestClient(app) as client:
        assert client.get("/repositories").status_code == 200
        options = client.get("/api/repository-actions").json()
        assert options["available"] is True
        assert options["repositories"][0]["name"] == "service"
        assert client.get("/setup").status_code == 200


def test_github_only_requires_the_reviewer_cli_not_codex_implementer():
    configuration = {
        "github": {},
        "agents": {
            "implementer": {"backend": "codex_cli"},
            "reviewer": {"backend": "command_cli"},
        },
    }

    with patch("app.__main__.shutil.which", return_value=None):
        _require_agent_cli_availability(configuration)


def test_server_composes_linear_and_github_workers(tmp_path, monkeypatch):
    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps(
            {
                "agents": {
                    "implementer": {"backend": "codex_cli"},
                    "reviewer": {"backend": "codex_cli"},
                },
                "repositories": {
                    "service": {
                        "local_path": str(tmp_path / "service"),
                        "url": "https://github.com/acme/service.git",
                        "base_branch": "main",
                    }
                },
                "workspace_root": str(tmp_path / "workspaces"),
                "linear": {
                    "connection_id": "linear-workspace",
                    "team_id": "team-uuid",
                    "ready_label": "agent-ready",
                    "token_env": "LINEAR_API_KEY",
                    "repositories": [{"team_id": "team-uuid", "repository": "service"}],
                },
                "github": {
                    "owner": "acme",
                    "repository": "service",
                    "api_url": "https://api.github.com",
                    "clone_url": "https://github.com/acme/service.git",
                    "token_env": "GITHUB_TOKEN",
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("LINEAR_API_KEY", "linear-token")
    monkeypatch.setenv("GITHUB_TOKEN", "github-token")

    from unittest.mock import patch

    with (
        patch("app.__main__.shutil.which", return_value="codex.exe"),
        patch("app.__main__.LinearClient") as linear_client,
        patch("app.__main__.LinearPoller") as linear_poller,
        patch("app.__main__.GitHubReviewProvider") as github_provider,
        patch("app.__main__.GitHubWorkspace"),
        patch("app.__main__.GitHubReviewProcessor"),
        patch("app.__main__.GitHubPoller") as github_poller,
        patch("app.web.composition.create_composed_app") as create_app,
        patch("uvicorn.run") as serve,
    ):
        linear_client.return_value.connection_id = "linear-workspace"
        github_provider.return_value.connection_id = (
            "https://api.github.com/acme/service"
        )
        run_server(config_path, None)

    arguments = create_app.call_args
    assert arguments.kwargs["linear_poller"] is linear_poller.return_value
    assert arguments.kwargs["github_poller"] is github_poller.return_value
    assert serve.call_args.kwargs["workers"] == 1
    assert os.environ["LINEAR_API_KEY"] == "linear-token"


def test_server_builds_a_review_worker_for_each_selected_github_repository(tmp_path, monkeypatch):
    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps(
            {
                "agents": {"reviewer": {"backend": "codex_cli"}},
                "repositories": {},
                "workspace_root": str(tmp_path / "workspaces"),
                "github": {
                    "api_url": "https://api.github.com",
                    "token_env": "GITHUB_TOKEN",
                    "repositories": [
                        {
                            "id": "acme/service",
                            "owner": "acme",
                            "name": "service",
                            "clone_url": "https://github.com/acme/service.git",
                            "connection_id": "https://api.github.com/acme/service",
                        },
                        {
                            "id": "acme/web",
                            "owner": "acme",
                            "name": "web",
                            "clone_url": "https://github.com/acme/web.git",
                            "connection_id": "https://api.github.com/acme/web",
                        },
                    ],
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("GITHUB_TOKEN", "github-token")
    pollers = [
        Mock(connection_id="https://api.github.com/acme/service"),
        Mock(connection_id="https://api.github.com/acme/web"),
    ]
    with (
        patch("app.__main__.shutil.which", return_value="codex.exe"),
        patch("app.__main__.GitHubReviewProvider") as provider,
        patch("app.__main__.GitHubWorkspace") as workspace,
        patch("app.__main__.GitHubReviewProcessor") as processor,
        patch("app.__main__.GitHubPoller", side_effect=pollers) as build_poller,
        patch("app.web.composition.create_composed_app") as create_app,
        patch("uvicorn.run"),
    ):
        run_server(config_path, None)

    assert provider.call_count == 2
    assert workspace.call_count == 2
    assert processor.call_count == 2
    assert build_poller.call_count == 2
    group = create_app.call_args.kwargs["github_poller"]
    assert [poller.connection_id for poller in group.pollers] == [
        "https://api.github.com/acme/service",
        "https://api.github.com/acme/web",
    ]
