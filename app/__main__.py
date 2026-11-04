"""Run configured work sources and publish successful changes."""

import argparse
import asyncio
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from app.agents.backend import available_backends
from app.agents.claude_code import ClaudeCodeSettings
from app.agents.codex_cli import CodexCliSettings
from app.agents.configuration import (
    command_backends,
    configured_execution_backend,
    create_resume_configuration,
)
from app.configuration import load_configuration, read_environment_file
from app.integrations.forges.bitbucket.client import (
    BitbucketClient,
    BitbucketCredentials,
    load_bitbucket_config,
)
from app.integrations.forges.bitbucket.composition import create_bitbucket_workspace
from app.integrations.forges.bitbucket.fix import BitbucketFixProcessor
from app.integrations.forges.bitbucket.poller import BitbucketPoller
from app.integrations.forges.bitbucket.review import BitbucketReviewProcessor
from app.integrations.forges.github.poller import GitHubPoller, GitHubPollerGroup
from app.integrations.forges.github.processor import GitHubReviewProcessor
from app.integrations.forges.github.review import GitHubReviewProvider
from app.integrations.forges.github.workspace import GitHubWorkspace
from app.integrations.trackers.jira.client import JiraClient, validate_poll_config
from app.integrations.trackers.jira.followup_worker import BugFollowUpWorker
from app.integrations.trackers.jira.orchestrator import (
    _ServerCancellation,
    process_ready_issue,
    run,
)
from app.integrations.trackers.jira.repository_routing import (
    JiraRepositoryResolver,
)
from app.integrations.trackers.jira.retention import (
    JiraWorkspaceRetention as WorkspaceRetention,
)
from app.integrations.trackers.linear.client import LinearClient
from app.integrations.trackers.linear.poller import LinearIssueLabels, LinearPoller
from app.integrations.trackers.linear.poller import (
    validate_poll_config as validate_linear_poll_config,
)
from app.repositories.action_runtime_backend import RepositoryActionRuntimeBackend
from app.repositories.catalog import RepositoryCatalog, default_python_test_command
from app.repositories.git.auth import GitCredentials
from app.repositories.git.workspace import GitWorkspace
from app.repositories.retention import WorkspaceRetentionPolicy
from app.reviews.docker import DockerReviewRunner
from app.reviews.execution import ReviewExecutionService
from app.reviews.recovery import ReviewRuntimeRecoveryWorker
from app.run_registry import RunRegistry
from app.runtime.agent_runner import create_agent_runner
from app.runtime.process_runner import ProcessRunner
from app.runtime.redaction import redact_output
from app.storage.persistence import open_run_store


def load_env(env_file: Path | None = None) -> None:
    if env_file is None:
        env_file = Path(__file__).resolve().parent.parent / ".env"
    for name, value in read_environment_file(env_file).items():
        if not os.environ.get(name):
            os.environ[name] = value


def load_config(path: Path, name: str | None = None) -> tuple[GitWorkspace, list[str]]:
    config = load_configuration(path)
    if "repositories" in config:
        catalog = RepositoryCatalog(config)
        if name is None:
            if len(config["repositories"]) != 1:
                raise ValueError("Select a repository with --repository")
            name = next(iter(config["repositories"]))
        selected = catalog.repository(name)
        return selected.git, selected.test_command
    else:
        if name is not None:
            raise ValueError("--repository requires a repositories mapping")
        repository = config["repository"]
        repo = Path(repository["path"]).expanduser().resolve()
        url = None
    workspace_root = Path(config["workspace_root"]).expanduser().resolve()
    base_branch = repository["base_branch"]
    tests = repository.get(
        "test_command", config.get("test_command", default_python_test_command())
    )
    if (
        not isinstance(base_branch, str)
        or not base_branch
        or base_branch.startswith("-")
    ):
        raise ValueError("repository.base_branch must be a branch name")
    if (
        not isinstance(tests, list)
        or not tests
        or any(not isinstance(argument, str) or not argument for argument in tests)
    ):
        raise ValueError("test_command must be a nonempty list of arguments")
    return GitWorkspace(repo, base_branch, workspace_root, url), tests


def load_jira_repository_resolver(
    config: dict,
) -> JiraRepositoryResolver:
    return JiraRepositoryResolver(config)


def _require_agent_cli_availability(
    config: dict[str, Any], *, review_backend: str = "local"
) -> None:
    roles = []
    agent_runner_settings = config.get("agent_runner", {})
    full_workflow_backend = (
        agent_runner_settings.get("backend", "local")
        if isinstance(agent_runner_settings, dict)
        else "local"
    )
    if full_workflow_backend not in {"docker", "kubernetes"} and ("jira" in config or "linear" in config):
        roles.append("implementer")
    if review_backend == "local" and ("bitbucket" in config or "github" in config):
        roles.append("reviewer")
    agent_settings = config.get("agents", {})
    for role in roles:
        settings = (
            agent_settings.get(role, {"backend": "codex_cli"})
            if isinstance(agent_settings, dict)
            else {"backend": "codex_cli"}
        )
        backend = settings.get("backend") if isinstance(settings, dict) else None
        executable = (
            {"codex_cli": "codex", "claude_code": "claude"}.get(backend)
            if isinstance(backend, str)
            else None
        )
        if executable is not None and not shutil.which(executable):
            raise RuntimeError(
                f"{executable.capitalize()} CLI not found in PATH for {role}"
            )


def _compose_server(config_path: Path, repository_name: str | None, config: dict, store):
    from app.integrations.trackers.jira.poller import JiraPoller
    from app.repositories.actions import RepositoryActions
    from app.web.composition import create_composed_app as create_app

    jira_resolver = None
    if "jira" in config:
        if repository_name is not None:
            raise ValueError(
                "--repository cannot override Jira project bindings in server mode; "
                "configure jira_projects for each Jira project"
            )
        jira_resolver = load_jira_repository_resolver(config)
    server_port = _server_port(config)
    jira_client = JiraClient.from_environment() if "jira" in config else None
    resume_backends, resume_environment = create_resume_configuration(os.environ.copy(), claude_code_settings=ClaudeCodeSettings.from_configuration(config.get("claude_code")))
    workspace_retention = WorkspaceRetention(
        store,
        WorkspaceRetentionPolicy.from_config(config),
        jira_client=jira_client,
        orchestrator_url=f"http://127.0.0.1:{server_port}",
        resume_backends=resume_backends,
        resume_environment_factory=resume_environment,
    )
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    registry = RunRegistry()
    native_tasks = None
    if "native_api" in config:
        from app.native_tasks import NativeTasks

        native_tasks = NativeTasks(config, config_path, store, registry)
    cancellation = _ServerCancellation()
    agent_runner = create_agent_runner(
        config, config_path, shutdown_event=cancellation.event, input_store=store,
        control_plane_url=f"http://host.docker.internal:{server_port}",
    )
    review_settings = config.get("review_runner", {})
    if not isinstance(review_settings, dict):
        raise TypeError("review_runner must be an object")
    unknown_review_settings = review_settings.keys() - {
        "backend", "image", "executable", "control_plane_url", "timeout_seconds",
        "git_credentials", "kubernetes",
    }
    if unknown_review_settings:
        raise ValueError(
            f"Unknown review_runner settings: {sorted(unknown_review_settings)}"
        )
    agent_settings = config.get("agent_runner", {})
    review_backend = review_settings.get(
        "backend",
        agent_settings.get("backend", "local")
        if isinstance(agent_settings, dict)
        else "local",
    )
    if review_backend not in {"local", "docker", "kubernetes"}:
        raise ValueError("review_runner.backend must be 'local', 'docker' or 'kubernetes'")
    remote_review_runner = None
    if review_backend in {"docker", "kubernetes"}:
        review_configuration = dict(config)
        review_configuration["review_runner"] = dict(review_settings)
        if review_backend == "docker" and "control_plane_url" not in review_configuration["review_runner"] and not (
            isinstance(agent_settings, dict) and "control_plane_url" in agent_settings
        ):
            review_configuration["agent_runner"] = {
                **(agent_settings if isinstance(agent_settings, dict) else {}),
                "control_plane_url": f"http://host.docker.internal:{server_port}",
            }
        from app.reviews.kubernetes import KubernetesReviewRunner
        review_runner_class = DockerReviewRunner if review_backend == "docker" else KubernetesReviewRunner
        remote_review_runner = review_runner_class(
            review_configuration,
            config_path.resolve().parent,
            store,
            shutdown_event=cancellation.event,
        )
    review_execution = ReviewExecutionService(
        remote_execute=remote_review_runner.run if remote_review_runner else None
    )
    review_recovery_worker = (
        ReviewRuntimeRecoveryWorker(store, remote_review_runner, shutdown_event=cancellation.event)
        if remote_review_runner is not None
        else None
    )
    from app.integrations.trackers.recovery import recovered_tracker_services
    from app.runtime.docker_runner import DockerAgentRunner, DockerRunnerSettings
    from app.runtime.recovery import RuntimeRecoveryWorker

    recovery_settings = DockerRunnerSettings.from_configuration(config) if config.get("agent_runner", {}).get("backend") == "docker" else DockerRunnerSettings()
    def recovery_backend(stop):
        if config.get("agent_runner", {}).get("backend") == "kubernetes":
            from app.runtime.kubernetes_runner import KubernetesAgentRunner
            return KubernetesAgentRunner(config, config_path.resolve().parent, shutdown_event=stop, input_store=store)
        return DockerAgentRunner(config, config_path.resolve().parent, settings=recovery_settings, shutdown_event=stop, input_store=store)

    runtime_recovery_worker = RuntimeRecoveryWorker(
        store, registry,
        recovery_backend,
        lambda execution: recovered_tracker_services(config, execution, store),
    )
    _require_agent_cli_availability(config, review_backend=review_backend)

    jira_poller = None
    linear_poller = None
    github_poller = None
    bug_followup_worker = None

    if "linear" in config:
        settings = config["linear"]
        if not isinstance(settings, dict):
            raise TypeError("linear must be an object")
        token_env = settings.get("token_env", "LINEAR_API_KEY")
        token = os.environ.get(token_env) if isinstance(token_env, str) else None
        if not token:
            raise ValueError("Configured Linear API credentials are missing")
        connection_id = settings.get("connection_id", "linear-workspace")
        endpoint = settings.get("endpoint", "https://api.linear.app/graphql")
        auth_scheme = settings.get("auth_scheme", "api_key")
        if not isinstance(connection_id, str) or not connection_id.strip():
            raise ValueError("linear.connection_id must be nonempty")
        if auth_scheme not in {"api_key", "bearer"}:
            raise ValueError("linear.auth_scheme must be api_key or bearer")
        team_id, _, project_id, linear_interval = validate_linear_poll_config(settings)
        labels = LinearIssueLabels.from_settings(settings)
        linear_client = LinearClient(
            token,
            connection_id=connection_id,
            endpoint=endpoint,
            auth_scheme=auth_scheme,
        )

        async def process_linear_issue(issue_id: str) -> bool:
            from app.integrations.trackers.linear.composition import run_linear_issue

            return await asyncio.to_thread(
                run_linear_issue,
                issue_id,
                config,
                config_path.resolve().parent,
                registry=registry,
                store=store,
                config_path=config_path,
                agent_runner=agent_runner,
            )

        linear_poller = LinearPoller(
            linear_interval,
            linear_client,
            team_id,
            labels,
            project_id,
            store,
            process_linear_issue,
            on_stop=cancellation.stop,
        )

    if "github" in config:
        settings = config["github"]
        if not isinstance(settings, dict):
            raise TypeError("github must be an object")
        token_env = settings.get("token_env", "GITHUB_TOKEN")
        token = os.environ.get(token_env) if isinstance(token_env, str) else None
        if not token:
            raise ValueError("Configured GitHub API credentials are missing")
        api_url = settings.get("api_url", "https://api.github.com")
        if not isinstance(api_url, str) or not api_url.strip():
            raise ValueError("github.api_url must be nonempty")
        github_interval = settings.get("poll_interval_seconds", 60)
        if isinstance(github_interval, bool) or not isinstance(github_interval, int) or github_interval < 5:
            raise ValueError("github.poll_interval_seconds must be at least 5")
        configured_repositories = settings.get("repositories")
        if not isinstance(configured_repositories, list) or not configured_repositories:
            configured_repositories = [
                {
                    "owner": settings.get("owner"),
                    "name": settings.get("repository"),
                    "clone_url": settings.get("clone_url"),
                }
            ]
        if any(
            not isinstance(item, dict)
            or not isinstance(item.get("owner"), str)
            or not item["owner"].strip()
            or not isinstance(item.get("name"), str)
            or not item["name"].strip()
            for item in configured_repositories
        ):
            raise ValueError("github.repositories must contain owner and name")
        cache_root = Path(settings.get("cache_root", "workspaces/github-pr-review"))
        if not cache_root.is_absolute():
            cache_root = config_path.resolve().parent / cache_root
        backend_runner = ProcessRunner(cancel_event=cancellation.event)
        execution_backend = configured_execution_backend(backend_runner, config)
        backends = available_backends(
            execution_backend,
            command_backends(execution_backend, config.get("cli_backends", {})),
            codex_cli_settings=CodexCliSettings.from_configuration(
                config.get("codex_cli")
            ),
            claude_code_settings=ClaudeCodeSettings.from_configuration(config.get("claude_code")),
        )
        github_pollers = []
        configured_catalog = config.get("repositories", {})
        if not isinstance(configured_catalog, dict):
            configured_catalog = {}
        for item in configured_repositories:
            owner = item["owner"]
            github_repository_name = item["name"]
            connection_id = item.get(
                "connection_id", f"{api_url.rstrip('/')}/{owner}/{github_repository_name}"
            )
            if not isinstance(connection_id, str) or not connection_id.strip():
                raise ValueError("github connection_id must be nonempty")
            clone_url = item.get("clone_url")
            if not isinstance(clone_url, str) or not clone_url:
                clone_url = next(
                    (
                        repository.get("url")
                        for repository in configured_catalog.values()
                        if isinstance(repository, dict)
                        and repository.get("forge_id") == item.get("id")
                    ),
                    settings.get("clone_url")
                    if len(configured_repositories) == 1
                    else None,
                )
            if not isinstance(clone_url, str) or not clone_url:
                raise ValueError(
                    f"GitHub repository {owner}/{github_repository_name} requires clone_url"
                )
            provider = GitHubReviewProvider(
                owner,
                github_repository_name,
                token,
                base_url=api_url,
                connection_id=connection_id,
            )
            github_workspace = GitHubWorkspace(
                cache_root,
                clone_url,
                owner,
                github_repository_name,
                connection_id,
                GitCredentials("x-access-token", token),
            )
            github_processor = GitHubReviewProcessor(
                provider,
                github_workspace,
                config_path,
                store,
                registry,
                backends,
                cancellation.event,
                review_execution,
            )
            github_pollers.append(
                GitHubPoller(
                    github_interval, provider, store, github_processor, on_stop=cancellation.stop
                )
            )
        github_poller = (
            github_pollers[0]
            if len(github_pollers) == 1
            else GitHubPollerGroup(github_pollers)
        )

    if "jira" in config:
        assert jira_client is not None
        assert jira_resolver is not None
        git = jira_resolver
        test_command = None
        jira_interval, jql, ready_label = validate_poll_config(config)
        jira_poller = JiraPoller(
            jira_interval,
            lambda: jira_client.ready_issues_async(jql, ready_label),
            lambda issue_key: process_ready_issue(
                issue_key,
                git,
                test_command,
                ready_label,
                registry,
                cancellation,
                jira_client=jira_client,
                config_path=config_path,
                store=store,
                workspace_retention=workspace_retention,
                agent_runner=agent_runner,
            ),
            on_stop=cancellation.stop,
        )

        def process_bug_followup(job: dict) -> bool:
            return run(
                job["issue_key"],
                git,
                test_command,
                registry,
                jira_client=jira_client,
                cancellation=cancellation,
                config_path=config_path,
                store=store,
                workspace_retention=workspace_retention,
                agent_runner=agent_runner,
                followup_finding=job["finding"],
                followup_id=job["id"],
                followup_parent=job,
            )

        bug_followup_worker = BugFollowUpWorker(
            store,
            process_bug_followup,
            connection_id=jira_client.connection_id,
            can_process=workspace_retention.bug_followup_ready,
        )

    bitbucket_poller = None
    if "bitbucket" in config:
        base_url, bitbucket_interval, cache_root = load_bitbucket_config(config["bitbucket"])
        if not cache_root.is_absolute():
            cache_root = config_path.resolve().parent / cache_root
        credentials = BitbucketCredentials.load(environment=os.environ.copy())
        client = BitbucketClient(base_url, credentials)
        backend_runner = ProcessRunner(cancel_event=cancellation.event)
        execution_backend = configured_execution_backend(backend_runner, config)
        backends = available_backends(
            execution_backend,
            command_backends(execution_backend, config.get("cli_backends", {})),
            codex_cli_settings=CodexCliSettings.from_configuration(
                config.get("codex_cli")
            ),
            claude_code_settings=ClaudeCodeSettings.from_configuration(config.get("claude_code")),
        )
        bitbucket_processor = BitbucketReviewProcessor(
            client,
            create_bitbucket_workspace(
                cache_root,
                credentials,
                config,
                cancellation.event,
                connection_id=client.base_url,
            ),
            config_path,
            store,
            registry,
            backends,
            cancellation.event,
            review_execution,
        )
        bitbucket_poller = BitbucketPoller(
            bitbucket_interval,
            client,
            store,
            bitbucket_processor,
            on_stop=cancellation.stop,
            repositories={
                f"{item['project_key']}/{item['slug']}"
                for item in config["bitbucket"].get("repositories", [])
                if isinstance(item, dict)
                and isinstance(item.get("project_key"), str)
                and isinstance(item.get("slug"), str)
            }
            or None,
            process_fix=BitbucketFixProcessor(
                client,
                create_bitbucket_workspace(
                    cache_root,
                    credentials,
                    config,
                    cancellation.event,
                    connection_id=client.base_url,
                ),
                config_path,
                store,
                registry,
                backends,
                cancellation.event,
            ) if review_backend != "kubernetes" else None,
        )
    if all(
        worker is None
        for worker in (jira_poller, linear_poller, bitbucket_poller, github_poller)
    ) and not config.get("repositories"):
        raise ValueError("Configure at least one repository or polling source")
    repository_actions = None
    change_evaluations = None
    if config.get("repositories"):
        action_backend = agent_settings.get("backend", "local")
        remote_action_runner = None
        runtime: RepositoryActionRuntimeBackend
        if action_backend in {"docker", "kubernetes"}:
            from app.repositories.remote_action import RemoteRepositoryActionRunner

            action_configuration = dict(config)
            action_configuration["agent_runner"] = dict(agent_settings)
            if action_backend == "docker":
                from app.repositories.docker_actions import (
                    DockerRepositoryActionRuntime,
                )

                if "control_plane_url" not in action_configuration["agent_runner"]:
                    action_configuration["agent_runner"]["control_plane_url"] = (
                        f"http://host.docker.internal:{server_port}"
                    )
                from app.repositories.action_runtime import (
                    DockerRepositoryActionSettings,
                )

                settings = DockerRepositoryActionSettings.model_validate(
                    {
                        key: value
                        for key, value in action_configuration["agent_runner"].items()
                        if key in {"image", "control_plane_url", "timeout_seconds", "executable"}
                    }
                )
                environment = dict(os.environ)
                runtime = DockerRepositoryActionRuntime(
                    config_path.resolve().parent,
                    settings,
                    environment=environment,
                    shutdown_event=cancellation.event,
                )
            elif action_backend == "kubernetes":
                from app.repositories.kubernetes_actions import (
                    KubernetesRepositoryActionRuntime,
                    KubernetesRepositoryActionSettings,
                )

                settings = KubernetesRepositoryActionSettings.from_configuration(
                    action_configuration
                )
                environment = {
                    name: "cluster-secret-reference"
                    for name in settings.kubernetes.secrets
                }
                runtime = KubernetesRepositoryActionRuntime(
                    settings, shutdown_event=cancellation.event
                )
            else:
                raise ValueError("agent_runner.backend must be 'local', 'docker' or 'kubernetes'")
            remote_action_runner = RemoteRepositoryActionRunner(
                action_configuration,
                store,
                settings,
                runtime,
                environment=environment,
                shutdown_event=cancellation.event,
            )
        repository_actions = RepositoryActions(
            config_path,
            store,
            registry,
            remote_runner=remote_action_runner,
        )
        from app.evaluations.service import ChangeEvaluations
        change_evaluations = ChangeEvaluations(repository_actions)
    repository_catalog = [
        {
            "name": name,
            "display_name": settings.get("display_name", name),
            "base_branch": settings.get("base_branch", ""),
        }
        for name, settings in config.get("repositories", {}).items()
        if isinstance(name, str) and isinstance(settings, dict)
    ]
    from app.agents.conversations import AgentConversations

    conversations = AgentConversations(store, registry, config, config_path.resolve())
    application = create_app(
        jira_poller,
        registry,
        store=store,
        bitbucket_poller=bitbucket_poller,
        linear_poller=linear_poller,
        github_poller=github_poller,
        bug_followup_worker=bug_followup_worker,
        workspace_retention=workspace_retention,
        setup_path=config_path.resolve(),
        repository_actions=repository_actions,
        change_evaluations=change_evaluations,
        repository_catalog=repository_catalog,
        runtime_recovery_worker=runtime_recovery_worker,
        review_recovery_worker=review_recovery_worker,
        conversations=conversations,
        native_tasks=native_tasks,
        task_runtime_backend=agent_settings.get("backend", "local"),
    )

    def validate_drained_configuration():
        # An observer can stop after a recoverable external failure. Retain its
        # original backend/credentials instead of orphaning that durable runtime.
        pending = store.recoverable_task_runtimes() or store.recoverable_review_runtimes()
        if native_tasks is not None:
            pending = pending or any(
                row["status"] == "RUNNING" or row.get("runtime_metadata")
                for row in store.list_native_pending(native_tasks.scope)
            )
        if repository_actions is not None:
            pending = pending or any(
                row["status"] == "RUNNING"
                for row in repository_actions.action_store.list_actions(limit=10000)
            )
        if pending:
            raise RuntimeError("Recover existing runtimes before changing configuration")

    application.state.validate_drained_configuration = validate_drained_configuration
    return application


def _build_server_application(config_path: Path, repository_name: str | None):
    config = load_configuration(config_path)
    store = open_run_store(config, config_path.resolve().parent)
    try:
        application = _compose_server(config_path, repository_name, config, store)
    except BaseException:
        store.close()
        raise
    application.state.close_configuration_resources = store.close
    _configure_activation(application, config_path, repository_name)
    return application


def _configure_activation(application, config_path: Path, repository_name: str | None):
    application.state.configuration_path = config_path.resolve()
    application.state.build_configuration = lambda: _build_server_application(config_path, repository_name)


def run_server(config_path: Path, repository_name: str | None) -> bool:
    application = _build_server_application(config_path, repository_name)
    try:
        return _serve_application(application, _server_port(load_configuration(config_path)))
    finally:
        application.state.close_configuration_resources()


def run_setup(config_path: Path) -> bool:
    """Keep administration available before product workers are configured."""
    from app.web.server import create_app

    application = create_app(setup_path=config_path.resolve(), setup_mode=True)
    _configure_activation(application, config_path, None)
    return _serve_application(application, _server_port())


def _serve_application(application, port: int) -> bool:
    import uvicorn

    from app.web.activation import ConfigurationApplication

    host = ConfigurationApplication(application)
    server = uvicorn.Server(uvicorn.Config(host.application, host=_server_host(), port=port, workers=1))
    try:
        server.run()
    except KeyboardInterrupt:
        pass
    return False


def run_application(config_path: Path, repository_name: str | None = None, *, setup_only: bool = False) -> None:
    from app.product_configuration import (
        ProductConfiguration,
        initialize_product_configuration,
    )

    managed = initialize_product_configuration(config_path)
    configured = config_path.is_file()
    if managed:
        product = ProductConfiguration(config_path)
        try:
            configured = product.describe()["active_configured"]
        finally:
            product.close()
    else:
        load_env(config_path.resolve().parent / ".env")
    if setup_only or not configured:
        run_setup(config_path)
    else:
        run_server(config_path, repository_name)


def _server_port(config: dict[str, Any] | None = None) -> int:
    server = config.get("server", {}) if config is not None else {}
    if not isinstance(server, dict):
        raise TypeError("server must be an object")
    configured_port = server.get("port", 8000)
    if (
        isinstance(configured_port, bool)
        or not isinstance(configured_port, int)
        or not 1 <= configured_port <= 65535
    ):
        raise ValueError("server.port must be an integer from 1 to 65535")

    environment_port = os.environ.get("ORCHESTRATOR_PORT")
    if environment_port is None:
        return configured_port
    try:
        port = int(environment_port)
    except ValueError as error:
        raise ValueError(
            "ORCHESTRATOR_PORT must be an integer from 1 to 65535"
        ) from error
    if not 1 <= port <= 65535:
        raise ValueError("ORCHESTRATOR_PORT must be an integer from 1 to 65535")
    return port


def _server_host() -> str:
    host = os.environ.get("ORCHESTRATOR_HOST", "127.0.0.1").strip()
    if not host:
        raise ValueError("ORCHESTRATOR_HOST must be nonempty")
    return host


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("issue_key", nargs="?", default="run", help="Task identifier or 'run' for polling")
    parser.add_argument(
        "--source",
        choices=("jira", "linear"),
        default="jira",
        help="Work source for a manual task (default: jira)",
    )
    parser.add_argument("--repository", help="Configured repository name")
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("config.json"),
        help="Installation identity for data/; configuration file in legacy mode",
    )
    args = parser.parse_args()
    try:
        from app.product_configuration import initialize_product_configuration

        if args.issue_key in {"run", "setup"}:
            run_application(args.config, args.repository, setup_only=args.issue_key == "setup")
            return 0
        managed = initialize_product_configuration(args.config)
        if not managed:
            load_env(args.config.resolve().parent / ".env")
        config = load_configuration(args.config)
        jira_resolver = (
            load_jira_repository_resolver(config) if args.source == "jira" else None
        )
        store = open_run_store(config, args.config.resolve().parent)
        if args.source == "linear":
            from app.integrations.trackers.linear.composition import run_linear_issue

            success = run_linear_issue(
                args.issue_key,
                config,
                args.config.resolve().parent,
                repository_name=args.repository,
                store=store,
                config_path=args.config,
                agent_runner=create_agent_runner(config, args.config, input_store=store,
                                                 control_plane_url=f"http://host.docker.internal:{_server_port(config)}"),
            )
            return 0 if success else 1
        assert jira_resolver is not None
        jira_client = JiraClient.from_environment()
        success = run(
            args.issue_key,
            jira_resolver,
            config_path=args.config,
            store=store,
            jira_client=jira_client,
            repository_name=args.repository,
            agent_runner=create_agent_runner(config, args.config, input_store=store,
                                             control_plane_url=f"http://host.docker.internal:{_server_port(config)}"),
        )
    except (
        ValueError,
        TypeError,
        KeyError,
        OSError,
        RuntimeError,
        subprocess.CalledProcessError,
    ) as error:
        print(f"Error: {redact_output(str(error))}", file=sys.stderr)
        return 1
    return 0 if success else 1


if __name__ == "__main__":
    sys.exit(main())
