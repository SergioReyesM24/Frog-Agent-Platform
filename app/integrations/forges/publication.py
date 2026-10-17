"""Resolve configured forge connections without exposing them to task policy."""

import os
from urllib.parse import urlsplit

from app.reviews.publication import ensure_execution_pull_request, plan_pull_request


def publish_configured_pull_request(configuration, store, execution_id):
    row = store.get_task_execution(execution_id)
    if row is None or row.get("pull_request") or row["publication_status"] != "PUSHED":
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
        api_host = urlsplit(github.get("api_url", "https://api.github.com")).hostname if github else None
        clone_host = urlsplit(github["clone_url"]).hostname if github and github.get("clone_url") else "github.com" if api_host == "api.github.com" else api_host
        if github and urlsplit(remote).hostname == clone_host and parts[-2:] == [github.get("owner"), github.get("repository")]:
            settings = {**github, "provider": "github"}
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
        from app.integrations.forges.bitbucket.client import BitbucketClient, BitbucketCredentials

        publisher = BitbucketClient(settings["base_url"], BitbucketCredentials.load())
        ensure_execution_pull_request(store, execution_id, publisher, f"{settings['project']}/{settings['repository']}")
    else:
        raise ValueError("Pull request publication requires github or bitbucket")
