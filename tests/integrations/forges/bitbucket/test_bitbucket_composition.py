import pytest

from app.integrations.forges.bitbucket.client import (
    BitbucketCredentials,
    PullRequestContext,
    PullRequestRef,
)
from app.integrations.forges.bitbucket.composition import create_bitbucket_workspace
from app.integrations.forges.bitbucket.workspace import BitbucketWorkspaceError


def context(branch):
    return PullRequestContext(
        PullRequestRef("ABC", "repo", 12, "https://bitbucket.invalid/pr/12"),
        {"fromRef": {"displayId": branch}},
        [],
        [],
        [],
    )


def test_default_policy_preserves_jira_requirement(tmp_path):
    workspace = create_bitbucket_workspace(
        tmp_path,
        BitbucketCredentials("user", "token"),
        {},
        connection_id="https://bitbucket.invalid",
    )
    assert (
        workspace.fix_commit_policy(context("feature/ABC-42"), 9)
        == "ABC-42: fix: apply PR #12 finding 9"
    )
    with pytest.raises(BitbucketWorkspaceError, match="clave Jira"):
        workspace.fix_commit_policy(context("feature/free-form"), 9)


def test_explicit_neutral_policy_supports_branches_without_tracker_key(tmp_path):
    workspace = create_bitbucket_workspace(
        tmp_path,
        BitbucketCredentials("user", "token"),
        {"pr_fix": {"commit_policy": "neutral"}},
        connection_id="https://bitbucket.invalid",
    )
    assert (
        workspace.fix_commit_policy(context("feature/free-form"), 9)
        == "fix: apply PR #12 finding 9"
    )


def test_unknown_policy_is_configuration_error(tmp_path):
    with pytest.raises(ValueError, match="commit_policy"):
        create_bitbucket_workspace(
            tmp_path,
            BitbucketCredentials("user", "token"),
            {"pr_fix": {"commit_policy": "typo"}},
            connection_id="https://bitbucket.invalid",
        )
