"""Small behavioral profiles for preparing and validating repository tests."""

from __future__ import annotations

import fnmatch
import os
import re
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path, PurePosixPath
from threading import Event
from typing import Protocol

from app.repositories.runtime import RepositoryRuntime
from app.runtime.environment import (
    repository_command_environment,
    repository_setup_environment,
)
from app.runtime.process_runner import ProcessRequest, ProcessResult, ProcessRunner
from app.testing.python_setup import prepare_python_workspace


class JUnitOutcome(str, Enum):
    PASS = "pass"
    ASSERTION_FAILURE = "assertion_failure"
    INFRASTRUCTURE_FAILURE = "infrastructure_failure"


@dataclass(frozen=True)
class JUnitTestReport:
    outcome: JUnitOutcome
    summary: str
    executed: int = 0
    failures: int = 0
    errors: int = 0


@dataclass(frozen=True)
class TestWriterContext:
    cwd: Path
    instructions: str


class RepositoryTestProfile(Protocol):
    """Own test discovery, setup, invocation, and RED/GREEN report semantics."""

    @property
    def agent_test_command(self) -> tuple[str, ...]: ...

    @property
    def managed_test_runtime(self) -> bool: ...

    def test_files(self, workspace: Path) -> frozenset[str]: ...

    def test_writer_context(self, workspace: Path) -> TestWriterContext: ...

    def regression_path(
        self, changed_files: Sequence[str], before: frozenset[str]
    ) -> str | None: ...

    def is_within_test_root(self, path: str) -> bool: ...

    def validate_protected_path(self, path: str) -> bool: ...

    def build_test_command(
        self, test_paths: Sequence[str] | None, report_path: Path
    ) -> list[str]: ...

    async def prepare(
        self,
        workspace: Path,
        *,
        timeout_seconds: float | None,
        cancel_event: Event | None,
        on_output: Callable[[str, str], None] | None = None,
    ) -> ProcessResult: ...

    async def run_tests(
        self,
        workspace: Path,
        test_paths: Sequence[str] | None,
        report_path: Path,
        *,
        timeout_seconds: float | None,
        cancel_event: Event | None,
        on_output: Callable[[str, str], None] | None = None,
    ) -> ProcessResult: ...

    def classify_report(self, report_path: Path) -> JUnitTestReport: ...

    def resolve_command(self, workspace: Path, command: Sequence[str]) -> list[str]: ...

    async def validate_repository(
        self,
        workspace: Path,
        report_path: Path,
        *,
        timeout_seconds: float | None,
        cancel_event: Event | None,
        on_output: Callable[[str, str], None] | None = None,
    ) -> ProcessResult: ...


@dataclass(frozen=True)
class _JUnitBase:
    test_root: str
    test_patterns: tuple[str, ...]
    assertion_failure_types: frozenset[str]

    def test_writer_context(self, workspace: Path) -> TestWriterContext:
        root = _test_root(workspace, self.test_root, create=True)
        return TestWriterContext(
            root,
            f"Create exactly one new test file under `{self.test_root}/`, matching "
            + ", ".join(self.test_patterns)
            + ". Only modify that new file. Use the configured test command and existing repository conventions.",
        )

    def test_files(self, workspace: Path) -> frozenset[str]:
        root = _test_root(workspace, self.test_root, create=True)
        files: set[str] = set()
        for path in root.rglob("*"):
            if path.is_symlink():
                raise ValueError("symbolic links are not allowed inside the test root")
            if path.is_file():
                files.add(path.relative_to(workspace).as_posix())
        return frozenset(files)

    def regression_path(
        self, changed_files: Sequence[str], before: frozenset[str]
    ) -> str | None:
        if len(changed_files) != 1:
            return None
        relative = _safe_test_path(changed_files[0], self.test_root)
        if relative is None or relative in before or not self._is_test_file(relative):
            return None
        return relative

    def is_within_test_root(self, path: str) -> bool:
        return _safe_test_path(path, self.test_root) is not None

    def validate_protected_path(self, path: str) -> bool:
        relative = _safe_test_path(path, self.test_root)
        return relative is not None and self._is_test_file(relative)

    def classify_report(self, report_path: Path) -> JUnitTestReport:
        try:
            root = ET.parse(report_path).getroot()
        except (OSError, ET.ParseError):
            return JUnitTestReport(
                JUnitOutcome.INFRASTRUCTURE_FAILURE,
                "Test runner did not produce a valid JUnit report",
            )
        cases = list(root.iter("testcase"))
        executed = [case for case in cases if case.find("skipped") is None]
        failures = [failure for failure in root.iter("failure")]
        errors = [error for error in root.iter("error")]
        declared_failures = _xml_count(root, "failures")
        declared_errors = _xml_count(root, "errors")
        if not executed:
            return JUnitTestReport(
                JUnitOutcome.INFRASTRUCTURE_FAILURE,
                "Test runner did not execute any tests",
                errors=max(len(errors), declared_errors),
            )
        failure_count = max(len(failures), declared_failures)
        error_count = max(len(errors), declared_errors)
        if error_count:
            return JUnitTestReport(
                JUnitOutcome.INFRASTRUCTURE_FAILURE,
                _junit_summary(root) or "JUnit reported test errors",
                len(executed),
                failure_count,
                error_count,
            )
        if not failure_count:
            return JUnitTestReport(JUnitOutcome.PASS, "All tests passed", len(executed))
        assertion_only = bool(failures) and all(
            _is_assertion_failure(failure, self.assertion_failure_types)
            for failure in failures
        )
        return JUnitTestReport(
            JUnitOutcome.ASSERTION_FAILURE
            if assertion_only
            else JUnitOutcome.INFRASTRUCTURE_FAILURE,
            _junit_summary(root) or "JUnit reported test failures",
            len(executed),
            failure_count,
            error_count,
        )

    def _is_test_file(self, path: str) -> bool:
        name = PurePosixPath(path).name
        return any(fnmatch.fnmatchcase(name, pattern) for pattern in self.test_patterns)


class PythonPytestProfile(_JUnitBase):
    """The existing Python/pytest setup and assertion-based RED semantics."""

    def __init__(
        self,
        runner: ProcessRunner,
        command_environment: Mapping[str, str],
        setup_environment: Mapping[str, str],
        python_version: str | None,
        repository_runtime: RepositoryRuntime | None = None,
        configured_command: Sequence[str] | None = None,
    ) -> None:
        super().__init__(
            "tests",
            ("test_*.py", "*_test.py"),
            frozenset({"AssertionError", "Failed"}),
        )
        self._runner = runner
        self._command_environment = dict(command_environment)
        self._setup_environment = dict(setup_environment)
        self._python_version = python_version
        self._repository_runtime = repository_runtime
        self._configured_command = list(configured_command or default_python_test_command())

    @property
    def agent_test_command(self) -> tuple[str, ...]:
        command = (
            self._repository_runtime.test_command
            if self._repository_runtime is not None
            else self._configured_command
        )
        return tuple(command)

    @property
    def managed_test_runtime(self) -> bool:
        return self._repository_runtime is not None

    async def prepare(
        self,
        workspace: Path,
        *,
        timeout_seconds: float | None,
        cancel_event: Event | None,
        on_output: Callable[[str, str], None] | None = None,
    ) -> ProcessResult:
        if self._repository_runtime is not None:
            return await self._repository_runtime.prepare(
                workspace,
                timeout_seconds=timeout_seconds,
                cancel_event=cancel_event,
                on_output=on_output,
            )
        return await prepare_python_workspace(
            workspace,
            self._runner,
            self._setup_environment,
            on_output or (lambda _stream, _text: None),
            timeout_seconds,
            cancel_event,
            self._python_version,
        )

    async def run_tests(
        self,
        workspace: Path,
        test_paths: Sequence[str] | None,
        report_path: Path,
        *,
        timeout_seconds: float | None,
        cancel_event: Event | None,
        on_output: Callable[[str, str], None] | None = None,
    ) -> ProcessResult:
        command = self.build_test_command(test_paths, report_path)
        if self._repository_runtime is not None:
            return await self._repository_runtime.run_tests(
                workspace,
                command=command,
                timeout_seconds=timeout_seconds,
                cancel_event=cancel_event,
                on_output=on_output,
                report_directory=report_path.parent,
            )
        command = self.resolve_command(workspace, command)
        environment = repository_command_environment(self._command_environment)
        environment.pop("PYTEST_ADDOPTS", None)
        return await self._runner.run(
            ProcessRequest(
                command[0],
                command[1:],
                cwd=workspace,
                timeout_seconds=timeout_seconds,
                env=environment,
                on_output=on_output,
                cancel_event=cancel_event,
            )
        )

    def resolve_command(self, workspace: Path, command: Sequence[str]) -> list[str]:
        result = list(command)
        if not result:
            raise ValueError("Test command must not be empty")
        executable_name = Path(result[0]).stem.casefold()
        if _is_python_executable_name(executable_name):
            return [_resolve_python_interpreter(workspace, result[0]), *result[1:]]
        if executable_name.startswith("pytest"):
            raise ValueError("Python tests must use the worktree's .venv interpreter")
        return _resolve_workspace_command(workspace, result)

    async def validate_repository(
        self,
        workspace: Path,
        report_path: Path,
        *,
        timeout_seconds: float | None,
        cancel_event: Event | None,
        on_output: Callable[[str, str], None] | None = None,
    ) -> ProcessResult:
        started = time.monotonic()
        preparation = await self.prepare(
            workspace,
            timeout_seconds=timeout_seconds,
            cancel_event=cancel_event,
            on_output=on_output,
        )
        if preparation.exit_code != 0 or preparation.timed_out:
            return preparation
        remaining = _remaining_budget(timeout_seconds, started)
        if remaining == 0:
            return _validation_timeout(preparation, started)
        command = (
            self._repository_runtime.test_command
            if self._repository_runtime is not None
            else self._configured_command
        )
        if len(command) >= 3 and command[1:3] == ["-m", "pytest"]:
            result = await self.run_tests(
                workspace,
                None,
                report_path,
                timeout_seconds=remaining,
                cancel_event=cancel_event,
                on_output=on_output,
            )
            return _validated_junit_result(result, self.classify_report(report_path))
        # Existing Python repositories may configure a script or `python -c` check.
        # This preserves full-suite behavior; such commands cannot establish RED.
        if self._repository_runtime is not None:
            return await self._repository_runtime.run_tests(
                workspace,
                command=command,
                timeout_seconds=remaining,
                cancel_event=cancel_event,
                on_output=on_output,
            )
        command = self.resolve_command(workspace, command)
        return await self._runner.run(
            ProcessRequest(
                command[0],
                command[1:],
                cwd=workspace,
                timeout_seconds=remaining,
                env=repository_command_environment(self._command_environment),
                cancel_event=cancel_event,
                on_output=on_output,
            )
        )

    def build_test_command(
        self, test_paths: Sequence[str] | None, report_path: Path
    ) -> list[str]:
        base = (
            self._repository_runtime.test_command
            if self._repository_runtime is not None
            else self._configured_command
        )
        return _pytest_command(base, test_paths, report_path)


class JUnitCommandProfile(_JUnitBase):
    """A language-neutral profile driven by explicit argv and JUnit output."""

    def __init__(
        self,
        runner: ProcessRunner,
        command: Sequence[str],
        *,
        test_root: str = "tests",
        test_patterns: Sequence[str] = (
            "*.test.js",
            "*.spec.js",
            "*.test.ts",
            "*.spec.ts",
        ),
        assertion_failure_types: Sequence[str] = (
            "AssertionError",
            "JestAssertionError",
        ),
        prepare_command: Sequence[str] = (),
        command_environment: Mapping[str, str] | None = None,
        setup_environment: Mapping[str, str] | None = None,
        repository_runtime: RepositoryRuntime | None = None,
    ) -> None:
        super().__init__(
            _validate_test_root(test_root),
            _validate_strings(test_patterns, "test_patterns"),
            frozenset(
                _validate_strings(assertion_failure_types, "assertion_failure_types")
            ),
        )
        self._runner = runner
        self._command = _validate_strings(command, "test_command")
        if "{junit_report}" not in " ".join(self._command):
            raise ValueError("test_command must include the {junit_report} placeholder")
        if "{test_paths}" not in self._command:
            raise ValueError(
                "test_command must include the {test_paths} argv placeholder"
            )
        self._prepare_command = _validate_strings(
            prepare_command, "prepare_command", allow_empty=True
        )
        self._command_environment = dict(command_environment or {})
        self._setup_environment = dict(setup_environment or {})
        self._repository_runtime = repository_runtime

    @property
    def agent_test_command(self) -> tuple[str, ...]:
        command = (
            self._repository_runtime.test_command
            if self._repository_runtime is not None
            else self._command
        )
        return tuple(command)

    @property
    def managed_test_runtime(self) -> bool:
        return self._repository_runtime is not None

    async def prepare(
        self,
        workspace: Path,
        *,
        timeout_seconds: float | None,
        cancel_event: Event | None,
        on_output: Callable[[str, str], None] | None = None,
    ) -> ProcessResult:
        if self._repository_runtime is not None:
            return await self._repository_runtime.prepare(
                workspace,
                timeout_seconds=timeout_seconds,
                cancel_event=cancel_event,
                on_output=on_output,
            )
        if not self._prepare_command:
            return ProcessResult(0, "", "", 0.0)
        command = self.resolve_command(workspace, self._prepare_command)
        return await self._runner.run(
            ProcessRequest(
                command[0],
                command[1:],
                cwd=workspace,
                timeout_seconds=timeout_seconds,
                env=repository_setup_environment(self._setup_environment),
                on_output=on_output,
                cancel_event=cancel_event,
            )
        )

    async def run_tests(
        self,
        workspace: Path,
        test_paths: Sequence[str] | None,
        report_path: Path,
        *,
        timeout_seconds: float | None,
        cancel_event: Event | None,
        on_output: Callable[[str, str], None] | None = None,
    ) -> ProcessResult:
        command = self.build_test_command(test_paths, report_path)
        if self._repository_runtime is not None:
            return await self._repository_runtime.run_tests(
                workspace,
                command=command,
                timeout_seconds=timeout_seconds,
                cancel_event=cancel_event,
                on_output=on_output,
                report_directory=report_path.parent,
            )
        command = self.resolve_command(workspace, command)
        return await self._runner.run(
            ProcessRequest(
                command[0],
                command[1:],
                cwd=workspace,
                timeout_seconds=timeout_seconds,
                env=repository_command_environment(self._command_environment),
                on_output=on_output,
                cancel_event=cancel_event,
            )
        )

    def resolve_command(self, workspace: Path, command: Sequence[str]) -> list[str]:
        return _resolve_workspace_command(workspace, command)

    def build_test_command(
        self, test_paths: Sequence[str] | None, report_path: Path
    ) -> list[str]:
        command_template = (
            self._repository_runtime.test_command
            if self._repository_runtime is not None
            else list(self._command)
        )
        return _expand_junit_command(command_template, test_paths, report_path)

    async def validate_repository(
        self,
        workspace: Path,
        report_path: Path,
        *,
        timeout_seconds: float | None,
        cancel_event: Event | None,
        on_output: Callable[[str, str], None] | None = None,
    ) -> ProcessResult:
        started = time.monotonic()
        preparation = await self.prepare(
            workspace,
            timeout_seconds=timeout_seconds,
            cancel_event=cancel_event,
            on_output=on_output,
        )
        if preparation.exit_code != 0 or preparation.timed_out:
            return preparation
        remaining = _remaining_budget(timeout_seconds, started)
        if remaining == 0:
            return _validation_timeout(preparation, started)
        result = await self.run_tests(
            workspace,
            None,
            report_path,
            timeout_seconds=remaining,
            cancel_event=cancel_event,
            on_output=on_output,
        )
        return _validated_junit_result(result, self.classify_report(report_path))


def _remaining_budget(timeout_seconds: float | None, started: float) -> float | None:
    return (
        None
        if timeout_seconds is None
        else max(0.0, timeout_seconds - (time.monotonic() - started))
    )


def _validation_timeout(
    prepared: ProcessResult | None, started: float
) -> ProcessResult:
    return ProcessResult(
        None,
        prepared.stdout if prepared is not None else "",
        (prepared.stderr if prepared is not None else "")
        + "\nValidation timeout after setup",
        time.monotonic() - started,
        True,
    )


def _validated_junit_result(
    result: ProcessResult, report: JUnitTestReport
) -> ProcessResult:
    if (
        result.exit_code == 0
        and not result.timed_out
        and report.outcome != JUnitOutcome.PASS
    ):
        return ProcessResult(
            1,
            result.stdout,
            result.stderr + f"\nTest report did not pass: {report.summary}",
            result.duration_seconds,
            result.timed_out,
        )
    return result


def create_repository_test_profile(
    config: Mapping[str, object],
    repository: str,
    runner: ProcessRunner,
    command_environment: Mapping[str, str],
    setup_environment: Mapping[str, str],
    *,
    configured_command: Sequence[str],
    repository_runtime: RepositoryRuntime | None = None,
) -> RepositoryTestProfile:
    """Select one explicit repository profile with a Python-compatible default."""
    from app.testing.package_indexes import python_package_index_environment

    setup_environment = python_package_index_environment(config, repository, setup_environment)
    settings: object = config.get("repository_profile", "python_pytest")
    repositories = config.get("repositories")
    if isinstance(repositories, Mapping):
        repository_settings = repositories.get(repository)
        if isinstance(repository_settings, Mapping):
            settings = repository_settings.get(
                "repository_profile", repository_settings.get("test_profile", settings)
            )
    profile_name: object
    if isinstance(settings, str):
        profile_name, options = settings, {}
    elif isinstance(settings, Mapping):
        profile_name = settings.get("name")
        options = dict(settings)
    else:
        raise TypeError("repository_profile must be a profile name or object")
    if not isinstance(profile_name, str):
        raise TypeError("repository_profile.name must be a nonempty string")
    if profile_name in {"python", "python_pytest"}:
        if options.keys() - {"name"}:
            raise ValueError("python_pytest profile does not accept extra options")
        python_version = config.get("python_version")
        if python_version is not None and (
            not isinstance(python_version, str)
            or not re.fullmatch(r"\d+\.\d+", python_version)
        ):
            raise ValueError("python_version must use MAJOR.MINOR format")
        return PythonPytestProfile(
            runner,
            command_environment,
            setup_environment,
            python_version,
            repository_runtime,
            configured_command,
        )
    if profile_name in {"junit", "junit_command"}:
        allowed = {
            "name",
            "test_root",
            "test_patterns",
            "assertion_failure_types",
            "prepare_command",
        }
        unknown = options.keys() - allowed
        if unknown:
            raise ValueError(
                f"Unknown junit_command profile options: {', '.join(sorted(unknown))}"
            )
        command = (
            repository_runtime.test_command
            if repository_runtime is not None
            else configured_command
        )
        return JUnitCommandProfile(
            runner,
            command,
            test_root=options.get("test_root", "tests"),
            test_patterns=options.get(
                "test_patterns",
                ("*.test.js", "*.spec.js", "*.test.ts", "*.spec.ts"),
            ),
            assertion_failure_types=options.get(
                "assertion_failure_types", ("AssertionError", "JestAssertionError")
            ),
            prepare_command=options.get("prepare_command", ()),
            command_environment=command_environment,
            setup_environment=setup_environment,
            repository_runtime=repository_runtime,
        )
    raise ValueError(f"Unknown repository test profile: {profile_name}")


def default_python_test_command() -> list[str]:
    executable = ".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python"
    return [executable, "-m", "pytest"]


def _is_python_executable_name(name: str) -> bool:
    return (
        name in {"python", "python3", "py"}
        or re.fullmatch(r"python\d+(?:\.\d+)?", name) is not None
        or re.fullmatch(r"py-\d+(?:\.\d+)?", name) is not None
    )


def _pytest_command(
    command: Sequence[str], test_paths: Sequence[str] | None, report_path: Path
) -> list[str]:
    if len(command) != 3 or list(command[1:]) != ["-m", "pytest"]:
        raise ValueError(
            "Python regression verification requires [interpreter, -m, pytest]"
        )
    return [
        command[0],
        "-m",
        "pytest",
        *(list(test_paths) if test_paths is not None else []),
        "--junitxml",
        str(report_path),
    ]


def _expand_junit_command(
    template: Sequence[str], test_paths: Sequence[str] | None, report_path: Path
) -> list[str]:
    result: list[str] = []
    for argument in template:
        if argument == "{test_paths}":
            result.extend(test_paths or [])
        else:
            result.append(argument.replace("{junit_report}", str(report_path)))
    return result


def _test_root(workspace: Path, relative: str, *, create: bool) -> Path:
    candidate = workspace.joinpath(*PurePosixPath(relative).parts)
    resolved_workspace = workspace.resolve()
    if candidate.is_symlink():
        raise ValueError("test root must not be a symbolic link")
    if not candidate.exists() and create:
        candidate.mkdir(parents=True)
    if not candidate.is_dir() or not candidate.resolve().is_relative_to(
        resolved_workspace
    ):
        raise ValueError("test root must be a directory inside the worktree")
    return candidate


def _safe_test_path(value: str, root: str) -> str | None:
    path = PurePosixPath(value.replace("\\", "/"))
    root_path = PurePosixPath(root)
    if path.is_absolute() or ".." in path.parts or not path.is_relative_to(root_path):
        return None
    return path.as_posix()


def _validate_test_root(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("test_root must be a nonempty relative path")
    path = PurePosixPath(value.replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise ValueError("test_root must stay inside the worktree")
    return path.as_posix()


def _validate_strings(
    values: object, field: str, *, allow_empty: bool = False
) -> tuple[str, ...]:
    if not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
        raise TypeError(f"{field} must be a sequence of strings")
    result = tuple(values)
    if (not allow_empty and not result) or any(
        not isinstance(value, str) or not value.strip() or "\0" in value
        for value in result
    ):
        raise ValueError(f"{field} must contain nonempty strings")
    return result


def _is_assertion_failure(failure: ET.Element, assertion_types: frozenset[str]) -> bool:
    if failure.get("type") in assertion_types:
        return True
    message = failure.get("message", "").strip()
    if message.startswith(("DID NOT RAISE", "Failed:")):
        return True
    text = failure.text or ""
    return any(failure_type in text for failure_type in assertion_types)


def _xml_count(root: ET.Element, name: str) -> int:
    try:
        declared = int(root.attrib.get(name, "0"))
    except ValueError:
        return 1
    suites = [suite for suite in root.iter("testsuite")]
    nested = 0
    for suite in suites:
        try:
            nested += int(suite.attrib.get(name, "0"))
        except ValueError:
            return max(1, declared)
    return max(declared, nested)


def _junit_summary(root: ET.Element) -> str:
    failure = next(root.iter("failure"), None)
    if failure is None:
        error = next(root.iter("error"), None)
        failure = error
    if failure is None:
        return ""
    failure_type = failure.get("type", "test failure")
    message = failure.get("message", "").strip()
    return (f"{failure_type}: {message}" if message else failure_type)[:1000]


def _resolve_python_interpreter(workspace: Path, executable: str) -> str:
    workspace = workspace.resolve(strict=True)
    normalized = executable.replace("\\", "/")
    portable_path = PurePosixPath(normalized)
    name = portable_path.stem.casefold()
    is_python = name in {"python", "python3", "py"} or name.startswith("python3.")
    expected = workspace / default_python_test_command()[0]
    worktree_python_paths = {".venv/bin/python", ".venv/Scripts/python.exe"}
    if not is_python:
        raise ValueError("Python tests must use the worktree's .venv interpreter")
    if len(portable_path.parts) == 1:
        candidate = expected
    elif Path(executable).is_absolute():
        candidate = Path(os.path.abspath(executable))
    else:
        candidate = Path(os.path.abspath(workspace / Path(normalized)))
    expected_lexical = Path(os.path.abspath(expected))
    if candidate != expected_lexical and normalized not in worktree_python_paths:
        raise ValueError("Python tests must use the worktree's .venv interpreter")
    parent: Path | None
    target: Path | None
    try:
        parent = expected.parent.resolve(strict=True)
        target = expected.resolve(strict=True)
    except OSError:
        parent = target = None
    if (
        not expected.is_file()
        or parent is None
        or not parent.is_relative_to(workspace)
        or target is None
        or not target.is_file()
        or (os.name != "nt" and not os.access(expected, os.X_OK))
    ):
        raise ValueError(
            "Worktree Python interpreter is missing; run setup before tests"
        )
    # Keep the lexical venv path: Linux venvs commonly symlink python to the
    # base interpreter, and resolving it would silently leave the environment.
    return str(expected_lexical)


def _resolve_workspace_command(workspace: Path, command: Sequence[str]) -> list[str]:
    result = list(_validate_strings(command, "command"))
    workspace = workspace.resolve(strict=True)
    executable = Path(result[0])
    if executable.is_absolute():
        resolved = executable.resolve()
        if not resolved.is_relative_to(workspace):
            raise ValueError("Repository test executables must be inside the worktree")
        result[0] = str(resolved)
    elif "/" in result[0] or "\\" in result[0]:
        resolved = (workspace / executable).resolve()
        if not resolved.is_file() or not resolved.is_relative_to(workspace):
            raise ValueError(
                "Repository test executable must exist inside the worktree"
            )
        result[0] = str(resolved)
    return result
