"""Provider-neutral execution of a planned work item against a Git repository."""

import logging
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Protocol

from pydantic import ValidationError

from app.agents.submission import BugReviewSubmission, IssueCommentSubmission
from app.domain import AgentResult, RunIdentity, WorkItem, WorkKind
from app.evidence.models import EvidenceBundle, EvidenceStatus
from app.repositories.git.workspace import GitError, GitWorkspace, WorktreeSnapshot
from app.repositories.runtime import create_repository_runtime
from app.run_registry import RunRegistry
from app.runtime.async_bridge import run_coroutine_sync
from app.runtime.environment import (
    repository_command_environment,
    repository_setup_environment,
)
from app.runtime.process_runner import ProcessCancelled, ProcessRunner, RunCancelled
from app.runtime.redaction import redact_output
from app.storage.persistence import RunStore
from app.testing.regression import (
    RegressionBaseline,
    RegressionConfirmed,
    RegressionFailure,
    RegressionTestVerifier,
)
from app.workflows.engine import WorkflowEngine
from app.workflows.models import AgentStep, CommandStep, Workflow
from app.workflows.plans import BugExecutionPlan, InvestigationOnly, RegressionBug
from app.workflows.router import WorkflowRoute

LOGGER = logging.getLogger(__name__)


class TaskReporter(Protocol):
    """Publish semantic task outcomes through the owning source adapter."""

    def comment(self, item: WorkItem, body: str) -> None: ...

    def failed(
        self,
        item: WorkItem,
        phase: str,
        code: str,
        details: str,
        *,
        run_id: int | None = None,
    ) -> None: ...

    def bug_stage(
        self, item: WorkItem, status: str, phase: str, details: str
    ) -> None: ...

    def investigation(self, item: WorkItem, decision: str, details: str) -> None: ...

    def needs_evidence(self, item: WorkItem, missing: tuple[str, ...]) -> None: ...

    def completed(self, item: WorkItem, report: str, commit: str) -> None: ...

    def bug_completed(
        self,
        item: WorkItem,
        investigation: Mapping[str, Any],
        review_summary: str,
        commit: str,
    ) -> None: ...


@dataclass(frozen=True)
class TaskExecutionPlan:
    workflow_route: WorkflowRoute | None
    workflow: Workflow
    test_command: tuple[str, ...]
    branch_name: str | None = None
    bug_execution: BugExecutionPlan | None = None
    followup_finding: Mapping[str, Any] | None = None
    followup_id: int | None = None


@dataclass
class TaskExecutionContext:
    configuration: Mapping[str, Any]
    config_root: Path
    store: RunStore
    retention: "TaskWorkspaceRetention"
    reporter: TaskReporter
    agent_planner: Callable[..., Any] | None
    agents_factory: Callable[[ProcessRunner, Mapping[str, Any]], dict]
    agent_failure_classifier: Callable[[str | None], tuple[str, str]]
    test_profile_factory: Callable[..., Any]
    runtime_environment: Mapping[str, str]
    reporting_failure_code: str = "REPORTING_FAILED"
    registry: RunRegistry | None = None
    cancellation: Any | None = None
    execution_id: str | None = None
    base_commit_sha: str | None = None
    start_commit_sha: str | None = None
    expected_remote_head_sha: str | None = None
    remote_head_observed: bool = False
    publish_branch_before_work: bool = True
    protected_regression_tests: tuple[Mapping[str, str], ...] | None = None
    runtime_factory: Callable[..., Any] = create_repository_runtime
    runner_factory: Callable[..., ProcessRunner] = ProcessRunner


class TaskWorkspaceRetention(Protocol):
    """Workspace lifecycle needed by a task, including disposable runtimes."""

    def register(self, git: GitWorkspace, task_id: str, branch: str) -> None: ...

    def retain(self, task_id: str, outcome: str) -> bool: ...


def _advance(
    registry: RunRegistry | None,
    identity: RunIdentity,
    phase: str,
    **fields: Any,
) -> None:
    if registry is not None:
        registry.update(identity, phase, **fields)
        registry.event(identity, phase.replace("_", " ").title())


def _submitted_comments(agent_results: Iterable[AgentResult]) -> list[str]:
    comments = []
    for agent_result in agent_results:
        submission = agent_result.parsed_output
        if (
            not isinstance(submission, dict)
            or submission.get("kind") != "issue_comment"
        ):
            continue
        payload = IssueCommentSubmission.model_validate(submission.get("payload"))
        comments.append(payload.body)
    return comments


def _commit_summary(
    task_id: str,
    workflow: Workflow,
    agent_results: dict[str, AgentResult],
    fallback: str,
) -> str:
    max_length = 72 - len(task_id) - 3
    for step in workflow.steps:
        if not isinstance(step, AgentStep) or step.agent != "implementer":
            continue
        result = agent_results.get(step.id)
        if result is None:
            continue
        match = re.search(
            r"(?im)^[ \t]*Commit summary:[ \t]*(.+?)[ \t]*$", result.stdout
        )
        if match:
            summary = " ".join(match.group(1).split())
            if summary and len(summary) <= max_length:
                return summary
    return fallback


def execute_task(
    item: WorkItem,
    plan: TaskExecutionPlan,
    git: GitWorkspace,
    context: TaskExecutionContext,
) -> bool:
    key = item.external_id
    registry = context.registry
    cancellation = context.cancellation
    config = context.configuration
    run_store = context.store
    retention = context.retention
    reporter = context.reporter
    test_command = list(plan.test_command)
    branch_name = plan.branch_name
    followup_finding = plan.followup_finding
    followup_id = plan.followup_id
    identity = RunIdentity(item.source, item.connection_id, item.external_id)

    def progress(phase: str) -> None:
        if registry is not None:
            registry.event(identity, f"Git: {phase}")
        if phase == "repository":
            return
        stage = {
            "clone": "FETCHING_REPOSITORY",
            "fetch": "FETCHING_REPOSITORY",
            "branch": "PREPARING_BRANCH",
            "worktree": "PREPARING_WORKTREE",
        }[phase]
        _advance(registry, identity, stage)

    if cancellation is not None:
        cancellation.check()
    _advance(registry, identity, "FETCHING_REPOSITORY")
    prepare_options = {"branch_name": branch_name}
    if context.start_commit_sha is not None:
        prepare_options["start_commit_sha"] = context.start_commit_sha
    if context.expected_remote_head_sha is not None:
        prepare_options["expected_remote_head_sha"] = context.expected_remote_head_sha
    if context.remote_head_observed:
        prepare_options["remote_head_observed"] = True
    if not context.publish_branch_before_work:
        prepare_options["publish_branch_before_work"] = False
    workspace, branch = git.prepare(
        key,
        progress if registry is not None else None,
        **prepare_options,
    )
    item.workspace = workspace
    item.branch = branch
    item.base_branch = git.base_branch
    _advance(
        registry,
        identity,
        "PREPARING_WORKTREE",
        branch=branch,
        workspace=str(workspace),
        base_commit_sha=context.base_commit_sha,
        start_commit_sha=context.start_commit_sha,
        expected_remote_head_sha=context.expected_remote_head_sha,
    )
    retention.register(git, key, branch)
    if cancellation is not None:
        cancellation.check()
    if followup_finding is not None:
        if item.kind is not WorkKind.BUG or followup_id is None:
            raise GitError("workflow", "Bug follow-up requires a bug and follow-up ID")
        item.source_metadata["bug_followup"] = dict(followup_finding)
        item.source_metadata["bug_followup_id"] = followup_id
        if registry is not None:
            registry.event(identity, f"Bug follow-up {followup_id} started")
    workflow = plan.workflow
    bug_plan = plan.bug_execution if item.kind is WorkKind.BUG else None
    bug_testing = isinstance(bug_plan, RegressionBug)
    investigation_only = isinstance(bug_plan, InvestigationOnly)
    restricted_bug_roles = {
        step.agent for step in workflow.steps if isinstance(step, AgentStep)
    } & {"implementer", "test_writer"}
    if item.kind is WorkKind.BUG and bug_plan is None and restricted_bug_roles:
        raise GitError(
            "workflow",
            "Bug tasks may use TestWriterAgent and ImplementerAgent only through a regression plan",
        )
    bug_agent_steps = [step for step in workflow.steps if isinstance(step, AgentStep)]
    investigator_step = bug_plan.investigator_step if bug_plan is not None else None
    test_writer_step = (
        bug_plan.test_writer_step if isinstance(bug_plan, RegressionBug) else None
    )
    implementer_step = (
        bug_plan.implementer_step if isinstance(bug_plan, RegressionBug) else None
    )
    if investigation_only and (
        len(workflow.steps) != 1
        or not isinstance(workflow.steps[0], AgentStep)
        or workflow.steps[0] != investigator_step
        or investigator_step.agent != "investigator"
    ):
        raise GitError("workflow", "Investigation plans require one Investigator step")
    if bug_testing and (
        len(workflow.steps) != 4
        or not isinstance(workflow.steps[0], CommandStep)
        or workflow.steps[0].command != "repository_setup"
        or not all(isinstance(step, AgentStep) for step in workflow.steps[1:])
        or [step.agent for step in bug_agent_steps]
        != ["investigator", "test_writer", "implementer"]
        or workflow.steps[1] != investigator_step
        or workflow.steps[2] != test_writer_step
        or workflow.steps[3] != implementer_step
    ):
        raise GitError(
            "workflow",
            "Regression plans require repository_setup, Investigator, TestWriter, and Implementer in that order",
        )
    investigator_head: tuple[str, str] | None = None
    bug_head: tuple[str, str] | None = None
    if investigation_only:
        if item.evidence is None:
            item.evidence = EvidenceBundle(
                status=EvidenceStatus.NO_SOURCE_CONFIGURED,
                source=None,
                identifiers={},
                records=[],
            )
        if git.inspect(workspace)[0]:
            raise GitError("workflow", "Investigator requires a clean worktree")
        investigator_head = git.head_state(workspace)
    elif bug_testing:
        if item.evidence is None:
            item.evidence = EvidenceBundle(
                status=EvidenceStatus.NO_SOURCE_CONFIGURED,
                source=None,
                identifiers={},
                records=[],
            )
        if git.inspect(workspace)[0]:
            raise GitError("workflow", "Bug investigation requires a clean worktree")
    runner = context.runner_factory(
        cancel_event=cancellation.event if cancellation is not None else None
    )
    try:
        agents = context.agents_factory(runner, config)
    except ValueError as error:
        raise GitError("workflow", str(error)) from error
    environment = repository_command_environment(context.runtime_environment)
    bootstrap_environment = repository_setup_environment(context.runtime_environment)
    runtime_needed = bug_testing or any(
        isinstance(step, CommandStep)
        and step.command in {"repository_setup", "repository_tests"}
        for step in workflow.steps
    )
    repository_runtime = None
    if runtime_needed:
        try:
            repository_runtime = context.runtime_factory(
                config,
                item.repository,
                workspace,
                runner,
                context.runtime_environment,
            )
        except ValueError as error:
            raise GitError("workflow", str(error)) from error
    try:
        test_profile = context.test_profile_factory(
            config,
            item.repository,
            runner,
            environment,
            bootstrap_environment,
            configured_command=test_command,
            repository_runtime=repository_runtime,
        )
    except (TypeError, ValueError) as error:
        raise GitError(
            "workflow", f"Invalid repository test profile: {error}"
        ) from error
    regression_verifier: RegressionTestVerifier | None = None
    regression_baseline: RegressionBaseline | None = None
    protected_regression_tests: tuple[RegressionConfirmed, ...] = ()
    if bug_testing:
        regression_verifier = RegressionTestVerifier(
            git,
            test_profile,
        )
        try:
            protected_regression_tests = tuple(
                RegressionConfirmed(test["path"], test["sha256"])
                for test in (
                    context.protected_regression_tests
                    if context.protected_regression_tests is not None
                    else run_store.protected_regression_tests(
                        item.source, key, connection_id=item.connection_id
                    )
                )
            )
            regression_baseline = regression_verifier.capture_baseline(
                workspace, protected_regression_tests
            )
        except (GitError, OSError, ValueError) as error:
            raise GitError("workflow", str(error)) from error
        item.source_metadata["protected_regression_tests"] = [
            {"path": test.path, "sha256": test.sha256}
            for test in protected_regression_tests
        ]
        bug_head = regression_baseline.head
    test_steps = {
        step.id
        for step in workflow.steps
        if isinstance(step, CommandStep) and step.command == "repository_tests"
    }
    reviewed_snapshot: WorktreeSnapshot | None = None
    inspection_error: GitError | None = None
    bug_stop_reason: tuple[str, str] | None = None

    def observe(change: dict) -> None:
        nonlocal reviewed_snapshot, inspection_error, bug_stop_reason
        if registry is not None:
            registry.workflow_event(identity, change)
        if change["kind"] == "step_started":
            if change["type"] == "agent":
                backend = change.get("backend")
                _advance(
                    registry,
                    identity,
                    "RUNNING_AGENT",
                    current_agent=backend,
                )
            elif change["step_id"] in test_steps:
                _advance(registry, identity, "RUNNING_TESTS", tests_status="RUNNING")
            else:
                _advance(registry, identity, "RUNNING_COMMAND")
        elif change["kind"] == "step_finished":
            if change["type"] == "agent":
                _advance(registry, identity, "CHECKING_CHANGES", current_agent=None)
                investigator_finished = (
                    bug_testing
                    and investigator_step is not None
                    and change["step_id"] == investigator_step.id
                )
                if change["status"] == "SUCCESS" or investigator_finished:
                    try:
                        snapshot = git.snapshot(workspace)
                        head_changed = (
                            investigator_finished
                            and git.head_state(workspace) != bug_head
                        )
                        if change["status"] == "SUCCESS":
                            reviewed_snapshot = snapshot
                    except GitError as error:
                        inspection_error = error
                        if investigator_finished:
                            bug_stop_reason = (
                                "INVESTIGATOR_MODIFIED_WORKTREE",
                                f"Could not verify Investigator worktree: {error}",
                            )
                    else:
                        if investigator_finished and (
                            snapshot.changed_files or head_changed
                        ):
                            bug_stop_reason = (
                                "INVESTIGATOR_MODIFIED_WORKTREE",
                                "Investigator changed tracked or untracked files; TestWriter was not started",
                            )
                        _advance(
                            registry,
                            identity,
                            "CHECKING_CHANGES",
                            changed_files=list(snapshot.changed_files),
                        )
            elif change["step_id"] in test_steps:
                _advance(
                    registry,
                    identity,
                    "CHECKING_CHANGES",
                    tests_status="PASS" if change["status"] == "SUCCESS" else "FAILED",
                )

    engine = WorkflowEngine(
        runner,
        agents,
        run_store,
        {item.repository: test_command},
        observe,
        command_env=environment,
        cancel_event=(
            registry.cancellation_event(identity) if registry is not None else None
        ),
        repository_test_profile=test_profile,
        agent_planner=context.agent_planner,
        execution_id=context.execution_id,
    )

    def before_bug_step(
        work_item: WorkItem, step: AgentStep | CommandStep
    ) -> str | None:
        nonlocal bug_stop_reason
        if not bug_testing or not isinstance(step, AgentStep):
            return None
        if step.agent in {"investigator", "test_writer"}:
            assert regression_verifier is not None
            protected_failure = regression_verifier.verify_protected_tests_hashes(
                work_item.workspace, protected_regression_tests
            )
            if protected_failure is not None:
                bug_stop_reason = (
                    protected_failure.code,
                    protected_failure.details,
                )
                return protected_failure.details
        if step.agent != "test_writer":
            return None
        try:
            changed_files, _diff = git.inspect(work_item.workspace)
            head_changed = git.head_state(work_item.workspace) != bug_head
        except GitError as error:
            bug_stop_reason = (
                "INVESTIGATOR_MODIFIED_WORKTREE",
                f"Could not verify Investigator worktree: {error}",
            )
        else:
            if changed_files or head_changed:
                bug_stop_reason = (
                    "INVESTIGATOR_MODIFIED_WORKTREE",
                    "Investigator changed tracked or untracked files; TestWriter was not started",
                )
        return bug_stop_reason[1] if bug_stop_reason is not None else None

    try:
        engine_workflow = (
            Workflow(name="bug-red", steps=workflow.steps[:-1])
            if bug_testing
            else workflow
        )
        result = run_coroutine_sync(
            engine.execute(
                item,
                engine_workflow,
                before_step=before_bug_step if bug_testing else None,
            )
        )
    except RunCancelled:
        raise
    except ProcessCancelled as error:
        raise GitError("shutdown", "Server stopped during issue processing") from error
    snapshot = run_store.get_run(result.run_id)
    if snapshot is None:
        raise GitError("workflow", f"Workflow run {result.run_id} was not persisted")
    work_item_id = snapshot["work_item_id"]
    if reviewed_snapshot is not None:
        run_store.record_event(
            work_item_id,
            "changes_reviewed",
            {
                "run_id": result.run_id,
                "files": list(reviewed_snapshot.changed_files),
            },
        )
    for step in result.step_results:
        if step.id in test_steps:
            run_store.record_event(
                work_item_id,
                "tests_completed" if step.status == "SUCCESS" else "tests_failed",
                {"run_id": result.run_id, "status": step.status},
            )
    report = (
        f"Repo: {item.repository}\nBranch: {branch}\nWorkspace: {workspace}\n"
        f"Workflow: {workflow.name} ({result.status})"
    )
    publish_with_failure: tuple[str, str] | None = None
    for step in result.step_results:
        if step.id in test_steps:
            report += f"\nTests: {'PASS' if step.status == 'SUCCESS' else 'FAILED'} (exit {step.exit_code})"

    def lifecycle_failed(code: str, run_id: int | None = None) -> None:
        run_store.record_event(
            work_item_id,
            "lifecycle_failed",
            {"run_id": run_id or result.run_id, "code": code},
        )

    def report_failure(phase: str, code: str, details: str) -> bool:
        if bug_testing and result.status == "SUCCESS":
            run_store.fail_successful_workflow(result.run_id)
        lifecycle_failed(code)
        try:
            reporter.failed(
                item,
                phase,
                code,
                redact_output(details, git.url),
                run_id=result.run_id,
            )
            if registry is not None:
                registry.event(identity, f"Failed: {code}")
                registry.finish(identity, "FAILED", code)
            return False
        except (OSError, ValueError, KeyError, RuntimeError) as error:
            lifecycle_failed(context.reporting_failure_code)
            raise GitError("reporting", "Could not publish task failure") from error

    def agent_report(step_id: str, role: str) -> str:
        attempt = result.agent_results.get(step_id)
        response = attempt.stdout.strip() if attempt is not None else ""
        if not response:
            return ""
        suffix = ""
        if len(response) > 1600:
            response = response[:1600].rstrip()
            suffix = "… [truncated]"
        return f"\n{role} report:\n{response}{suffix}"

    def record_bug_stage(
        run_id: int,
        status: str,
        phase: str,
        details: str,
        *,
        tests_status: str | None = None,
    ) -> None:
        run_store.set_workflow_gate_status(run_id, status)
        run_store.record_event(
            work_item_id,
            "bug_stage",
            {
                "run_id": run_id,
                "status": status,
                "phase": phase,
                "details": details,
            },
        )
        if registry is not None:
            registry.event(identity, status)
            registry.update(
                identity,
                phase,
                tests_status=tests_status,
                gate_status=status,
            )

    def finish_bug_stage(
        run_id: int,
        status: str,
        phase: str,
        details: str,
        *,
        tests_status: str | None = None,
    ) -> bool:
        record_bug_stage(
            run_id,
            status,
            phase,
            details,
            tests_status=tests_status,
        )
        try:
            reporter.bug_stage(item, status, phase, redact_output(details, git.url))
        except (OSError, ValueError, KeyError, RuntimeError) as error:
            lifecycle_failed(context.reporting_failure_code, run_id)
            raise GitError("reporting", "Could not publish bug stage") from error
        if registry is not None:
            registry.finish(
                identity,
                status,
                status,
            )
        return False

    bug_review_summary = ""
    if bug_testing:
        assert investigator_step is not None
        assert test_writer_step is not None
        assert implementer_step is not None

        if result.failed_step == workflow.steps[0].id:
            return report_failure(
                "repository setup",
                "ENVIRONMENT_SETUP_FAILED",
                result.error or "Could not prepare the repository environment",
            )

        if bug_stop_reason is not None:
            code, details = bug_stop_reason
            phase = (
                "protected test"
                if code == "PROTECTED_TEST_MODIFIED"
                else "investigation"
            )
            return report_failure(phase, code, details)

        if result.status == "NEEDS_EVIDENCE":
            submission = result.agent_results[investigator_step.id].parsed_output
            assert isinstance(submission, dict)
            investigation = submission["payload"]
            run_store.record_event(
                work_item_id,
                "investigation_completed",
                {
                    "run_id": result.run_id,
                    "decision": "NEEDS_EVIDENCE",
                    **investigation,
                },
            )
            try:
                reporter.needs_evidence(item, tuple(investigation["missing_evidence"]))
            except (OSError, ValueError, KeyError, RuntimeError) as error:
                lifecycle_failed(context.reporting_failure_code)
                raise GitError(
                    "reporting", "Could not publish missing-evidence outcome"
                ) from error
            if registry is not None:
                registry.event(identity, "Investigation: NEEDS_EVIDENCE")
                registry.finish(identity, "NEEDS_EVIDENCE")
            return False

        if (
            result.failed_step == investigator_step.id
            or investigator_step.id not in result.agent_results
        ):
            failure_details = [
                "Investigator failed: "
                + (result.error or "Agent backend did not complete successfully."),
                "TestWriter was not started.",
            ]
            failed_investigation = result.agent_results.get(investigator_step.id)
            submitted = (
                failed_investigation.parsed_output
                if failed_investigation is not None
                else None
            )
            if (
                isinstance(submitted, dict)
                and submitted.get("kind") == "investigation"
                and isinstance(submitted.get("payload"), dict)
            ):
                payload = submitted["payload"]
                hypothesis = payload.get("hypothesis")
                reproduction = payload.get("suggested_reproduction")
                missing = payload.get("missing_evidence")
                if isinstance(hypothesis, str) and hypothesis.strip():
                    failure_details.append(
                        "Investigator hypothesis: " + hypothesis[:1200]
                    )
                if isinstance(reproduction, str) and reproduction.strip():
                    failure_details.append(
                        "Suggested reproduction: " + reproduction[:800]
                    )
                if isinstance(missing, list) and all(
                    isinstance(item, str) for item in missing
                ):
                    failure_details.append(
                        "Missing evidence: " + ", ".join(missing)[:1000]
                    )
                evidence = payload.get("evidence")
                if isinstance(evidence, list) and all(
                    isinstance(item, str) for item in evidence
                ):
                    references = "; ".join(item[:240] for item in evidence[:8])
                    if references:
                        failure_details.append("Investigator evidence: " + references)
            investigator_report = agent_report(investigator_step.id, "Investigator")
            if investigator_report:
                failure_details.append(investigator_report.strip())
            return report_failure(
                "investigation",
                "WORKFLOW_FAILED",
                "\n".join(failure_details),
            )

        investigation_submission = result.agent_results[
            investigator_step.id
        ].parsed_output
        assert isinstance(investigation_submission, dict)
        investigation = investigation_submission["payload"]
        run_store.record_event(
            work_item_id,
            "investigation_completed",
            {
                "run_id": result.run_id,
                "decision": "CONTINUE",
                **investigation,
            },
        )

        if result.status != "SUCCESS":
            return report_failure(
                "test_writer",
                "TEST_WRITER_FAILED",
                "Regression-test creation failed before RED verification. "
                + (result.error or "TestWriter did not complete successfully.")
                + agent_report(test_writer_step.id, "TestWriter"),
            )

        if regression_verifier is None or regression_baseline is None:
            raise GitError("workflow", "RED verifier was not configured")
        _advance(registry, identity, "VERIFYING_RED", tests_status="RUNNING")
        verification = regression_verifier.verify(
            item,
            regression_baseline,
            registry.cancellation_event(identity) if registry is not None else None,
        )
        if isinstance(verification, RegressionFailure):
            _advance(
                registry,
                identity,
                "CHECKING_CHANGES",
                tests_status=verification.tests_status or "FAILED",
            )
            return report_failure(
                verification.phase,
                verification.code,
                verification.details + agent_report(test_writer_step.id, "TestWriter"),
            )
        assert isinstance(verification, RegressionConfirmed)
        run_store.record_event(
            work_item_id,
            "regression_test_protected",
            {
                "run_id": result.run_id,
                "path": verification.path,
                "sha256": verification.sha256,
                "verification": "RED",
            },
        )
        item.source_metadata["protected_regression_test"] = {
            "path": verification.path,
            "sha256": verification.sha256,
        }
        protected_regression_tests = (
            *protected_regression_tests,
            verification,
        )
        item.source_metadata["protected_regression_tests"] = [
            {"path": test.path, "sha256": test.sha256}
            for test in protected_regression_tests
        ]
        red_details = (
            "Investigation: CONTINUE\n"
            "Regression test: CREATED\n"
            "RED verification: PASS\n"
            f"Protected test: {verification.path}\n"
            f"SHA-256: {verification.sha256}"
        )
        record_bug_stage(
            result.run_id,
            "RED_CONFIRMED",
            "verify_red",
            red_details,
            tests_status="RED",
        )

        if regression_verifier is None:
            raise GitError("workflow", "RED verifier was not configured")
        protected_failure = regression_verifier.verify_protected_tests_hashes(
            workspace, protected_regression_tests
        )
        if protected_failure is not None:
            return finish_bug_stage(
                result.run_id,
                "PROTECTED_TEST_MODIFIED",
                "implementer",
                protected_failure.details,
                tests_status="FAILED",
            )
        fix_workflow = Workflow(name="bug-fix", steps=[implementer_step])
        try:
            fix_result = run_coroutine_sync(
                engine.execute(
                    item,
                    fix_workflow,
                    work_item_id=work_item_id,
                )
            )
        except RunCancelled:
            raise
        except ProcessCancelled as error:
            raise GitError(
                "shutdown", "Server stopped during issue processing"
            ) from error

        protected_failure = regression_verifier.verify_protected_tests_hashes(
            workspace, protected_regression_tests
        )
        if protected_failure is not None:
            return finish_bug_stage(
                fix_result.run_id,
                "PROTECTED_TEST_MODIFIED",
                "implementer",
                protected_failure.details,
                tests_status="FAILED",
            )
        if git.head_state(workspace) != bug_head:
            return finish_bug_stage(
                fix_result.run_id,
                "FIX_FAILED",
                "implementer",
                "Implementer created a local commit; the workflow stopped without publishing it",
                tests_status="FAILED",
            )
        if fix_result.status != "SUCCESS":
            return finish_bug_stage(
                fix_result.run_id,
                "FIX_FAILED",
                "implementer",
                fix_result.error or "Implementer did not complete successfully",
                tests_status="FAILED",
            )

        _advance(registry, identity, "VERIFYING_GREEN", tests_status="RUNNING")
        green_failure = regression_verifier.verify_protected_tests(
            item,
            protected_regression_tests,
            registry.cancellation_event(identity) if registry is not None else None,
        )
        if green_failure is not None:
            return finish_bug_stage(
                fix_result.run_id,
                green_failure.code,
                green_failure.phase,
                green_failure.details,
                tests_status=green_failure.tests_status,
            )

        record_bug_stage(
            fix_result.run_id,
            "GREEN_CONFIRMED",
            "verify_green",
            f"Protected test passed: {verification.path}",
            tests_status="PASS",
        )

        _advance(registry, identity, "RUNNING_TESTS", tests_status="RUNNING")
        suite_failure = regression_verifier.verify_full_suite(
            item,
            protected_regression_tests,
            registry.cancellation_event(identity) if registry is not None else None,
        )
        if suite_failure is not None:
            return finish_bug_stage(
                fix_result.run_id,
                suite_failure.code,
                suite_failure.phase,
                suite_failure.details,
                tests_status=suite_failure.tests_status,
            )

        if git.head_state(workspace) != bug_head:
            return finish_bug_stage(
                fix_result.run_id,
                "FIX_FAILED",
                "full suite",
                "A verification command changed HEAD; the workflow stopped without publishing",
                tests_status="FAILED",
            )
        protected_failure = regression_verifier.verify_protected_tests_hashes(
            workspace, protected_regression_tests
        )
        if protected_failure is not None:
            return finish_bug_stage(
                fix_result.run_id,
                "PROTECTED_TEST_MODIFIED",
                "full suite",
                protected_failure.details,
                tests_status="FAILED",
            )

        details = (
            "Investigation: CONTINUE\n"
            "Regression test: CREATED\n"
            "RED verification: PASS\n"
            "Implementation: COMPLETED\n"
            "GREEN verification: PASS\n"
            "Full suite: PASS\n"
            f"Protected test: {verification.path}\n"
            f"SHA-256: {verification.sha256}\n"
            "Reviewer pending; no commit or push has been made."
        )
        record_bug_stage(
            fix_result.run_id,
            "FIX_VERIFIED",
            "FIX_VERIFIED",
            details,
            tests_status="PASS",
        )

        reviewer_step = AgentStep(id="review_fix", type="agent", agent="reviewer")
        review_workflow = Workflow(name="bug-review", steps=[reviewer_step])
        try:
            protected_tests_context = [
                {
                    "path": test.path,
                    "sha256": test.sha256,
                    "content": (
                        workspace / Path(*PurePosixPath(test.path).parts)
                    ).read_text(encoding="utf-8"),
                }
                for test in protected_regression_tests
            ]
            review_snapshot = git.snapshot(workspace)
        except (GitError, OSError, UnicodeError) as error:
            run_store.fail_successful_workflow(fix_result.run_id)
            return finish_bug_stage(
                fix_result.run_id,
                "REVIEW_FAILED",
                "review",
                f"Could not prepare a read-only review context: {error}",
                tests_status="PASS",
            )
        item.source_metadata["bug_review_context"] = {
            "investigation": investigation,
            "followup_finding": item.source_metadata.get("bug_followup", {}),
            "protected_regression_test": {
                "path": verification.path,
                "sha256": verification.sha256,
            },
            "protected_regression_tests": protected_tests_context,
            "verification": {
                "red": "PASS",
                "green": "PASS",
                "full_suite": "PASS",
            },
            "changed_files": list(review_snapshot.changed_files),
            "diff": review_snapshot.diff,
        }
        try:
            review_result = run_coroutine_sync(
                engine.execute(
                    item,
                    review_workflow,
                    work_item_id=work_item_id,
                )
            )
        except RunCancelled:
            raise
        except ProcessCancelled as error:
            raise GitError(
                "shutdown", "Server stopped during issue processing"
            ) from error
        result = review_result

        protected_failure = regression_verifier.verify_protected_tests_hashes(
            workspace, protected_regression_tests
        )
        if protected_failure is not None:
            if review_result.status == "SUCCESS":
                run_store.fail_successful_workflow(review_result.run_id)
            return finish_bug_stage(
                review_result.run_id,
                protected_failure.code,
                "review",
                protected_failure.details,
                tests_status="PASS",
            )

        try:
            after_review = git.snapshot(workspace)
        except GitError as error:
            if review_result.status == "SUCCESS":
                run_store.fail_successful_workflow(review_result.run_id)
            return finish_bug_stage(
                review_result.run_id,
                "REVIEW_FAILED",
                "review",
                f"Could not verify the Reviewer worktree: {error}",
                tests_status="PASS",
            )
        if after_review != review_snapshot:
            if review_result.status == "SUCCESS":
                run_store.fail_successful_workflow(review_result.run_id)
            return finish_bug_stage(
                review_result.run_id,
                "REVIEWER_MODIFIED_FILES",
                "review",
                "Reviewer changed the worktree; no commit or push was made",
                tests_status="PASS",
            )
        if (
            review_result.status != "SUCCESS"
            or reviewer_step.id not in review_result.agent_results
        ):
            return finish_bug_stage(
                review_result.run_id,
                "REVIEW_FAILED",
                "review",
                review_result.error or "Reviewer did not complete successfully",
                tests_status="PASS",
            )

        submitted_review = review_result.agent_results[reviewer_step.id].parsed_output
        try:
            if (
                not isinstance(submitted_review, dict)
                or submitted_review.get("kind") != "bug_review"
            ):
                raise ValueError("Reviewer did not submit a structured result")
            review = BugReviewSubmission.model_validate(submitted_review.get("payload"))
        except (ValidationError, TypeError, ValueError):
            run_store.fail_successful_workflow(review_result.run_id)
            return finish_bug_stage(
                review_result.run_id,
                "REVIEW_FAILED",
                "review",
                "Reviewer returned an invalid structured result",
                tests_status="PASS",
            )

        review_status = (
            "REVIEW_APPROVED" if review.status == "approved" else "NEEDS_CHANGES"
        )
        review_details = review.summary
        if review.findings:
            review_details += "\n" + "\n".join(
                f"- {finding.severity}: {finding.file or '(file unspecified)'}"
                f"{':' + str(finding.line) if finding.line is not None else ''}: "
                f"{finding.description}"
                for finding in review.findings
            )
        run_store.record_event(
            work_item_id,
            "bug_review_completed",
            {
                "run_id": review_result.run_id,
                "decision": review_status,
                "summary": review.summary,
                "findings": [
                    finding.model_dump(mode="json") for finding in review.findings
                ],
            },
        )
        if review.status == "needs_changes":
            return finish_bug_stage(
                review_result.run_id,
                "NEEDS_CHANGES",
                "review",
                review_details,
                tests_status="PASS",
            )
        bug_review_summary = review.summary
        record_bug_stage(
            review_result.run_id,
            "REVIEW_APPROVED",
            "review",
            review_details,
            tests_status="PASS",
        )
        report = (
            f"Repo: {item.repository}\nBranch: {branch}\nWorkspace: {workspace}\n"
            f"Workflow: {engine_workflow.name} + {review_workflow.name} (SUCCESS)\n"
            "Investigation: CONTINUE\nRED: PASS\nGREEN: PASS\n"
            "Full suite: PASS\nReview: APPROVED\n"
            f"Review summary: {bug_review_summary}"
        )

    if investigation_only:
        if git.inspect(workspace)[0] or git.head_state(workspace) != investigator_head:
            return report_failure(
                "investigation",
                "INVESTIGATOR_MODIFIED_WORKTREE",
                "Investigator changed tracked or untracked files; no changes were published",
            )
        if result.status in {"SUCCESS", "NEEDS_EVIDENCE"}:
            investigator_step = next(
                step
                for step in workflow.steps
                if isinstance(step, AgentStep) and step.agent == "investigator"
            )
            submission = result.agent_results[investigator_step.id].parsed_output
            assert isinstance(submission, dict)
            investigation = submission["payload"]
            assert isinstance(investigation, dict)
            decision = "CONTINUE" if result.status == "SUCCESS" else "NEEDS_EVIDENCE"
            run_store.record_event(
                work_item_id,
                "investigation_completed",
                {
                    "run_id": result.run_id,
                    "decision": decision,
                    **investigation,
                },
            )
            details = (
                f"Hypothesis: {investigation['hypothesis']}\n"
                f"Suggested reproduction: {investigation['suggested_reproduction']}"
                if decision == "CONTINUE"
                else "Missing: " + ", ".join(investigation["missing_evidence"])
            )
            try:
                reporter.investigation(item, decision, redact_output(details, git.url))
            except (OSError, ValueError, KeyError, RuntimeError) as error:
                lifecycle_failed(context.reporting_failure_code)
                raise GitError(
                    "reporting", "Could not publish investigation outcome"
                ) from error
            if registry is not None:
                registry.event(identity, f"Investigation: {decision}")
                registry.finish(identity, result.status)
            return result.status == "SUCCESS"
        return report_failure(
            "investigation",
            "WORKFLOW_FAILED",
            "Investigator failed; no changes were published",
        )

    if result.status != "SUCCESS":
        failed = next(
            step for step in result.step_results if step.id == result.failed_step
        )
        if failed.id in test_steps:
            phase, code = "tests", "TESTS_FAILED"
        elif failed.type == "agent":
            phase, code = context.agent_failure_classifier(failed.backend)
        else:
            phase, code = "workflow", "WORKFLOW_FAILED"
        report += (
            f"\nFailed step: {failed.id}\nBackend: {failed.backend or 'none'}"
            f"\nExit code: {failed.exit_code}\nError: {result.error or failed.error or 'Step failed'}"
        )
        if item.kind is WorkKind.BUG:
            return report_failure(phase, code, redact_output(report, git.url))
        if failed.type == "agent" or reviewed_snapshot is None:
            return report_failure(phase, code, redact_output(report, git.url))
        publish_with_failure = (phase, code)
        report += "\nPublishing the reviewed changes despite the failed validation."

    try:
        if cancellation is not None:
            cancellation.check()
        if inspection_error is not None:
            raise GitError("verification", str(inspection_error)) from inspection_error
        _advance(registry, identity, "CHECKING_CHANGES")
        current_snapshot = git.snapshot(workspace)
        changed_files = list(current_snapshot.changed_files)
        if reviewed_snapshot is not None and current_snapshot != reviewed_snapshot:
            raise GitError(
                "verification",
                "A verification command changed the worktree; review changes before publishing",
            )
        if reviewed_snapshot is None and changed_files:
            raise GitError("verification", "No agent reviewed the worktree changes")
        _advance(registry, identity, "CHECKING_CHANGES", changed_files=changed_files)
        if reviewed_snapshot is not None:
            (git.workspace_root / f"{key}-agent-diff.log").write_text(
                redact_output(reviewed_snapshot.diff, git.url), encoding="utf-8"
            )
        report += "\nChanged files:\n" + (
            "\n".join(f"- {name}" for name in changed_files) or "(none)"
        )
        report = redact_output(report, git.url)
        if not changed_files and not git.has_task_commits(workspace):
            return report_failure("verification (no changes)", "NO_CHANGES", report)
    except (GitError, OSError) as error:
        if isinstance(error, GitError) and error.phase == "reporting":
            raise
        lifecycle_failed(
            "CANCELLED"
            if isinstance(error, GitError) and error.phase == "shutdown"
            else "GIT_FAILED"
        )
        raise

    if cancellation is not None:
        try:
            cancellation.check()
        except GitError:
            lifecycle_failed("CANCELLED")
            raise
    _advance(registry, identity, "COMMITTING")
    try:
        commit_summary = _commit_summary(
            key, workflow, result.agent_results, item.title
        )
        sha = git.commit(workspace, key, redact_output(commit_summary, git.url), branch)
    except (GitError, OSError):
        lifecycle_failed("COMMIT_FAILED")
        raise
    if registry is not None:
        registry.update(identity, "COMMITTING", commit_sha=sha)
    commit_event = {"run_id": result.run_id, "sha": sha}
    if not changed_files:
        commit_event["existing"] = True
    run_store.record_event(work_item_id, "commit_created", commit_event)
    if bug_testing:
        record_bug_stage(
            result.run_id,
            "COMMIT_SUCCESS",
            "commit",
            f"Commit created: {sha}",
            tests_status="PASS",
        )
    if cancellation is not None:
        try:
            cancellation.check()
        except GitError:
            lifecycle_failed("CANCELLED")
            raise
    _advance(registry, identity, "PUSHING", push_status="RUNNING")
    try:
        if context.remote_head_observed:
            push_output = git.push_from_expected_remote_head(
                workspace,
                key,
                branch,
                context.expected_remote_head_sha,
            )
        else:
            push_output = git.push(workspace, key, branch)
    except (GitError, OSError) as error:
        failure_code = (
            "REMOTE_BRANCH_MOVED"
            if isinstance(error, GitError)
            and error.phase == "remote_branch_moved"
            else "PUSH_FAILED"
        )
        run_store.record_event(
            work_item_id,
            "push_failed",
            {
                "run_id": result.run_id,
                "code": failure_code,
                "branch": branch,
                "commit_sha": sha,
                "detail": redact_output(str(error), git.url)[:4000],
            },
        )
        lifecycle_failed(failure_code)
        if failure_code == "REMOTE_BRANCH_MOVED":
            raise GitError(
                "remote_branch_moved",
                f"{redact_output(str(error), git.url)}; commit {sha} was not published",
            ) from error
        raise GitError("push", f"Push failed; commit retained: {sha}") from error
    run_store.record_event(work_item_id, "push_completed", {"run_id": result.run_id})
    if registry is not None:
        registry.update(identity, "PUSHING", push_status="SUCCESS")
    if bug_testing:
        record_bug_stage(
            result.run_id,
            "PUSH_SUCCESS",
            "push",
            "Changes pushed successfully",
            tests_status="PASS",
        )
    if publish_with_failure is not None:
        phase, code = publish_with_failure
        failure_report = redact_output(
            f"{report}\nCommit: {sha}\nPush: SUCCESS", git.url
        )
        print(
            f"Commit: {sha}\nPush: SUCCESS\n{push_output}\nResult: FAILED ({code})",
            flush=True,
        )
        return report_failure(phase, code, failure_report)
    try:
        for comment in _submitted_comments(result.agent_results.values()):
            reporter.comment(item, comment)
        if bug_testing:
            reporter.bug_completed(
                item,
                investigation,
                bug_review_summary,
                sha,
            )
            completed_details = (
                f"Investigation: {investigation.get('hypothesis', '')}\n"
                f"Review: {bug_review_summary}\nCommit: {sha}"
            )
            record_bug_stage(
                result.run_id,
                "BUG_COMPLETED",
                "BUG_COMPLETED",
                completed_details,
                tests_status="PASS",
            )
        else:
            reporter.completed(item, report, sha)
    except (OSError, ValueError, KeyError, RuntimeError) as error:
        lifecycle_failed(context.reporting_failure_code)
        raise GitError(
            "reporting", "Could not publish successful task outcome"
        ) from error
    if registry is not None:
        if bug_testing:
            registry.finish(identity, "BUG_COMPLETED")
        else:
            registry.event(identity, "Success")
            registry.finish(identity, "SUCCESS")
    print(f"Commit: {sha}\nPush: SUCCESS\n{push_output}\nResult: SUCCESS", flush=True)
    try:
        if not retention.retain(key, "completed"):
            LOGGER.warning("Published %s but its workspace was not registered", key)
    except (OSError, RuntimeError, ValueError) as error:
        LOGGER.warning("Published %s but could not retain its worktree: %s", key, error)
    return True
