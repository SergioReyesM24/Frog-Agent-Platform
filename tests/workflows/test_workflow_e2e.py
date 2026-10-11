import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from app.agents.backend import FakeAgentBackend
from app.domain import AgentResult, WorkItem
from app.paths import PROJECT_ROOT
from app.repositories.git.workspace import GitWorkspace
from app.runtime.process_runner import ProcessRequest, ProcessResult, ProcessRunner
from app.storage.persistence import RunStore
from app.testing.profiles import PythonPytestProfile
from app.workflows.engine import WorkflowEngine
from app.workflows.models import WorkflowLoader


def git(cwd: Path, *arguments: str) -> None:
    subprocess.run(
        ["git", *arguments], cwd=cwd, capture_output=True, text=True, check=True
    )


class WritingAgentBackend(FakeAgentBackend):
    async def execute(self, request):
        result = await super().execute(request)
        (request.cwd / "example.py").write_text("VALUE = 2\n", encoding="utf-8")
        return result


class CommandRuntime:
    """Use an explicit host command while keeping setup deterministic in this test."""

    def __init__(self, runner, test_command):
        self.runner = runner
        self.test_command = test_command

    async def prepare(self, *_args, **_kwargs):
        return ProcessResult(0, "", "", 0.0)

    async def run_tests(
        self,
        workspace,
        command=None,
        *,
        timeout_seconds,
        cancel_event,
        on_output=None,
        report_directory=None,
    ):
        argv = self.test_command if command is None else command
        return await self.runner.run(
            ProcessRequest(
                argv[0],
                argv[1:],
                cwd=workspace,
                timeout_seconds=timeout_seconds,
                cancel_event=cancel_event,
                on_output=on_output,
            )
        )


class LocalWorkflowEndToEndTest(unittest.IsolatedAsyncioTestCase):
    async def test_fake_agent_and_real_command_persist_success_in_git_worktree(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            remote = root / "remote.git"
            seed = root / "seed"
            git(root, "init", "--bare", str(remote))
            git(root, "init", "-b", "develop", str(seed))
            git(seed, "config", "user.email", "test@example.com")
            git(seed, "config", "user.name", "Test")
            (seed / "example.py").write_text("VALUE = 1\n", encoding="utf-8")
            (seed / "requirements.txt").write_text("", encoding="utf-8")
            (seed / ".gitignore").write_text(".venv/\n", encoding="utf-8")
            git(seed, "add", ".")
            git(seed, "commit", "-m", "Initial")
            git(seed, "remote", "add", "origin", str(remote))
            git(seed, "push", "origin", "develop")

            workspace, branch = GitWorkspace(
                root / "checkout", "develop", root / "workspaces", str(remote)
            ).prepare("ABC-1")
            item = WorkItem(
                source="jira",
                external_id="ABC-1",
                type="task",
                state="ready",
                title="Change value",
                description="Set VALUE to 2",
                repository="backend",
                branch=branch,
                workspace=workspace,
            )
            workflow = WorkflowLoader.load(
                PROJECT_ROOT
                / "workflows"
                / "simple-change.yaml"
            )
            agent = WritingAgentBackend(AgentResult(True, 0, "updated", "", "updated"))
            db_path = root / "data" / "orchestrator.db"
            check_command = [
                sys.executable,
                "-c",
                "from pathlib import Path; assert Path('example.py').read_text() == 'VALUE = 2\\n'",
            ]
            runner = ProcessRunner()
            profile = PythonPytestProfile(
                runner,
                {},
                {},
                None,
                repository_runtime=CommandRuntime(runner, check_command),
                configured_command=check_command,
            )
            engine = WorkflowEngine(
                runner,
                {"implementer": agent},
                RunStore(db_path),
                {"backend": check_command},
                repository_test_profile=profile,
            )

            result = await engine.execute(item, workflow)

            self.assertEqual(result.status, "SUCCESS")
            self.assertEqual(
                [step.id for step in result.step_results],
                ["setup", "implement", "setup-after-agent", "tests"],
            )
            self.assertEqual(agent.calls[0].cwd, workspace)
            reopened = RunStore(db_path).get_run(result.run_id)
            self.assertEqual(reopened["source"], "jira")
            self.assertEqual(reopened["external_id"], "ABC-1")
            self.assertEqual(reopened["status"], "SUCCESS")
            self.assertEqual(
                [step["status"] for step in reopened["steps"]],
                ["SUCCESS", "SUCCESS", "SUCCESS", "SUCCESS"],
            )
            self.assertEqual(reopened["agent_runs"][0]["backend"], "fake")
