import subprocess

import pytest

from app.repositories.git.workspace import GitBranchNotFound, GitError, GitWorkspace


def test_branch_resolution_distinguishes_missing_ref_from_git_access_failure(tmp_path):
    remote = tmp_path / "remote"
    subprocess.run(
        ["git", "init", "-b", "develop", str(remote)], check=True, capture_output=True
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(remote),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.test",
            "commit",
            "--allow-empty",
            "-m",
            "baseline",
        ],
        check=True,
        capture_output=True,
    )
    git = GitWorkspace(
        tmp_path / "cache", "develop", tmp_path / "worktrees", str(remote)
    )
    assert len(git.resolve_commit_sha("develop")) == 40
    with pytest.raises(GitBranchNotFound) as missing:
        git.resolve_commit_sha("main")
    assert missing.value.branch == "main"
    unavailable = GitWorkspace(
        tmp_path / "cache", "main", tmp_path / "worktrees", str(tmp_path / "absent")
    )
    with pytest.raises(GitError) as failed:
        unavailable.resolve_commit_sha("main")
    assert not isinstance(failed.value, GitBranchNotFound)
    assert failed.value.returncode == 128
