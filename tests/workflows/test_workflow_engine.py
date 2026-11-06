import asyncio
import json
import os
import sqlite3
import sys
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from testing.helpers import (
    create_fake_worktree_python,
    temporary_workspace_directory,
)

from app.agents.backend import FakeAgentBackend
from app.domain import AgentResult, WorkItem
from app.repositories.catalog import default_python_test_command
from app.runtime.process_runner import (
    ProcessCancelled,
    ProcessResult,
    ProcessRunner,
    RunCancelled,
)
from app.storage.persistence import RunStore
from app.testing.profiles import (
    JUnitCommandProfile,
    JUnitOutcome,
    JUnitTestReport,
    PythonPytestProfile,
)
from app.workflows.engine import WorkflowEngine
from app.workflows.models import AgentStep, CommandStep, Workflow


class RecordingRunner:
    def __init__(self, *outcomes):
        self.outcomes = iter(outcomes)
        self.requests = []

    async def run(self, request):
        self.requests.append(request)
        outcome = next(self.outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class WorkflowEngineTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = temporary_workspace_directory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        create_fake_worktree_python(self.workspace)
        self.db_path = self.root / "runs.db"
        self.store = RunStore(self.db_path)
        self.item = WorkItem(
            source="bitbucket_pr",
            external_id="42",
            type="pull_request",
            state="open",
            title="Fix a bug",
            description="Add coverage",
            repository="service",
            branch="agent/42",
            workspace=self.workspace,
        )
        self.events = []

    def workflow(self, *steps):
        return Workflow(name="change", steps=list(steps))

    def agent_step(self, identifier="implement"):
        return AgentStep(id=identifier, type="agent", agent="implementer")

    def command_step(self, identifier="tests"):
        return CommandStep(id=identifier, type="command", command="repository_tests")

    def engine(
        self,
        runner,
        agents=None,
        commands=None,
        command_env=None,
        cancel_event=None,
        planner=None,
    ):
        return WorkflowEngine(
            runner,
            agents or {},
            self.store,
            {"service": default_python_test_command()}
            if commands is None
            else commands,
            self.events.append,
            command_env=command_env,
            cancel_event=cancel_event,
            agent_planner=planner,
        )

    async def test_agent_then_repository_command_persists_history_and_events(self):
        agent = FakeAgentBackend(AgentResult(True, 0, "changed", "", "changed"))
        runner = RecordingRunner(ProcessResult(0, "passed", "", 0.01))
        result = await self.engine(runner, {"implementer": agent}).execute(
            self.item, self.workflow(self.agent_step(), self.command_step())
        )

        self.assertEqual(result.status, "SUCCESS")
        persisted = self.store.get_run(result.run_id)
        self.assertTrue(persisted["execution_id"])
        execution = self.store.get_task_execution(persisted["execution_id"])
        self.assertEqual(execution["status"], "SUCCESS")
        history = self.store.get_task_execution_history(persisted["execution_id"])
        self.assertEqual(len(history["workflows"]), 1)
        self.assertIsNone(result.failed_step)
        self.assertEqual(
            [
                (step.id, step.type, step.status, step.exit_code, step.backend)
                for step in result.step_results
            ],
            [
                ("implement", "agent", "SUCCESS", 0, "fake"),
                ("tests", "command", "SUCCESS", 0, None),
            ],
        )
        self.assertTrue(all(step.duration_seconds >= 0 for step in result.step_results))
        self.assertEqual(agent.calls[0].work_item, self.item)
        self.assertEqual(agent.calls[0].role, "implementer")
        self.assertEqual(agent.calls[0].cwd, self.workspace)
        for value in ("42", "Fix a bug", "Add coverage"):
            self.assertIn(value, agent.calls[0].prompt)
        self.assertIn(
            json.dumps(default_python_test_command()), agent.calls[0].prompt
        )
        self.assertIn("run tests relevant to your changes", agent.calls[0].prompt)
        self.assertIn("full test step afterward", agent.calls[0].prompt)
        self.assertEqual(
            runner.requests[0].executable,
            default_python_test_command()[0],
        )
        self.assertEqual(runner.requests[0].args, ["-m", "pytest"])
        self.assertEqual(runner.requests[0].cwd, self.workspace)
        self.assertEqual(
            [event["kind"] for event in self.events],
            [
                "workflow_started",
                "step_started",
                "agent_finished",
                "step_finished",
                "step_started",
                "step_finished",
                "workflow_finished",
            ],
        )
        self.assertEqual(
            [event["run_id"] for event in self.events], [result.run_id] * 7
        )
        self.assertEqual(self.events[2]["backend"], "fake")
        self.assertEqual(self.events[5]["exit_code"], 0)
        self.assertTrue(all("timestamp" in event for event in self.events))
        self.assertEqual(result.agent_results["implement"], agent.result)

        persisted = self.store.get_run(result.run_id)
        self.assertEqual(persisted["source"], "bitbucket_pr")
        self.assertEqual(persisted["status"], "SUCCESS")
        self.assertEqual(
            [step["status"] for step in persisted["steps"]], ["SUCCESS", "SUCCESS"]
        )
        self.assertEqual(len(persisted["agent_runs"]), 1)
        self.assertEqual(persisted["agent_runs"][0]["backend"], "fake")
        self.assertEqual(
            [event["type"] for event in persisted["events"]],
            [event["kind"] for event in self.events],
        )
        with closing(sqlite3.connect(self.db_path)) as connection:
            prompt, raw_output = connection.execute(
                "SELECT prompt, raw_output FROM agent_runs"
            ).fetchone()
            self.assertIn("Fix a bug", prompt)
            self.assertEqual(raw_output, "changed")
            self.assertEqual(
                connection.execute(
                    "SELECT stdout FROM step_runs WHERE step_id = 'tests'"
                ).fetchone()[0],
                "passed",
            )

    async def test_generic_engine_prompt_does_not_depend_on_provider(self):
        prompts = []
        agent = FakeAgentBackend(AgentResult(True, 0, "done", "", "done"))
        for source, item_type in (("jira", "Bug"), ("linear", "issue")):
            self.item.source = source
            self.item.type = item_type
            await self.engine(RecordingRunner(), {"implementer": agent}).execute(
                self.item, self.workflow(self.agent_step())
            )
            prompts.append(agent.calls[-1].prompt)
        self.assertEqual(prompts[0], prompts[1])

    async def test_injected_agent_planner_owns_prompt_and_policy(
        self,
    ):
        self.item.type = "code_review"
        self.item.title = "Review {{description}}"
        self.item.description = "Description with {{title}}."
        self.item.source_metadata = {
            "review_context": {
                "mode": "comment_response",
                "head_sha": "a83cd12",
                "comments": [
                    {
                        "id": 7,
                        "activity_id": 804,
                        "text": "Why this approach? {{title}}",
                    }
                ],
                "new_comment_ids": [7],
            }
        }
        output = '{"summary":"Looks sound","findings":[],"responses":[]}'
        agent = FakeAgentBackend(AgentResult(True, 0, output, "", output))
        from app.agents.policy import AgentAccess, AgentPolicy
        from app.domain import AgentRequest
        from app.workflows.engine import PreparedAgentStep

        def planner(item, step, context):
            return PreparedAgentStep(
                AgentRequest(
                    work_item=item,
                    role=step.agent,
                    prompt="provider supplied review prompt",
                    cwd=context.cwd,
                    policy=AgentPolicy(access=AgentAccess.READ_ONLY),
                    on_output=context.on_output,
                    cancel_event=context.cancel_event,
                )
            )

        result = await self.engine(
            RecordingRunner(), {"reviewer": agent}, planner=planner
        ).execute(
            self.item,
            self.workflow(AgentStep(id="review", type="agent", agent="reviewer")),
        )

        self.assertEqual(agent.calls[0].prompt, "provider supplied review prompt")
        self.assertEqual(agent.calls[0].policy.access, AgentAccess.READ_ONLY)
        self.assertEqual(result.agent_results["review"].stdout, output)

    async def test_command_failure_stops_later_steps(self):
        runner = RecordingRunner(ProcessResult(3, "", "failure", 0.01))
        agent = FakeAgentBackend(AgentResult(True, 0, "", "", ""))
        result = await self.engine(runner, {"implementer": agent}).execute(
            self.item, self.workflow(self.command_step(), self.agent_step())
        )
        self.assertEqual((result.status, result.failed_step), ("FAILED", "tests"))
        self.assertEqual(len(result.step_results), 1)
        self.assertEqual(result.step_results[0].exit_code, 3)
        self.assertEqual(result.error, "Command exited with code 3")
        self.assertEqual(result.step_results[0].error, result.error)
        self.assertEqual(self.events[-2]["error"], result.error)
        self.assertEqual(agent.calls, [])
        persisted = self.store.get_run(result.run_id)
        self.assertEqual(persisted["status"], "FAILED")
        self.assertEqual([step["step_id"] for step in persisted["steps"]], ["tests"])
        self.assertEqual(self.events[-1]["failed_step"], "tests")

    async def test_agent_failure_stops_command_even_with_zero_exit_code(self):
        agent = FakeAgentBackend(AgentResult(False, 0, "", "failed", "failed"))
        runner = RecordingRunner()
        result = await self.engine(runner, {"implementer": agent}).execute(
            self.item, self.workflow(self.agent_step(), self.command_step())
        )
        self.assertEqual((result.status, result.failed_step), ("FAILED", "implement"))
        self.assertEqual(result.error, "Agent backend reported failure (exit 0)")
        self.assertEqual(runner.requests, [])
        self.assertEqual(
            self.store.get_run(result.run_id)["agent_runs"][0]["exit_code"], 0
        )

    async def test_timeout_and_missing_command_are_failed_steps(self):
        for runner, commands, expected_error in (
            (
                RecordingRunner(ProcessResult(None, "partial", "", 0.01, True)),
                {"service": ["test"]},
                "Command timed out",
            ),
            (RecordingRunner(), {}, "ValueError"),
        ):
            with self.subTest(expected_error=expected_error):
                result = await self.engine(runner, commands=commands).execute(
                    self.item, self.workflow(self.command_step())
                )
                self.assertEqual(result.status, "FAILED")
                self.assertIn(expected_error, result.error)
                self.assertEqual(self.store.get_run(result.run_id)["status"], "FAILED")

    async def test_explicit_argv_runs_in_workspace_without_shell(self):
        runner = RecordingRunner(ProcessResult(0, "", "", 0.01))
        step = CommandStep(
            id="check",
            type="command",
            executable="tool",
            args=["two words", "a&b"],
            timeout_minutes=2,
        )
        result = await self.engine(runner, commands={}).execute(
            self.item, self.workflow(step)
        )
        self.assertEqual(result.status, "SUCCESS")
        self.assertEqual(runner.requests[0].executable, "tool")
        self.assertEqual(runner.requests[0].args, ["two words", "a&b"])
        self.assertEqual(runner.requests[0].cwd, self.workspace)
        self.assertEqual(runner.requests[0].timeout_seconds, 120)

    async def test_command_uses_explicit_environment_without_parent_secret(self):
        step = CommandStep(
            id="check",
            type="command",
            executable=sys.executable,
            args=["-c", "import os; print(os.getenv('JIRA_TOKEN', 'missing'))"],
        )
        with patch.dict(os.environ, {"JIRA_TOKEN": "secret-token"}):
            filtered = {
                name: value
                for name, value in os.environ.items()
                if name != "JIRA_TOKEN"
            }
            result = await self.engine(ProcessRunner(), command_env=filtered).execute(
                self.item, self.workflow(step)
            )
        self.assertEqual(result.status, "SUCCESS")
        with closing(sqlite3.connect(self.db_path)) as connection:
            output = connection.execute("SELECT stdout FROM step_runs").fetchone()[0]
        self.assertEqual(output.strip(), "missing")

    async def test_repository_tests_map_portable_python_names_to_worktree_venv(self):
        profile = PythonPytestProfile(
            ProcessRunner(), {}, {}, None,
            configured_command=default_python_test_command(),
        )
        expected = str(
            (self.workspace / default_python_test_command()[0]).resolve()
        )

        self.assertEqual(
            profile.resolve_command(self.workspace, ["python", "-m", "pytest"]),
            [expected, "-m", "pytest"],
        )
        self.assertEqual(
            profile.resolve_command(
                self.workspace, [".venv/Scripts/python.exe", "-m", "pytest"]
            ),
            [expected, "-m", "pytest"],
        )

    async def test_repository_tests_reject_host_python_and_path_lookup(self):
        external_python = self.root / "python.exe"
        external_python.touch()
        profile = PythonPytestProfile(
            ProcessRunner(), {}, {}, None,
            configured_command=default_python_test_command(),
        )
        for command in (
            [sys.executable, "-m", "pytest"],
            ["pytest"],
            ["..\\outside\\python.exe", "-m", "pytest"],
            [str(external_python), "-m", "pytest"],
        ):
            with self.subTest(command=command), self.assertRaises(ValueError):
                profile.resolve_command(self.workspace, command)

    async def test_repository_tests_fail_clearly_when_worktree_venv_is_missing(self):
        (self.workspace / default_python_test_command()[0]).unlink()
        profile = PythonPytestProfile(
            ProcessRunner(), {}, {}, None,
            configured_command=default_python_test_command(),
        )

        with self.assertRaisesRegex(ValueError, "interpreter is missing"):
            profile.resolve_command(self.workspace, default_python_test_command())

    async def test_cli_only_engine_runs_explicit_generic_python_check(self):
        runner = RecordingRunner(ProcessResult(0, "checked", "", 0.01))
        command = [sys.executable, "-c", "assert 1 == 1"]

        result = await self.engine(
            runner, commands={"service": command}
        ).execute(self.item, self.workflow(self.command_step()))

        self.assertEqual(result.status, "SUCCESS")
        self.assertEqual(runner.requests[0].executable, sys.executable)
        self.assertEqual(runner.requests[0].args, command[1:])

    async def test_repository_setup_receives_registry_env_and_tests_do_not(self):
        (self.workspace / "requirements.txt").write_text("pytest\n", encoding="utf-8")
        runner = RecordingRunner(
            ProcessResult(0, "venv created", "", 0.01),
            ProcessResult(0, "installed", "", 0.01),
            ProcessResult(0, "venv checked", "", 0.01),
            ProcessResult(0, "installed again", "", 0.01),
            ProcessResult(0, "passed", "", 0.01),
        )
        profile = PythonPytestProfile(
            runner,
            {"PATH": "safe-path"},
            {
                "PATH": "safe-path",
                "PIP_INDEX_URL": "https://user:secret@example.invalid/simple",
                "JIRA_TOKEN": "jira-secret",
            },
            "3.12",
            configured_command=default_python_test_command(),
        )
        profile.classify_report = Mock(
            return_value=JUnitTestReport(JUnitOutcome.PASS, "All tests passed", 1)
        )
        engine = WorkflowEngine(
            runner,
            {},
            self.store,
            {"service": default_python_test_command()},
            command_env={"PATH": "safe-path"},
            repository_test_profile=profile,
        )

        result = await engine.execute(
            self.item,
            self.workflow(
                CommandStep(id="setup", type="command", command="repository_setup"),
                self.command_step(),
            ),
        )

        self.assertEqual(result.status, "SUCCESS")
        self.assertEqual(len(runner.requests), 5)
        self.assertEqual(
            runner.requests[0].executable,
            "py" if os.name == "nt" else "python3.12",
        )
        self.assertEqual(
            runner.requests[0].args[:3],
            ["-3.12", "-m", "venv"]
            if os.name == "nt"
            else ["-m", "venv", "--clear"],
        )
        self.assertNotIn("PIP_INDEX_URL", runner.requests[0].env)
        self.assertNotIn("JIRA_TOKEN", runner.requests[1].env)
        self.assertEqual(runner.requests[1].env["PIP_INDEX_URL"], "https://user:secret@example.invalid/simple")
        self.assertNotIn("JIRA_TOKEN", runner.requests[3].env)
        self.assertEqual(runner.requests[3].env["PIP_INDEX_URL"], "https://user:secret@example.invalid/simple")
        self.assertEqual(
            runner.requests[3].env["UV_DEFAULT_INDEX"],
            "https://user:secret@example.invalid/simple",
        )
        self.assertNotIn("PIP_INDEX_URL", runner.requests[2].env)
        self.assertEqual(runner.requests[2].env, {"PATH": "safe-path"})

    async def test_injected_profile_owns_setup_and_junit_success(self):
        profile = JUnitCommandProfile(RecordingRunner(), ["test-tool", "{test_paths}", "{junit_report}"])
        profile.prepare = AsyncMock(wraps=profile.prepare)

        async def run_tests(workspace, test_paths, report_path, **_kwargs):
            self.assertEqual(workspace, self.workspace)
            self.assertIsNone(test_paths)
            report_path.write_text(
                '<testsuites tests="1" failures="0" errors="0">'
                '<testsuite><testcase name="green"/></testsuite></testsuites>',
                encoding="utf-8",
            )
            return ProcessResult(0, "passed", "", 0.01)

        profile.run_tests = AsyncMock(side_effect=run_tests)
        profile.classify_report = Mock(wraps=profile.classify_report)
        runner = RecordingRunner()
        engine = WorkflowEngine(
            runner,
            {},
            self.store,
            {},
            repository_test_profile=profile,
        )

        result = await engine.execute(
            self.item,
            self.workflow(
                CommandStep(id="setup", type="command", command="repository_setup"),
                self.command_step(),
            ),
        )

        self.assertEqual(result.status, "SUCCESS")
        self.assertEqual(profile.prepare.await_count, 2)
        profile.run_tests.assert_awaited_once()
        profile.classify_report.assert_called_once()
        self.assertEqual(runner.requests, [])

    async def test_injected_profile_does_not_accept_invalid_junit_as_green(self):
        profile = JUnitCommandProfile(RecordingRunner(), ["test-tool", "{test_paths}", "{junit_report}"])
        profile.run_tests = AsyncMock(return_value=ProcessResult(0, "", "", 0.01))
        engine = WorkflowEngine(
            RecordingRunner(),
            {},
            self.store,
            {},
            repository_test_profile=profile,
        )

        result = await engine.execute(self.item, self.workflow(self.command_step()))

        self.assertEqual(result.status, "FAILED")
        self.assertEqual(result.failed_step, "tests")
        self.assertIn("valid JUnit report", self.store.get_run_logs(result.run_id)[-1]["stderr"])

    async def test_observer_error_is_logged_without_interrupting_workflow(self):
        def broken_observer(event):
            raise RuntimeError("observer failed")

        engine = WorkflowEngine(
            RecordingRunner(ProcessResult(0, "", "", 0.01)),
            {},
            self.store,
            {"service": ["tool"]},
            broken_observer,
        )
        with self.assertLogs("app.workflows.engine", level="ERROR") as captured:
            result = await engine.execute(self.item, self.workflow(self.command_step()))
        self.assertEqual(result.status, "SUCCESS")
        self.assertEqual(len(captured.records), 4)
        self.assertEqual(len(self.store.get_run(result.run_id)["events"]), 4)

    async def test_step_guard_stops_before_agent_without_splitting_the_run(self):
        first = FakeAgentBackend(AgentResult(True, 0, "", "", ""))
        following = FakeAgentBackend(AgentResult(True, 0, "", "", ""))
        workflow = self.workflow(
            AgentStep(id="investigate", type="agent", agent="investigator"),
            AgentStep(id="write_test", type="agent", agent="test_writer"),
        )
        result = await self.engine(
            RecordingRunner(), {"investigator": first, "test_writer": following}
        ).execute(
            self.item,
            workflow,
            before_step=lambda _item, step: (
                "worktree changed" if step.id == "write_test" else None
            ),
        )

        history = self.store.get_run(result.run_id)
        self.assertEqual(result.status, "FAILED")
        self.assertEqual(result.failed_step, "write_test")
        self.assertEqual(
            [step["step_id"] for step in history["steps"]], ["investigate"]
        )
        self.assertEqual(len(first.calls), 1)
        self.assertEqual(following.calls, [])

    async def test_operational_exception_is_recorded_without_exception_text(self):
        runner = RecordingRunner(RuntimeError("secret-token"))
        result = await self.engine(runner).execute(
            self.item, self.workflow(self.command_step())
        )
        self.assertEqual(result.status, "FAILED")
        self.assertEqual(result.error, "command step failed (RuntimeError)")
        self.assertNotIn("secret-token", json.dumps(self.store.get_run(result.run_id)))
        self.assertNotIn("secret-token", json.dumps(self.events))
        self.assertEqual(self.store.incomplete_runs(), [])

    async def test_agent_exception_still_records_agent_attempt(self):
        class BrokenAgent:
            name = "broken"

            async def execute(self, request):
                raise RuntimeError("secret-token")

        result = await self.engine(
            RecordingRunner(), {"implementer": BrokenAgent()}
        ).execute(self.item, self.workflow(self.agent_step()))
        self.assertEqual(result.status, "FAILED")
        self.assertEqual(result.error, "agent step failed (RuntimeError)")
        self.assertEqual(
            self.store.get_run(result.run_id)["agent_runs"][0]["backend"], "broken"
        )

    async def test_custom_backend_exception_is_persisted_without_secret_log(self):
        class BackendFailure(Exception):
            pass

        class BrokenAgent:
            name = "broken"

            async def execute(self, request):
                raise BackendFailure("secret-token")

        with self.assertLogs("app.workflows.engine", level="ERROR") as captured:
            result = await self.engine(
                RecordingRunner(), {"implementer": BrokenAgent()}
            ).execute(self.item, self.workflow(self.agent_step()))
        self.assertEqual((result.status, result.failed_step), ("FAILED", "implement"))
        self.assertEqual(result.error, "agent step failed (BackendFailure)")
        self.assertEqual(self.store.get_run(result.run_id)["status"], "FAILED")
        self.assertEqual(self.store.incomplete_runs(), [])
        self.assertIn("BackendFailure", captured.output[0])
        self.assertNotIn("secret-token", captured.output[0])
        self.assertFalse(captured.records[0].exc_info)

    async def test_agent_timeout_records_failed_attempt_and_stops(self):
        class SlowAgent:
            name = "slow"

            async def execute(self, request):
                await asyncio.sleep(10)

        runner = RecordingRunner()
        step = AgentStep(
            id="implement", type="agent", agent="implementer", timeout_minutes=0.0001
        )
        result = await self.engine(runner, {"implementer": SlowAgent()}).execute(
            self.item, self.workflow(step, self.command_step())
        )
        self.assertEqual((result.status, result.failed_step), ("FAILED", "implement"))
        self.assertEqual(result.error, "Agent timed out")
        self.assertEqual(runner.requests, [])
        self.assertEqual(len(self.store.get_run(result.run_id)["agent_runs"]), 1)

    async def test_process_cancellation_persists_interrupted_and_propagates(self):
        runner = RecordingRunner(ProcessCancelled("stopped"))
        with self.assertRaises(ProcessCancelled):
            await self.engine(runner).execute(
                self.item, self.workflow(self.command_step())
            )
        persisted = self.store.list_runs()[0]
        self.assertEqual(persisted["status"], "INTERRUPTED")
        self.assertEqual(
            self.store.get_run(persisted["id"])["steps"][0]["status"], "FAILED"
        )
        self.assertEqual(self.events[-2]["status"], "INTERRUPTED")
        self.assertEqual(self.events[-1]["status"], "INTERRUPTED")
        self.assertEqual(self.store.incomplete_runs(), [])

    async def test_run_cancellation_does_not_continue_after_agent_returns(self):
        cancel_event = threading.Event()

        class FinishingAgent:
            name = "fake"

            async def execute(self, request):
                cancel_event.set()
                return AgentResult(True, 0, "finished", "", "finished")

        with self.assertRaises(RunCancelled):
            await self.engine(
                RecordingRunner(),
                {"implementer": FinishingAgent()},
                cancel_event=cancel_event,
            ).execute(self.item, self.workflow(self.agent_step(), self.command_step()))

        run = self.store.list_runs()[0]
        self.assertEqual(run["status"], "INTERRUPTED")
        snapshot = self.store.get_run(run["id"])
        self.assertEqual(snapshot["steps"][0]["status"], "INTERRUPTED")
        self.assertEqual(len(snapshot["steps"]), 1)

    async def test_asyncio_cancellation_persists_interrupted_and_propagates(self):
        class WaitingRunner:
            def __init__(self):
                self.started = asyncio.Event()

            async def run(self, request):
                self.started.set()
                await asyncio.Event().wait()

        runner = WaitingRunner()
        task = asyncio.create_task(
            self.engine(runner).execute(self.item, self.workflow(self.command_step()))
        )
        await runner.started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.store.list_runs()[0]["status"], "INTERRUPTED")
        self.assertEqual(self.store.incomplete_runs(), [])

    async def test_real_process_runner_executes_local_python(self):
        step = CommandStep(
            id="local",
            type="command",
            executable=sys.executable,
            args=["-c", "import os; print(os.path.basename(os.getcwd()))"],
        )
        result = await self.engine(ProcessRunner()).execute(
            self.item, self.workflow(step)
        )
        self.assertEqual(result.status, "SUCCESS")
        with closing(sqlite3.connect(self.db_path)) as connection:
            output = connection.execute("SELECT stdout FROM step_runs").fetchone()[0]
        self.assertEqual(output.strip(), "workspace")


if __name__ == "__main__":
    unittest.main()
