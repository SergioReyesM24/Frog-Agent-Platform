import os
import subprocess
import tempfile
import traceback
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.domain import RunIdentity
from app.repositories.git.execution import GitCommandResult
from app.repositories.git.workspace import GitError, GitWorkspace
from app.repositories.namespace import scope_git_workspace
from app.workflows.tasks import execute_task


def git(*arguments: str, cwd: Path) -> str:
    return subprocess.run(
        ["git", *arguments], cwd=cwd, capture_output=True, text=True, check=True
    ).stdout.strip()


class GitWorkspaceTest(unittest.TestCase):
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
        (self.seed / ".gitignore").write_text(".env\n", encoding="utf-8")
        (self.seed / "example.txt").write_text("base\n", encoding="utf-8")
        git("add", ".gitignore", "example.txt", cwd=self.seed)
        git("commit", "-m", "Initial", cwd=self.seed)
        git("remote", "add", "origin", str(self.remote), cwd=self.seed)
        git("push", "origin", "develop", cwd=self.seed)
        self.backend = GitWorkspace(
            self.repo, "develop", self.workspaces, str(self.remote)
        )

    def test_phases_clone_fetch_and_reuse_dirty_local_branch(self):
        phases = []
        workspace, branch = self.backend.prepare("ABC-1", phases.append)
        self.assertEqual(phases, ["repository", "clone", "fetch", "branch", "worktree"])
        self.assertEqual(branch, "agent/ABC-1")
        original_head = git("rev-parse", "HEAD", cwd=workspace)
        (workspace / "pending.txt").write_text("do not remove\n", encoding="utf-8")

        phases.clear()
        self.assertEqual(
            self.backend.prepare("ABC-1", phases.append), (workspace, branch)
        )
        self.assertEqual(phases, ["repository", "fetch", "branch", "worktree"])
        self.assertEqual(git("rev-parse", "HEAD", cwd=workspace), original_head)
        self.assertEqual((workspace / "pending.txt").read_text(), "do not remove\n")
        self.assertEqual(
            git("branch", "--list", branch, cwd=self.repo).count(branch), 1
        )

        (self.seed / "later.txt").write_text("new base\n", encoding="utf-8")
        git("add", "later.txt", cwd=self.seed)
        git("commit", "-m", "Update base", cwd=self.seed)
        git("push", "origin", "develop", cwd=self.seed)
        new_workspace, _ = self.backend.prepare("ABC-2", phases.append)
        self.assertTrue((new_workspace / "later.txt").exists())
        self.assertFalse((workspace / "later.txt").exists())
        self.assertTrue((workspace / "pending.txt").exists())

    def test_pinned_base_commit_survives_remote_branch_advancing(self):
        pinned = self.backend.resolve_commit_sha("develop")
        (self.seed / "later.txt").write_text("later base\n", encoding="utf-8")
        git("add", "later.txt", cwd=self.seed)
        git("commit", "-m", "Advance base", cwd=self.seed)
        git("push", "origin", "develop", cwd=self.seed)

        workspace, _branch = self.backend.prepare(
            "PINNED-1", start_commit_sha=pinned
        )

        self.assertEqual(git("rev-parse", "HEAD", cwd=workspace), pinned)
        self.assertFalse((workspace / "later.txt").exists())

    def test_pinned_base_does_not_rewind_a_retained_local_branch(self):
        base = self.backend.resolve_commit_sha("develop")
        workspace, branch = self.backend.prepare("LOCAL-1")
        git("config", "user.email", "worker@example.test", cwd=workspace)
        git("config", "user.name", "Worker", cwd=workspace)
        (workspace / "retained.txt").write_text("local checkpoint\n", encoding="utf-8")
        git("add", "retained.txt", cwd=workspace)
        git("commit", "-m", "LOCAL-1: retained checkpoint", cwd=workspace)
        retained_head = git("rev-parse", "HEAD", cwd=workspace)
        self.backend.remove_worktree(workspace, "LOCAL-1", branch)

        resumed, resumed_branch = self.backend.prepare(
            "LOCAL-1", start_commit_sha=base, remote_head_observed=False
        )

        self.assertEqual(resumed_branch, branch)
        self.assertEqual(git("rev-parse", "HEAD", cwd=resumed), retained_head)
        self.assertTrue((resumed / "retained.txt").is_file())

    def test_opaque_task_identity_is_safe_and_uses_generic_branch_policy(self):
        task_id = "run-7e2ab2"
        workspace, branch = self.backend.prepare(task_id)

        self.assertEqual(workspace, self.workspaces / task_id)
        self.assertEqual(branch, f"agent/{task_id}")

        for unsafe_id in ("../escape", "nested/task", ".", "-leading"):
            with self.subTest(task_id=unsafe_id), self.assertRaises(GitError):
                self.backend.prepare(unsafe_id)

    @unittest.skipUnless(os.name == "nt", "Verifies Git for Windows long path support")
    def test_windows_longpaths_supports_nested_connection_branch_refs(self):
        nested = Path(
            *(f"directory-{index}-" + "x" * 24 for index in range(5)),
            "payload.txt",
        )
        source = self.seed / nested
        source.parent.mkdir(parents=True)
        source.write_text("long path base\n", encoding="utf-8")
        git("add", str(nested), cwd=self.seed)
        git("commit", "-m", "Add a deeply nested file", cwd=self.seed)
        git("push", "origin", "develop", cwd=self.seed)

        identity = RunIdentity("jira", "https://jira.invalid", "ISSUE-1")
        backend = scope_git_workspace(self.backend, identity)
        workspace, branch = backend.prepare("ISSUE-1")
        branch_lock = (
            backend.repo / ".git" / "refs" / "heads" / Path(*branch.split("/"))
        )
        branch_lock = branch_lock.with_name(branch_lock.name + ".lock")
        deep_worktree_path = workspace / nested
        self.assertLessEqual(len(str(branch_lock)), 260)
        self.assertGreater(len(str(deep_worktree_path)), 260)
        self.assertEqual(
            backend._git(
                backend.repo, "check", "config", "--get", "core.longpaths"
            ).stdout.strip(),
            "true",
        )
        self.assertEqual(
            deep_worktree_path.read_text(encoding="utf-8"), "long path base\n"
        )
        git("config", "user.email", "long-path-test@example.com", cwd=workspace)
        git("config", "user.name", "Long Path Test", cwd=workspace)
        deep_worktree_path.write_text("long path commit\n", encoding="utf-8")
        sha, _output = backend.publish(workspace, "ISSUE-1", "Change long path file")

        self.assertEqual(branch, backend.default_branch("ISSUE-1"))
        self.assertEqual(git("rev-parse", f"refs/heads/{branch}", cwd=self.remote), sha)

    def test_invalid_explicit_branch_error_does_not_name_a_provider(self):
        with self.assertRaises(GitError) as failure:
            self.backend.prepare("opaque-task", branch_name="bad branch")

        self.assertEqual(failure.exception.phase, "branch")
        self.assertIn("Configured branch name is invalid", str(failure.exception))
        self.assertNotIn("Bitbucket", str(failure.exception))

    def test_existing_remote_branch_discovered_on_later_fetch(self):
        self.backend.prepare("ABC-1")
        git("checkout", "-b", "agent/ABC-2", cwd=self.seed)
        (self.seed / "example.txt").write_text("remote work\n", encoding="utf-8")
        git("commit", "-am", "ABC-2: Prior work", cwd=self.seed)
        git("push", "origin", "agent/ABC-2", cwd=self.seed)

        workspace, branch = self.backend.prepare("ABC-2")
        self.assertEqual(branch, "agent/ABC-2")
        self.assertEqual((workspace / "example.txt").read_text(), "remote work\n")
        self.assertEqual(
            git("rev-parse", "HEAD", cwd=workspace),
            git("rev-parse", "refs/heads/agent/ABC-2", cwd=self.remote),
        )
        self.assertTrue(self.backend.has_ticket_commits(workspace))

    def test_clean_worker_continues_remote_ticket_branch_from_exact_head(self):
        first = GitWorkspace(
            self.root / "worker-1" / "repository",
            "develop",
            self.root / "worker-1" / "worktrees",
            str(self.remote),
        )
        base = first.resolve_commit_sha("develop")
        workspace, branch = first.prepare(
            "SER-20",
            start_commit_sha=base,
            expected_remote_head_sha=None,
            remote_head_observed=True,
        )
        self.assertEqual(branch, "agent/SER-20")
        self.assertEqual(git("rev-parse", "HEAD", cwd=workspace), base)
        git("config", "user.email", "worker@example.test", cwd=workspace)
        git("config", "user.name", "Worker", cwd=workspace)
        for filename, contents, message in (
            ("first.txt", "D\n", "SER-20: first change"),
            ("second.txt", "E\n", "SER-20: second change"),
        ):
            (workspace / filename).write_text(contents, encoding="utf-8")
            git("add", filename, cwd=workspace)
            git("commit", "-m", message, cwd=workspace)
        prior_head = git("rev-parse", "HEAD", cwd=workspace)
        first.push_from_expected_remote_head(workspace, "SER-20", branch, None)
        first.remove_worktree(workspace, "SER-20", branch)

        second = GitWorkspace(
            self.root / "worker-2" / "repository",
            "develop",
            self.root / "worker-2" / "worktrees",
            str(self.remote),
        )
        expected_head = second.resolve_remote_branch_sha(branch)
        self.assertEqual(expected_head, prior_head)
        workspace, selected_branch = second.prepare(
            "SER-20",
            start_commit_sha=expected_head,
            expected_remote_head_sha=expected_head,
            remote_head_observed=True,
            publish_branch_before_work=False,
        )
        self.assertEqual(selected_branch, branch)
        self.assertEqual(git("rev-parse", "HEAD", cwd=workspace), prior_head)
        git("config", "user.email", "worker@example.test", cwd=workspace)
        git("config", "user.name", "Worker", cwd=workspace)
        (workspace / "third.txt").write_text("F\n", encoding="utf-8")
        git("add", "third.txt", cwd=workspace)
        git("commit", "-m", "SER-20: third change", cwd=workspace)
        final_head = git("rev-parse", "HEAD", cwd=workspace)
        second.push_from_expected_remote_head(
            workspace, "SER-20", branch, expected_head
        )

        self.assertEqual(
            git("--git-dir", str(self.remote), "rev-parse", f"refs/heads/{branch}", cwd=self.root),
            final_head,
        )
        self.assertEqual(
            git("--git-dir", str(self.remote), "merge-base", "--is-ancestor", prior_head, final_head, cwd=self.root),
            "",
        )
        self.assertEqual(
            git("--git-dir", str(self.remote), "show", f"{branch}:first.txt", cwd=self.root),
            "D",
        )
        self.assertEqual(
            git("--git-dir", str(self.remote), "show", f"{branch}:second.txt", cwd=self.root),
            "E",
        )

    def test_push_reports_remote_branch_moved_without_overwriting_other_commit(self):
        branch = "agent/SER-21"
        seed = self.backend.resolve_commit_sha("develop")
        setup, _ = self.backend.prepare("SER-21", start_commit_sha=seed)
        git("config", "user.email", "worker@example.test", cwd=setup)
        git("config", "user.name", "Worker", cwd=setup)
        (setup / "prior.txt").write_text("E\n", encoding="utf-8")
        git("add", "prior.txt", cwd=setup)
        git("commit", "-m", "SER-21: prior", cwd=setup)
        expected_head = git("rev-parse", "HEAD", cwd=setup)
        self.backend.push(setup, "SER-21", branch)

        worker = GitWorkspace(
            self.root / "worker-moved" / "repository",
            "develop",
            self.root / "worker-moved" / "worktrees",
            str(self.remote),
        )
        workspace, _ = worker.prepare(
            "SER-21",
            start_commit_sha=expected_head,
            expected_remote_head_sha=expected_head,
            remote_head_observed=True,
            publish_branch_before_work=False,
        )
        git("config", "user.email", "worker@example.test", cwd=workspace)
        git("config", "user.name", "Worker", cwd=workspace)
        (workspace / "worker.txt").write_text("F\n", encoding="utf-8")
        git("add", "worker.txt", cwd=workspace)
        git("commit", "-m", "SER-21: worker", cwd=workspace)
        worker_head = git("rev-parse", "HEAD", cwd=workspace)

        actor = self.root / "concurrent-actor"
        git("clone", str(self.remote), str(actor), cwd=self.root)
        git("checkout", branch, cwd=actor)
        git("config", "user.email", "actor@example.test", cwd=actor)
        git("config", "user.name", "Concurrent Actor", cwd=actor)
        (actor / "actor.txt").write_text("G\n", encoding="utf-8")
        git("add", "actor.txt", cwd=actor)
        git("commit", "-m", "SER-21: concurrent change", cwd=actor)
        concurrent_head = git("rev-parse", "HEAD", cwd=actor)

        push_normally = worker.push

        def move_remote_during_push(workspace, task_id, branch_name):
            git("push", "origin", branch_name, cwd=actor)
            return push_normally(workspace, task_id, branch_name)

        with (
            patch.object(worker, "push", side_effect=move_remote_during_push),
            self.assertRaises(GitError) as failure,
        ):
            worker.push_from_expected_remote_head(
                workspace, "SER-21", branch, expected_head
            )

        self.assertEqual(failure.exception.phase, "remote_branch_moved")
        self.assertIn("REMOTE_BRANCH_MOVED", str(failure.exception))
        self.assertEqual(
            git("--git-dir", str(self.remote), "rev-parse", f"refs/heads/{branch}", cwd=self.root),
            concurrent_head,
        )
        self.assertNotEqual(worker_head, concurrent_head)
        self.assertEqual(
            git("--git-dir", str(self.remote), "show", f"{branch}:actor.txt", cwd=self.root),
            "G",
        )

    def test_task_stops_when_branch_appears_after_absent_snapshot(self):
        task_id = "SER-23"
        branch = f"agent/{task_id}"
        base = self.backend.resolve_commit_sha("develop")
        self.assertIsNone(self.backend.resolve_remote_branch_sha(branch))

        git("checkout", "-b", branch, cwd=self.seed)
        (self.seed / "concurrent.txt").write_text("E\n", encoding="utf-8")
        git("add", "concurrent.txt", cwd=self.seed)
        git("commit", "-m", f"{task_id}: concurrent work", cwd=self.seed)
        concurrent_head = git("rev-parse", "HEAD", cwd=self.seed)
        git("push", "origin", branch, cwd=self.seed)

        worker_root = self.root / "worker-absent-branch"
        worker = GitWorkspace(
            worker_root / "repository",
            "develop",
            worker_root / "worktrees",
            str(self.remote),
        )
        agent_planner = Mock()
        agents_factory = Mock()
        runner_factory = Mock()
        retention = Mock()
        context = SimpleNamespace(
            registry=None,
            cancellation=None,
            configuration={},
            store=Mock(),
            retention=retention,
            reporter=Mock(),
            agent_planner=agent_planner,
            agents_factory=agents_factory,
            runner_factory=runner_factory,
            agent_failure_classifier=Mock(),
            test_profile_factory=Mock(),
            runtime_environment={},
            execution_id="execution-23",
            base_commit_sha=base,
            start_commit_sha=base,
            expected_remote_head_sha=None,
            remote_head_observed=True,
            publish_branch_before_work=False,
        )
        item = SimpleNamespace(
            external_id=task_id,
            source="linear",
            connection_id="linear-example",
        )
        plan = SimpleNamespace(
            test_command=(),
            branch_name=branch,
            followup_finding=None,
            followup_id=None,
        )

        with (
            patch.object(worker, "push") as push,
            self.assertRaises(GitError) as failure,
        ):
            execute_task(item, plan, worker, context)

        self.assertEqual(failure.exception.phase, "remote_branch_moved")
        self.assertIn("REMOTE_BRANCH_MOVED", str(failure.exception))
        self.assertEqual(
            git(
                "--git-dir",
                str(self.remote),
                "rev-parse",
                f"refs/heads/{branch}",
                cwd=self.root,
            ),
            concurrent_head,
        )
        self.assertFalse((worker_root / "worktrees" / task_id).exists())
        push.assert_not_called()
        agent_planner.assert_not_called()
        agents_factory.assert_not_called()
        runner_factory.assert_not_called()
        retention.register.assert_not_called()

    def test_prepare_reports_branch_moved_after_the_control_plane_snapshot(self):
        branch = "agent/SER-22"
        seed = self.backend.resolve_commit_sha("develop")
        setup, _ = self.backend.prepare("SER-22", start_commit_sha=seed)
        git("config", "user.email", "worker@example.test", cwd=setup)
        git("config", "user.name", "Worker", cwd=setup)
        (setup / "prior.txt").write_text("E\n", encoding="utf-8")
        git("add", "prior.txt", cwd=setup)
        git("commit", "-m", "SER-22: prior", cwd=setup)
        expected_head = git("rev-parse", "HEAD", cwd=setup)
        self.backend.push(setup, "SER-22", branch)

        actor = self.root / "concurrent-prepare-actor"
        git("clone", str(self.remote), str(actor), cwd=self.root)
        git("checkout", branch, cwd=actor)
        git("config", "user.email", "actor@example.test", cwd=actor)
        git("config", "user.name", "Concurrent Actor", cwd=actor)
        (actor / "actor.txt").write_text("G\n", encoding="utf-8")
        git("add", "actor.txt", cwd=actor)
        git("commit", "-m", "SER-22: concurrent change", cwd=actor)
        concurrent_head = git("rev-parse", "HEAD", cwd=actor)
        git("push", "origin", branch, cwd=actor)

        worker = GitWorkspace(
            self.root / "worker-moved-before-start" / "repository",
            "develop",
            self.root / "worker-moved-before-start" / "worktrees",
            str(self.remote),
        )
        with self.assertRaises(GitError) as failure:
            worker.prepare(
                "SER-22",
                branch_name=branch,
                start_commit_sha=expected_head,
                expected_remote_head_sha=expected_head,
                remote_head_observed=True,
            )

        self.assertEqual(failure.exception.phase, "remote_branch_moved")
        self.assertIn("REMOTE_BRANCH_MOVED", str(failure.exception))
        self.assertFalse((self.root / "worker-moved-before-start" / "worktrees" / "SER-22").exists())
        self.assertEqual(
            git("--git-dir", str(self.remote), "rev-parse", f"refs/heads/{branch}", cwd=self.root),
            concurrent_head,
        )

    def test_prepares_worktree_from_custom_remote_ticket_branch(self):
        branch = "feature/ABC-42-monitor"
        git("checkout", "-b", branch, cwd=self.seed)
        (self.seed / "example.txt").write_text("ticket work\n", encoding="utf-8")
        git("commit", "-am", "ABC-42: prior work", cwd=self.seed)
        git("push", "origin", branch, cwd=self.seed)

        workspace, selected_branch = self.backend.prepare("ABC-42", branch_name=branch)

        self.assertEqual(selected_branch, branch)
        self.assertEqual(git("branch", "--show-current", cwd=workspace), branch)
        self.assertEqual((workspace / "example.txt").read_text(), "ticket work\n")

    def test_publishes_new_explicit_ticket_branch_during_prepare(self):
        branch = "feature/ABC-43"

        workspace, selected_branch = self.backend.prepare("ABC-43", branch_name=branch)

        self.assertEqual(selected_branch, branch)
        self.assertEqual(
            git("rev-parse", "HEAD", cwd=workspace),
            git("rev-parse", "refs/remotes/origin/develop", cwd=self.repo),
        )
        self.assertEqual(
            git("rev-parse", f"refs/heads/{branch}", cwd=self.remote),
            git("rev-parse", "HEAD", cwd=workspace),
        )
        self.assertEqual(
            git(
                "rev-parse",
                "--abbrev-ref",
                "--symbolic-full-name",
                "@{upstream}",
                cwd=workspace,
            ),
            f"origin/{branch}",
        )

    def test_copies_agent_safe_env_into_worktree_and_refreshes_it(self):
        initial, _ = self.backend.prepare("ABC-9")
        git("worktree", "remove", "--force", str(initial), cwd=self.repo)
        source = self.repo / ".env.agent"
        source.write_text("API_KEY=parent\n", encoding="utf-8")

        workspace, _ = self.backend.prepare("ABC-1")
        target = workspace / ".env"
        self.assertEqual(target.read_text(encoding="utf-8"), "API_KEY=parent\n")
        self.assertEqual(source.read_text(encoding="utf-8"), "API_KEY=parent\n")
        self.assertEqual(git("status", "--porcelain", cwd=workspace), "")
        self.assertEqual(git("check-ignore", "--quiet", ".env", cwd=workspace), "")

        target.write_text("API_KEY=changed-by-agent\n", encoding="utf-8")
        self.backend.prepare("ABC-1")
        self.assertEqual(target.read_text(encoding="utf-8"), "API_KEY=parent\n")

        source.unlink()
        self.backend.prepare("ABC-1")
        self.assertFalse(target.exists())

    def test_does_not_copy_repository_env_without_agent_safe_source(self):
        initial, _ = self.backend.prepare("ABC-9")
        git("worktree", "remove", "--force", str(initial), cwd=self.repo)
        (self.repo / ".env").write_text("API_KEY=private\n", encoding="utf-8")

        workspace, _ = self.backend.prepare("ABC-1")

        self.assertFalse((workspace / ".env").exists())

    def test_rejects_unignored_stale_worktree_env_without_safe_source(self):
        workspace, _ = self.backend.prepare("ABC-1")
        git("config", "user.email", "test@example.com", cwd=workspace)
        git("config", "user.name", "Test", cwd=workspace)
        (workspace / ".gitignore").write_text("", encoding="utf-8")
        git("add", ".gitignore", cwd=workspace)
        git("commit", "-m", "Stop ignoring env", cwd=workspace)
        (workspace / ".env").write_text("API_KEY=private\n", encoding="utf-8")

        with self.assertRaisesRegex(GitError, "not ignored"):
            self.backend.prepare("ABC-1")

    def test_refuses_to_copy_an_env_file_that_is_tracked(self):
        (self.seed / ".env").write_text("API_KEY=tracked\n", encoding="utf-8")
        git("add", "-f", ".env", cwd=self.seed)
        git("commit", "-m", "Track env", cwd=self.seed)
        git("push", "origin", "develop", cwd=self.seed)

        with self.assertRaisesRegex(GitError, "tracked by Git"):
            self.backend.prepare("ABC-1")

    def test_refuses_to_copy_local_env_when_repository_does_not_ignore_it(self):
        initial, _ = self.backend.prepare("ABC-9")
        git("worktree", "remove", "--force", str(initial), cwd=self.repo)
        (self.seed / ".gitignore").write_text("", encoding="utf-8")
        git("add", ".gitignore", cwd=self.seed)
        git("commit", "-m", "Stop ignoring env", cwd=self.seed)
        git("push", "origin", "develop", cwd=self.seed)
        (self.repo / ".env.agent").write_text("API_KEY=local\n", encoding="utf-8")

        with self.assertRaisesRegex(GitError, "Add .env to the repository .gitignore"):
            self.backend.prepare("ABC-1")

    def test_removes_worktree_but_keeps_branch_for_recreation(self):
        workspace, branch = self.backend.prepare("ABC-1")

        self.backend.remove_worktree(workspace, "ABC-1")

        self.assertFalse(workspace.exists())
        self.assertTrue(
            git("show-ref", "--verify", f"refs/heads/{branch}", cwd=self.repo)
        )
        recreated, recreated_branch = self.backend.prepare("ABC-1")
        self.assertEqual(recreated, workspace)
        self.assertEqual(recreated_branch, branch)

    def test_publish_refuses_another_issues_workspace_before_staging(self):
        workspace, _ = self.backend.prepare("ABC-1")
        (workspace / "pending.txt").write_text("not published\n", encoding="utf-8")
        with self.assertRaises(GitError) as failure:
            self.backend.publish(workspace, "ABC-2", "Wrong ticket")
        self.assertEqual(failure.exception.phase, "commit")
        self.assertIn("agent/ABC-2", str(failure.exception))
        self.assertEqual(git("status", "--porcelain", cwd=workspace), "?? pending.txt")
        self.assertEqual(git("branch", "--list", "agent/ABC-2", cwd=self.remote), "")

    def test_publish_commits_pushes_and_reuses_existing_commit(self):
        workspace, _ = self.backend.prepare("ABC-1")
        git("config", "user.email", "test@example.com", cwd=workspace)
        git("config", "user.name", "Test", cwd=workspace)
        (workspace / "example.txt").write_text("changed\n", encoding="utf-8")
        self.assertEqual(self.backend.inspect(workspace)[0], ["example.txt"])
        sha, output = self.backend.publish(workspace, "ABC-1", "Change  value")
        self.assertEqual(
            git("rev-parse", "refs/heads/agent/ABC-1", cwd=self.remote), sha
        )
        self.assertEqual(
            git("log", "-1", "--format=%s", cwd=workspace), "[ABC-1] Change value"
        )
        self.assertRegex(
            git("log", "-1", "--format=%s", cwd=workspace),
            r"^\[[A-Z][A-Z_0-9]+-[0-9]+\].*$",
        )
        self.assertEqual(git("status", "--porcelain", cwd=workspace), "")
        self.assertEqual(
            git(
                "rev-parse",
                "--abbrev-ref",
                "--symbolic-full-name",
                "@{upstream}",
                cwd=workspace,
            ),
            "origin/agent/ABC-1",
        )
        self.assertIn("origin", output)
        self.assertEqual(
            self.backend.publish(workspace, "ABC-1", "Change value")[0], sha
        )

    def test_separate_commit_and_push_keep_branch_and_retry_without_recommit(self):
        workspace, _ = self.backend.prepare("ABC-1")
        git("config", "user.email", "test@example.com", cwd=workspace)
        git("config", "user.name", "Test", cwd=workspace)
        (workspace / "example.txt").write_text("changed\n", encoding="utf-8")
        sha = self.backend.commit(workspace, "ABC-1", "Change")
        self.assertEqual(git("branch", "--list", "agent/ABC-1", cwd=self.remote), "")
        git(
            "remote",
            "set-url",
            "--push",
            "origin",
            str(self.root / "missing.git"),
            cwd=self.repo,
        )
        with self.assertRaises(GitError) as failure:
            self.backend.push(workspace, "ABC-1")
        self.assertEqual(failure.exception.phase, "push")
        self.assertEqual(git("rev-parse", "HEAD", cwd=workspace), sha)
        git("remote", "set-url", "--push", "origin", str(self.remote), cwd=self.repo)
        self.assertIn("origin", self.backend.push(workspace, "ABC-1"))
        self.assertEqual(
            git("rev-parse", "refs/heads/agent/ABC-1", cwd=self.remote), sha
        )
        self.assertEqual(git("status", "--porcelain", cwd=workspace), "")

    def test_commit_omits_new_runtime_garbage_but_keeps_tracked_runtime_named_files(self):
        tracked_runtime_file = self.seed / "node_modules" / "legitimate.txt"
        tracked_runtime_file.parent.mkdir()
        tracked_runtime_file.write_text("tracked base\n", encoding="utf-8")
        git("add", "node_modules/legitimate.txt", cwd=self.seed)
        git("commit", "-m", "Track a legitimate runtime-named path", cwd=self.seed)
        git("push", "origin", "develop", cwd=self.seed)

        workspace, _branch = self.backend.prepare("RUNTIME-1")
        (workspace / "node_modules" / "legitimate.txt").write_text(
            "tracked update\n", encoding="utf-8"
        )
        (workspace / "node_modules" / "generated.js").write_text(
            "generated\n", encoding="utf-8"
        )
        (workspace / "venv" / "bin").mkdir(parents=True)
        (workspace / "venv" / "bin" / "python").write_text(
            "runtime\n", encoding="utf-8"
        )
        (workspace / "normal.txt").write_text("legitimate\n", encoding="utf-8")
        git("config", "user.email", "test@example.com", cwd=workspace)
        git("config", "user.name", "Test", cwd=workspace)

        sha = self.backend.commit(workspace, "RUNTIME-1", "Update source")

        committed = set(
            git("show", "--pretty=", "--name-only", sha, cwd=workspace).splitlines()
        )
        self.assertEqual(committed, {"node_modules/legitimate.txt", "normal.txt"})

    def test_push_refuses_different_issues_branch(self):
        workspace, _ = self.backend.prepare("ABC-1")
        with self.assertRaises(GitError) as failure:
            self.backend.push(workspace, "ABC-2")
        self.assertEqual(failure.exception.phase, "push")
        self.assertEqual(git("branch", "--list", "agent/ABC-2", cwd=self.remote), "")

    def test_worktree_error_reports_phase_without_removing_foreign_directory(self):
        self.backend.prepare("ABC-1")
        foreign = self.workspaces / "ABC-2"
        foreign.mkdir()
        (foreign / "pending.txt").write_text("keep\n", encoding="utf-8")
        phases = []
        with self.assertRaises(GitError) as failure:
            self.backend.prepare("ABC-2", phases.append)
        self.assertEqual(failure.exception.phase, "worktree")
        self.assertEqual(phases, ["repository", "fetch", "branch", "worktree"])
        self.assertEqual((foreign / "pending.txt").read_text(), "keep\n")

    def test_clone_error_redacts_url_arguments_stdout_and_stderr(self):
        url = "https://alice:secret@remote.example/repo.git?token=private"
        backend = GitWorkspace(self.repo, "develop", self.workspaces, url)
        output = subprocess.CompletedProcess(
            ["git", "clone"],
            128,
            f"stdout: {url} auth=standalone-jira-token",
            "stderr: https://bob:another@remote.example/repo.git",
        )
        phases = []
        with (
            patch.dict(os.environ, {"JIRA_TOKEN": "standalone-jira-token"}),
            patch(
                "app.repositories.git.workspace.GitCommandRunner.run",
                return_value=GitCommandResult(
                    output.returncode, output.stdout, output.stderr
                ),
            ) as execute,
            self.assertRaises(GitError) as failure,
        ):
            backend.prepare("ABC-1", phases.append)
        self.assertNotIn("JIRA_TOKEN", execute.call_args.args[1])
        self.assertEqual(failure.exception.phase, "clone")
        self.assertEqual(phases, ["repository", "clone"])
        self.assertIn("exit 128", str(failure.exception))
        self.assertIn("[remote URL redacted]", str(failure.exception))
        for secret in (
            "alice",
            "secret",
            "private",
            "bob",
            "another",
            "standalone-jira-token",
        ):
            self.assertNotIn(secret, str(failure.exception))

    def test_missing_git_reports_phase_without_leaking_url(self):
        url = "https://alice:secret@remote.example/repo.git"
        backend = GitWorkspace(self.repo, "develop", self.workspaces, url)
        with (
            patch(
                "app.repositories.git.workspace.GitCommandRunner.run",
                side_effect=FileNotFoundError(2, "git unavailable", url),
            ),
            self.assertRaises(GitError) as failure,
        ):
            backend.prepare("ABC-1")
        self.assertEqual(failure.exception.phase, "clone")
        self.assertNotIn("secret", str(failure.exception))
        self.assertNotIn(
            "secret", "".join(traceback.format_exception(failure.exception))
        )

    def test_successful_push_output_redacts_remote_credentials(self):
        workspace, _ = self.backend.prepare("ABC-1")
        git("config", "user.email", "test@example.com", cwd=workspace)
        git("config", "user.name", "Test", cwd=workspace)
        (workspace / "example.txt").write_text("changed\n", encoding="utf-8")
        real_run = self.backend._command_runner.run

        def run_with_git_output(cwd, environment, *arguments, **kwargs):
            result = real_run(cwd, environment, *arguments, **kwargs)
            if arguments[0] == "push":
                return GitCommandResult(
                    result.returncode,
                    result.stdout + "To https://bob:other@remote.example/repo.git\n",
                    result.stderr + "To https://alice:secret@remote.example/repo.git\n",
                )
            return result

        with patch(
            "app.repositories.git.workspace.GitCommandRunner.run", side_effect=run_with_git_output
        ):
            sha, output = self.backend.publish(workspace, "ABC-1", "Change")
        self.assertEqual(
            git("rev-parse", "refs/heads/agent/ABC-1", cwd=self.remote), sha
        )
        self.assertIn("[remote URL redacted]", output)
        self.assertNotIn("secret", output)
        self.assertNotIn("other", output)

    def test_failed_push_redacts_credentials_and_retains_commit(self):
        workspace, _ = self.backend.prepare("ABC-1")
        git("config", "user.email", "test@example.com", cwd=workspace)
        git("config", "user.name", "Test", cwd=workspace)
        (workspace / "example.txt").write_text("changed\n", encoding="utf-8")
        git(
            "remote",
            "set-url",
            "--push",
            "origin",
            str(self.root / "missing.git"),
            cwd=self.repo,
        )
        real_run = self.backend._command_runner.run

        def run_with_git_error(cwd, environment, *arguments, **kwargs):
            result = real_run(cwd, environment, *arguments, **kwargs)
            if arguments[0] == "push":
                return GitCommandResult(
                    result.returncode,
                    result.stdout,
                    result.stderr
                    + "fatal: https://alice:secret@remote.example/repo.git\n",
                )
            return result

        with (
            patch(
                "app.repositories.git.workspace.GitCommandRunner.run", side_effect=run_with_git_error
            ),
            self.assertRaises(GitError) as failure,
        ):
            self.backend.publish(workspace, "ABC-1", "Change")
        self.assertEqual(failure.exception.phase, "push")
        self.assertIn("exit", str(failure.exception))
        self.assertIn("commit retained:", str(failure.exception))
        self.assertNotIn(
            "secret", "".join(traceback.format_exception(failure.exception))
        )
        self.assertEqual(
            git("log", "-1", "--format=%s", cwd=workspace), "[ABC-1] Change"
        )


if __name__ == "__main__":
    unittest.main()
