"""Resolve Jira components to Bitbucket repositories and ticket branches."""

import re
from pathlib import Path

from app.configuration import load_configuration
from app.integrations.forges.bitbucket.client import (
    BitbucketClient,
    BitbucketCredentials,
)
from app.repositories.catalog import (
    Repository,
    RepositoryCatalog,
    default_python_test_command,
)
from app.repositories.git.auth import GitCredentials
from app.repositories.git.workspace import GitWorkspace


class JiraRepositoryResolver:
    def __init__(
        self,
        config: dict,
        bitbucket: BitbucketClient,
        credentials: BitbucketCredentials,
    ):
        workspace_root = config.get("workspace_root")
        if not isinstance(workspace_root, str) or not workspace_root.strip():
            raise ValueError("workspace_root must be a nonempty path")
        self.workspace_root = Path(workspace_root).expanduser()
        jira_settings = config.get("jira", {})
        if not isinstance(jira_settings, dict):
            raise TypeError("jira must be an object")
        base_branch = jira_settings.get("base_branch", "develop")
        if not isinstance(base_branch, str):
            raise TypeError("jira.base_branch must be a string")
        if not base_branch.strip() or base_branch.startswith("-"):
            raise ValueError("jira.base_branch must be a branch name")
        self.base_branch = base_branch
        self.bitbucket = bitbucket
        self.credentials = credentials
        test_command = config.get("test_command", default_python_test_command())
        if (
            not isinstance(test_command, list)
            or not test_command
            or any(
                not isinstance(argument, str) or not argument.strip()
                for argument in test_command
            )
        ):
            raise ValueError("test_command must be a nonempty list of arguments")
        self.test_command = test_command

    def for_issue(self, issue_key: str, components: tuple[str, ...]) -> Repository:
        if not isinstance(issue_key, str) or not re.fullmatch(
            r"[A-Za-z][A-Za-z0-9_]*-[0-9]+", issue_key
        ):
            raise ValueError(f"Invalid Jira issue key: {issue_key!r}")
        if len(components) != 1:
            raise ValueError(
                f"Jira issue {issue_key} must have exactly one component containing the Bitbucket repository slug"
            )

        project_key = issue_key.rsplit("-", 1)[0]
        repository_slug = components[0].strip()
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", repository_slug):
            raise ValueError(
                f"Jira component {components[0]!r} must be a lowercase Bitbucket repository slug"
            )

        remote = self.bitbucket.repository(project_key, repository_slug)
        issue_branch = re.compile(
            rf"(?<![A-Za-z0-9]){re.escape(issue_key)}(?![0-9])", re.IGNORECASE
        )
        matching_branches = sorted(
            {
                branch
                for branch in self.bitbucket.branches_for_issue(
                    project_key, repository_slug, issue_key
                )
                if issue_branch.search(branch)
            }
        )
        if len(matching_branches) > 1:
            raise ValueError(
                f"Multiple Bitbucket branches match Jira issue {issue_key}: {', '.join(matching_branches)}"
            )
        branch_name = (
            matching_branches[0] if matching_branches else f"feature/{issue_key}"
        )
        repo_path = self.workspace_root / "repositories" / project_key / remote.slug
        worktree_root = self.workspace_root / "worktrees" / project_key / remote.slug
        git = GitWorkspace(
            repo_path,
            self.base_branch,
            worktree_root,
            remote.clone_url,
            GitCredentials(self.credentials.username, self.credentials.token),
        )
        return Repository(
            remote.slug,
            git,
            list(self.test_command),
            branch_name,
            branch_is_explicit=bool(matching_branches),
        )


class ConfiguredJiraRepositoryResolver:
    """Bind Jira projects/components to explicitly configured repositories.

    Explicit bindings allow any Git host; the convention-based Bitbucket
    resolver above remains available for existing deployments.
    """

    def __init__(self, source: Path | str | dict):
        config = (
            load_configuration(source) if isinstance(source, (Path, str)) else source
        )
        self.catalog = RepositoryCatalog(config)
        projects = config.get("jira_projects")
        if not isinstance(projects, dict):
            raise TypeError("jira_projects must be a mapping")
        self._projects: dict[str, str | dict[str, str]] = {}
        for project, mapping in projects.items():
            if not isinstance(project, str) or not re.fullmatch(
                r"[A-Za-z][A-Za-z0-9_]*", project
            ):
                raise ValueError(f"Invalid Jira project: {project!r}")
            if not isinstance(mapping, dict):
                raise TypeError(
                    f"jira_projects.{project} must define a repository mapping"
                )
            repository_name = mapping.get("repository")
            component_repositories = mapping.get("component_repositories")
            if repository_name is not None and component_repositories is not None:
                raise ValueError(
                    f"jira_projects.{project} cannot define both repository and component_repositories"
                )
            if repository_name is not None:
                if not isinstance(repository_name, str) or not repository_name.strip():
                    raise ValueError(
                        f"jira_projects.{project}.repository must be a repository name"
                    )
                if repository_name not in self.catalog:
                    raise ValueError(
                        f"Jira project {project} refers to unknown repository: {repository_name}"
                    )
                self._projects[project] = repository_name
                continue

            if (
                not isinstance(component_repositories, dict)
                or not component_repositories
            ):
                raise ValueError(
                    f"jira_projects.{project}.component_repositories must be a nonempty mapping"
                )
            resolved_components: dict[str, str] = {}
            for component, repository_name in component_repositories.items():
                if not isinstance(component, str) or not component.strip():
                    raise ValueError(
                        f"jira_projects.{project}.component_repositories keys must be component names"
                    )
                if not isinstance(repository_name, str) or not repository_name.strip():
                    raise ValueError(
                        f"jira_projects.{project}.component_repositories.{component} must be a repository name"
                    )
                if repository_name not in self.catalog:
                    raise ValueError(
                        f"Jira project {project} maps component {component} to unknown repository: {repository_name}"
                    )
                resolved_components[component] = repository_name
            self._projects[project] = resolved_components

    def for_issue(self, issue_key: str, components: tuple[str, ...] = ()) -> Repository:
        if not isinstance(issue_key, str) or not re.fullmatch(
            r"[A-Za-z][A-Za-z0-9_]*-[0-9]+", issue_key
        ):
            raise ValueError(f"Invalid Jira issue key: {issue_key!r}")
        project = issue_key.rsplit("-", 1)[0]
        if project not in self._projects:
            raise ValueError(f"No repository configured for Jira project: {project}")
        route = self._projects[project]
        if isinstance(route, str):
            repository_name = route
        else:
            if len(components) != 1:
                raise ValueError(
                    f"Jira issue {issue_key} must have exactly one component to select its repository"
                )
            component = components[0]
            mapped_repository = route.get(component)
            if mapped_repository is None:
                raise ValueError(
                    f"No repository configured for Jira component {component!r} in project {project}"
                )
            repository_name = mapped_repository
        return self.catalog.repository(repository_name)
