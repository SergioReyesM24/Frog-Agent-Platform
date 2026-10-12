"""Run configured work sources and publish successful changes."""

import argparse
import logging
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from app.agents.backend import available_backends
from app.agents.configuration import command_backends, create_resume_configuration
from app.configuration import load_configuration
from app.integrations.forges.bitbucket.client import (
    BitbucketClient,
    BitbucketCredentials,
    load_bitbucket_config,
)
from app.integrations.forges.bitbucket.composition import create_bitbucket_workspace
from app.integrations.forges.bitbucket.fix import BitbucketFixProcessor
from app.integrations.forges.bitbucket.poller import BitbucketPoller
from app.integrations.forges.bitbucket.review import BitbucketReviewProcessor
from app.integrations.trackers.jira.client import JiraClient, validate_poll_config
from app.integrations.trackers.jira.followup_worker import BugFollowUpWorker
from app.integrations.trackers.jira.orchestrator import (
    _ServerCancellation,
    process_ready_issue,
    run,
)
from app.integrations.trackers.jira.repository_routing import (
    ConfiguredJiraRepositoryResolver,
    JiraRepositoryResolver,
)
from app.integrations.trackers.jira.retention import (
    JiraWorkspaceRetention as WorkspaceRetention,
)
from app.repositories.catalog import RepositoryCatalog, default_python_test_command
from app.repositories.git.workspace import GitWorkspace
from app.repositories.retention import WorkspaceRetentionPolicy
from app.run_registry import RunRegistry
from app.runtime.process_runner import ProcessRunner
from app.runtime.redaction import redact_output
from app.storage.persistence import open_run_store


def load_env(env_file: Path | None = None) -> None:
    if env_file is None:
        env_file = Path(__file__).resolve().parent.parent / ".env"
    if env_file.is_file():
        for raw_line in env_file.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[7:].lstrip()
            name, separator, value = line.partition("=")
            name = name.strip()
            if (
                separator
                and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name)
                and not os.environ.get(name)
            ):
                os.environ[name] = value.strip().strip("'\"")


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
) -> JiraRepositoryResolver | ConfiguredJiraRepositoryResolver:
    if "jira_projects" in config:
        return ConfiguredJiraRepositoryResolver(config)
    settings = config.get("bitbucket")
    if settings is None:
        raise ValueError(
            "Configure bitbucket.base_url or BITBUCKET_URL to resolve Jira components"
        )
    base_url, _, _ = load_bitbucket_config(settings)
    credentials = BitbucketCredentials.load(environment=os.environ.copy())
    return JiraRepositoryResolver(
        config,
        BitbucketClient(base_url, credentials),
        credentials,
    )


def run_server(config_path: Path, repository_name: str | None) -> None:
    import uvicorn

    from app.integrations.trackers.jira.poller import JiraPoller
    from app.web.composition import create_composed_app as create_app

    config = load_configuration(config_path)
    server_port = _server_port(config)
    store = open_run_store(config, config_path.resolve().parent)
    jira_client = JiraClient.from_environment() if "jira" in config else None
    resume_backends, resume_environment = create_resume_configuration(os.environ.copy())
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
    cancellation = _ServerCancellation()
    jira_poller = None
    bug_followup_worker = None
    if "jira" in config:
        assert jira_client is not None
        git: GitWorkspace | ConfiguredJiraRepositoryResolver | JiraRepositoryResolver
        if repository_name is None:
            git, test_command = load_jira_repository_resolver(config), None
        else:
            git, test_command = load_config(config_path, repository_name)
        interval, jql, ready_label = validate_poll_config(config)
        jira_agent_settings = config.get("agents", {})
        implementer = (
            jira_agent_settings.get("implementer", {"backend": "codex_cli"})
            if isinstance(jira_agent_settings, dict)
            else {}
        )
        backend = implementer.get("backend") if isinstance(implementer, dict) else None
        executable = (
            {"codex_cli": "codex", "claude_code": "claude"}.get(backend)
            if isinstance(backend, str)
            else None
        )
        if executable is not None and not shutil.which(executable):
            raise RuntimeError(f"{executable.capitalize()} CLI not found in PATH")
        jira_poller = JiraPoller(
            interval,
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
        base_url, interval, cache_root = load_bitbucket_config(config["bitbucket"])
        if not cache_root.is_absolute():
            cache_root = config_path.resolve().parent / cache_root
        credentials = BitbucketCredentials.load(environment=os.environ.copy())
        client = BitbucketClient(base_url, credentials)
        # This composition supports one Bitbucket connection; legacy jobs are unambiguous.
        store.adopt_legacy_connection("bitbucket_pr", client.base_url)
        store.adopt_legacy_fix_connection("bitbucket_pr", client.base_url)
        backend_runner = ProcessRunner(cancel_event=cancellation.event)
        backends = available_backends(
            backend_runner,
            command_backends(backend_runner, config.get("cli_backends", {})),
        )
        processor = BitbucketReviewProcessor(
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
        )
        bitbucket_poller = BitbucketPoller(
            interval,
            client,
            store,
            processor,
            on_stop=cancellation.stop,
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
            ),
        )
    if jira_poller is None and bitbucket_poller is None:
        raise ValueError("Configure at least one polling source: jira or bitbucket")
    uvicorn.run(
        create_app(
            jira_poller,
            registry,
            store=store,
            bitbucket_poller=bitbucket_poller,
            bug_followup_worker=bug_followup_worker,
            workspace_retention=workspace_retention,
        ),
        host=_server_host(),
        port=server_port,
        workers=1,
    )


def run_setup(config_path: Path) -> None:
    """Start the local setup UI without requiring a completed configuration."""
    import uvicorn

    from app.web.server import create_app

    uvicorn.run(
        create_app(setup_path=config_path.resolve(), setup_mode=True),
        host="127.0.0.1",
        port=_server_port(),
        workers=1,
    )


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
    parser.add_argument(
        "issue_key", help="Task identifier, 'hello', or 'run' for polling"
    )
    parser.add_argument(
        "--source",
        choices=("jira", "linear"),
        default="jira",
        help="Work source for a manual task (default: jira)",
    )
    parser.add_argument("--repository", help="Repository name from config.json")
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("config.json"),
        help="JSON configuration file",
    )
    args = parser.parse_args()
    try:
        if args.issue_key == "hello":
            print("Hola mundo")
            return 0
        load_env(args.config.resolve().parent / ".env")
        if args.issue_key == "setup":
            run_setup(args.config)
            return 0
        if args.issue_key == "run":
            if args.source != "jira":
                raise ValueError(
                    "Linear supports manual tasks; polling is not configured"
                )
            run_server(args.config, args.repository)
            return 0
        config = load_configuration(args.config)
        store = open_run_store(config, args.config.resolve().parent)
        if args.source == "linear":
            from app.integrations.trackers.linear.composition import run_linear_issue

            success = run_linear_issue(
                args.issue_key,
                config,
                args.config.resolve().parent,
                repository_name=args.repository,
                store=store,
            )
            return 0 if success else 1
        jira_client = JiraClient.from_environment()
        if args.repository is None:
            success = run(
                args.issue_key,
                load_jira_repository_resolver(config),
                config_path=args.config,
                store=store,
                jira_client=jira_client,
            )
        else:
            success = run(
                args.issue_key,
                *load_config(args.config, args.repository),
                config_path=args.config,
                store=store,
                jira_client=jira_client,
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
