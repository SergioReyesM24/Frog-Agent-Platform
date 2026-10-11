from dataclasses import replace

import pytest

from app.reviews.contracts import (
    PullRequestIdentity,
    ReviewIntent,
    ReviewSnapshot,
    require_same_review_revision,
)


def snapshot():
    return ReviewSnapshot(
        identity=PullRequestIdentity("forge_pr", "connection", "repo", "1"),
        url="https://forge.invalid/pr/1",
        title="Review",
        description="",
        state="open",
        base_sha="b" * 40,
        head_sha="a" * 40,
        commits=(),
        changed_files=(),
        diff="",
        intent=ReviewIntent.INITIAL,
    )


@pytest.mark.parametrize("side", ["head_sha", "base_sha"])
def test_changed_branch_prevents_publication(side):
    reviewed = snapshot()
    current = replace(reviewed, **{side: "c" * 40})
    with pytest.raises(RuntimeError, match="revision changed"):
        require_same_review_revision(reviewed.base_sha, reviewed.head_sha, current)


def test_closed_pr_prevents_publication():
    reviewed = snapshot()
    current = replace(reviewed, state="merged")
    with pytest.raises(RuntimeError, match="closed"):
        require_same_review_revision(reviewed.base_sha, reviewed.head_sha, current)


def test_identical_snapshot_can_be_published():
    reviewed = snapshot()
    require_same_review_revision(reviewed.base_sha, reviewed.head_sha, reviewed)
