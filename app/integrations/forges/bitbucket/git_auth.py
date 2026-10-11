"""Bitbucket adapter for the provider-neutral Git askpass helper."""

from collections.abc import Iterator
from contextlib import contextmanager

from app.integrations.forges.bitbucket.client import BitbucketCredentials
from app.repositories.git.auth import GitCredentials
from app.repositories.git.auth import git_auth_environment as _git_auth_environment


@contextmanager
def git_auth_environment(credentials: BitbucketCredentials) -> Iterator[dict[str, str]]:
    """Keep the existing token-shaped Bitbucket credential API at this boundary."""
    with _git_auth_environment(
        GitCredentials(credentials.username, credentials.token)
    ) as environment:
        yield environment
