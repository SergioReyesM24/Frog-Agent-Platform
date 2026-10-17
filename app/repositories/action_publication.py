"""Resolve configured forge destinations and publish correction pull requests."""

import os
import re
from urllib.parse import quote, urlsplit

import httpx

from app.integrations.forges.bitbucket.client import BitbucketCredentials
from app.repositories.git.auth import configured_git_credentials
from app.runtime.redaction import redactions


def repository_coordinates(remote: str) -> tuple[str, str, str]:
    """Extract host and repository identity from HTTPS and SSH clone URLs."""
    if "://" not in remote:
        match = re.fullmatch(r"[^@]+@([^:]+):(.+)", remote)
        if not match:
            raise ValueError("No se reconoce el destino Git para crear una PR")
        host, path = match.groups()
    else:
        parsed = urlsplit(remote)
        host, path = parsed.hostname or "", parsed.path
    parts = path.removesuffix(".git").strip("/").split("/")
    if len(parts) < 2:
        raise ValueError("El remoto no identifica un propietario y repositorio")
    return host, parts[-2], parts[-1]


class CorrectionPublisher:
    """Keep provider paths, authentication and idempotency out of action execution."""

    def __init__(self, configuration: dict, repository: str, *, transport=None):
        settings = configuration["repositories"][repository]
        host, owner, slug = repository_coordinates(
            settings.get("remote_url", settings.get("url", ""))
        )
        target = settings.get("pull_request", {})
        if not isinstance(target, dict):
            raise ValueError("pull_request debe ser un objeto")
        github = configuration.get("github", {})
        bitbucket = configuration.get("bitbucket", {})
        github_host = urlsplit(github.get("clone_url", "")).hostname
        bitbucket_host = urlsplit(bitbucket.get("base_url", "")).hostname
        self.provider = target.get("provider") or (
            "github"
            if host == "github.com" or host == github_host
            else "bitbucket"
            if host == bitbucket_host
            else None
        )
        if self.provider not in {"github", "bitbucket"}:
            raise ValueError(
                "Configura repositories.<nombre>.pull_request para este servidor Git"
            )
        self.owner = target.get("owner", owner)
        self.repository = target.get("repository", slug)
        self.api_url = target.get("api_url") or (
            github.get("api_url", "https://api.github.com")
            if self.provider == "github"
            else bitbucket.get("base_url")
        )
        parsed = urlsplit(self.api_url or "")
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                "La URL de la API de PR debe ser HTTP(S), sin credenciales"
            )
        self.transport = transport
        git_credentials = configured_git_credentials(
            settings.get("credentials"), os.environ
        )
        if self.provider == "github":
            token = os.environ.get(
                target.get("token_env", github.get("token_env", "GITHUB_TOKEN"))
            )
            if not token and git_credentials and "token_env" not in target:
                token = git_credentials.password
            if not token:
                raise ValueError("Faltan las credenciales de GitHub para crear PRs")
            redactions.register_secret(token, purpose="Repository correction PR")
            self.headers = {
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
            }
            self.auth = None
        else:
            credentials = (
                BitbucketCredentials(git_credentials.username, git_credentials.password)
                if git_credentials
                else BitbucketCredentials.load()
            )
            redactions.register_secret(
                credentials.token, purpose="Repository correction PR"
            )
            self.auth = (credentials.username, credentials.token)
            self.headers = {"Accept": "application/json"}

    def publish(self, branch: str, base: str, title: str, description: str) -> str:
        owner, repository = quote(self.owner, safe=""), quote(self.repository, safe="")
        if self.provider == "github":
            path = f"/repos/{owner}/{repository}/pulls"
            params = {"state": "open", "head": f"{self.owner}:{branch}", "base": base}
            payload = {
                "title": title,
                "body": description,
                "head": branch,
                "base": base,
                "draft": True,
            }
        else:
            path = f"/rest/api/1.0/projects/{owner}/repos/{repository}/pull-requests"
            params = {
                "state": "OPEN",
                "at": f"refs/heads/{branch}",
                "direction": "OUTGOING",
            }
            ref = {"slug": self.repository, "project": {"key": self.owner}}
            payload = {
                "title": title,
                "description": description,
                "fromRef": {"id": f"refs/heads/{branch}", "repository": ref},
                "toRef": {"id": f"refs/heads/{base}", "repository": ref},
            }
        with httpx.Client(
            base_url=self.api_url.rstrip("/") + "/",
            headers=self.headers,
            auth=self.auth,
            transport=self.transport,
            timeout=30,
        ) as client:
            existing = client.get(path.lstrip("/"), params=params)
            existing.raise_for_status()
            values = (
                existing.json()
                if self.provider == "github"
                else existing.json().get("values", [])
            )
            if values:
                return self._url(values[0])
            response = client.post(path.lstrip("/"), json=payload)
            response.raise_for_status()
            return self._url(response.json())

    def _url(self, payload: dict) -> str:
        url = (
            payload.get("html_url")
            if self.provider == "github"
            else payload["links"]["self"][0]["href"]
        )
        parsed = urlsplit(url or "")
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or parsed.username
            or parsed.password
        ):
            raise ValueError("La API devolvió una URL de PR inválida")
        return url
