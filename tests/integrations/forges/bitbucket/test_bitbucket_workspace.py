import os
import subprocess
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

from app.integrations.forges.bitbucket.client import (
    BitbucketCredentials,
    PullRequestContext,
    PullRequestRef,
)
from app.integrations.forges.bitbucket.workspace import BitbucketWorkspace


def git(*arguments: str, cwd: Path) -> str:
    return subprocess.run(
        ["git", *arguments],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


class BitbucketWorkspaceTest(unittest.TestCase):
    def test_provider_credentials_are_converted_once_for_real_git_authentication(self):
        # Do not mock the provider adapter: a double conversion used to access
        # .token on neutral GitCredentials and fail before running any Git command.
        with self.workspace._git_auth_environment() as environment:
            self.assertEqual(environment["GIT_USERNAME"], "reviewer")
            self.assertEqual(environment["GIT_PASSWORD"], "token")
            result = subprocess.run(
                ["git", "credential", "fill"], input="protocol=https\nhost=git.example\n\n",
                capture_output=True, text=True, env=environment, check=True,
            )
            self.assertIn("username=reviewer", result.stdout)
            self.assertIn("password=token", result.stdout)

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.remote = self.root / "remote"
        self.seed = self.root / "seed"
        git("init", "-b", "main", str(self.seed), cwd=self.root)
        git("config", "user.email", "test@example.com", cwd=self.seed)
        git("config", "user.name", "Test", cwd=self.seed)
        (self.seed / ".gitignore").write_text(".env\n", encoding="utf-8")
        (self.seed / "src.py").write_text("value = 1\n", encoding="utf-8")
        git("add", ".gitignore", "src.py", cwd=self.seed)
        git("commit", "-m", "initial", cwd=self.seed)
        self.head = git("rev-parse", "HEAD", cwd=self.seed)
        self.env_file = self.seed / ".env"
        self.env_file.write_text("SECRET=should-not-be-copied\n", encoding="utf-8")
        self.context = PullRequestContext(
            PullRequestRef("PAY", "payments-api", 42, "https://bb/pr/42"),
            {
                "state": "OPEN",
                "fromRef": {
                    "id": "refs/heads/topic",
                    "displayId": "topic",
                    "latestCommit": self.head,
                    "repository": {"slug": "payments-api"},
                },
                "toRef": {
                    "id": "refs/heads/main",
                    "displayId": "main",
                    "latestCommit": self.head,
                    "repository": {"slug": "payments-api"},
                },
            },
            [],
            [],
            [],
        )
        self.workspace = BitbucketWorkspace(
            self.root / "review-cache",
            BitbucketCredentials("reviewer", "token"),
            connection_id="https://bb.example.test",
        )

    def test_prepares_exact_detached_commit_without_parent_env_and_removes_worktree(
        self,
    ):
        environment = os.environ.copy()
        with (
            patch.object(self.workspace, "_clone_url", return_value=str(self.seed)),
            patch.object(
                self.workspace,
                "_git_auth_environment",
                return_value=nullcontext(environment),
            ),
        ):
            worktree, mirror = self.workspace.prepare(self.context)
            self.assertEqual(git("rev-parse", "HEAD", cwd=worktree), self.head)
            self.assertEqual(
                git("rev-parse", "--abbrev-ref", "HEAD", cwd=worktree), "HEAD"
            )
            self.assertFalse((worktree / ".env").exists())
            self.assertTrue(mirror.is_dir())
            self.workspace.remove(self.context.ref)

        self.assertFalse(worktree.exists())
        self.assertTrue(mirror.exists())
        self.assertEqual(
            self.env_file.read_text(encoding="utf-8"), "SECRET=should-not-be-copied\n"
        )

    def test_committed_fix_adopts_legacy_mirror_before_push_retry(self):
        git("branch", "topic", self.head, cwd=self.seed)
        legacy = self.workspace._legacy_mirror_path(self.context.ref)
        git("clone", "--mirror", str(self.seed), str(legacy), cwd=self.root)
        git("config", "user.name", "Test", cwd=legacy)
        git("config", "user.email", "test@example.invalid", cwd=legacy)
        tree = git("rev-parse", f"{self.head}^{{tree}}", cwd=legacy)
        message = "fix: apply PR #42 finding 7"
        sha = git("commit-tree", tree, "-p", self.head, "-m", message, cwd=legacy)
        git("update-ref", "refs/agent-fixes/42/7", sha, cwd=legacy)
        environment = os.environ.copy()
        with (
            patch.object(self.workspace, "_clone_url", return_value=str(self.seed)),
            patch.object(self.workspace, "fix_commit_policy", return_value=message),
            patch.object(
                self.workspace,
                "_git_auth_environment",
                return_value=nullcontext(environment),
            ),
        ):
            prepared = self.workspace.prepare_fix_commit(self.context, sha, 7)
            self.assertEqual(prepared, sha)
            scoped_mirror = self.workspace._mirror_path(self.context.ref)
            self.assertEqual(
                git("cat-file", "-e", f"{sha}^{{commit}}", cwd=scoped_mirror), ""
            )
            self.workspace.push_fix(self.context, sha)

        self.assertEqual(git("rev-parse", "topic", cwd=self.seed), sha)
        self.assertTrue(legacy.is_dir())


if __name__ == "__main__":
    unittest.main()
