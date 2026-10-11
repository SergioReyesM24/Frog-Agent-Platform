import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.__main__ import load_config, load_env, load_jira_repository_resolver, main
from app.domain import RunIdentity
from app.integrations.forges.bitbucket.client import BitbucketCredentials
from app.integrations.trackers.jira.client import JiraClient, JiraIssue
from app.integrations.trackers.jira.orchestrator import run
from app.integrations.trackers.jira.repository_routing import JiraRepositoryResolver
from app.repositories.catalog import default_python_test_command
from app.repositories.git.workspace import GitError, GitWorkspace
from app.repositories.namespace import scope_git_workspace
from app.runtime.process_runner import ProcessResult, ProcessRunner
from app.storage.persistence import RunStore

JIRA = JiraClient("https://jira.invalid", "test-token")


def git(*arguments, cwd):
    return subprocess.run(
        ["git", *arguments], cwd=cwd, capture_output=True, text=True, check=True
    )


class GitFlowTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.remote = self.root / "remote.git"
        self.seed = self.root / "seed"
        self.repo = self.root / "checkout"
        self.workspaces = self.root / "workspaces"
        git("init", "--bare", str(self.remote), cwd=self.root)
        git("init", "-b", "develop", str(self.seed), cwd=self.root)
        git("config", "user.email", "test@example.com", cwd=self.seed)
        git("config", "user.name", "Test", cwd=self.seed)
        (self.seed / "example.py").write_text("VALUE = 1\n", encoding="utf-8")
        (self.seed / ".gitignore").write_text(
            "__pycache__/\n.pytest_cache/\n.env\n.venv\n", encoding="utf-8"
        )
        (self.seed / "requirements.txt").write_text("", encoding="utf-8")
        git("add", ".", cwd=self.seed)
        git("commit", "-m", "Initial", cwd=self.seed)
        git("remote", "add", "origin", str(self.remote), cwd=self.seed)
        git("push", "-u", "origin", "develop", cwd=self.seed)
        self.backend = GitWorkspace(
            self.repo, "develop", self.workspaces, str(self.remote)
        )

    def jira_workspace(self, key):
        scoped = scope_git_workspace(
            self.backend, RunIdentity("jira", JIRA.connection_id, key)
        )
        workspace, branch = scoped.prepare(key)
        git("config", "user.email", "test@example.com", cwd=scoped.repo)
        git("config", "user.name", "Test", cwd=scoped.repo)
        return scoped, workspace, branch

    def test_load_env_accepts_uv_package_indexes(self):
        env_file = self.root / ".env"
        env_file.write_text(
            "UV_INDEX_URL=https://uv.invalid/simple\n"
            "UV_DEFAULT_INDEX=https://default.invalid/simple\n"
            "UV_EXTRA_INDEX_URL=https://extra.invalid/simple\n",
            encoding="utf-8",
        )

        with patch.dict(os.environ, {}, clear=True):
            load_env(env_file)
            self.assertEqual(os.environ["UV_INDEX_URL"], "https://uv.invalid/simple")
            self.assertEqual(
                os.environ["UV_DEFAULT_INDEX"], "https://default.invalid/simple"
            )
            self.assertEqual(
                os.environ["UV_EXTRA_INDEX_URL"], "https://extra.invalid/simple"
            )

    def test_load_env_accepts_elastic_credentials(self):
        env_file = self.root / ".env"
        env_file.write_text("ELASTIC_LOGS_TOKEN=private\n", encoding="utf-8")

        with patch.dict(os.environ, {}, clear=True):
            load_env(env_file)
            self.assertEqual(os.environ["ELASTIC_LOGS_TOKEN"], "private")

    def test_clone_fetch_and_reuse_without_discarding_changes(self):
        workspace, branch = self.backend.prepare("ABC-1")
        self.assertEqual(branch, "agent/ABC-1")
        self.assertEqual(
            git("remote", "get-url", "origin", cwd=self.repo).stdout.strip(),
            str(self.remote),
        )
        self.assertEqual(
            git("branch", "--show-current", cwd=workspace).stdout.strip(), branch
        )
        (workspace / "example.py").write_text("VALUE = 2\n", encoding="utf-8")
        self.assertEqual(self.backend.prepare("ABC-1"), (workspace, branch))
        self.assertEqual(
            (workspace / "example.py").read_text(encoding="utf-8"), "VALUE = 2\n"
        )
        git("worktree", "remove", "--force", str(workspace), cwd=self.repo)
        second, _ = self.backend.prepare("ABC-1")
        self.assertEqual(second, workspace)
        self.assertEqual(
            git("branch", "--show-current", cwd=second).stdout.strip(), branch
        )
        (self.seed / "new.py").write_text("VALUE = 3\n", encoding="utf-8")
        git("add", "new.py", cwd=self.seed)
        git("commit", "-m", "Update base", cwd=self.seed)
        git("push", "origin", "develop", cwd=self.seed)
        newer, _ = self.backend.prepare("ABC-2")
        self.assertTrue((newer / "new.py").exists())
        self.assertFalse((second / "new.py").exists())
        self.assertFalse((self.repo / "new.py").exists())

    def test_rejects_wrong_workspace_repository_and_remote(self):
        with self.assertRaisesRegex(GitError, "Invalid task identity"):
            self.backend.prepare("../escape")
        with self.assertRaisesRegex(GitError, "Repository does not exist"):
            GitWorkspace(self.repo, "develop", self.workspaces).prepare("ABC-1")
        with self.assertRaisesRegex(GitError, "workspace_root must be outside"):
            GitWorkspace(self.seed, "develop", self.seed / "nested").prepare("ABC-1")
        (self.workspaces / "ABC-1").mkdir(parents=True)
        with self.assertRaisesRegex(GitError, "not registered"):
            self.backend.prepare("ABC-1")
        with self.assertRaisesRegex(GitError, "origin does not match"):
            GitWorkspace(self.seed, "develop", self.workspaces, "incorrect").prepare(
                "ABC-2"
            )
        with self.assertRaises(GitError) as failure:
            GitWorkspace(
                self.root / "missing",
                "develop",
                self.workspaces,
                str(self.root / "unreachable.git"),
            ).prepare("ABC-2")
        self.assertEqual(failure.exception.phase, "clone")
        with self.assertRaises(GitError) as failure:
            GitWorkspace(self.seed, "missing", self.workspaces).prepare("ABC-2")
        self.assertEqual(failure.exception.phase, "fetch")

    def test_reuses_remote_ticket_branch_after_fresh_clone(self):
        git("checkout", "-b", "agent/ABC-9", cwd=self.seed)
        (self.seed / "example.py").write_text("VALUE = 9\n", encoding="utf-8")
        git("commit", "-am", "ABC-9: prior work", cwd=self.seed)
        git("push", "origin", "agent/ABC-9", cwd=self.seed)
        workspace, branch = self.backend.prepare("ABC-9")
        self.assertEqual(branch, "agent/ABC-9")
        self.assertEqual(
            (workspace / "example.py").read_text(encoding="utf-8"), "VALUE = 9\n"
        )
        self.assertEqual(
            git("rev-parse", "HEAD", cwd=workspace).stdout,
            git("rev-parse", "refs/heads/agent/ABC-9", cwd=self.remote).stdout,
        )

    def test_rejects_registered_worktree_on_a_different_branch(self):
        self.backend.prepare("ABC-2")
        wrong_workspace = self.workspaces / "ABC-1"
        git(
            "worktree",
            "add",
            "-b",
            "agent/ABC-3",
            str(wrong_workspace),
            "refs/remotes/origin/develop",
            cwd=self.repo,
        )
        with self.assertRaisesRegex(GitError, "does not use agent/ABC-1"):
            self.backend.prepare("ABC-1")
        self.assertEqual(
            git("branch", "--show-current", cwd=wrong_workspace).stdout.strip(),
            "agent/ABC-3",
        )

    def test_config_selects_repository_and_supports_existing_config(self):
        config = self.root / "config.json"
        config.write_text(
            json.dumps(
                {
                    "repositories": {
                        "first": {
                            "url": str(self.remote),
                            "local_path": str(self.repo),
                            "base_branch": "develop",
                        },
                        "second": {
                            "remote_url": str(self.remote),
                            "local_path": str(self.root / "second"),
                            "base_branch": "main",
                            "test_command": ["python", "-c", "pass"],
                        },
                    },
                    "workspace_root": str(self.workspaces),
                }
            ),
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "Select a repository"):
            load_config(config)
        backend, command = load_config(config, "first")
        self.assertEqual(backend.repo, self.repo)
        self.assertEqual(backend.url, str(self.remote))
        self.assertEqual(command, default_python_test_command())
        second, second_command = load_config(config, "second")
        self.assertEqual(second.url, str(self.remote))
        self.assertEqual(second_command, ["python", "-c", "pass"])
        with self.assertRaisesRegex(ValueError, "Unknown repository"):
            load_config(config, "missing")
        config.write_text(
            json.dumps(
                {
                    "repository": {"path": str(self.seed), "base_branch": "develop"},
                    "workspace_root": str(self.workspaces),
                }
            ),
            encoding="utf-8",
        )
        self.assertIsNone(load_config(config)[0].url)

    def test_jira_repository_resolver_uses_bitbucket_configuration(self):
        credentials = BitbucketCredentials("agent", "token")
        with (
            patch(
                "app.__main__.load_bitbucket_config",
                return_value=("https://bitbucket.example", 60, self.root / "cache"),
            ),
            patch("app.__main__.BitbucketCredentials.load", return_value=credentials),
        ):
            resolver = load_jira_repository_resolver(
                {
                    "workspace_root": str(self.workspaces),
                    "bitbucket": {"base_url": "https://bitbucket.example"},
                }
            )

        self.assertIsInstance(resolver, JiraRepositoryResolver)
        with self.assertRaisesRegex(ValueError, "bitbucket.base_url"):
            load_jira_repository_resolver({"workspace_root": str(self.workspaces)})

    def test_main_uses_dynamic_resolver_without_repository_option(self):
        config_path = self.root / "config.json"
        config_path.write_text("{}", encoding="utf-8")
        config = {"workspace_root": str(self.workspaces), "bitbucket": {}}
        resolver = object()
        with (
            patch("sys.argv", ["app", "IAGAVSEG-706", "--config", str(config_path)]),
            patch("app.__main__.load_env"),
            patch("app.__main__.load_configuration", return_value=config),
            patch("app.__main__.JiraClient.from_environment", return_value=JIRA),
            patch("app.__main__.open_run_store", return_value=object()),
            patch(
                "app.__main__.load_jira_repository_resolver", return_value=resolver
            ) as resolve,
            patch("app.__main__.run", return_value=True) as run_issue,
        ):
            self.assertEqual(main(), 0)

        resolve.assert_called_once_with(config)
        self.assertIs(run_issue.call_args.args[1], resolver)

    def test_commit_push_and_rerun_without_new_commit(self):
        workspace, _ = self.backend.prepare("ABC-1")
        git("config", "user.email", "test@example.com", cwd=workspace)
        git("config", "user.name", "Test", cwd=workspace)
        (workspace / "example.py").write_text("VALUE = 2\n", encoding="utf-8")
        (workspace / "a space.py").write_text("NEW = 1\n", encoding="utf-8")
        changed, diff = self.backend.inspect(workspace)
        self.assertEqual(changed, ["example.py", "a space.py"])
        self.assertIn("VALUE = 2", diff)
        sha, output = self.backend.publish(workspace, "ABC-1", "Change\nvalue")
        self.assertEqual(
            git("rev-parse", "refs/heads/agent/ABC-1", cwd=self.remote).stdout.strip(),
            sha,
        )
        self.assertIn("origin", output)
        self.assertEqual(git("status", "--porcelain", cwd=workspace).stdout, "")
        self.assertTrue(self.backend.has_ticket_commits(workspace))
        sha_again, _ = self.backend.publish(workspace, "ABC-1", "Change value")
        self.assertEqual(sha_again, sha)
        self.assertEqual(
            git("log", "-1", "--format=%s", cwd=workspace).stdout.strip(),
            "[ABC-1] Change value",
        )

    def test_push_failure_preserves_commit(self):
        workspace, _ = self.backend.prepare("ABC-1")
        git("config", "user.email", "test@example.com", cwd=workspace)
        git("config", "user.name", "Test", cwd=workspace)
        (workspace / "example.py").write_text("VALUE = 2\n", encoding="utf-8")
        git(
            "remote",
            "set-url",
            "--push",
            "origin",
            str(self.root / "missing.git"),
            cwd=self.repo,
        )
        with self.assertRaises(GitError) as failure:
            self.backend.publish(workspace, "ABC-1", "Change value")
        self.assertEqual(failure.exception.phase, "push")
        self.assertTrue(self.backend.has_ticket_commits(workspace))
        self.assertEqual(git("status", "--porcelain", cwd=workspace).stdout, "")

    def test_run_reports_push_failure_and_retries_existing_commit(self):
        scoped, workspace, branch = self.jira_workspace("ABC-4")
        (workspace / "example.py").write_text("VALUE = 4\n", encoding="utf-8")
        git(
            "remote",
            "set-url",
            "--push",
            "origin",
            str(self.root / "missing.git"),
            cwd=scoped.repo,
        )
        real_process_run = ProcessRunner.run

        async def execute(runner, request):
            if request.executable == "codex.cmd":
                return ProcessResult(0, "", "", 0.0)
            return await real_process_run(runner, request)

        with (
            patch("app.agents.backend.shutil.which", return_value="codex.cmd"),
            patch(
                "app.integrations.trackers.jira.client.JiraClient.fetch_issue",
                return_value=JiraIssue(
                    "ABC-4", "Change value", "Update example", "Task", ()
                ),
            ),
            patch("app.integrations.trackers.jira.client.JiraClient.comment_on_issue") as comment,
            patch.object(ProcessRunner, "run", execute),
        ):
            self.assertFalse(
                run(
                    "ABC-4",
                    self.backend,
                    [default_python_test_command()[0], "-c", "pass"],
                    jira_client=JIRA,
                )
            )
            self.assertIn("Phase: push", comment.call_args.args[1])
            self.assertIn("commit retained:", comment.call_args.args[1])
            sha = git("rev-parse", "HEAD", cwd=workspace).stdout
            git(
                "remote", "set-url", "--push", "origin", str(self.remote), cwd=scoped.repo
            )
            self.assertTrue(
                run(
                    "ABC-4",
                    self.backend,
                    [default_python_test_command()[0], "-c", "pass"],
                    jira_client=JIRA,
                )
            )
            self.assertIn("Execution: SUCCESS", comment.call_args.args[1])
            self.assertTrue(workspace.exists())
            self.assertEqual(
                git("rev-parse", f"refs/heads/{branch}", cwd=self.remote).stdout, sha
            )
            self.assertEqual(
                git("rev-parse", f"refs/heads/{branch}", cwd=scoped.repo).stdout, sha
            )
            recreated, _ = scoped.prepare("ABC-4")
            self.assertEqual(git("rev-parse", "HEAD", cwd=recreated).stdout, sha)
            history = RunStore(
                self.workspaces / "data" / "orchestrator.db"
            ).find_latest_run("jira", "ABC-4", connection_id=JIRA.connection_id)
            self.assertEqual(history["events"][-2]["type"], "commit_created")
            self.assertEqual(history["events"][-2]["payload"]["sha"], sha.strip())
            self.assertTrue(history["events"][-2]["payload"]["existing"])
            self.assertEqual(history["events"][-1]["type"], "push_completed")

    def test_run_comments_after_real_test_and_push(self):
        (self.seed / "test_example.py").write_text(
            "from example import VALUE\n\ndef test_value():\n    assert VALUE == 2\n",
            encoding="utf-8",
        )
        git("add", "test_example.py", cwd=self.seed)
        git("commit", "-m", "Add verification", cwd=self.seed)
        git("push", "origin", "develop", cwd=self.seed)
        self.backend.prepare("ABC-1")
        scoped, workspace, branch = self.jira_workspace("ABC-1")
        parent_env = self.repo / ".env.agent"
        parent_env.write_text("E2E_ENDPOINT=https://test.invalid\n", encoding="utf-8")
        real_process_run = ProcessRunner.run

        async def execute(runner, request):
            if request.executable == "codex.cmd":
                workspace = request.cwd
                self.assertEqual(workspace, scoped.workspace_root / "ABC-1")
                self.assertEqual(
                    (workspace / ".env").read_text(encoding="utf-8"),
                    "E2E_ENDPOINT=https://test.invalid\n",
                )
                self.assertNotIn("JIRA_TOKEN", request.env)
                self.assertIn("Set value to 2", request.stdin)
                (workspace / "example.py").write_text("VALUE = 2\n", encoding="utf-8")
                (workspace / ".env").write_text(
                    "E2E_ENDPOINT=https://agent-local.invalid\n", encoding="utf-8"
                )
                return ProcessResult(0, "Codex stdout\n", "", 0.0)
            if request.args[:2] == ["-m", "venv"]:
                self.assertNotIn("JIRA_TOKEN", request.env)
                self.assertNotIn("JIRA_URL", request.env)
            if request.args[:2] == ["--system-certs", "pip"]:
                self.assertNotIn("JIRA_TOKEN", request.env)
                self.assertNotIn("PIP_INDEX_URL", request.env)
            if Path(request.executable).resolve() == (
                request.cwd / default_python_test_command()[0]
            ).resolve() and request.args[:1] == ["-c"]:
                self.assertNotIn("JIRA_TOKEN", request.env)
                self.assertNotIn("PIP_INDEX_URL", request.env)
                self.assertEqual(
                    (request.cwd / ".env").read_text(encoding="utf-8"),
                    "E2E_ENDPOINT=https://agent-local.invalid\n",
                )
            return await real_process_run(runner, request)

        with (
            patch.dict(os.environ, {"JIRA_TOKEN": "secret"}),
            patch("app.agents.backend.shutil.which", return_value="codex.cmd"),
            patch(
                "app.integrations.trackers.jira.client.JiraClient.fetch_issue",
                return_value=JiraIssue(
                    "ABC-1", "Set value to 2", "Update example", "Task", ()
                ),
            ),
            patch("app.integrations.trackers.jira.client.JiraClient.comment_on_issue") as comment,
            patch.object(ProcessRunner, "run", execute),
        ):
            comment.side_effect = lambda *_: self.assertTrue(
                (workspace / ".env").is_file()
            )
            self.assertTrue(
                run(
                    "ABC-1",
                    self.backend,
                    [
                        default_python_test_command()[0],
                        "-c",
                        "from example import VALUE; assert VALUE == 2",
                    ],
                    jira_client=JIRA,
                )
            )
        report = comment.call_args.args[1]
        self.assertIn("Execution: SUCCESS", report)
        self.assertIn("Tests: PASS", report)
        self.assertIn("Push: SUCCESS", report)
        self.assertIn("Commit:", report)
        self.assertTrue(workspace.exists())
        self.assertEqual(
            parent_env.read_text(encoding="utf-8"),
            "E2E_ENDPOINT=https://test.invalid\n",
        )
        self.assertEqual(
            git("rev-parse", f"refs/heads/{branch}", cwd=scoped.repo).stdout,
            git("rev-parse", f"refs/heads/{branch}", cwd=self.remote).stdout,
        )
        self.assertNotIn(
            ".env",
            git(
                "ls-tree",
                "-r",
                "--name-only",
                f"refs/heads/{branch}",
                cwd=self.remote,
            ).stdout.splitlines(),
        )

    def test_tests_cannot_add_unreviewed_files(self):
        _, workspace, _ = self.jira_workspace("ABC-1")
        real_process_run = ProcessRunner.run

        async def execute(runner, request):
            if request.executable == "codex.cmd":
                (request.cwd / "example.py").write_text("VALUE = 2\n", encoding="utf-8")
                return ProcessResult(0, "", "", 0.0)
            if Path(request.executable).resolve() == (
                request.cwd / default_python_test_command()[0]
            ).resolve() and request.args[:1] == ["-c"]:
                (request.cwd / "generated.txt").write_text("output", encoding="utf-8")
                return ProcessResult(0, "", "", 0.0)
            return await real_process_run(runner, request)

        with (
            patch("app.agents.backend.shutil.which", return_value="codex.cmd"),
            patch(
                "app.integrations.trackers.jira.client.JiraClient.fetch_issue",
                return_value=JiraIssue(
                    "ABC-1", "Change value", "Update example", "Task", ()
                ),
            ),
            patch("app.integrations.trackers.jira.client.JiraClient.comment_on_issue") as comment,
            patch.object(ProcessRunner, "run", execute),
        ):
            self.assertFalse(
                run(
                    "ABC-1",
                    self.backend,
                    [default_python_test_command()[0], "-c", "pass"],
                    jira_client=JIRA,
                )
            )
        self.assertIn("Phase: verification", comment.call_args.args[1])
        self.assertTrue((workspace / "generated.txt").exists())

    def test_run_preserves_changes_on_test_failure_only(self):
        real_process_run = ProcessRunner.run
        for key, codex_exit, change, test_exit, phase, published in (
            ("ABC-1", 1, True, 0, "Codex", False),
            ("ABC-2", 0, True, 1, "tests", True),
            ("ABC-3", 0, False, 0, "verification", False),
        ):
            with self.subTest(key=key):
                _scoped, workspace, branch = self.jira_workspace(key)

                async def execute(
                    runner,
                    request,
                    *,
                    codex_exit=codex_exit,
                    change=change,
                    test_exit=test_exit,
                ):
                    if request.executable == "codex.cmd":
                        if change:
                            (request.cwd / "example.py").write_text(
                                "VALUE = 2\n", encoding="utf-8"
                            )
                        return ProcessResult(codex_exit, "", "", 0.0)
                    if request.args[:2] == ["-m", "venv"] or request.args[:2] == [
                        "--system-certs",
                        "pip",
                    ]:
                        return await real_process_run(runner, request)
                    if request.args[:1] == ["-c"]:
                        return ProcessResult(test_exit, "", "", 0.0)
                    self.fail("Unexpected process")

                with (
                    patch("app.agents.backend.shutil.which", return_value="codex.cmd"),
                    patch(
                        "app.integrations.trackers.jira.client.JiraClient.fetch_issue",
                        return_value=JiraIssue(
                            key, "Change value", "Update example", "Task", ()
                        ),
                    ),
                    patch("app.integrations.trackers.jira.client.JiraClient.comment_on_issue") as comment,
                    patch.object(ProcessRunner, "run", execute),
                ):
                    self.assertFalse(
                        run(
                            key,
                            self.backend,
                            [default_python_test_command()[0], "-c", "pass"],
                            jira_client=JIRA,
                        )
                    )
                self.assertIn(f"Phase: {phase}", comment.call_args.args[1])
                ref_exists = (
                    subprocess.run(
                        ["git", "show-ref", "--verify", f"refs/heads/{branch}"],
                        cwd=self.remote,
                        capture_output=True,
                        check=False,
                    ).returncode
                    == 0
                )
                self.assertEqual(ref_exists, published)
                if published:
                    self.assertIn("Commit:", comment.call_args.args[1])
                    self.assertIn("Push: SUCCESS", comment.call_args.args[1])
                self.assertEqual(
                    git("status", "--porcelain", cwd=workspace).stdout
                    != "",
                    change and not published,
                )


if __name__ == "__main__":
    unittest.main()
