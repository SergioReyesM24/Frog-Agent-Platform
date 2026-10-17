import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.integrations.trackers.jira.repository_routing import (
    ConfiguredJiraRepositoryResolver,
)
from app.web.server import create_app


class SetupApiTest(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.config_path = Path(self.temporary_directory.name) / "config.json"
        self.client_context = TestClient(
            create_app(setup_path=self.config_path, setup_mode=True)
        )
        self.client = self.client_context.__enter__()

    def tearDown(self):
        self.client_context.__exit__(None, None, None)
        self.temporary_directory.cleanup()

    def test_setup_page_and_options_do_not_expose_saved_secrets(self):
        self.config_path.write_text(
            json.dumps({"jira": {"jql": "project = ABC"}}), encoding="utf-8"
        )
        (self.config_path.parent / ".env").write_text(
            "JIRA_URL=https://jira.example\nJIRA_TOKEN=hidden-token-value\n",
            encoding="utf-8",
        )
        with patch.dict("os.environ", {"AZURE_OPENAI_API_KEY": ""}):
            options = self.client.get("/api/setup/options")

        self.assertEqual(options.status_code, 200)
        self.assertTrue(options.json()["config_exists"])
        self.assertTrue(options.json()["jira"]["credentials_configured"])
        self.assertEqual(options.json()["codex_cli"]["provider"], "openai")
        self.assertFalse(
            options.json()["codex_cli"]["azure_credentials_configured"]
        )
        self.assertEqual(options.json()["jira"]["base_url"], "https://jira.example")
        self.assertNotIn("token", options.text.lower())
        self.assertNotIn("hidden-token-value", options.text)
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertIn("/assets/", self.client.get("/").text)

    def test_save_writes_custom_endpoints_and_keeps_tokens_out_of_config(self):
        (self.config_path.parent / ".env").write_text(
            "# Keep local notes\nOTHER_SETTING=preserved\nJIRA_TOKEN=old-token\n",
            encoding="utf-8",
        )
        payload = {
            "backend": "codex_cli",
            "cli_authenticated": True,
            "jira_enabled": True,
            "jira_verified": True,
            "jira_base_url": "https://jira.corp.example/context",
            "jira_token": "jira-secret-value",
            "jira_project_key": "APP",
            "jira_jql": "project = APP",
            "jira_ready_label": "agent-ready",
            "jira_poll_interval_seconds": 45,
            "repository_name": "service",
            "repository_local_path": "C:/AgentRepos/service",
            "repository_verified": True,
            "repository_url": "https://git.corp.example/platform/service.git",
            "base_branch": "main",
            "workspace_root": "C:/AgentWorkspaces",
            "git_username": "git-user",
            "git_token": "git-secret-value",
            "bitbucket_enabled": True,
            "bitbucket_verified": True,
            "bitbucket_base_url": "https://git.corp.example/bitbucket",
            "bitbucket_username": "review-user",
            "bitbucket_token": "bitbucket-secret-value",
            "bitbucket_poll_interval_seconds": 60,
        }
        with patch("app.web.setup.shutil.which", return_value="codex.exe"):
            response = self.client.post("/api/setup/save", json=payload)

        self.assertEqual(response.status_code, 200, response.text)
        saved_config = json.loads(self.config_path.read_text(encoding="utf-8"))
        saved_env = (self.config_path.parent / ".env").read_text(encoding="utf-8")
        self.assertEqual(
            saved_config["bitbucket"]["base_url"], payload["bitbucket_base_url"]
        )
        self.assertEqual(saved_config["jira_projects"]["APP"]["repository"], "service")
        self.assertEqual(
            saved_config["repositories"]["service"]["url"], payload["repository_url"]
        )
        self.assertEqual(
            saved_config["repositories"]["service"]["credentials"]["username_env"],
            "REPOSITORY_GIT_USER",
        )
        self.assertNotIn("secret-value", self.config_path.read_text(encoding="utf-8"))
        self.assertIn("JIRA_TOKEN=jira-secret-value", saved_env)
        self.assertIn("BITBUCKET_API_TOKEN=bitbucket-secret-value", saved_env)
        self.assertIn("REPOSITORY_GIT_TOKEN=git-secret-value", saved_env)
        self.assertIn("# Keep local notes", saved_env)
        self.assertIn("OTHER_SETTING=preserved", saved_env)
        self.assertNotIn("JIRA_TOKEN=old-token", saved_env)
        with patch.dict(
            "os.environ",
            {
                "REPOSITORY_GIT_USER": "git-user",
                "REPOSITORY_GIT_TOKEN": "git-secret-value",
            },
        ):
            repository = ConfiguredJiraRepositoryResolver(saved_config).for_issue(
                "APP-123"
            )
        self.assertEqual(
            repository.git.url,
            "https://git.corp.example/platform/service.git",
        )

    def test_save_requires_verified_cli_and_provider_connections(self):
        payload = {
            "backend": "codex_cli",
            "cli_authenticated": True,
            "jira_enabled": True,
            "jira_verified": False,
        }
        with patch("app.web.setup.shutil.which", return_value="codex.exe"):
            response = self.client.post("/api/setup/save", json=payload)

        self.assertEqual(response.status_code, 400)
        self.assertIn("Prueba la conexión Jira", response.json()["detail"])
        self.assertFalse(self.config_path.exists())

    def test_save_configures_linear_and_github_polling_without_persisting_tokens(self):
        payload = {
            "backend": "codex_cli",
            "cli_authenticated": True,
            "repository_verified": True,
            "repository_name": "service",
            "repository_local_path": "./service",
            "repository_url": "https://github.com/acme/service.git",
            "base_branch": "main",
            "workspace_root": "./workspaces",
            "linear_enabled": True,
            "linear_verified": True,
            "linear_endpoint": "https://api.linear.app/graphql",
            "linear_token": "linear-secret",
            "linear_team_id": "team-uuid",
            "linear_project_id": "project-uuid",
            "linear_ready_label": "agent-ready",
            "linear_poll_interval_seconds": 30,
            "github_enabled": True,
            "github_verified": True,
            "github_api_url": "https://api.github.com",
            "github_token": "github-secret",
            "github_owner": "acme",
            "github_repository": "service",
            "github_poll_interval_seconds": 60,
        }
        with patch("app.web.setup.shutil.which", return_value="codex.exe"):
            response = self.client.post("/api/setup/save", json=payload)

        self.assertEqual(response.status_code, 200, response.text)
        saved = json.loads(self.config_path.read_text(encoding="utf-8"))
        secret_file = (self.config_path.parent / ".env").read_text(encoding="utf-8")
        self.assertEqual(saved["linear"]["team_id"], "team-uuid")
        self.assertEqual(saved["linear"]["repositories"][0]["repository"], "service")
        self.assertEqual(saved["github"]["clone_url"], payload["repository_url"])
        self.assertNotIn("secret", self.config_path.read_text(encoding="utf-8"))
        self.assertIn("LINEAR_API_KEY=linear-secret", secret_file)
        self.assertIn("GITHUB_TOKEN=github-secret", secret_file)

    def test_check_cli_confirms_installation_and_authentication(self):
        class ProcessResult:
            returncode = 0
            stdout = "Codex CLI 1.2.3"
            stderr = ""

        with (
            patch("app.web.setup.shutil.which", return_value="codex.exe"),
            patch("app.web.setup.subprocess.run", return_value=ProcessResult()) as run,
        ):
            response = self.client.post(
                "/api/setup/check-cli", json={"backend": "codex_cli"}
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["installed"])
        self.assertTrue(response.json()["authenticated"])
        self.assertEqual(run.call_count, 2)

    def test_azure_codex_check_calls_deployment_without_exposing_key(self):
        class AzureResponse:
            status_code = 200

            @staticmethod
            def raise_for_status():
                return None

        key = "azure-key-do-not-return"
        payload = {
            "backend": "codex_cli",
            "codex_provider": "azure",
            "codex_base_url": "https://resource.openai.azure.com/",
            "codex_model": "deployment-name",
            "azure_openai_api_key": key,
        }
        with (
            patch("app.web.setup.shutil.which", return_value="codex.exe"),
            patch("app.web.setup._run_cli", return_value=(0, "Codex CLI 1.2.3", "")),
            patch("app.web.setup.httpx.post", return_value=AzureResponse()) as post,
        ):
            response = self.client.post("/api/setup/check-cli", json=payload)

        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["authenticated"])
        self.assertNotIn(key, response.text)
        self.assertEqual(
            post.call_args.args[0],
            "https://resource.openai.azure.com/openai/v1/responses",
        )
        self.assertEqual(post.call_args.kwargs["headers"], {"api-key": key})
        self.assertEqual(post.call_args.kwargs["json"]["model"], "deployment-name")
        self.assertEqual(post.call_args.kwargs["json"]["max_output_tokens"], 16)

    def test_save_configures_azure_codex_without_storing_key_in_json(self):
        payload = {
            "backend": "codex_cli",
            "codex_provider": "azure",
            "codex_base_url": "https://resource.openai.azure.com/",
            "codex_model": "deployment-name",
            "azure_openai_api_key": "azure-key-secret",
            "cli_authenticated": True,
            "linear_enabled": True,
            "linear_verified": True,
            "linear_endpoint": "https://api.linear.app/graphql",
            "linear_token": "linear-secret",
            "linear_team_id": "team-uuid",
            "linear_project_id": "",
            "linear_ready_label": "agent-ready",
            "linear_poll_interval_seconds": 30,
            "repository_verified": True,
            "repository_name": "service",
            "repository_local_path": "./service",
            "repository_url": "https://github.com/acme/service.git",
            "base_branch": "main",
            "workspace_root": "./workspaces",
        }
        with patch("app.web.setup.shutil.which", return_value="codex.exe"):
            response = self.client.post("/api/setup/save", json=payload)

        self.assertEqual(response.status_code, 200, response.text)
        saved = json.loads(self.config_path.read_text(encoding="utf-8"))
        secret_file = (self.config_path.parent / ".env").read_text(encoding="utf-8")
        self.assertEqual(
            saved["codex_cli"],
            {
                "provider": "azure",
                "base_url": "https://resource.openai.azure.com/openai/v1",
                "model": "deployment-name",
            },
        )
        self.assertNotIn("azure-key-secret", self.config_path.read_text(encoding="utf-8"))
        self.assertIn("AZURE_OPENAI_API_KEY=azure-key-secret", secret_file)

    def test_check_integration_uses_custom_instance_url(self):
        class SuccessfulResponse:
            status_code = 200

            @staticmethod
            def raise_for_status():
                return None

        with patch("app.web.setup.httpx.get", return_value=SuccessfulResponse()) as get:
            response = self.client.post(
                "/api/setup/check-integration",
                json={
                    "provider": "jira",
                    "base_url": "https://jira.corp.example/context",
                    "token": "test-token",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            get.call_args.args[0],
            "https://jira.corp.example/context/rest/api/2/myself",
        )

    def test_check_repository_uses_git_remote_without_shell(self):
        class GitResult:
            returncode = 0
            stdout = "abc123 refs/heads/main"
            stderr = ""

        with patch("app.web.setup.subprocess.run", return_value=GitResult()) as run:
            response = self.client.post(
                "/api/setup/check-repository",
                json={"url": "https://git.example.test/team/service.git"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["message"], "Remoto Git accesible.")
        self.assertEqual(
            run.call_args.args[0],
            [
                "git",
                "ls-remote",
                "--heads",
                "https://git.example.test/team/service.git",
            ],
        )
        self.assertIsNone(run.call_args.kwargs.get("shell"))

    def test_repository_options_list_every_repository_without_exposing_credentials(self):
        self.config_path.write_text(
            json.dumps(
                {
                    "workspace_root": "./workspaces",
                    "repositories": {
                        "service": {
                            "local_path": "./service",
                            "url": "https://git.example.test/service.git",
                            "base_branch": "main",
                            "credentials": {
                                "username_env": "SERVICE_USER",
                                "password_env": "SERVICE_TOKEN",
                            },
                        },
                        "frontend": {
                            "local_path": "./frontend",
                            "url": "https://git.example.test/frontend.git",
                            "base_branch": "develop",
                        },
                    },
                    "jira_projects": {"APP": {"repository": "frontend"}},
                }
            ),
            encoding="utf-8",
        )
        (self.config_path.parent / ".env").write_text(
            "SERVICE_USER=git-user\nSERVICE_TOKEN=private-token\n",
            encoding="utf-8",
        )

        response = self.client.get("/api/setup/options")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [repository["name"] for repository in response.json()["repositories"]],
            ["service", "frontend"],
        )
        self.assertTrue(response.json()["repositories"][0]["credentials_configured"])
        self.assertEqual(response.json()["jira"]["repository"], "frontend")
        self.assertNotIn("private-token", response.text)

    def test_repository_manager_saves_and_rejects_deletion_of_bound_or_last_repository(self):
        self.config_path.write_text(
            json.dumps(
                {
                    "workspace_root": "./workspaces",
                    "repositories": {
                        "service": {
                            "local_path": "./service",
                            "url": "https://git.example.test/service.git",
                            "base_branch": "main",
                        }
                    },
                    "jira_projects": {"APP": {"repository": "service"}},
                }
            ),
            encoding="utf-8",
        )
        saved = self.client.put(
            "/api/setup/repositories",
            json={
                "name": "frontend",
                "local_path": "./frontend",
                "url": "https://git.example.test/frontend.git",
                "base_branch": "develop",
                "verified": True,
            },
        )

        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["repository"]["name"], "frontend")
        self.assertIn("reinicia", saved.json()["message"].lower())
        self.assertEqual(
            self.client.delete("/api/setup/repositories/service").status_code,
            409,
        )
        self.assertEqual(
            self.client.delete("/api/setup/repositories/frontend").status_code,
            200,
        )
        last_repository = self.client.delete("/api/setup/repositories/service")
        self.assertEqual(last_repository.status_code, 409)
        self.assertIn("al menos un repositorio", last_repository.json()["detail"])

    def test_repository_manager_rejects_duplicate_local_paths(self):
        self.config_path.write_text(
            json.dumps(
                {
                    "workspace_root": "./workspaces",
                    "repositories": {
                        "service": {
                            "local_path": "./service",
                            "url": "https://git.example.test/service.git",
                            "base_branch": "main",
                        }
                    },
                }
            ),
            encoding="utf-8",
        )

        response = self.client.put(
            "/api/setup/repositories",
            json={
                "name": "frontend",
                "local_path": ".\\service",
                "url": "https://git.example.test/frontend.git",
                "base_branch": "main",
                "verified": True,
            },
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("carpeta local", response.json()["detail"])


if __name__ == "__main__":
    unittest.main()
