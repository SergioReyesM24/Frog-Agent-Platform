import asyncio
import subprocess
import tempfile
import unittest
from pathlib import Path

from app.agents.backend import FakeAgentBackend
from app.domain import AgentResult
from app.repositories.git.workspace import GitWorkspace
from app.reviews.contracts import PullRequestIdentity, ReviewIntent, ReviewSnapshot
from app.reviews.execution import execute_pr_review
from app.runtime.process_runner import ProcessRunner
from app.storage.persistence import RunStore
from app.workflows.models import AgentStep, Workflow


class PullRequestReviewExecutionTest(unittest.IsolatedAsyncioTestCase):
    def make_workspace(self, root: Path) -> str:
        workspace = root / "workspace"
        workspace.mkdir()
        for args in (
            ("init", "-b", "main"),
            ("config", "user.email", "review@example.com"),
            ("config", "user.name", "Review Test"),
        ):
            subprocess.run(
                ["git", *args], cwd=workspace, check=True, capture_output=True
            )
        (workspace / "source.py").write_text("value = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "source.py"], cwd=workspace, check=True)
        subprocess.run(
            ["git", "commit", "-m", "base"],
            cwd=workspace,
            check=True,
            capture_output=True,
        )
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=workspace,
            check=True,
            capture_output=True,
            text=True,
        )
        return result.stdout.strip()

    def make_snapshot(self, head_sha: str) -> ReviewSnapshot:
        return ReviewSnapshot(
            identity=PullRequestIdentity(
                "example_forge", "test-connection", "team/project", "opaque-17"
            ),
            url="https://forge.invalid/team/project/pull/opaque-17",
            title="Review this change",
            description="",
            state="open",
            base_sha="b" * 40,
            head_sha=head_sha,
            commits=(),
            changed_files=(),
            diff="",
            intent=ReviewIntent.INITIAL,
        )

    async def test_failure_keeps_workflow_result_for_provider_lifecycle(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace"
            head_sha = self.make_workspace(root)
            store = RunStore(root / "runs.db")
            workflow = Workflow(
                name="pr-review",
                steps=[AgentStep(id="review", type="agent", agent="reviewer")],
            )
            backend = FakeAgentBackend(AgentResult(False, 1, "", "failed", "failed"))

            execution = await execute_pr_review(
                self.make_snapshot(head_sha),
                workspace,
                workflow,
                ProcessRunner(),
                {"reviewer": backend},
                store,
            )

            self.assertEqual(execution.item.source, "example_forge")
            self.assertEqual(execution.item.external_id, "team/project#opaque-17")
            self.assertEqual(execution.workflow_result.status, "FAILED")
            self.assertIsNone(execution.submission)
            self.assertIn("Review workflow failed at review", execution.error)
            self.assertIsNotNone(store.get_run(execution.workflow_result.run_id))

    async def test_worktree_mutation_after_success_prevents_review_submission(self):
        class MutatingBackend:
            name = "mutating-test"

            async def execute(self, request):
                (request.cwd / "unexpected.txt").write_text(
                    "changed\n", encoding="utf-8"
                )
                return AgentResult(
                    True,
                    0,
                    "",
                    "",
                    "",
                    parsed_output={
                        "kind": "review",
                        "payload": {
                            "summary": "Looks good",
                            "findings": [],
                            "responses": [],
                        },
                    },
                )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            head_sha = self.make_workspace(root)
            workspace = root / "workspace"
            store = RunStore(root / "runs.db")
            workflow = Workflow(
                name="pr-review",
                steps=[AgentStep(id="review", type="agent", agent="reviewer")],
            )
            execution = await execute_pr_review(
                self.make_snapshot(head_sha),
                workspace,
                workflow,
                ProcessRunner(),
                {"reviewer": MutatingBackend()},
                store,
            )

            self.assertEqual(execution.workflow_result.status, "FAILED")
            self.assertIsNone(execution.submission)
            self.assertIn("modified the worktree", execution.error)
            persisted = store.get_run(execution.workflow_result.run_id)
            self.assertEqual(persisted["status"], "FAILED")

    async def test_missing_or_invalid_submission_fails_workflow_lifecycle(self):
        invalid_outputs = (
            None,
            {"kind": "review", "payload": {"summary": 3}},
        )
        for parsed_output in invalid_outputs:
            with (
                self.subTest(parsed_output=parsed_output),
                tempfile.TemporaryDirectory() as directory,
            ):
                root = Path(directory)
                head_sha = self.make_workspace(root)
                store = RunStore(root / "runs.db")
                workflow = Workflow(
                    name="pr-review",
                    steps=[AgentStep(id="review", type="agent", agent="reviewer")],
                )
                backend = FakeAgentBackend(
                    AgentResult(
                        True,
                        0,
                        "",
                        "",
                        "",
                        parsed_output=parsed_output,
                    )
                )

                execution = await execute_pr_review(
                    self.make_snapshot(head_sha),
                    root / "workspace",
                    workflow,
                    ProcessRunner(),
                    {"reviewer": backend},
                    store,
                )

                self.assertEqual(execution.workflow_result.status, "FAILED")
                self.assertIsNone(execution.submission)
                self.assertIsNotNone(execution.error)
                persisted = store.get_run(execution.workflow_result.run_id)
                self.assertEqual(persisted["status"], "FAILED")

    async def test_git_workspace_snapshot_supports_detached_head(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_workspace(root)
            workspace = root / "workspace"
            await asyncio.to_thread(
                subprocess.run,
                ["git", "checkout", "--detach", "HEAD"],
                cwd=workspace,
                check=True,
                capture_output=True,
            )

            snapshot = GitWorkspace(workspace, "main", root).snapshot(workspace)

            self.assertEqual(snapshot.head[0], "HEAD")
            self.assertTrue(snapshot.head[1])
            self.assertEqual(snapshot.changed_files, ())


if __name__ == "__main__":
    unittest.main()
