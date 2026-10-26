"""Resolve Jira project/component bindings through the shared repository catalog."""

import re
from pathlib import Path

from app.configuration import load_configuration
from app.repositories.catalog import (
    Repository,
    RepositoryCatalog,
)


def validate_jira_project_key(project: object) -> str:
    if not isinstance(project, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", project):
        raise ValueError("La clave del proyecto Jira debe empezar por una letra y contener letras, números o guion bajo")
    return project


class JiraRepositoryResolver:
    """Bind Jira projects/components to explicitly configured repositories.

    Explicit bindings resolve to the shared repository catalog and work with any Git remote.
    """

    def __init__(self, source: Path | str | dict):
        config = (
            load_configuration(source) if isinstance(source, (Path, str)) else source
        )
        if not isinstance(config, dict):
            raise TypeError("Configuration must be a JSON object")
        projects = config.get("jira_projects")
        if not isinstance(projects, dict):
            raise TypeError(
                "jira_projects must be configured as a mapping before processing Jira issues"
            )
        self.catalog = RepositoryCatalog(config)
        self._projects: dict[str, str | dict[str, str]] = {}
        for project, mapping in projects.items():
            validate_jira_project_key(project)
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
            raise ValueError(
                f"No repository configured for Jira project: {project}. "
                "Configure jira_projects before processing this issue."
            )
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
