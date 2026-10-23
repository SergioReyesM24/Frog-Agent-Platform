import hashlib
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from app.domain import WorkItem
from app.repositories.git.workspace import GitWorkspace, WorktreeSnapshot
from app.runtime.environment import (
    repository_command_environment,
    repository_setup_environment,
)
from app.runtime.process_runner import ProcessResult, ProcessRunner
from app.testing.profiles import JUnitOutcome, PythonPytestProfile
from app.testing.regression import (
    RegressionConfirmed,
    RegressionTestVerifier,
)


class RegressionRedTest(unittest.TestCase):
    def _profile(self):
        command_environment = repository_command_environment(os.environ)
        setup_environment = repository_setup_environment(os.environ)
        return PythonPytestProfile(
            ProcessRunner(),
            command_environment,
            setup_environment,
            None,
            configured_command=[sys.executable, "-m", "pytest"],
        )

    def test_existing_test_arguments_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "interpreter, -m, pytest"):
            PythonPytestProfile(
                ProcessRunner(), {}, {}, None,
                configured_command=[sys.executable, "-m", "pytest", "tests/test_existing.py"],
            ).build_test_command(["tests/test_reproduction.py"], Path("results.xml"))

    def test_green_command_runs_every_protected_regression_file(self):
        command = self._profile().build_test_command(
            ["tests/test_first.py", "tests/test_second.py"], Path("results.xml")
        )
        self.assertEqual(command[3:5], ["tests/test_first.py", "tests/test_second.py"])

    def test_real_pytest_assertion_failure_is_reported_as_red(self):
        with tempfile.TemporaryDirectory() as workspace_directory:
            workspace = Path(workspace_directory)
            tests = workspace / "tests"
            tests.mkdir()
            regression_test = tests / "test_reproduction.py"
            regression_test.write_text(
                "def test_bug_reproduces():\n    assert 1 == 2\n",
                encoding="utf-8",
            )
            (workspace / "pyproject.toml").write_text(
                '[tool.pytest.ini_options]\naddopts = ""\n',
                encoding="utf-8",
            )
            (tests / "test_existing.py").write_text(
                "def test_not_the_regression():\n    assert (\n",
                encoding="utf-8",
            )
            with tempfile.TemporaryDirectory(prefix="red-report-") as report_directory:
                report_root = Path(report_directory)
                junit_path = report_root / "results.xml"
                profile = self._profile()
                command = profile.build_test_command(
                    ["tests/test_reproduction.py"], junit_path
                )
                test_environment = os.environ.copy()
                test_environment.pop("PYTEST_ADDOPTS", None)
                result = subprocess.run(
                    command,
                    cwd=workspace,
                    env=test_environment,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual(
                    profile.classify_report(junit_path).outcome,
                    JUnitOutcome.ASSERTION_FAILURE,
                )

    def test_runtime_configuration_failure_is_not_accepted_as_red(self):
        with tempfile.TemporaryDirectory() as workspace_directory:
            workspace = Path(workspace_directory)
            tests = workspace / "tests"
            tests.mkdir()
            (tests / "test_reproduction.py").write_text(
                "def test_bug_reproduces():\n"
                "    raise ValueError('service name is missing')\n",
                encoding="utf-8",
            )
            with tempfile.TemporaryDirectory(prefix="red-report-") as report_directory:
                junit_path = Path(report_directory) / "results.xml"
                profile = self._profile()
                command = profile.build_test_command(
                    ["tests/test_reproduction.py"], junit_path
                )
                test_environment = os.environ.copy()
                test_environment.pop("PYTEST_ADDOPTS", None)
                result = subprocess.run(
                    command,
                    cwd=workspace,
                    env=test_environment,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual(
                    profile.classify_report(junit_path).outcome,
                    JUnitOutcome.INFRASTRUCTURE_FAILURE,
                )

    def test_full_suite_respects_importlib_for_duplicate_test_names(self):
        with tempfile.TemporaryDirectory() as workspace_directory:
            workspace = Path(workspace_directory)
            (workspace / "pyproject.toml").write_text(
                '[tool.pytest.ini_options]\naddopts = "--import-mode=importlib"\n',
                encoding="utf-8",
            )
            protected_path = workspace / "tests" / "test_protected.py"
            protected_path.parent.mkdir(parents=True)
            protected_path.write_text(
                "def test_protected_regression():\n    assert True\n",
                encoding="utf-8",
            )
            marker = workspace / "duplicate_tests_ran.txt"
            duplicate_test = (
                "from pathlib import Path\n"
                f"marker = Path({str(marker)!r})\n"
                "def test_duplicate_name():\n"
                "    with marker.open('a', encoding='utf-8') as result:\n"
                "        result.write('ran\\n')\n"
            )
            for directory in (
                workspace / "src" / "app" / "services" / "tests",
                workspace / "tests" / "services",
            ):
                directory.mkdir(parents=True)
                (directory / "test_historial_mapper.py").write_text(
                    duplicate_test,
                    encoding="utf-8",
                )

            protected = RegressionConfirmed(
                "tests/test_protected.py",
                hashlib.sha256(protected_path.read_bytes()).hexdigest(),
            )
            item = WorkItem(
                source="jira",
                external_id="ABC-1",
                type="Bug",
                state="ready",
                title="Duplicate pytest names",
                description="",
                repository="repo",
                branch="feature/ABC-1",
                workspace=workspace,
            )
            git = Mock()
            git.inspect.return_value = ([], "")
            git.head_state.return_value = ("HEAD", "")
            git.snapshot.return_value = WorktreeSnapshot(
                head=("HEAD", ""), changed_files=(), diff="", content_hashes=()
            )
            verifier = RegressionTestVerifier(
                git,
                self._profile(),
            )

            with patch(
                "app.testing.profiles._resolve_python_interpreter",
                return_value=sys.executable,
            ), patch.object(
                verifier._profile,
                "prepare",
                new=AsyncMock(return_value=ProcessResult(0, "", "", 0.0)),
            ):
                failure = verifier.verify_full_suite(item, (protected,), None)

            self.assertIsNone(failure)
            self.assertEqual(
                marker.read_text(encoding="utf-8").splitlines(), ["ran", "ran"]
            )

    def test_green_and_full_suite_reject_test_runner_worktree_mutations(self):
        for full_suite in (False, True):
            for mutation in ("product", "head"):
                with self.subTest(full_suite=full_suite, mutation=mutation):
                    with tempfile.TemporaryDirectory() as directory:
                        workspace = Path(directory)
                        test_path = workspace / "tests" / "test_protected.py"
                        test_path.parent.mkdir()
                        test_path.write_text(
                            "def test_protected():\n    assert True\n",
                            encoding="utf-8",
                        )
                        protected = RegressionConfirmed(
                            "tests/test_protected.py",
                            hashlib.sha256(test_path.read_bytes()).hexdigest(),
                        )
                        item = WorkItem(
                            source="linear",
                            external_id="ENG-1",
                            type="issue",
                            state="ready",
                            title="Guard test",
                            description="",
                            repository="repo",
                            branch="agent/ENG-1",
                            workspace=workspace,
                        )
                        changed = {"value": False}
                        head = {"value": "HEAD"}
                        git = Mock()

                        def snapshot(
                            _workspace,
                            *,
                            changed=changed,
                            head=head,
                            mutation=mutation,
                        ):
                            return WorktreeSnapshot(
                                head=(head["value"], ""),
                                changed_files=(
                                    ("src.py",)
                                    if changed["value"] and mutation == "product"
                                    else ()
                                ),
                                diff=(
                                    "source diff"
                                    if changed["value"] and mutation == "product"
                                    else ""
                                ),
                                content_hashes=(),
                            )

                        git.snapshot.side_effect = snapshot
                        profile = Mock()
                        profile.prepare = AsyncMock(
                            return_value=ProcessResult(0, "", "", 0.0)
                        )
                        profile.classify_report.return_value = Mock(
                            outcome=JUnitOutcome.PASS
                        )

                        async def run_tests(
                            *_args,
                            changed=changed,
                            head=head,
                            mutation=mutation,
                            **_kwargs,
                        ):
                            if mutation == "product":
                                changed["value"] = True
                            else:
                                head["value"] = "new-head"
                            return ProcessResult(0, "", "", 0.0)

                        profile.run_tests = AsyncMock(side_effect=run_tests)
                        verifier = RegressionTestVerifier(git, profile)

                        failure = (
                            verifier.verify_full_suite(item, (protected,), None)
                            if full_suite
                            else verifier.verify_protected_tests(
                                item, (protected,), None
                            )
                        )

                    self.assertIsNotNone(failure)
                    self.assertEqual(failure.code, "REGRESSION_TEST_MODIFIED_WORKTREE")

    def test_green_and_full_suite_detect_untracked_source_content_changes(self):
        for full_suite in (False, True):
            with self.subTest(full_suite=full_suite):
                with tempfile.TemporaryDirectory() as directory:
                    workspace = Path(directory)
                    subprocess.run(
                        ["git", "init", "-b", "main"],
                        cwd=workspace,
                        check=True,
                        capture_output=True,
                        text=True,
                    )
                    for name, value in (
                        ("user.email", "test@example.com"),
                        ("user.name", "Test"),
                    ):
                        subprocess.run(
                            ["git", "config", name, value],
                            cwd=workspace,
                            check=True,
                            capture_output=True,
                            text=True,
                        )
                    protected_path = workspace / "tests" / "test_protected.py"
                    protected_path.parent.mkdir()
                    protected_path.write_text(
                        "def test_protected():\n    assert True\n",
                        encoding="utf-8",
                    )
                    subprocess.run(
                        ["git", "add", "tests/test_protected.py"],
                        cwd=workspace,
                        check=True,
                        capture_output=True,
                        text=True,
                    )
                    subprocess.run(
                        ["git", "commit", "-m", "baseline"],
                        cwd=workspace,
                        check=True,
                        capture_output=True,
                        text=True,
                    )
                    source_path = workspace / "src.py"
                    source_path.write_text("VALUE = 1\n", encoding="utf-8")
                    protected = RegressionConfirmed(
                        "tests/test_protected.py",
                        hashlib.sha256(protected_path.read_bytes()).hexdigest(),
                    )
                    item = WorkItem(
                        source="linear",
                        external_id="ENG-1",
                        type="issue",
                        state="ready",
                        title="Guard an untracked source",
                        description="",
                        repository="repo",
                        branch="agent/ENG-1",
                        workspace=workspace,
                    )
                    profile = Mock()
                    profile.prepare = AsyncMock(
                        return_value=ProcessResult(0, "", "", 0.0)
                    )
                    profile.classify_report.return_value = Mock(
                        outcome=JUnitOutcome.PASS
                    )

                    async def run_tests(*_args, source_path=source_path, **_kwargs):
                        source_path.write_text("VALUE = 2\n", encoding="utf-8")
                        return ProcessResult(0, "", "", 0.0)

                    profile.run_tests = AsyncMock(side_effect=run_tests)
                    verifier = RegressionTestVerifier(
                        GitWorkspace(workspace, "main", workspace / "workspaces"),
                        profile,
                    )

                    failure = (
                        verifier.verify_full_suite(item, (protected,), None)
                        if full_suite
                        else verifier.verify_protected_tests(item, (protected,), None)
                    )

                self.assertIsNotNone(failure)
                self.assertEqual(failure.code, "REGRESSION_TEST_MODIFIED_WORKTREE")
