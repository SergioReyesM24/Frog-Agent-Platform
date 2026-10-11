"""Select repository policies for the Bitbucket application composition."""

from pathlib import Path
from threading import Event

from app.integrations.forges.bitbucket.client import (
    BitbucketCredentials,
    PullRequestContext,
)
from app.integrations.forges.bitbucket.workspace import (
    BitbucketWorkspace,
    jira_fix_commit_policy,
)


def neutral_fix_commit_policy(context: PullRequestContext, comment_id: int) -> str:
    return f"fix: apply PR #{context.ref.pull_request_id} finding {comment_id}"


def create_bitbucket_workspace(
    cache_root: Path,
    credentials: BitbucketCredentials,
    config: dict,
    cancellation: Event | None = None,
    *,
    connection_id: str,
) -> BitbucketWorkspace:
    settings = config.get("pr_fix", {})
    if not isinstance(settings, dict):
        raise TypeError("pr_fix must be an object")
    policy_name = settings.get("commit_policy", "jira")
    policies = {"jira": jira_fix_commit_policy, "neutral": neutral_fix_commit_policy}
    if not isinstance(policy_name, str) or policy_name not in policies:
        raise ValueError("pr_fix.commit_policy must be jira or neutral")
    return BitbucketWorkspace(
        cache_root,
        credentials,
        connection_id=connection_id,
        fix_commit_policy=policies[policy_name],
        cancel_event=cancellation,
    )
