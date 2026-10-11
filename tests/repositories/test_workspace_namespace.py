import subprocess
from pathlib import Path

from app.domain import RunIdentity
from app.repositories.git.workspace import GitWorkspace
from app.repositories.namespace import scope_git_workspace
from app.repositories.retention import WorkspaceRetention, WorkspaceRetentionPolicy
from app.storage.persistence import RunStore


def git(cwd: Path, *arguments: str) -> str:
    result = subprocess.run(
        ["git", *arguments],
        cwd=cwd,
        capture_output=True,
        check=True,
        text=True,
    )
    return result.stdout.strip()


def make_remote(root: Path) -> tuple[Path, Path]:
    remote = root / "remote.git"
    seed = root / "seed"
    git(root, "init", "--bare", str(remote))
    git(root, "init", "-b", "main", str(seed))
    git(seed, "config", "user.name", "Test")
    git(seed, "config", "user.email", "test@example.invalid")
    (seed / "value.txt").write_text("base\n", encoding="utf-8")
    git(seed, "add", "value.txt")
    git(seed, "commit", "-m", "base")
    git(seed, "remote", "add", "origin", str(remote))
    git(seed, "push", "origin", "main")
    return remote, seed


def test_same_external_id_uses_isolated_repositories_and_branches(tmp_path):
    remote, seed = make_remote(tmp_path)
    template = GitWorkspace(seed, "main", tmp_path / "workspaces", str(remote))
    first = RunIdentity("jira", "https://jira-a.invalid", "ISSUE-1")
    second = RunIdentity("jira", "https://jira-b.invalid", "ISSUE-1")
    third = RunIdentity("linear", "https://jira-a.invalid", "ISSUE-1")
    first_git = scope_git_workspace(template, first)
    second_git = scope_git_workspace(template, second)
    third_git = scope_git_workspace(template, third)
    first_branch = first_git.default_branch("ISSUE-1")
    second_branch = second_git.default_branch("ISSUE-1")
    third_branch = third_git.default_branch("ISSUE-1")

    first_worktree, _ = first_git.prepare("ISSUE-1")
    second_worktree, _ = second_git.prepare("ISSUE-1")
    third_worktree, _ = third_git.prepare("ISSUE-1")
    for branch in (first_branch, second_branch, third_branch):
        assert (
            subprocess.run(
                [
                    "git",
                    "--git-dir",
                    str(remote),
                    "show-ref",
                    "--verify",
                    "--quiet",
                    f"refs/heads/{branch}",
                ],
                check=False,
                capture_output=True,
                text=True,
            ).returncode
            == 1
        )
    for worktree, value in (
        (first_worktree, "from-a"),
        (second_worktree, "from-b"),
        (third_worktree, "from-c"),
    ):
        git(worktree, "config", "user.name", "Test")
        git(worktree, "config", "user.email", "test@example.invalid")
        (worktree / "value.txt").write_text(value + "\n", encoding="utf-8")
        git(worktree, "add", "value.txt")
        git(worktree, "commit", "-m", value)
        git(worktree, "push", "origin", git(worktree, "branch", "--show-current"))

    assert first_git.repo != second_git.repo
    assert first_git.repo != third_git.repo
    assert first_git.workspace_root != second_git.workspace_root
    assert first_git.workspace_root != third_git.workspace_root
    assert first_branch != second_branch
    assert first_branch != third_branch
    assert (
        git(tmp_path, "--git-dir", str(remote), "show", f"{first_branch}:value.txt")
        == "from-a"
    )
    assert (
        git(tmp_path, "--git-dir", str(remote), "show", f"{second_branch}:value.txt")
        == "from-b"
    )
    assert (
        git(tmp_path, "--git-dir", str(remote), "show", f"{third_branch}:value.txt")
        == "from-c"
    )


def test_scoped_env_source_and_absence(tmp_path):
    remote, seed = make_remote(tmp_path)
    (seed / ".gitignore").write_text(".env\n", encoding="utf-8")
    git(seed, "add", ".gitignore")
    git(seed, "commit", "-m", "Ignore local environment")
    git(seed, "push", "origin", "main")
    configured_repo = tmp_path / "configured-repository"
    git(tmp_path, "clone", str(remote), str(configured_repo))
    local_env = configured_repo / ".env.agent"
    local_env.write_text("PRIVATE_SETTING=local\n", encoding="utf-8")
    template = GitWorkspace(
        configured_repo, "main", tmp_path / "workspaces", str(remote)
    )

    scoped, _ = scope_git_workspace(
        template, RunIdentity("jira", "https://jira.invalid", "ISSUE-1")
    ).prepare("ISSUE-1")
    assert (scoped / ".env").read_text(encoding="utf-8") == ("PRIVATE_SETTING=local\n")

    local_env.unlink()
    fresh, _ = scope_git_workspace(
        template, RunIdentity("jira", "https://other-jira.invalid", "ISSUE-1")
    ).prepare("ISSUE-1")
    assert not (fresh / ".env").exists()
    assert local_env == configured_repo / ".env.agent"


def test_identity_reuses_validated_legacy_workspace(tmp_path):
    remote, _ = make_remote(tmp_path)
    legacy_repo = tmp_path / "legacy-repo"
    git(tmp_path, "clone", str(remote), str(legacy_repo))
    legacy_root = tmp_path / "legacy-worktrees"
    legacy_workspace = legacy_root / "ISSUE-1"
    legacy_workspace.mkdir(parents=True)
    store = RunStore(tmp_path / "state.sqlite")
    identity = RunIdentity("jira", "https://jira.invalid", "ISSUE-1")
    store.register_workspace(
        source=identity.source,
        connection_id=identity.connection_id,
        external_id=identity.external_id,
        workspace=legacy_workspace,
        repository_path=legacy_repo,
        workspace_root=legacy_root,
        base_branch="main",
        branch="feature/ISSUE-1",
    )
    template = GitWorkspace(legacy_repo, "main", tmp_path / "workspaces", str(remote))
    scoped = scope_git_workspace(template, identity)
    retention = WorkspaceRetention(
        store,
        WorkspaceRetentionPolicy(),
        source=identity.source,
        connection_id=identity.connection_id,
    )

    resumed, branch = retention.bind_registered_workspace(
        scoped, identity.external_id, None
    )

    assert resumed.repo == legacy_repo.resolve()
    assert resumed.workspace_root == legacy_root.resolve()
    assert branch == "feature/ISSUE-1"
