import hashlib
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import ClassVar

from app.agents.backend import FakeAgentBackend
from app.domain import AgentResult, WorkItem, WorkKind
from app.integrations.trackers.jira.agent_planning import jira_agent_planner
from app.repositories.git.workspace import GitWorkspace
from app.runtime.process_runner import ProcessResult, ProcessRunner
from app.storage.persistence import RunStore
from app.testing.profiles import PythonPytestProfile
from app.testing.regression import (
    RegressionConfirmed,
    RegressionFailure,
    RegressionTestVerifier,
)
from app.workflows.engine import WorkflowEngine
from app.workflows.models import AgentStep, CommandStep, Workflow


class FakeRepositoryRuntime:
    test_command: ClassVar[list[str]] = ["python", "-m", "pytest"]

    def __init__(self):
        self.calls = []
        self.junit_outcome = "red"
        self.prepare_exit_code = 0

    async def prepare(self, workspace, *, timeout_seconds, cancel_event, on_output=None):
        self.calls.append(("prepare", workspace, timeout_seconds, cancel_event))
        return ProcessResult(self.prepare_exit_code, "prepared", "", 0.01)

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
        self.calls.append(
            ("tests", workspace, list(command or self.test_command), timeout_seconds, report_directory)
        )
        if report_directory is not None:
            report_directory.mkdir(parents=True, exist_ok=True)
            if self.junit_outcome == "red":
                report = (
                    '<testsuites failures="1" errors="0"><testsuite failures="1" errors="0">'
                    '<testcase><failure type="AssertionError" message="expected mismatch">'
                    'AssertionError</failure></testcase></testsuite></testsuites>'
                )
                exit_code = 1
            elif self.junit_outcome == "collection_error":
                report = (
                    '<testsuites failures="0" errors="1"><testsuite failures="0" errors="1">'
                    '<testcase><error type="ImportError" message="collection failed">'
                    'ImportError</error></testcase></testsuite></testsuites>'
                )
                exit_code = 2
            else:
                report = (
                    '<testsuites failures="0" errors="0"><testsuite failures="0" errors="0">'
                    '<testcase /></testsuite></testsuites>'
                )
                exit_code = 0
            (report_directory / "results.xml").write_text(report, encoding="utf-8")
        else:
            exit_code = 0
        return ProcessResult(exit_code, "test output", "", 0.02)


class RuntimeWorkflowIntegrationTest(unittest.IsolatedAsyncioTestCase):
    async def test_test_writer_prompt_matches_local_or_managed_test_execution(self):
        for managed in (False, True):
            with self.subTest(managed=managed), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                workspace = root / "worktree"
                workspace.mkdir()
                item = WorkItem(
                    source="jira",
                    external_id="ABC-1",
                    type="Bug",
                    state="ready",
                    title="Reproduce a regression",
                    description="",
                    repository="backend",
                    branch="agent/ABC-1",
                    workspace=workspace,
                    kind=WorkKind.BUG,
                )
                backend = FakeAgentBackend(AgentResult(True, 0, "", "", ""))
                runtime = FakeRepositoryRuntime() if managed else None
                profile = (
                    PythonPytestProfile(
                        ProcessRunner(), {}, {}, None, runtime,
                        configured_command=["python", "-m", "pytest"],
                    )
                    if runtime is not None
                    else None
                )
                engine = WorkflowEngine(
                    ProcessRunner(),
                    {"test_writer": backend},
                    RunStore(root / "runs.db"),
                    {"backend": ["python", "-m", "pytest"]},
                    agent_planner=jira_agent_planner,
                    repository_test_profile=profile,
                )
                workflow = Workflow(
                    name="test-writer-prompt",
                    steps=[
                        AgentStep(
                            id="write-regression",
                            type="agent",
                            agent="test_writer",
                        )
                    ],
                )

                result = await engine.execute(item, workflow)

            self.assertEqual(result.status, "SUCCESS")
            prompt = backend.calls[0].prompt
            if managed:
                self.assertIn("Do not run tests or install dependencies on the host", prompt)
                self.assertIn('"python"', prompt)
                self.assertIn('"pytest"', prompt)
            else:
                self.assertIn("Run only the new test file", prompt)

    async def test_repository_setup_and_test_steps_use_the_selected_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "worktree"
            workspace.mkdir()
            item = WorkItem(
                source="jira",
                external_id="ABC-1",
                type="Bug",
                state="ready",
                title="Reproduce a regression",
                description="",
                repository="backend",
                branch="agent/ABC-1",
                workspace=workspace,
            )
            runtime = FakeRepositoryRuntime()
            runtime.junit_outcome = "green"
            workflow = Workflow(
                name="runtime-check",
                steps=[
                    CommandStep(id="setup", type="command", command="repository_setup"),
                    CommandStep(id="tests", type="command", command="repository_tests"),
                ],
            )
            engine = WorkflowEngine(
                ProcessRunner(),
                {},
                RunStore(root / "runs.db"),
                {},
                repository_test_profile=PythonPytestProfile(
                    ProcessRunner(), {}, {}, None, runtime,
                    configured_command=runtime.test_command,
                ),
            )

            result = await engine.execute(item, workflow)

        self.assertEqual(result.status, "SUCCESS")
        self.assertEqual([call[0] for call in runtime.calls], ["prepare", "prepare", "tests"])
        self.assertEqual(runtime.calls[0][1], workspace)
        self.assertEqual(runtime.calls[2][2][:3], ["python", "-m", "pytest"])
        self.assertEqual(runtime.calls[2][2][3], "--junitxml")
        self.assertEqual([step.status for step in result.step_results], ["SUCCESS", "SUCCESS"])

    async def test_setup_failure_stops_the_workflow_before_tests(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "worktree"
            workspace.mkdir()
            item = WorkItem(
                source="jira",
                external_id="ABC-1",
                type="Bug",
                state="ready",
                title="Blocked setup",
                description="",
                repository="backend",
                branch="agent/ABC-1",
                workspace=workspace,
            )
            runtime = FakeRepositoryRuntime()
            runtime.prepare_exit_code = 125
            workflow = Workflow(
                name="runtime-check",
                steps=[
                    CommandStep(id="setup", type="command", command="repository_setup"),
                    CommandStep(id="tests", type="command", command="repository_tests"),
                ],
            )
            engine = WorkflowEngine(
                ProcessRunner(), {}, RunStore(root / "runs.db"), {},
                repository_test_profile=PythonPytestProfile(
                    ProcessRunner(), {}, {}, None, runtime,
                    configured_command=runtime.test_command,
                ),
            )

            result = await engine.execute(item, workflow)

        self.assertEqual(result.status, "FAILED")
        self.assertEqual(result.failed_step, "setup")
        self.assertEqual([call[0] for call in runtime.calls], ["prepare"])


class RuntimeRegressionIntegrationTest(unittest.TestCase):
    @staticmethod
    def _git(cwd: Path, *args: str) -> None:
        subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)

    def test_red_confirmation_and_green_verification_keep_junit_contract(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._git(root, "init", "-b", "main")
            self._git(root, "config", "user.email", "test@example.com")
            self._git(root, "config", "user.name", "Test")
            (root / "README.md").write_text("baseline\n", encoding="utf-8")
            self._git(root, "add", "README.md")
            self._git(root, "commit", "-m", "baseline")

            runtime = FakeRepositoryRuntime()
            verifier = RegressionTestVerifier(
                GitWorkspace(root, "main", root / "workspaces"),
                PythonPytestProfile(
                    ProcessRunner(), {}, {}, None, runtime, runtime.test_command
                ),
            )
            item = WorkItem(
                source="jira",
                external_id="ABC-1",
                type="Bug",
                state="ready",
                title="Bug",
                description="",
                repository="backend",
                branch="agent/ABC-1",
                workspace=root,
            )
            baseline = verifier.capture_baseline(root)
            regression_path = root / "tests" / "test_reproduction.py"
            regression_path.parent.mkdir(exist_ok=True)
            regression_path.write_text(
                "def test_bug_reproduces():\n    assert False\n", encoding="utf-8"
            )

            red_result = verifier.verify(item, baseline, None)

            self.assertIsInstance(red_result, RegressionConfirmed)
            self.assertEqual(red_result.path, "tests/test_reproduction.py")
            self.assertEqual(
                hashlib.sha256(regression_path.read_bytes()).hexdigest(), red_result.sha256
            )
            red_call = next(call for call in runtime.calls if call[0] == "tests")
            self.assertIn("tests/test_reproduction.py", red_call[2])
            self.assertIn("--junitxml", red_call[2])
            self.assertEqual(red_call[4].name.startswith("frog-regression-"), True)

            runtime.junit_outcome = "collection_error"
            collection_result = verifier.verify(item, baseline, None)
            self.assertIsInstance(collection_result, RegressionFailure)
            self.assertEqual(
                collection_result.code, "REGRESSION_TEST_INFRASTRUCTURE_FAILED"
            )

            runtime.junit_outcome = "green"
            calls_before_green = len(
                [call for call in runtime.calls if call[0] == "tests"]
            )
            green_result = verifier.verify_protected_tests(item, (red_result,), None)

            self.assertIsNone(green_result)
            green_calls = [call for call in runtime.calls if call[0] == "tests"][
                calls_before_green:
            ]
            self.assertEqual(len(green_calls), 1)
            self.assertIn("tests/test_reproduction.py", green_calls[0][2])
            self.assertIn("--junitxml", green_calls[0][2])
            self.assertEqual(green_calls[0][4].name.startswith("frog-regression-"), True)

            runtime.junit_outcome = "green"
            full_suite_result = verifier.verify_full_suite(item, (red_result,), None)

            self.assertIsNone(full_suite_result)
            full_suite_call = [call for call in runtime.calls if call[0] == "tests"][-1]
            self.assertEqual(full_suite_call[2][:3], ["python", "-m", "pytest"])
            self.assertNotIn("tests/test_reproduction.py", full_suite_call[2])
            self.assertIn("--junitxml", full_suite_call[2])

            regression_path.write_text("def test_tampered():\n    assert True\n", encoding="utf-8")
            calls_before_hash_rejection = list(runtime.calls)
            hash_failure = verifier.verify_protected_tests(item, (red_result,), None)

            self.assertIsInstance(hash_failure, RegressionFailure)
            self.assertEqual(hash_failure.code, "PROTECTED_TEST_MODIFIED")
            self.assertEqual(runtime.calls, calls_before_hash_rejection)


if __name__ == "__main__":
    unittest.main()
