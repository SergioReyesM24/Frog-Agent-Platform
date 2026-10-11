import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.integrations.trackers.jira.repository_routing import (
    ConfiguredJiraRepositoryResolver,
)
from app.repositories.catalog import default_python_test_command
from app.repositories.git.workspace import GitWorkspace


class RepositoryResolverTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.config = {
            "workspace_root": str(self.root / "workspaces"),
            "test_command": default_python_test_command(),
            "repositories": {
                "backend": {
                    "url": "git@example.com:backend.git",
                    "local_path": str(self.root / "backend"),
                    "base_branch": "develop",
                },
                "frontend": {
                    "remote_url": "git@example.com:frontend.git",
                    "local_path": str(self.root / "frontend"),
                    "base_branch": "main",
                    "test_command": ["npm", "test"],
                },
            },
            "jira_projects": {
                "IAGAVSEG": {"repository": "backend"},
                "WEB": {"repository": "frontend"},
                "DYNAMIC": {
                    "component_repositories": {
                        "Backend API": "backend",
                        "Web UI": "frontend",
                    }
                },
            },
        }

    def test_resolves_projects_without_running_git(self):
        with patch("subprocess.run", side_effect=AssertionError("Git was invoked")):
            resolver = ConfiguredJiraRepositoryResolver(self.config)
            backend = resolver.for_issue("IAGAVSEG-723")
            frontend = resolver.for_issue("WEB-5")

        self.assertEqual(backend.name, "backend")
        self.assertIsInstance(backend.git, GitWorkspace)
        self.assertEqual(backend.git.repo, self.root / "backend")
        self.assertEqual(backend.git.workspace_root, self.root / "workspaces")
        self.assertEqual(backend.git.base_branch, "develop")
        self.assertEqual(backend.git.url, "git@example.com:backend.git")
        self.assertEqual(backend.test_command, default_python_test_command())
        self.assertFalse((self.root / "backend").exists())
        self.assertEqual(frontend.name, "frontend")
        self.assertEqual(frontend.git.base_branch, "main")
        self.assertEqual(frontend.git.url, "git@example.com:frontend.git")
        self.assertEqual(frontend.test_command, ["npm", "test"])

    def test_loads_json_path_and_defaults_test_command(self):
        del self.config["test_command"]
        path = self.root / "config.json"
        path.write_text(json.dumps(self.config), encoding="utf-8")
        resolver = ConfiguredJiraRepositoryResolver(path)
        self.assertEqual(
            resolver.for_issue("IAGAVSEG-1").test_command,
            default_python_test_command(),
        )
        self.assertEqual(resolver.for_issue("WEB-1").test_command, ["npm", "test"])

    def test_rejects_unknown_project_and_invalid_issue_key(self):
        resolver = ConfiguredJiraRepositoryResolver(self.config)
        with self.assertRaisesRegex(
            ValueError, "No repository configured for Jira project: OTHER"
        ):
            resolver.for_issue("OTHER-1")
        with self.assertRaisesRegex(ValueError, "Invalid Jira issue key"):
            resolver.for_issue("../IAGAVSEG-1")

    def test_routes_by_exactly_one_jira_component(self):
        resolver = ConfiguredJiraRepositoryResolver(self.config)

        backend = resolver.for_issue("DYNAMIC-1", ("Backend API",))
        frontend = resolver.for_issue("DYNAMIC-2", ("Web UI",))

        self.assertEqual(backend.name, "backend")
        self.assertEqual(frontend.name, "frontend")
        self.assertEqual(frontend.test_command, ["npm", "test"])

    def test_component_route_requires_one_known_component(self):
        resolver = ConfiguredJiraRepositoryResolver(self.config)
        for components, expected_message in (
            ((), "exactly one component"),
            (("Backend API", "Web UI"), "exactly one component"),
            (("Unknown",), "No repository configured for Jira component"),
        ):
            with (
                self.subTest(components=components),
                self.assertRaisesRegex(ValueError, expected_message),
            ):
                resolver.for_issue("DYNAMIC-3", components)

    def test_component_route_rejects_unknown_repository_alias(self):
        self.config["jira_projects"]["DYNAMIC"]["component_repositories"][
            "Backend API"
        ] = "missing"
        with self.assertRaisesRegex(
            ValueError, "maps component Backend API to unknown repository: missing"
        ):
            ConfiguredJiraRepositoryResolver(self.config)

    def test_project_cannot_mix_static_and_component_routing(self):
        self.config["jira_projects"]["DYNAMIC"]["repository"] = "backend"
        with self.assertRaisesRegex(ValueError, "cannot define both repository"):
            ConfiguredJiraRepositoryResolver(self.config)

    def test_rejects_missing_mapped_repository(self):
        self.config["jira_projects"]["IAGAVSEG"]["repository"] = "missing"
        with self.assertRaisesRegex(
            ValueError, "IAGAVSEG refers to unknown repository: missing"
        ):
            ConfiguredJiraRepositoryResolver(self.config)

    def test_rejects_invalid_configuration(self):
        invalid_settings = (
            ("workspace_root", None, ValueError, "workspace_root"),
            ("repositories", [], TypeError, "repositories"),
            ("repositories", {}, ValueError, "repositories"),
            ("jira_projects", None, TypeError, "jira_projects"),
            ("test_command", [], ValueError, "test_command"),
        )
        for field, value, error_type, error in invalid_settings:
            with self.subTest(field=field):
                config = {**self.config, field: value}
                with self.assertRaisesRegex(error_type, error):
                    ConfiguredJiraRepositoryResolver(config)

        with self.assertRaisesRegex(TypeError, "Configuration must be a JSON object"):
            ConfiguredJiraRepositoryResolver([])
        with self.assertRaisesRegex(
            TypeError, "repositories.backend must be an object"
        ):
            ConfiguredJiraRepositoryResolver(
                {
                    **self.config,
                    "repositories": {**self.config["repositories"], "backend": []},
                }
            )

        for field, value in (
            ("local_path", ""),
            ("base_branch", "-invalid"),
            ("url", ""),
            ("test_command", "pytest"),
        ):
            with self.subTest(repository_field=field):
                config = {
                    **self.config,
                    "repositories": {**self.config["repositories"]},
                }
                config["repositories"]["backend"] = {
                    **self.config["repositories"]["backend"],
                    field: value,
                }
                with self.assertRaisesRegex(
                    ValueError, f"repositories.backend.{field}"
                ):
                    ConfiguredJiraRepositoryResolver(config)

        self.config["jira_projects"]["IAGAVSEG"] = {"repository": ""}
        with self.assertRaisesRegex(ValueError, "jira_projects.IAGAVSEG.repository"):
            ConfiguredJiraRepositoryResolver(self.config)

    def test_rejects_conflicting_url_aliases_and_malformed_json(self):
        self.config["repositories"]["backend"]["remote_url"] = (
            "git@example.com:other.git"
        )
        with self.assertRaisesRegex(ValueError, "url and remote_url must match"):
            ConfiguredJiraRepositoryResolver(self.config)
        path = self.root / "config.json"
        path.write_text("{broken", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Expecting property name"):
            ConfiguredJiraRepositoryResolver(path)


if __name__ == "__main__":
    unittest.main()
