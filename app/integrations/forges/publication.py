"""Resolve configured forge connections without exposing them to task policy."""

import os
from urllib.parse import urlsplit

from app.reviews.publication import ensure_execution_pull_request, plan_pull_request


def publish_configured_pull_request(configuration, store, execution_id):
    row = store.get_task_execution(execution_id)
    if row is None:
        return
    if plan_pull_request(row) is None:
        return
    spec = row["spec"]
    repositories = configuration.get("repositories", {})
    repository = repositories.get(spec["repository"], {})
    settings = repository.get("pull_request")
    remote = spec.get("repository_url") or ""
    parts = urlsplit(remote).path.removesuffix(".git").strip("/").split("/")
    if settings is None:
        github = configuration.get("github")
        # Parse api_url before repository fallback to preserve malformed-URL errors.
        _api_host = (
            urlsplit(github.get("api_url", "https://api.github.com")).hostname
            if github
            else None
        )
        if github:
            configured = github.get("repositories")
            if not isinstance(configured, list) or not configured:
                configured = [
                    {
                        "owner": github.get("owner"),
                        "name": github.get("repository"),
                        "clone_url": github.get("clone_url"),
                    }
                ]
            selected = next(
                (
                    item
                    for item in configured
                    if isinstance(item, dict)
                    and parts[-2:] == [item.get("owner"), item.get("name")]
                    and urlsplit(remote).hostname
                    == urlsplit(item.get("clone_url", remote)).hostname
                ),
                None,
            )
        else:
            selected = None
        if selected is not None:
            owner, name = selected["owner"], selected["name"]
            settings = {
                **github,
                **selected,
                "repository": name,
                "connection_id": selected.get(
                    "connection_id",
                    github.get("connection_id")
                    or f"{github.get('api_url', 'https://api.github.com').rstrip('/')}/{owner}/{name}",
                ),
                "provider": "github",
            }
        else:
            bitbucket = configuration.get("bitbucket")
            if not bitbucket or len(parts) < 2 or urlsplit(remote).hostname != urlsplit(bitbucket.get("base_url", "")).hostname:
                return
            settings = {**bitbucket, "provider": "bitbucket", "project": parts[-2], "repository": parts[-1]}
    if not isinstance(settings, dict):
        raise ValueError("repositories.<name>.pull_request must be an object")
    provider = settings.get("provider")
    if provider == "github":
        from app.integrations.forges.github.review import GitHubReviewProvider

        owner, name = settings["owner"], settings["repository"]
        token = os.environ[settings.get("token_env", "GITHUB_TOKEN")]
        with GitHubReviewProvider(owner, name, token,
                                  base_url=settings.get("api_url", "https://api.github.com"),
                                  connection_id=settings.get("connection_id")) as publisher:
            ensure_execution_pull_request(store, execution_id, publisher, f"{owner}/{name}")
    elif provider == "bitbucket":
        from app.integrations.forges.bitbucket.client import (
            BitbucketClient,
            BitbucketCredentials,
        )

        publisher = BitbucketClient(settings["base_url"], BitbucketCredentials.load())
        ensure_execution_pull_request(store, execution_id, publisher, f"{settings['project']}/{settings['repository']}")
    else:
        raise ValueError("Pull request publication requires github or bitbucket")
