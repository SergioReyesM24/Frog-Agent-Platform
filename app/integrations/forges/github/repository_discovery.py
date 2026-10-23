"""GitHub repository listing and translation into the shared discovery value."""

import httpx

from app.integrations.forges.repository_discovery import RemoteRepository


class GitHubRepositoryDiscovery:
    def __init__(self, api_url: str, token: str) -> None:
        self._api_url = api_url
        self._token = token

    def discover(self) -> list[RemoteRepository]:
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        repositories: list[RemoteRepository] = []
        with httpx.Client(timeout=20) as client:
            for page in range(1, 101):
                response = client.get(
                    f"{self._api_url.rstrip('/')}/user/repos",
                    headers=headers,
                    params={
                        "visibility": "all",
                        "affiliation": "owner,collaborator,organization_member",
                        "per_page": 100,
                        "page": page,
                    },
                )
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, list):
                    raise ValueError("GitHub devolvió una lista de repositorios no válida.")
                for item in payload:
                    if not isinstance(item, dict):
                        continue
                    owner = item.get("owner")
                    owner_name = owner.get("login") if isinstance(owner, dict) else None
                    name, clone_url = item.get("name"), item.get("clone_url")
                    if not isinstance(owner_name, str) or not owner_name:
                        continue
                    if not isinstance(name, str) or not name:
                        continue
                    if not isinstance(clone_url, str) or not clone_url:
                        continue
                    full_name = f"{owner_name}/{name}"
                    default_branch = item.get("default_branch")
                    if not isinstance(default_branch, str) or not default_branch:
                        default_branch = "main"
                    repositories.append(
                        RemoteRepository(
                            provider="github",
                            external_id=str(item.get("node_id") or full_name),
                            owner=owner_name,
                            name=name,
                            display_name=full_name,
                            clone_url=clone_url,
                            default_branch=default_branch,
                            visibility="private" if item.get("private") else "public",
                        )
                    )
                if len(payload) < 100:
                    break
        return repositories
