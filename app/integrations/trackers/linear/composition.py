"""Compose a Linear issue with the provider-neutral task execution core."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from app.agents.claude_code import ClaudeCodeSettings
from app.agents.configuration import (
    configured_agent_planner,
    create_configured_agents,
    create_resume_configuration,
)
from app.domain import RunIdentity, WorkItem, WorkKind
from app.evidence.composition import create_evidence_collector
from app.evidence.configuration import load_evidence_config
from app.evidence.models import EvidenceBundle, EvidenceStatus
from app.integrations.trackers.linear.client import LinearClient
from app.integrations.trackers.linear.source import (
    LinearRepositoryBinding,
    LinearRepositoryCatalog,
    LinearWorkSource,
)
from app.integrations.trackers.linear.task_reporting import LinearTaskReporter
from app.repositories.catalog import RepositoryCatalog
from app.repositories.git.workspace import GitError
from app.repositories.namespace import scope_git_workspace
from app.repositories.retention import WorkspaceRetention, WorkspaceRetentionPolicy
from app.run_registry import RunRegistry
from app.runtime.agent_runner import (
    AgentRunner,
    prepare_agent_execution,
    run_persisted_execution,
)
from app.runtime.async_bridge import run_coroutine_sync
from app.runtime.redaction import redactions
from app.runtime.task_runtime import ObservationPaused
from app.storage.persistence import RunStore, open_run_store
from app.testing.configuration import create_repository_test_profile
from app.workflows.bug_planning import bug_agent_plan
from app.workflows.engine import generic_agent_plan
from app.workflows.models import AgentStep, WorkflowLoader
from app.workflows.plans import bug_execution_plan
from app.workflows.router import WorkflowRouter
from app.workflows.tasks import (
    TaskExecutionContext,
    TaskExecutionPlan,
    execute_task,
)


def run_linear_issue(
    issue_id: str,
    config: dict[str, Any],
    config_root: Path,
    *,
    repository_name: str | None = None,
    registry: RunRegistry | None = None,
    store: RunStore | None = None,
    config_path: Path | None = None,
    agent_runner: AgentRunner | None = None,
) -> bool:
    """Fetch, map, execute, and report one Linear issue.

    Repository selection is explicit in `linear.repositories`, keyed by Linear
    team and optional project IDs. No issue-key parsing is used for routing.
    """
    linear_settings = config.get("linear")
    if not isinstance(linear_settings, dict):
        raise TypeError("linear must be an object")
    token_env = _required_text(linear_settings, "token_env")
    # Register arbitrary configured credential names before any child/runtime
    # environment snapshot can be constructed.
    redactions.register_authentication_environment(
        os.environ,
        names=(token_env,),
        purpose="Linear API authentication",
    )
    token = os.environ.get(token_env)
    if not token:
        raise ValueError(
            f"The configured Linear credential environment variable {token_env!r} is empty"
        )
    runtime_environment = os.environ.copy()
    resume_backends, resume_environment_factory = create_resume_configuration(
        runtime_environment, claude_code_settings=ClaudeCodeSettings.from_configuration(config.get("claude_code"))
    )
    connection_id = _required_text(linear_settings, "connection_id")
    endpoint = linear_settings.get("endpoint", "https://api.linear.app/graphql")
    auth_scheme = linear_settings.get("auth_scheme", "api_key")
    if not isinstance(endpoint, str) or not endpoint.strip():
        raise ValueError("linear.endpoint must be a nonempty URL")
    if auth_scheme not in {"api_key", "bearer"}:
        raise ValueError("linear.auth_scheme must be api_key or bearer")
    bug_labels = linear_settings.get("bug_labels", ["bug"])
    if not isinstance(bug_labels, list) or any(
        not isinstance(label, str) for label in bug_labels
    ):
        raise TypeError("linear.bug_labels must be an array of strings")

    with LinearClient(
        token,
        connection_id=connection_id,
        auth_scheme=auth_scheme,
        endpoint=endpoint,
    ) as client:
        source = LinearWorkSource(
            client,
            LinearRepositoryCatalog.from_config(linear_settings.get("repositories")),
            bug_labels=bug_labels,
        )
        resolved_issue = client.fetch_issue(issue_id)
        binding = source.repositories.resolve(
            resolved_issue.team_id, resolved_issue.project_id
        )
        if repository_name is not None and repository_name != binding.repository:
            raise ValueError(
                "The requested repository does not match the explicit Linear team/project binding"
            )
        repository_catalog = RepositoryCatalog(config)
        repository = repository_catalog.repository(binding.repository)
        item = source.map_issue(
            resolved_issue,
            workspace=repository.git.workspace_root / resolved_issue.identifier,
        )
        workflow_route = WorkflowRouter(config_root, config.get("routing")).for_item(
            item
        )
        git = (
            repository.git.with_base_branch(workflow_route.base_branch)
            if workflow_route.base_branch is not None
            else repository.git
        )
        identity = RunIdentity(item.source, item.connection_id, item.external_id)
        git = scope_git_workspace(git, identity)
        generated_branch = item.branch
        try:
            workflow = WorkflowLoader.load(workflow_route.workflow_path)
        except (OSError, TypeError, ValueError) as error:
            raise GitError("workflow", str(error)) from error
        test_command = tuple(repository.test_command)
        run_store = store if store is not None else open_run_store(config, config_root)
        retention = WorkspaceRetention(
            run_store,
            WorkspaceRetentionPolicy.from_config(config),
            source="linear",
            connection_id=connection_id,
            resume_backends=resume_backends,
            resume_environment_factory=resume_environment_factory,
        )
        retained_branch = None
        if agent_runner is None:
            git, retained_branch = retention.bind_registered_workspace(
                git, item.external_id, None
            )
        item.branch = retained_branch or generated_branch
        item.workspace = git.workspace_root / item.external_id
        plan = TaskExecutionPlan(
            workflow_route=workflow_route,
            workflow=workflow,
            test_command=test_command,
            branch_name=retained_branch,
            bug_execution=bug_execution_plan(item.kind, workflow),
        )
        if registry is not None:
            registry.start(
                item.external_id, source=item.source, connection_id=connection_id
            )
        _collect_linear_evidence(
            item, binding, config, registry, project_id=resolved_issue.project_id
        )
        if agent_runner is None:
            default_agents = {
                step.agent: {"backend": "codex_cli"}
                for step in workflow.steps
                if isinstance(step, AgentStep)
            }
            if item.kind is WorkKind.BUG:
                default_agents["reviewer"] = {"backend": "codex_cli"}
            context = TaskExecutionContext(
                configuration=config,
                config_root=config_root,
                store=run_store,
                retention=retention,
                reporter=LinearTaskReporter(client),
                # Linear BUG workflows use the same provider-neutral role policy
                # as Jira; ordinary work uses WorkflowEngine's generic planner.
                agent_planner=configured_agent_planner(
                    _linear_bug_agent_plan
                    if item.kind is WorkKind.BUG
                    else generic_agent_plan,
                    config,
                ),
                agents_factory=lambda runner, configuration: create_configured_agents(
                    runner,
                    configuration,
                    default_agents,
                ),
                agent_failure_classifier=_agent_failure,
                test_profile_factory=create_repository_test_profile,
                runtime_environment=runtime_environment,
                reporting_failure_code="LINEAR_FAILED",
                registry=registry,
            )
            return execute_task(item, plan, git, context)
        if config_path is None:
            raise ValueError("AgentRunner requires the application's config path")
        execution, local = prepare_agent_execution(
            item,
            plan,
            git,
            config,
            config_path=config_path,
            config_root=config_root,
            store=run_store,
        )
        fallback_reporter = LinearTaskReporter(client)
        from app.integrations.forges.publication import publish_configured_pull_request
        try:
            return run_persisted_execution(
                agent_runner,
                execution,
                local,
                run_store,
                registry=registry,
                reporter=fallback_reporter,
                pull_request_publisher=lambda execution_id: publish_configured_pull_request(config, run_store, execution_id),
                failure_reporter=lambda details: fallback_reporter.failed(
                    item, "runner", "RUNNER_FAILED", details
                ),
            )
        except ObservationPaused:
            raise
        except Exception:
            if registry is not None:
                identity = RunIdentity(item.source, item.connection_id, item.external_id)
                snapshot = registry.get(identity)
                if snapshot is not None and snapshot["status"] == "RUNNING":
                    if snapshot["current_agent"] is not None:
                        registry.update(
                            identity,
                            snapshot["phase"],
                            current_agent=None,
                        )
                    registry.event(identity, "Failed: LINEAR_FAILED")
                    registry.finish(identity, "FAILED", "LINEAR_FAILED")
            raise


def _agent_failure(backend: str | None) -> tuple[str, str]:
    return (
        ("Codex", "CODEX_FAILED")
        if backend == "codex_cli"
        else ("workflow", "WORKFLOW_FAILED")
    )


def _collect_linear_evidence(
    item: WorkItem,
    binding: LinearRepositoryBinding,
    configuration: Mapping[str, Any],
    registry: RunRegistry | None,
    *,
    project_id: str | None,
) -> None:
    if item.kind is not WorkKind.BUG:
        return
    try:
        evidence_config = load_evidence_config(dict(configuration))
        source_name = binding.evidence_source
        if source_name is None:
            item.evidence = EvidenceBundle(
                EvidenceStatus.NO_SOURCE_CONFIGURED, None, {}, []
            )
        else:
            if source_name not in evidence_config.sources:
                raise ValueError(
                    f"linear repository evidence_source references unknown evidence source '{source_name}'"
                )
            collector = create_evidence_collector(evidence_config, source_name)
            item.evidence = run_coroutine_sync(
                collector.collect(
                    item.title,
                    item.description,
                    item.comments,
                    context={
                        "source": "linear",
                        "team_id": binding.team_id,
                        "project_id": project_id or "",
                    },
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


def _linear_bug_agent_plan(item, step, context):
    prepared = bug_agent_plan(item, step, context)
    if prepared is None:
        raise ValueError(f"Unsupported Linear bug workflow role: {step.agent}")
    return prepared


def _required_text(settings: Mapping[str, Any], key: str) -> str:
    value = settings.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"linear.{key} must be a nonempty string")
    return value.strip()
