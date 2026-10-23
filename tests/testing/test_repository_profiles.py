import asyncio
import subprocess
import sys
import tempfile
import unittest
import venv
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.domain import WorkItem, WorkKind
from app.runtime.process_runner import ProcessResult, ProcessRunner
from app.testing.configuration import create_repository_test_profile
from app.testing.profiles import (
    JUnitCommandProfile,
    JUnitOutcome,
    PythonPytestProfile,
    _resolve_python_interpreter,
)
from app.workflows.bug_planning import bug_agent_plan
from app.workflows.engine import AgentExecutionContext
from app.workflows.models import AgentStep

from .helpers import temporary_workspace_directory


class RepositoryProfileTest(unittest.TestCase):
    def setUp(self):
        self.runner = ProcessRunner()

    def test_validation_does_not_start_tests_after_setup_consumes_deadline(self):
        profiles = (
            PythonPytestProfile(self.runner, {}, {}, None),
            JUnitCommandProfile(
                self.runner, ["tests", "{test_paths}", "{junit_report}"]
            ),
        )
        for profile in profiles:
            with self.subTest(profile=type(profile).__name__):
                clock = {"now": 0.0}

                async def prepare(*args, _clock=clock, **kwargs):
                    _clock["now"] = 2.0
                    return ProcessResult(0, "setup", "", 2)

                profile.prepare = AsyncMock(side_effect=prepare)
                profile.run_tests = AsyncMock()
                with patch(
                    "app.testing.profiles.time",
                    SimpleNamespace(monotonic=lambda _clock=clock: _clock["now"]),
                ):
                    result = asyncio.run(
                        profile.validate_repository(
                            Path("workspace"),
                            Path("report.xml"),
                            timeout_seconds=1,
                            cancel_event=None,
                        )
                    )
                self.assertTrue(result.timed_out)
                profile.run_tests.assert_not_awaited()

    def test_bug_writer_receives_selected_language_and_test_root(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            profile = JUnitCommandProfile(
                self.runner,
                ["node-tests", "{test_paths}", "--report={junit_report}"],
                test_root="spec",
                test_patterns=("*.test.js",),
            )
            item = WorkItem(
                "linear",
                "ENG-1",
                "incident",
                "ready",
                "title",
                "",
                "frontend",
                "topic",
                workspace,
                kind=WorkKind.BUG,
            )
            context = AgentExecutionContext(
                workspace,
                lambda *_: None,
                None,
                ("node-tests", "{test_paths}", "--report={junit_report}"),
                False,
                profile.test_writer_context,
            )
            prepared = bug_agent_plan(
                item, AgentStep(id="write", type="agent", agent="test_writer"), context
            )
            self.assertEqual(prepared.request.cwd, workspace / "spec")
            self.assertIn("*.test.js", prepared.request.prompt)
            self.assertIn("`spec/`", prepared.request.prompt)
            self.assertNotIn("pytest", prepared.request.prompt)
            self.assertNotIn("`tests/`", prepared.request.prompt)

    def test_default_and_repository_override_are_explicit(self):
        default = create_repository_test_profile(
            {},
            "repo",
            self.runner,
            {},
            {},
            configured_command=[".venv/bin/python", "-m", "pytest"],
        )
        selected = create_repository_test_profile(
            {
                "repositories": {
                    "repo": {
                        "repository_profile": {
                            "name": "junit_command",
                            "test_root": "spec",
                            "test_patterns": ["*.test.js"],
                            "assertion_failure_types": ["AssertionError"],
                        }
                    }
                }
            },
            "repo",
            self.runner,
            {},
            {},
            configured_command=[
                "jest",
                "--reporters=default",
                "--outputFile={junit_report}",
                "{test_paths}",
            ],
        )

        self.assertIsInstance(default, PythonPytestProfile)
        self.assertIsInstance(selected, JUnitCommandProfile)
        self.assertTrue(selected.is_within_test_root("spec/new.test.js"))
        self.assertFalse(selected.is_within_test_root("tests/new.test.js"))
        self.assertEqual(
            selected.build_test_command(["spec/new.test.js"], Path("result.xml")),
            [
                "jest",
                "--reporters=default",
                "--outputFile=result.xml",
                "spec/new.test.js",
            ],
        )

    @unittest.skipUnless(sys.platform.startswith("linux"), "Requires Linux venv symlinks")
    def test_linux_python_interpreter_keeps_virtual_environment_semantics(self):
        with temporary_workspace_directory() as directory:
            workspace = Path(directory)
            venv_path = workspace / ".venv"
            venv.EnvBuilder(with_pip=False).create(venv_path)
            lexical_python = venv_path / "bin" / "python"

            selected = _resolve_python_interpreter(workspace, ".venv/bin/python")
            output = subprocess.check_output(
                [selected, "-c", "import sys; print(sys.prefix); print(sys.base_prefix)"],
                text=True,
            ).splitlines()

            self.assertEqual(Path(selected), lexical_python)
            self.assertNotEqual(output[0], output[1])
            self.assertEqual(Path(output[0]), venv_path)

    def test_junit_profile_requires_explicit_report_and_test_path_contract(self):
        with self.assertRaisesRegex(ValueError, "junit_report"):
            JUnitCommandProfile(self.runner, ["jest", "{test_paths}"])
        with self.assertRaisesRegex(ValueError, "test_paths"):
            JUnitCommandProfile(self.runner, ["jest", "--output={junit_report}"])

    def test_junit_reports_distinguish_green_assertion_red_and_infrastructure(self):
        with tempfile.TemporaryDirectory() as directory:
            report_path = Path(directory) / "results.xml"
            profile = JUnitCommandProfile(
                self.runner,
                ["jest", "--output={junit_report}", "{test_paths}"],
                test_root="spec",
                test_patterns=("*.test.js",),
                assertion_failure_types=("AssertionError",),
            )

            report_path.write_text(
                '<testsuites tests="1" failures="0" errors="0">'
                '<testsuite><testcase name="green"/></testsuite></testsuites>',
                encoding="utf-8",
            )
            self.assertEqual(
                profile.classify_report(report_path).outcome, JUnitOutcome.PASS
            )

            report_path.write_text(
                '<testsuites tests="1" failures="1" errors="0">'
                '<testsuite><testcase name="red"><failure type="AssertionError">expected</failure>'
                "</testcase></testsuite></testsuites>",
                encoding="utf-8",
            )
            self.assertEqual(
                profile.classify_report(report_path).outcome,
                JUnitOutcome.ASSERTION_FAILURE,
            )

            report_path.write_text(
                '<testsuites tests="1" failures="1" errors="0">'
                '<testsuite><testcase name="broken"><failure type="TypeError">bad setup</failure>'
                "</testcase></testsuite></testsuites>",
                encoding="utf-8",
            )
            self.assertEqual(
                profile.classify_report(report_path).outcome,
                JUnitOutcome.INFRASTRUCTURE_FAILURE,
            )

            report_path.write_text("not xml", encoding="utf-8")
            self.assertEqual(
                profile.classify_report(report_path).outcome,
                JUnitOutcome.INFRASTRUCTURE_FAILURE,
            )


if __name__ == "__main__":
    unittest.main()
