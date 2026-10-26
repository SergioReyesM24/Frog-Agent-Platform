"""Run Jira issues through configured workflows and publish successful changes."""

import asyncio
import logging
import os
import sys
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from app.agents.claude_code import ClaudeCodeSettings
from app.agents.configuration import (
    configured_agent_planner,
    create_configured_agents,
    create_resume_configuration,
)
from app.configuration import load_configuration
from app.domain import RunIdentity, WorkItem, WorkKind
from app.evidence.composition import create_evidence_collector
from app.evidence.configuration import load_evidence_config
from app.evidence.models import EvidenceBundle, EvidenceStatus
from app.integrations.trackers.jira.agent_planning import jira_agent_planner
from app.integrations.trackers.jira.client import JiraClient
from app.integrations.trackers.jira.lifecycle import JiraTrackerLifecycle
from app.integrations.trackers.jira.repository_routing import (
    JiraRepositoryResolver,
)
from app.integrations.trackers.jira.retention import (
    JiraWorkspaceRetention as WorkspaceRetention,
)
from app.integrations.trackers.jira.task_reporting import JiraTaskReporter
from app.integrations.trackers.lifecycle import (
    DEFAULT_READY_LABEL,
    TrackerLifecycleService,
    TrackerState,
)
from app.repositories.git.workspace import GitError, GitWorkspace
from app.repositories.namespace import scope_git_workspace
from app.repositories.retention import WorkspaceRetentionPolicy
from app.run_registry import RunRegistry
from app.runtime.agent_runner import (
    AgentRunner,
    FollowupWorkspaceIdentity,
    prepare_agent_execution,
    run_persisted_execution,
)
from app.runtime.async_bridge import run_coroutine_sync
from app.runtime.process_runner import RunCancelled
from app.runtime.redaction import redact_output
from app.runtime.task_runtime import ObservationPaused
from app.storage.persistence import RunStore, open_run_store
from app.testing.configuration import create_repository_test_profile
from app.workflows.models import WorkflowLoader
from app.workflows.plans import bug_execution_plan
from app.workflows.router import WorkflowRoute, WorkflowRouter
from app.workflows.tasks import (
    TaskExecutionContext,
    TaskExecutionPlan,
    _advance,
    execute_task,
)

LOGGER = logging.getLogger(__name__)


def _jira_workspace_retention(
    store: RunStore,
    configuration: Mapping[str, Any],
    jira_client: JiraClient,
    *,
    orchestrator_url: str = "http://127.0.0.1:8000",
) -> WorkspaceRetention:
    resume_backends, resume_environment_factory = create_resume_configuration(
        os.environ.copy(), claude_code_settings=ClaudeCodeSettings.from_configuration(configuration.get("claude_code"))
    )
    return WorkspaceRetention(
        store,
        WorkspaceRetentionPolicy.from_config(dict(configuration)),
        jira_client=jira_client,
        orchestrator_url=orchestrator_url,
        resume_backends=resume_backends,
        resume_environment_factory=resume_environment_factory,
    )


def _jira_agents_factory(runner, configuration, *, externally_sandboxed=False):
    return create_configured_agents(
        runner,
        configuration,
        {"implementer": {"backend": "codex_cli"}},
        externally_sandboxed=externally_sandboxed,
    )


def _jira_agent_failure(backend: str | None) -> tuple[str, str]:
    if backend == "codex_cli":
        return "Codex", "CODEX_FAILED"
    return "workflow", "WORKFLOW_FAILED"


class _ServerCancellation:
    def __init__(self) -> None:
        self._stopped = threading.Event()

    def check(self) -> None:
        if self._stopped.is_set():
            raise GitError("shutdown", "Server stopped during issue processing")

    @property
    def event(self) -> threading.Event:
        return self._stopped

    def stop(self) -> None:
        self._stopped.set()


def run(
    issue_key: str,
    git: GitWorkspace | JiraRepositoryResolver,
    test_command: list[str] | None = None,
    registry: RunRegistry | None = None,
    *,
    jira_client: JiraClient,
    cancellation: _ServerCancellation | None = None,
    config_path: Path | None = None,
    store: RunStore | None = None,
    workspace_retention: WorkspaceRetention | None = None,
    followup_finding: Mapping[str, Any] | None = None,
    followup_id: int | None = None,
    followup_parent: Mapping[str, Any] | None = None,
    repository_name: str | None = None,
    agent_runner: AgentRunner | None = None,
) -> bool:
    connection_id = jira_client.connection_id
    if (
        workspace_retention is not None
        and workspace_retention.connection_id != connection_id
    ):
        raise ValueError("Jira retention is bound to a different connection")
    if registry is not None:
        registry.start(issue_key, source="jira", connection_id=connection_id)
        _advance(
            registry, RunIdentity("jira", connection_id, issue_key), "LOADING_JIRA"
        )
    retention = workspace_retention
    failure_phase = "jira"
    try:
        if followup_finding is None:
            if followup_id is not None or followup_parent is not None:
                raise ValueError("Bug follow-up context is incomplete")
        elif followup_id is None or followup_parent is None:
            raise ValueError("Bug follow-up context is incomplete")
        if cancellation is not None:
            cancellation.check()
        issue = jira_client.fetch_issue(issue_key)
        key = issue.key
        _advance(
            registry, RunIdentity("jira", connection_id, key), "RESOLVING_REPOSITORY"
        )
        failure_phase = "repository"
        selected_tests: list[str] | None
        branch_name: str | None = None
        branch_is_explicit = False
        if isinstance(git, JiraRepositoryResolver):
            repository = git.for_issue(key, issue.components)
            if repository_name is not None and repository.name != repository_name:
                raise ValueError(
                    "The requested repository does not match the Jira project/component binding"
                )
            selected_git = repository.git
            selected_tests = repository.test_command
            repository_name = repository.name
            branch_name = repository.branch_name
            branch_is_explicit = repository.branch_is_explicit
        else:
            selected_git = git
            selected_tests = test_command
            repository_name = git.repo.name
        if selected_tests is None:
            raise ValueError("test_command is required for a GitWorkspace")
        config = load_configuration(config_path) if config_path else {}
        config_root = (
            config_path.resolve().parent if config_path else selected_git.workspace_root
        )
        try:
            workflow_route = WorkflowRouter(
                config_root, config.get("routing")
            ).for_source_and_type("jira", issue.issue_type)
        except (OSError, TypeError, ValueError) as error:
            raise GitError("workflow", str(error)) from error
        if workflow_route.base_branch is not None:
            selected_git = selected_git.with_base_branch(workflow_route.base_branch)
        run_store = store or open_run_store(config, config_root)
        retention = workspace_retention or _jira_workspace_retention(
            run_store, config, jira_client
        )
        identity = RunIdentity("jira", connection_id, key)
        default_branch_family = (
            branch_name.partition("/")[0]
            if branch_name is not None and not branch_is_explicit
            else "agent"
        )
        selected_git = scope_git_workspace(
            selected_git, identity, default_branch_family=default_branch_family
        )
        if followup_parent is None and not branch_is_explicit:
            branch_name = None
        elif followup_parent is not None:
            branch_name = str(followup_parent["branch"])
        if agent_runner is None:
            selected_git, branch_name = retention.bind_registered_workspace(
                selected_git, key, branch_name
            )
        if followup_parent is not None:
            identity_mismatch = (
                repository_name != followup_parent["repository"]
                or selected_git.base_branch != followup_parent["base_branch"]
                or branch_name != followup_parent["branch"]
            )
            workspace_mismatch = (
                agent_runner is None
                and (selected_git.workspace_root / key).resolve()
                != Path(str(followup_parent["followup_workspace"])).resolve()
            )
            if identity_mismatch or workspace_mismatch:
                raise GitError(
                    "repository",
                    "The Jira issue no longer resolves to the workspace used by its completed review",
                )
        if registry is not None:
            registry.update(
                key,
                "RESOLVING_REPOSITORY",
                repository=repository_name,
                base_branch=selected_git.base_branch,
                source="jira",
                connection_id=connection_id,
            )
        failure_phase = "execution"
        succeeded = execute_issue(
            key,
            issue.summary,
            issue.description,
            selected_git,
            selected_tests,
            registry,
            repository_name,
            branch_name=branch_name,
            cancellation=cancellation,
            item_type=issue.issue_type,
            comments=issue.comments,
            config_path=config_path,
            store=run_store,
            workspace_retention=retention,
            jira_client=jira_client,
            workflow_route=workflow_route,
            followup_finding=followup_finding,
            followup_id=followup_id,
            followup_workspace=(
                FollowupWorkspaceIdentity(
                    repository=str(followup_parent["repository"]),
                    base_branch=str(followup_parent["base_branch"]),
                    branch=str(followup_parent["branch"]),
                )
                if followup_parent is not None and agent_runner is not None
                else None
            ),
            agent_runner=agent_runner,
        )
        if not succeeded:
            retention.retain(key, "failed")
        return succeeded
    except RunCancelled:
        if retention is not None:
            retention.retain(issue_key, "failed")
        snapshot = (
            registry.get(issue_key, source="jira", connection_id=connection_id)
            if registry is not None
            else None
        )
        if (
            registry is not None
            and snapshot is not None
            and snapshot["status"] == "RUNNING"
        ):
            registry.update(
                issue_key,
                "CANCELLED",
                current_agent=None,
                source="jira",
                connection_id=connection_id,
            )
            registry.event(
                issue_key,
                "Execution cancelled",
                source="jira",
                connection_id=connection_id,
            )
            registry.finish(
                issue_key,
                "CANCELLED",
                "Cancelled by user",
                source="jira",
                connection_id=connection_id,
            )
        return False
    except (GitError, OSError, RuntimeError, ValueError, TypeError, KeyError) as error:
        failure_phase = error.phase if isinstance(error, GitError) else failure_phase
        if retention is not None:
            retention.retain(issue_key, "failed")
        failure_code = {
            "Codex": "CODEX_FAILED",
            "tests": "TESTS_FAILED",
            "commit": "COMMIT_FAILED",
            "push": "PUSH_FAILED",
            "repository": "REPOSITORY_FAILED",
            "shutdown": "CANCELLED",
            "workflow": "WORKFLOW_FAILED",
            "jira_report": "JIRA_FAILED",
        }.get(failure_phase, "GIT_FAILED")
        if failure_phase == "jira":
            failure_code = "JIRA_FAILED"
        print(f"{failure_phase}: {redact_output(str(error))}", file=sys.stderr)
        snapshot = (
            registry.get(issue_key, source="jira", connection_id=connection_id)
            if registry is not None
            else None
        )
        active = registry is None or (
            snapshot is not None and snapshot["status"] == "RUNNING"
        )
        if registry is not None and snapshot is not None and active:
            if snapshot["current_agent"] is not None:
                registry.update(
                    issue_key,
                    snapshot["phase"],
                    current_agent=None,
                    source="jira",
                    connection_id=connection_id,
                )
            if failure_phase == "push":
                registry.update(
                    issue_key,
                    "PUSHING",
                    push_status="FAILED",
                    source="jira",
                    connection_id=connection_id,
                )
            elif failure_phase == "tests":
                registry.update(
                    issue_key,
                    "RUNNING_TESTS",
                    tests_status="FAILED",
                    source="jira",
                    connection_id=connection_id,
                )
            registry.event(
                issue_key,
                f"Failed: {failure_code}",
                source="jira",
                connection_id=connection_id,
            )
            registry.finish(
                issue_key,
                "FAILED",
                failure_code,
                source="jira",
                connection_id=connection_id,
            )
        if failure_phase not in {"jira", "jira_report"} and active:
            retained = ""
            if (
                failure_phase in {"push", "shutdown"}
                and snapshot is not None
                and snapshot["commit_sha"]
            ):
                sha = snapshot["commit_sha"]
                retained = f"; commit retained: {sha}"
            elif failure_phase == "push":
                sha = snapshot["commit_sha"] if snapshot is not None else None
                retained = f"; commit retained: {sha or 'see local Git log'}"
            reason = (
                f"\nReason: {redact_output(str(error))}; check the Jira component slug and Bitbucket repository access"
                if failure_phase == "repository"
                else ""
            )
            details = (
                "Hay que poner el ticket en progreso para lanzar el flujo automáticamente."
                if failure_phase == "push"
                and _jira_status_blocked_branch_creation(error)
                else f"Error: {failure_code}{retained}{reason}"
            )
            jira_client.comment_on_issue(
                issue_key,
                _jira_failure_comment(failure_phase, details),
            )
        return False


def _jira_failure_comment(phase: str, details: str) -> str:
    return f"Execution: FAILED\nPhase: {phase}\n{details}"


def _jira_status_blocked_branch_creation(error: Exception) -> bool:
    messages = []
    cause: BaseException | None = error
    while cause is not None:
        messages.append(str(cause).casefold())
        cause = cause.__cause__
    detail = "\n".join(messages)
    return all(
        phrase in detail
        for phrase in (
            "controlfreak",
            "new branch creation failed",
            "does not have a valid status",
        )
    )


def _collect_jira_evidence(
    item: WorkItem,
    configuration: Mapping[str, Any],
    registry: RunRegistry | None,
) -> None:
    if item.kind is not WorkKind.BUG or "evidence" not in configuration:
        return
    try:
        evidence_config = load_evidence_config(dict(configuration))
        project = item.external_id.rsplit("-", 1)[0]
        source_name = evidence_config.projects.get(project)
        if source_name is None:
            item.evidence = EvidenceBundle(
                EvidenceStatus.NO_SOURCE_CONFIGURED, None, {}, []
            )
        else:
            collector = create_evidence_collector(evidence_config, source_name)
            item.evidence = run_coroutine_sync(
                collector.collect(
                    item.title,
                    item.description,
                    item.comments,
                    context={"project": project, "source": item.source},
                )
            )
            item.evidence.source = source_name
    except (TypeError, ValueError) as error:
        raise GitError(
            "workflow", f"Invalid evidence configuration: {error}"
        ) from error
    if registry is not None and item.evidence is not None:
        registry.event(
            RunIdentity(item.source, item.connection_id, item.external_id),
            f"Evidence: {item.evidence.status.value} "
            f"({len(item.evidence.records)} records)",
        )


def execute_issue(
    key: str,
    summary: str,
    description: str,
    git: GitWorkspace,
    test_command: list[str],
    registry: RunRegistry | None = None,
    repository_name: str | None = None,
    *,
    branch_name: str | None = None,
    jira_client: JiraClient,
    cancellation: _ServerCancellation | None = None,
    item_type: str = "issue",
    comments: tuple[str, ...] = (),
    config_path: Path | None = None,
    store: RunStore | None = None,
    workspace_retention: WorkspaceRetention | None = None,
    workflow_route: WorkflowRoute | None = None,
    followup_finding: Mapping[str, Any] | None = None,
    followup_id: int | None = None,
    followup_workspace: FollowupWorkspaceIdentity | None = None,
    agent_runner: AgentRunner | None = None,
) -> bool:
    configuration = load_configuration(config_path) if config_path else {}
    config_root = config_path.resolve().parent if config_path else git.workspace_root
    connection_id = jira_client.connection_id
    if (
        workspace_retention is not None
        and workspace_retention.connection_id != connection_id
    ):
        raise ValueError("Jira retention is bound to a different connection")
    item_kind = WorkKind.BUG if item_type in {"Bug", "Incidencia"} else WorkKind.CHANGE
    item = WorkItem(
        source="jira",
        connection_id=connection_id,
        external_id=key,
        type=item_type,
        kind=item_kind,
        state="ready",
        title=summary,
        description=description,
        repository=repository_name or git.repo.name,
        base_branch=git.base_branch,
        branch=branch_name or f"agent/{key}",
        workspace=git.workspace_root / key,
        comments=comments,
        source_metadata={
            "execution": {
                "workflow_family": "bug" if item_kind is WorkKind.BUG else "change",
                "execution_kind": "bug" if item_kind is WorkKind.BUG else "change",
            }
        },
    )
    if followup_finding is not None:
        item.source_metadata["bug_followup"] = dict(followup_finding)
        if followup_id is not None:
            item.source_metadata["bug_followup_id"] = followup_id
    selected_route = workflow_route or WorkflowRouter(
        config_root, configuration.get("routing")
    ).for_item(item)
    selected_git = (
        git.with_base_branch(selected_route.base_branch)
        if selected_route.base_branch is not None
        else git
    )
    try:
        workflow = WorkflowLoader.load(selected_route.workflow_path)
    except (OSError, TypeError, ValueError) as error:
        raise GitError("workflow", str(error)) from error
    plan = TaskExecutionPlan(
        workflow_route=selected_route,
        workflow=workflow,
        test_command=tuple(test_command),
        branch_name=branch_name,
        bug_execution=bug_execution_plan(item.kind, workflow),
        followup_finding=followup_finding,
        followup_id=followup_id,
    )
    run_store = (
        store if store is not None else open_run_store(configuration, config_root)
    )
    retention = workspace_retention or _jira_workspace_retention(
        run_store, configuration, jira_client
    )
    _collect_jira_evidence(item, configuration, registry)
    try:
        if agent_runner is None:
            context = TaskExecutionContext(
                configuration=configuration,
                config_root=config_root,
                store=run_store,
                retention=retention,
                reporter=JiraTaskReporter(jira_client),
                agent_planner=configured_agent_planner(
                    jira_agent_planner, configuration
                ),
                agents_factory=_jira_agents_factory,
                agent_failure_classifier=_jira_agent_failure,
                test_profile_factory=create_repository_test_profile,
                runtime_environment=os.environ.copy(),
                reporting_failure_code="JIRA_FAILED",
                registry=registry,
                cancellation=cancellation,
            )
            return execute_task(item, plan, selected_git, context)
        if config_path is None:
            raise ValueError("AgentRunner requires the application's config path")
        execution, local = prepare_agent_execution(
            item,
            plan,
            selected_git,
            configuration,
            config_path=config_path,
            config_root=config_root,
            store=run_store,
            control_plane_url=retention.orchestrator_url,
            followup_workspace=followup_workspace,
        )
        fallback_reporter = JiraTaskReporter(jira_client)
        from app.integrations.forges.publication import publish_configured_pull_request
        return run_persisted_execution(
            agent_runner,
            execution,
            local,
            run_store,
            registry=registry,
            reporter=fallback_reporter,
            pull_request_publisher=lambda execution_id: publish_configured_pull_request(configuration, run_store, execution_id),
            failure_reporter=lambda details: fallback_reporter.failed(
                item, "runner", "RUNNER_FAILED", details
            ),
        )
    except GitError as error:
        if error.phase == "reporting":
            raise GitError(
                "jira_report", "Could not report task outcome to Jira"
            ) from error
        raise


async def process_ready_issue(
    issue_key: str,
    git: GitWorkspace | JiraRepositoryResolver,
    test_command: list[str] | None = None,
    ready_label: str = DEFAULT_READY_LABEL,
    registry: RunRegistry | None = None,
    cancellation: _ServerCancellation | None = None,
    *,
    jira_client: JiraClient,
    config_path: Path | None = None,
    store: RunStore | None = None,
    workspace_retention: WorkspaceRetention | None = None,
    agent_runner: AgentRunner | None = None,
) -> None:
    connection_id = jira_client.connection_id
    if cancellation is not None and cancellation.event.is_set():
        return
    lifecycle = TrackerLifecycleService(
        JiraTrackerLifecycle(jira_client, ready_label)
    )

    async def process_issue() -> bool:
        try:
            if agent_runner is not None:
                return await asyncio.to_thread(
                    run,
                    issue_key,
                    git,
                    test_command,
                    registry,
                    jira_client=jira_client,
                    cancellation=cancellation,
                    config_path=config_path,
                    store=store,
                    workspace_retention=workspace_retention,
                    agent_runner=agent_runner,
                )
            return await asyncio.to_thread(
                run,
                issue_key,
                git,
                test_command,
                registry,
                jira_client=jira_client,
                cancellation=cancellation,
                config_path=config_path,
                store=store,
                workspace_retention=workspace_retention,
            )
        except ObservationPaused:
            raise
        except Exception:
            LOGGER.exception("Unexpected error processing %s", issue_key)
            if workspace_retention is not None:
                workspace_retention.retain(issue_key, "failed")
            try:
                await asyncio.to_thread(
                    jira_client.comment_on_issue,
                    issue_key,
                    "Execution: FAILED\nPhase: polling\nUnexpected processing error; check local logs",
                )
            except Exception:
                LOGGER.exception("Could not comment on %s", issue_key)
            return False

    def outcome_for_result(_success: bool) -> TrackerState | None:
        snapshot = (
            registry.get(issue_key, source="jira", connection_id=connection_id)
            if registry is not None
            else None
        )
        status = snapshot["status"] if snapshot is not None else None
        if status == "CANCELLED":
            return TrackerState.CANCELLED
        if status == "NEEDS_EVIDENCE":
            return TrackerState.NEEDS_EVIDENCE
        if status == "RED_CONFIRMED":
            return TrackerState.RED_CONFIRMED
        return None

    execution = await lifecycle.run(
        RunIdentity("jira", connection_id, issue_key),
        process_issue,
        outcome_for_result=outcome_for_result,
    )
    if not execution.claimed:
        LOGGER.info("%s is no longer ready; skipping", issue_key)
        return
    if store is not None and execution.finalized:
        store.mark_tracker_finalized(RunIdentity("jira", connection_id, issue_key))
