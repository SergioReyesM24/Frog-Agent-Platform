import ast
import tempfile
import unittest
from pathlib import Path

from app.__main__ import load_jira_repository_resolver
from app.integrations.trackers.jira.repository_routing import JiraRepositoryResolver


class JiraRepositoryResolverTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.config = {
            "workspace_root": str(self.root / "workspaces"),
            "repositories": {
                "backend": {
                    "forge": "github",
                    "forge_id": "R_backend",
                    "url": "https://github.example/acme/backend.git",
                    "local_path": str(self.root / "backend"),
                    "base_branch": "develop",
                }
            },
            "jira_projects": {
                "ENG": {"component_repositories": {"Backend API": "backend"}},
            },
        }

    def test_resolves_project_component_to_any_configured_git_remote(self):
        for forge, clone_url in (
            ("github", "https://github.example/acme/backend.git"),
            ("bitbucket", "https://bitbucket.example/scm/eng/backend.git"),
        ):
            with self.subTest(forge=forge):
                config = {
                    **self.config,
                    "repositories": {
                        "backend": {
                            **self.config["repositories"]["backend"],
                            "forge": forge,
                            "url": clone_url,
                        }
                    },
                }
                repository = JiraRepositoryResolver(config).for_issue(
                    "ENG-42", ("Backend API",)
                )
                self.assertEqual(repository.name, "backend")
                self.assertEqual(repository.git.url, clone_url)
                self.assertEqual(repository.git.base_branch, "develop")

    def test_missing_jira_projects_fails_with_migration_instruction(self):
        config = {**self.config}
        config.pop("jira_projects")
        for resolve in (
            lambda: JiraRepositoryResolver(config),
            lambda: load_jira_repository_resolver(config),
        ):
            with self.assertRaisesRegex(
                TypeError, "jira_projects must be configured as a mapping"
            ):
                resolve()

    def test_missing_project_binding_fails_clearly(self):
        resolver = JiraRepositoryResolver(self.config)
        with self.assertRaisesRegex(
            ValueError, "Configure jira_projects before processing this issue"
        ):
            resolver.for_issue("OPS-1")

    def test_jira_integration_has_no_bitbucket_imports(self):
        package = Path(__file__).resolve().parents[4] / "app" / "integrations" / "trackers" / "jira"
        for source in package.rglob("*.py"):
            tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    imported = [node.module or ""]
                else:
                    continue
                self.assertFalse(
                    any(name == "app.integrations.forges.bitbucket" or name.startswith("app.integrations.forges.bitbucket.") for name in imported),
                    f"Bitbucket import found in {source}",
                )


if __name__ == "__main__":
    unittest.main()
