"""Bitbucket Server repository listing and neutral value translation."""

from urllib.parse import urlsplit

import httpx

from app.integrations.forges.repository_discovery import RemoteRepository


class BitbucketRepositoryDiscovery:
    def __init__(self, base_url: str, username: str, token: str) -> None:
        self._base_url = base_url
        self._username = username
        self._token = token

    def discover(self) -> list[RemoteRepository]:
        repositories: list[RemoteRepository] = []
        start = 0
        with httpx.Client(timeout=20, auth=(self._username, self._token)) as client:
            for _ in range(100):
                response = client.get(
                    f"{self._base_url.rstrip('/')}/rest/api/1.0/repos",
                    params={"limit": 100, "start": start},
                    headers={"Accept": "application/json"},
                )
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, dict) or not isinstance(payload.get("values"), list):
                    raise ValueError("Bitbucket devolvió una página de repositorios no válida.")
                for item in payload["values"]:
                    if not isinstance(item, dict):
                        continue
                    project = item.get("project")
                    project_key = project.get("key") if isinstance(project, dict) else None
                    slug, name = item.get("slug"), item.get("name")
                    clone_url = _clone_url(item)
                    if not isinstance(project_key, str) or not project_key:
                        continue
                    if not isinstance(slug, str) or not slug:
                        continue
                    if not isinstance(name, str) or not name:
                        continue
                    if not isinstance(clone_url, str) or not clone_url:
                        continue
                    default_branch = item.get("defaultBranch")
                    branch = default_branch.get("displayId") if isinstance(default_branch, dict) else None
                    if not isinstance(branch, str) or not branch:
                        branch = default_branch.get("id") if isinstance(default_branch, dict) else None
                    if isinstance(branch, str) and branch.startswith("refs/heads/"):
                        branch = branch[len("refs/heads/"):]
                    if not isinstance(branch, str) or not branch:
                        branch = "main"
                    repositories.append(
                        RemoteRepository(
                            provider="bitbucket",
                            external_id=str(item.get("id") or f"{project_key}/{slug}"),
                            owner=project_key,
                            name=slug,
                            display_name=name,
                            clone_url=clone_url,
                            default_branch=branch,
                            visibility="public" if item.get("public") else "private",
                        )
                    )
                if payload.get("isLastPage", True):
                    break
                next_start = payload.get("nextPageStart")
                if not isinstance(next_start, int) or next_start <= start:
                    raise ValueError("La paginación de Bitbucket no avanzó correctamente.")
                start = next_start
        return repositories


def _clone_url(repository: dict) -> str | None:
    links = repository.get("links")
    clones = links.get("clone") if isinstance(links, dict) else None
    if not isinstance(clones, list):
        return None
    for clone in clones:
        href = clone.get("href") if isinstance(clone, dict) else None
        if isinstance(href, str) and href.startswith("https://"):
            parsed = urlsplit(href)
            if parsed.username or parsed.password:
                hostname = parsed.hostname or ""
                if parsed.port:
                    hostname = f"{hostname}:{parsed.port}"
                return parsed._replace(netloc=hostname).geturl()
            return href
    return None
