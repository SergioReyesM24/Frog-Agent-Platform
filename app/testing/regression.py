"""Create and verify protected regression tests during task execution."""

import asyncio
import hashlib
import re
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from threading import Event

from app.domain import WorkItem
from app.repositories.git.workspace import (
    GitError,
    GitWorkspace,
)
from app.repositories.git.workspace import (
    WorktreeSnapshot as GitWorktreeSnapshot,
)
from app.runtime.process_runner import ProcessCancelled, RunCancelled
from app.runtime.redaction import redact_output
from app.testing.profiles import (
    JUnitOutcome,
    RepositoryTestProfile,
)


@dataclass(frozen=True)
class RegressionFailure:
    phase: str
    code: str
    details: str
    tests_status: str | None = None


@dataclass(frozen=True)
class RegressionConfirmed:
    path: str
    sha256: str


@dataclass(frozen=True)
class RegressionBaseline:
    head: tuple[str, str]
    test_files: frozenset[str]
    protected_tests: tuple[RegressionConfirmed, ...] = ()


@dataclass(frozen=True)
class RegressionSnapshot:
    git: GitWorktreeSnapshot
    protected_hashes: tuple[tuple[str, str], ...]
    guarded_hashes: tuple[tuple[str, str], ...] = ()


RegressionResult = RegressionFailure | RegressionConfirmed


class RegressionTestVerifier:
    """Own the tests-only boundary and the complete RED verification operation."""

    def __init__(
        self,
        git: GitWorkspace,
        profile: RepositoryTestProfile,
    ) -> None:
        self._git = git
        self._profile = profile

    def capture_baseline(
        self,
        workspace: Path,
        protected_tests: Sequence[RegressionConfirmed] = (),
    ) -> RegressionBaseline:
        return RegressionBaseline(
            self._git.head_state(workspace),
            self._profile.test_files(workspace),
            tuple(protected_tests),
        )

    def verify(
        self,
        item: WorkItem,
        baseline: RegressionBaseline,
        cancel_event: Event | None,
    ) -> RegressionResult:
        workspace = item.workspace
        failure = self.verify_protected_tests_hashes(
            workspace, baseline.protected_tests
        )
        if failure is not None:
            return failure
        try:
            changed_files, _diff = self._git.inspect(workspace)
            head_changed = self._git.head_state(workspace) != baseline.head
        except GitError as error:
            return RegressionFailure(
                "test_writer",
                "TEST_WRITER_WORKTREE_CHECK_FAILED",
                str(error),
            )
        if head_changed:
            return RegressionFailure(
                "test_writer",
                "TEST_WRITER_MODIFIED_HEAD",
                "TestWriter created a local commit; no changes were published",
            )
        if any(
            not self._profile.is_within_test_root(name)
            for name in changed_files
        ):
            return RegressionFailure(
                "test_writer",
                "TEST_WRITER_MODIFIED_OUTSIDE_TESTS",
                "TestWriter changed files outside tests/**; no changes were published",
            )
        path = self._profile.regression_path(changed_files, baseline.test_files)
        if path is None:
            return RegressionFailure(
                "test_writer",
                "INVALID_REPRODUCTION",
                "TestWriter must create exactly one new test file under the selected profile's test root",
            )
        regression_file = workspace / Path(*PurePosixPath(path).parts)
        if regression_file.is_symlink() or not regression_file.is_file():
            return RegressionFailure(
                "test_writer",
                "INVALID_REPRODUCTION",
                "The regression test must be a regular file inside tests/**",
            )
        try:
            protected_hash = hashlib.sha256(regression_file.read_bytes()).hexdigest()
        except OSError as error:
            return RegressionFailure(
                "test_writer",
                "INVALID_REPRODUCTION",
                redact_output(str(error), self._git.url),
            )
        try:
            self._profile.build_test_command([path], Path("."))
        except (OSError, ValueError) as error:
            return RegressionFailure(
                "regression test",
                "REGRESSION_TEST_CONFIGURATION_INVALID",
                redact_output(str(error), self._git.url),
            )

        confirmed = RegressionConfirmed(path, protected_hash)
        if self._git.head_state(workspace) != baseline.head:
            return RegressionFailure(
                "regression test setup",
                "REGRESSION_TEST_SETUP_MODIFIED_WORKTREE",
                "TestWriter changed HEAD before verification",
                tests_status="FAILED",
            )
        setup_failure = self._prepare(
            workspace,
            baseline.protected_tests,
            cancel_event,
            guarded_tests=(confirmed,),
            expected_head=baseline.head,
        )
        if setup_failure is not None:
            return setup_failure
        return self._run_test(
            item,
            path,
            baseline,
            baseline.protected_tests,
            guarded_tests=(confirmed,),
            cancel_event=cancel_event,
        )

    def verify_protected_test(
        self,
        item: WorkItem,
        protected: RegressionConfirmed,
        cancel_event: Event | None,
    ) -> RegressionFailure | None:
        """Run the RED test after implementation and require it to pass."""
        return self.verify_protected_tests(item, (protected,), cancel_event)

    def verify_protected_tests(
        self,
        item: WorkItem,
        protected: Sequence[RegressionConfirmed],
        cancel_event: Event | None,
    ) -> RegressionFailure | None:
        """Run all protected RED tests after implementation and require them to pass."""
        return self._verify_after_fix(item, protected, cancel_event, full_suite=False)

    def verify_full_suite(
        self,
        item: WorkItem,
        protected: Sequence[RegressionConfirmed],
        cancel_event: Event | None,
    ) -> RegressionFailure | None:
        """Run the configured full suite and keep the RED test unchanged."""
        return self._verify_after_fix(item, protected, cancel_event, full_suite=True)

    def _verify_after_fix(
        self,
        item: WorkItem,
        protected: Sequence[RegressionConfirmed],
        cancel_event: Event | None,
        *,
        full_suite: bool,
    ) -> RegressionFailure | None:
        failure = self.verify_protected_tests_hashes(item.workspace, protected)
        if failure is not None:
            return failure
        if protected:
            setup_failure = self._prepare(
                item.workspace, protected, cancel_event
            )
            if setup_failure is not None:
                return setup_failure
        try:
            test_snapshot = self._capture_worktree_snapshot(item.workspace, protected)
            with tempfile.TemporaryDirectory(prefix="frog-regression-") as directory:
                junit_path = Path(directory) / "results.xml"
                result = asyncio.run(
                    self._profile.run_tests(
                        item.workspace,
                        None if full_suite else [test.path for test in protected],
                        junit_path,
                        timeout_seconds=1800 if full_suite else 300,
                        cancel_event=cancel_event,
                    )
                )
                report = self._profile.classify_report(junit_path)
        except RunCancelled:
            raise
        except ProcessCancelled as error:
            raise GitError(
                "shutdown", "Server stopped during issue processing"
            ) from error
        except (OSError, ValueError) as error:
            code = "REGRESSION_FAILED" if full_suite else "FIX_FAILED"
            phase = "full suite" if full_suite else "verify green"
            return RegressionFailure(
                phase,
                code,
                redact_output(str(error), self._git.url),
                tests_status="FAILED",
            )

        failure = self._verify_worktree_snapshot(
            item.workspace,
            test_snapshot,
            phase="full suite" if full_suite else "verify green",
            code="REGRESSION_TEST_MODIFIED_WORKTREE",
            message="The repository test command changed the reviewed worktree",
        )
        if failure is not None:
            return failure
        if (
            result.timed_out
            or result.exit_code != 0
            or report.outcome != JUnitOutcome.PASS
        ):
            code = "REGRESSION_FAILED" if full_suite else "FIX_FAILED"
            phase = "full suite" if full_suite else "verify green"
            description = (
                "The repository test suite did not pass"
                if full_suite
                else "The protected regression test did not pass after the fix"
            )
            return RegressionFailure(
                phase,
                code,
                description,
                tests_status="FAILED",
            )
        return None

    def _check_protected_test(
        self, workspace: Path, protected: RegressionConfirmed
    ) -> RegressionFailure | None:
        relative = Path(protected.path.replace("\\", "/"))
        if (
            not self._profile.validate_protected_path(protected.path)
            or re.fullmatch(r"[0-9a-f]{64}", protected.sha256) is None
        ):
            return RegressionFailure(
                "protected test",
                "PROTECTED_TEST_MODIFIED",
                "The protected regression test reference is invalid",
                tests_status="FAILED",
            )
        path = workspace / Path(*relative.parts)
        try:
            if path.is_symlink() or not path.is_file():
                raise OSError(
                    "Protected regression test is missing or not a regular file"
                )
            current_hash = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError as error:
            return RegressionFailure(
                "protected test",
                "PROTECTED_TEST_MODIFIED",
                redact_output(str(error), self._git.url),
                tests_status="FAILED",
            )
        if current_hash != protected.sha256:
            return RegressionFailure(
                "protected test",
                "PROTECTED_TEST_MODIFIED",
                "The regression test SHA-256 changed after RED was confirmed",
                tests_status="FAILED",
            )
        return None

    def verify_protected_hash(
        self, workspace: Path, protected: RegressionConfirmed
    ) -> RegressionFailure | None:
        """Check the snapshot at a workflow boundary without running tests."""
        return self.verify_protected_tests_hashes(workspace, (protected,))

    def verify_protected_tests_hashes(
        self, workspace: Path, protected: Sequence[RegressionConfirmed]
    ) -> RegressionFailure | None:
        """Check all protected snapshots at a workflow boundary."""
        for test in protected:
            failure = self._check_protected_test(workspace, test)
            if failure is not None:
                return failure
        return None

    def _prepare(
        self,
        workspace: Path,
        protected_tests: Sequence[RegressionConfirmed],
        cancel_event: Event | None,
        *,
        guarded_tests: Sequence[RegressionConfirmed] = (),
        expected_head: tuple[str, str] | None = None,
    ) -> RegressionFailure | None:
        try:
            setup_snapshot = self._capture_worktree_snapshot(
                workspace, protected_tests, guarded_tests
            )
        except (GitError, OSError, ValueError) as error:
            return RegressionFailure(
                "regression test setup",
                "REGRESSION_TEST_SETUP_FAILED",
                redact_output(str(error), self._git.url),
                tests_status="FAILED",
            )
        if expected_head is not None and setup_snapshot.git.head != expected_head:
            return RegressionFailure(
                "regression test setup",
                "REGRESSION_TEST_SETUP_MODIFIED_WORKTREE",
                "TestWriter changed HEAD before verification",
                tests_status="FAILED",
            )
        try:
            result = asyncio.run(
                self._profile.prepare(
                    workspace,
                    timeout_seconds=300,
                    cancel_event=cancel_event,
                )
            )
        except RunCancelled:
            raise
        except ProcessCancelled as error:
            raise GitError(
                "shutdown", "Server stopped during issue processing"
            ) from error
        except (OSError, ValueError) as error:
            return RegressionFailure(
                "regression test setup",
                "REGRESSION_TEST_SETUP_FAILED",
                redact_output(str(error), self._git.url),
                tests_status="FAILED",
            )
        if result.exit_code != 0 or result.timed_out:
            return RegressionFailure(
                "regression test setup",
                "REGRESSION_TEST_SETUP_FAILED",
                "Could not prepare the repository test environment",
                tests_status="FAILED",
            )
        return self._verify_worktree_snapshot(
            workspace,
            setup_snapshot,
            phase="regression test setup",
            code="REGRESSION_TEST_SETUP_MODIFIED_WORKTREE",
            message="Repository setup changed the reviewed worktree",
        )

    def _capture_worktree_snapshot(
        self,
        workspace: Path,
        protected: Sequence[RegressionConfirmed],
        guarded: Sequence[RegressionConfirmed] = (),
    ) -> RegressionSnapshot:
        git_snapshot = self._git.snapshot(workspace)

        def hashes(
            tests: Sequence[RegressionConfirmed],
        ) -> tuple[tuple[str, str], ...]:
            result: list[tuple[str, str]] = []
            for test in tests:
                path = workspace / Path(*Path(test.path.replace("\\", "/")).parts)
                if path.is_symlink() or not path.is_file():
                    raise OSError(
                        "Protected regression test is missing or not a regular file"
                    )
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                result.append((test.path, digest))
            return tuple(result)

        return RegressionSnapshot(git_snapshot, hashes(protected), hashes(guarded))

    def _verify_worktree_snapshot(
        self,
        workspace: Path,
        expected: RegressionSnapshot,
        *,
        phase: str,
        code: str,
        message: str,
    ) -> RegressionFailure | None:
        try:
            actual = self._capture_worktree_snapshot(
                workspace,
                tuple(
                    RegressionConfirmed(path, digest)
                    for path, digest in expected.protected_hashes
                ),
                tuple(
                    RegressionConfirmed(path, digest)
                    for path, digest in expected.guarded_hashes
                ),
            )
        except (GitError, OSError, ValueError) as error:
            return RegressionFailure(
                phase,
                "REGRESSION_TEST_INFRASTRUCTURE_FAILED",
                redact_output(str(error), self._git.url),
                tests_status="FAILED",
            )
        if actual.protected_hashes != expected.protected_hashes:
            return RegressionFailure(
                "protected test",
                "PROTECTED_TEST_MODIFIED",
                "The regression test SHA-256 changed after RED was confirmed",
                tests_status="FAILED",
            )
        if actual.guarded_hashes != expected.guarded_hashes or actual.git != expected.git:
            return RegressionFailure(phase, code, message, tests_status="FAILED")
        return None

    def _run_test(
        self,
        item: WorkItem,
        path: str,
        baseline: RegressionBaseline,
        protected_tests: Sequence[RegressionConfirmed],
        *,
        guarded_tests: Sequence[RegressionConfirmed],
        cancel_event: Event | None,
    ) -> RegressionResult:
        try:
            test_snapshot = self._capture_worktree_snapshot(
                item.workspace, protected_tests, guarded_tests
            )
            if test_snapshot.git.head != baseline.head:
                return RegressionFailure(
                    "regression test",
                    "REGRESSION_TEST_MODIFIED_WORKTREE",
                    "The regression test command started from a changed HEAD",
                    tests_status="FAILED",
                )
            with tempfile.TemporaryDirectory(prefix="frog-regression-") as directory:
                report_directory = Path(directory)
                junit_path = report_directory / "results.xml"
                process_result = asyncio.run(
                    self._profile.run_tests(
                        item.workspace,
                        [path],
                        junit_path,
                        timeout_seconds=300,
                        cancel_event=cancel_event,
                    )
                )
                report = self._profile.classify_report(junit_path)
        except RunCancelled:
            raise
        except ProcessCancelled as error:
            raise GitError(
                "shutdown", "Server stopped during issue processing"
            ) from error
        except (OSError, ValueError) as error:
            return RegressionFailure(
                "regression test",
                "REGRESSION_TEST_INFRASTRUCTURE_FAILED",
                redact_output(str(error), self._git.url),
                tests_status="FAILED",
            )

        mutation_failure = self._verify_worktree_snapshot(
            item.workspace,
            test_snapshot,
            phase="regression test",
            code="REGRESSION_TEST_MODIFIED_WORKTREE",
            message="The regression test command changed the reviewed worktree",
        )
        if mutation_failure is not None:
            return mutation_failure

        exit_code = process_result.exit_code
        if (
            process_result.timed_out
            or exit_code not in (0, 1)
            or report.outcome == JUnitOutcome.INFRASTRUCTURE_FAILURE
        ):
            return RegressionFailure(
                "regression test",
                "REGRESSION_TEST_INFRASTRUCTURE_FAILED",
                "The regression test command did not report an assertion failure",
                tests_status="FAILED",
            )
        if exit_code == 1 and report.outcome != JUnitOutcome.ASSERTION_FAILURE:
            return RegressionFailure(
                "regression test",
                "INVALID_REPRODUCTION",
                "The test failed before demonstrating the bug with an assertion: "
                + redact_output(report.summary, self._git.url),
                tests_status="FAILED",
            )
        if exit_code == 0:
            return RegressionFailure(
                "regression test",
                "INVALID_REPRODUCTION",
                "The regression test passed before any fix",
                tests_status="PASS",
            )
        return RegressionConfirmed(path, guarded_tests[0].sha256)
