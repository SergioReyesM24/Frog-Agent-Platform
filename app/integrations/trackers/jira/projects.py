"""Jira project selection and generation of the default issue search."""

import httpx

from app.integrations.trackers.jira.repository_routing import validate_jira_project_key


def project_jql(projects) -> str:
    keys = sorted({validate_jira_project_key(key) for key in projects})
    if not keys:
        raise ValueError("Select at least one Jira project")
    return "project in (" + ", ".join(keys) + ")"


def discover_projects(base_url: str, token: str) -> list[dict[str, str]]:
    # Data Center's project resource returns the projects visible to this user.
    response = httpx.get(
        f"{base_url.rstrip('/')}/rest/api/2/project",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        timeout=12,
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, list):
        raise TypeError("Jira did not return a project list")
    projects = []
    for item in payload:
        key = validate_jira_project_key(
            item.get("key") if isinstance(item, dict) else None
        )
        name = item.get("name")
        if not isinstance(name, str):
            raise TypeError("Jira returned an invalid project name")
        projects.append({"id": key, "name": name})
    return projects
