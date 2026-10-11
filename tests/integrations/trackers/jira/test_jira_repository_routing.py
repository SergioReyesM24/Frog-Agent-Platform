import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from app.integrations.forges.bitbucket.client import (
    BitbucketCredentials,
    BitbucketRepository,
)
from app.integrations.trackers.jira.repository_routing import JiraRepositoryResolver
from app.repositories.catalog import default_python_test_command


class JiraRepositoryResolverTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.bitbucket = Mock()
        self.bitbucket.repository.return_value = BitbucketRepository(
            "IAGAVSEG",
            "iagavseg-seguros-ms-monitor",
            "https://bitbucket.example/scm/iagavseg/iagavseg-seguros-ms-monitor.git",
            "master",
        )
        self.resolver = JiraRepositoryResolver(
            {
                "workspace_root": str(self.root / "agent-workspaces"),
                "test_command": default_python_test_command(),
            },
            self.bitbucket,
            BitbucketCredentials("agent", "token"),
        )

    def test_resolves_repo_slug_and_existing_issue_branch(self):
        self.bitbucket.branches_for_issue.return_value = [
            "develop",
            "feature/IAGAVSEG-706-v2-monitor",
        ]

        repository = self.resolver.for_issue(
            "IAGAVSEG-706", ("iagavseg-seguros-ms-monitor",)
        )

        self.bitbucket.repository.assert_called_once_with(
            "IAGAVSEG", "iagavseg-seguros-ms-monitor"
        )
        self.bitbucket.branches_for_issue.assert_called_once_with(
            "IAGAVSEG", "iagavseg-seguros-ms-monitor", "IAGAVSEG-706"
        )
        self.assertEqual(repository.name, "iagavseg-seguros-ms-monitor")
        self.assertEqual(repository.git.base_branch, "develop")
        self.assertEqual(
            repository.git.url, self.bitbucket.repository.return_value.clone_url
        )
        self.assertEqual(repository.branch_name, "feature/IAGAVSEG-706-v2-monitor")
        self.assertEqual(repository.test_command, default_python_test_command())
        self.assertEqual(
            repository.git.repo,
            self.root
            / "agent-workspaces"
            / "repositories"
            / "IAGAVSEG"
            / "iagavseg-seguros-ms-monitor",
        )
        self.assertEqual(
            repository.git.workspace_root,
            self.root
            / "agent-workspaces"
            / "worktrees"
            / "IAGAVSEG"
            / "iagavseg-seguros-ms-monitor",
        )

    def test_selects_feature_branch_when_no_issue_branch_exists(self):
        self.bitbucket.branches_for_issue.return_value = [
            "develop",
            "master",
            "feature/IAGAVSEG-7060-unrelated",
        ]

        repository = self.resolver.for_issue(
            "IAGAVSEG-706", ("iagavseg-seguros-ms-monitor",)
        )

        self.assertEqual(repository.branch_name, "feature/IAGAVSEG-706")

    def test_uses_configured_jira_base_branch(self):
        self.bitbucket.branches_for_issue.return_value = []
        resolver = JiraRepositoryResolver(
            {
                "workspace_root": str(self.root / "agent-workspaces"),
                "jira": {"base_branch": "main"},
            },
            self.bitbucket,
            BitbucketCredentials("agent", "token"),
        )

        repository = resolver.for_issue(
            "IAGAVSEG-706", ("iagavseg-seguros-ms-monitor",)
        )

        self.assertEqual(repository.git.base_branch, "main")

    def test_rejects_invalid_configured_jira_base_branch(self):
        for base_branch in ("", "  ", "-invalid"):
            with (
                self.subTest(base_branch=base_branch),
                self.assertRaisesRegex(ValueError, "jira.base_branch"),
            ):
                JiraRepositoryResolver(
                    {
                        "workspace_root": str(self.root / "agent-workspaces"),
                        "jira": {"base_branch": base_branch},
                    },
                    self.bitbucket,
                    BitbucketCredentials("agent", "token"),
                )

        with self.assertRaisesRegex(TypeError, "jira.base_branch"):
            JiraRepositoryResolver(
                {
                    "workspace_root": str(self.root / "agent-workspaces"),
                    "jira": {"base_branch": None},
                },
                self.bitbucket,
                BitbucketCredentials("agent", "token"),
            )

    def test_rejects_missing_multiple_or_invalid_components(self):
        for components, message in (
            ((), "exactly one component"),
            (("repo-a", "repo-b"), "exactly one component"),
            (("Repository Name",), "lowercase Bitbucket repository slug"),
        ):
            with (
                self.subTest(components=components),
                self.assertRaisesRegex(ValueError, message),
            ):
                self.resolver.for_issue("IAGAVSEG-706", components)
        self.bitbucket.repository.assert_not_called()

    def test_rejects_ambiguous_issue_branches(self):
        self.bitbucket.branches_for_issue.return_value = [
            "feature/IAGAVSEG-706-one",
            "bugfix/IAGAVSEG-706-two",
        ]

        with self.assertRaisesRegex(ValueError, "Multiple Bitbucket branches"):
            self.resolver.for_issue("IAGAVSEG-706", ("iagavseg-seguros-ms-monitor",))


if __name__ == "__main__":
    unittest.main()
