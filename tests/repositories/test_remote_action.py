import os
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from app.domain import AgentResult
from app.repositories.action_runtime import (
    DockerRepositoryActionContext,
    DockerRepositoryActionRequest,
    RepositoryActionExecutionSpec,
    RepositoryActionWorkerResult,
)
from app.repositories.remote_action import RemoteRepositoryActionRunner
from app.runtime.events import EVENT_MARKER, RunnerEvent
from app.runtime.process_runner import ProcessResult
from app.runtime.task_runtime import ObservationPaused, RuntimeHandle, RuntimeStatus
from app.storage.persistence import RunStore


def git(path, *args):
    return subprocess.run(
        ["git", *args], cwd=path, check=True, capture_output=True, text=True
    ).stdout.strip()


class _Settings:
    control_plane_url = "http://frog.example:8000"


class _ActionRuntime:
    runtime_backend = "docker"

    def __init__(self, *, interrupt_after_event=False, missing_first=False):
        self.request = None
        self.handle = None
        self.launches = 0
        self.observations = 0
        self.cleanups = 0
        self.interrupt_after_event = interrupt_after_event
        self.missing_first = missing_first

    def launch(self, request, issue_bootstrap_token):
        self.launches += 1
        self.request = request
        token = issue_bootstrap_token()
        self.handle = RuntimeHandle("docker", "container-id", {"event_token": "event-token"})
        assert token
        return self.handle

    def find(self, spec):
        if self.request and self.request.execution.execution_id == spec.execution_id:
            return self.handle
        return None

    def observe(self, handle, on_output, cancel_event=None):
        self.observations += 1
        spec = self.request.execution
        if self.missing_first and self.observations == 1:
            return RuntimeStatus("MISSING", error="runtime disappeared")
        result = RepositoryActionWorkerResult(
            execution_id=spec.execution_id,
            action_id=spec.action_id,
            attempt=spec.attempt,
            status="SUCCESS",
            base_sha="a" * 40,
            report="# Report",
            branch="codex/action" if spec.action == "corrections" else None,
            commit_sha="b" * 40 if spec.action == "corrections" else None,
            branch_pushed=spec.action == "corrections",
        )
        event = RunnerEvent(
            execution_id=spec.execution_id,
            sequence=1,
            type="repository_action_result",
            payload=result.model_dump(mode="json"),
        )
        line = f"{EVENT_MARKER}event-token:{event.model_dump_json()}\n"
        on_output("stdout", line)
        if self.interrupt_after_event and self.observations == 1:
            raise ObservationPaused("simulated control-plane restart")
        return RuntimeStatus("SUCCEEDED", 0)

    def status(self, runtime_id):
        return RuntimeStatus("SUCCEEDED", 0)

    def cancel(self, runtime_id):
        pass

    def cleanup(self, runtime_id):
        self.cleanups += 1


def _runner(tmp_path, runtime, *, environment=None):
    config = {
        "agents": {"reviewer": {"backend": "custom"}},
        "cli_backends": {"custom": {"argv": ["custom"], "credential_environment": []}},
        "repositories": {
            "service": {
                "url": "https://github.example/acme/service.git",
                "base_branch": "main",
                "credentials": {"username_env": "GIT_READ_USER", "password_env": "GIT_READ_TOKEN"},
                "push_credentials": {"username_env": "GIT_WRITE_USER", "password_env": "GIT_WRITE_TOKEN"},
                "pull_request": {"token_env": "GITHUB_TOKEN"},
            }
        },
    }
    store = RunStore(tmp_path / "runs.db")
    runner = RemoteRepositoryActionRunner(
        config,
        store,
        _Settings(),
        runtime,
        environment=environment or {
            "GIT_READ_USER": "read-user",
            "GIT_READ_TOKEN": "read-token",
            "GIT_WRITE_USER": "write-user",
            "GIT_WRITE_TOKEN": "write-token",
            "GITHUB_TOKEN": "forge-api-token",
            "DATABASE_URL": "postgresql://secret",
        },
    )
    repository = SimpleNamespace(
        git=SimpleNamespace(url="https://github.example/acme/service.git"),
        test_command=["python", "-m", "pytest"],
    )
    job = {
        "id": "a1" * 16,
        "repository": "service",
        "action": "code-review",
        "prompt": "Review this repository",
        "agent": "reviewer",
        "timeout_minutes": 30,
        "base_branch": "main",
        "base_sha": None,
        "attempt": 1,
    }
    return runner, store, job, repository


def test_remote_action_persists_worker_result_and_only_passes_worker_credentials(tmp_path):
    runtime = _ActionRuntime()
    runner, store, job, repository = _runner(tmp_path, runtime)
    try:
        result = runner.run(job, None, repository)
        assert result.status == "SUCCESS"
        assert runtime.launches == 1
        assert runtime.cleanups == 1
        assert runtime.request.docker.credential_environment == [
            "GIT_READ_TOKEN", "GIT_READ_USER"
        ]
        assert runtime.request.docker.git_push_password_environment is None
        assert "push_credentials" not in runtime.request.docker.configuration["repositories"]["service"]
        assert "pull_request" not in runtime.request.docker.configuration["repositories"]["service"]
        row = store.get_repository_action_execution(result.execution_id)
        assert row["status"] == "SUCCESS"
        assert row["result"]["report"] == "# Report"
        assert row["runtime_cleaned_at"] is not None
        assert len(store.repository_action_execution_events(result.execution_id)) == 1
    finally:
        store.close()


def test_only_corrections_receive_repository_test_runtime_variables(tmp_path):
    runtime = _ActionRuntime()
    runner, store, _, _ = _runner(
        tmp_path,
        runtime,
        environment={
            "GIT_READ_USER": "read-user",
            "GIT_READ_TOKEN": "read-token",
            "GIT_WRITE_USER": "write-user",
            "GIT_WRITE_TOKEN": "write-token",
            "PRIVATE_PACKAGE_TOKEN": "package-token",
            "DATABASE_URL": "postgresql://secret",
        },
    )
    runner._configuration["repository_runtime"] = {
        "mode": "docker",
        "image": "registry.example/python-tests:latest",
        "test_command": ["pytest"],
        "environment": ["PRIVATE_PACKAGE_TOKEN"],
    }
    try:
        analysis_names = runner._credential_names("service", "reviewer", "code-review")
        correction_names = runner._credential_names("service", "reviewer", "corrections")
        assert "PRIVATE_PACKAGE_TOKEN" not in analysis_names
        assert "PRIVATE_PACKAGE_TOKEN" in correction_names
        assert "repository_runtime" not in runner._worker_configuration(
            "service", "reviewer", "code-review"
        )
        assert runner._worker_configuration("service", "reviewer", "corrections")[
            "repository_runtime"
        ]["environment"] == ["PRIVATE_PACKAGE_TOKEN"]
    finally:
        store.close()


def test_remote_action_replays_persisted_event_after_supervisor_restart(tmp_path):
    runtime = _ActionRuntime(interrupt_after_event=True)
    runner, store, job, repository = _runner(tmp_path, runtime)
    try:
        with pytest.raises(ObservationPaused):
            runner.run(job, None, repository)
        result = runner.run(job, None, repository)
        assert result.status == "SUCCESS"
        assert runtime.launches == 1
        assert runtime.observations == 2
        assert runtime.cleanups == 1
        assert len(store.repository_action_execution_events(result.execution_id)) == 1
    finally:
        store.close()


def test_remote_correction_with_missing_terminal_result_pauses_without_launching(tmp_path):
    runtime = _ActionRuntime()
    runner, store, job, repository = _runner(tmp_path, runtime)
    job.update(action="corrections", base_sha="a" * 40)
    try:
        with (
            patch.object(
                store,
                "get_repository_action_execution",
                return_value={"status": "FAILED", "result": None},
            ),
            patch.object(runner, "recover", return_value=None),
            pytest.raises(ObservationPaused, match="needs recovery"),
        ):
            runner.run(job, {"report": "# Parent report"}, repository)

        assert runtime.launches == 0
    finally:
        store.close()


def test_lost_correction_runtime_retries_same_branch_identity_and_adopts_result(tmp_path):
    runtime = _ActionRuntime(missing_first=True)
    runner, store, job, repository = _runner(tmp_path, runtime)
    job.update(action="corrections", base_sha="a" * 40)
    parent = {"report": "# Parent report"}
    try:
        result = runner.run(job, parent, repository)
        assert result.status == "SUCCESS"
        assert result.branch_pushed is True
        assert result.attempt == 2
        assert runtime.request.docker.credential_environment == [
            "GIT_READ_TOKEN", "GIT_READ_USER", "GIT_WRITE_TOKEN", "GIT_WRITE_USER"
        ]
        assert runtime.request.docker.git_push_password_environment == "GIT_WRITE_TOKEN"
        old = store.get_repository_action_execution(runner.execution_id(job["id"], 1))
        current = store.get_repository_action_execution(runner.execution_id(job["id"], 2))
        assert old["status"] == "INTERRUPTED"
        assert current["status"] == "SUCCESS"
        assert runtime.launches == 2
    finally:
        store.close()


@pytest.fixture
def remote_git(tmp_path, monkeypatch):
    for key, value in {
        "GIT_AUTHOR_NAME": "Frog Test",
        "GIT_COMMITTER_NAME": "Frog Test",
        "GIT_AUTHOR_EMAIL": "frog@example.test",
        "GIT_COMMITTER_EMAIL": "frog@example.test",
    }.items():
        monkeypatch.setenv(key, value)
    remote, seed = tmp_path / "remote.git", tmp_path / "seed"
    git(tmp_path, "init", "--bare", str(remote))
    git(tmp_path, "init", "-b", "main", str(seed))
    (seed / "example.txt").write_text("bug\n", encoding="utf-8")
    git(seed, "add", ".")
    git(seed, "commit", "-m", "Initial")
    git(seed, "remote", "add", "origin", str(remote))
    git(seed, "push", "origin", "main")
    return remote, seed


def _worker_request(tmp_path, remote, *, action="code-review", base_sha=None, attempt=1):
    spec = RepositoryActionExecutionSpec(
        execution_id=f"repository-action-test-{attempt}",
        action_id="action-test",
        attempt=attempt,
        repository="service",
        repository_url=str(remote),
        action=action,
        prompt="Inspect and report",
        agent="reviewer" if action != "corrections" else "implementer",
        timeout_minutes=5,
        base_branch="main",
        base_sha=base_sha,
        parent_report="# Verified finding" if action == "corrections" else None,
        test_command=["python", "-m", "pytest"],
        agent_provider="fake",
    )
    config = {
        "workspace_root": str(tmp_path / "worktrees"),
        "repositories": {
            "service": {
                "url": str(remote),
                "local_path": str(tmp_path / "repository"),
                "base_branch": "main",
                "test_command": ["python", "-m", "pytest"],
            }
        },
        "agents": {spec.agent: {"backend": "fake"}},
        "execution": {"backend": "local"},
    }
    context = DockerRepositoryActionContext(
        control_plane_url="http://frog.example:8000",
        configuration=config,
        credential_environment=[],
    )
    return DockerRepositoryActionRequest(execution=spec, docker=context)


class _Agent:
    name = "fake"

    def __init__(self, mutate=False):
        self.mutate = mutate

    async def execute(self, request):
        if self.mutate or request.policy.access.value == "workspace_write":
            (request.cwd / "example.txt").write_text("fixed\n", encoding="utf-8")
        if request.on_output is not None:
            request.on_output("stdout", "Agent progress")
            request.on_output("stderr", "diagnostics")
        text = "# Report\n\nVerified finding in example.txt:1."
        return AgentResult(True, 0, "Agent progress", "diagnostics", "raw logs", final_response=text)


@pytest.mark.parametrize("action", ["code-review", "custom-" + "a" * 32])
def test_worker_analysis_is_read_only_and_reports_the_resolved_revision(
    tmp_path, remote_git, monkeypatch, action, capsys
):
    from app.repository_action_runner import execute_repository_action
    from app.runtime.events import RunnerEventEmitter

    remote, _ = remote_git
    create_agents = Mock(return_value={"reviewer": _Agent()})
    monkeypatch.setattr("app.repository_action_runner.create_configured_agents", create_agents)
    request = _worker_request(tmp_path, remote, action=action)
    result = execute_repository_action(
        request, tmp_path / "cancel", RunnerEventEmitter("event-token", request.execution.execution_id)
    )
    assert result.status == "SUCCESS"
    assert create_agents.call_args.kwargs["externally_sandboxed"] is True
    assert result.base_sha == git(remote.parent, "--git-dir", str(remote), "rev-parse", "refs/heads/main")
    assert result.report.startswith("# Report")
    frames = [line for line in capsys.readouterr().out.splitlines() if "repository_action_output" in line]
    assert len(frames) == 2
    assert "Agent progress" in frames[0]
    assert "diagnostics" in frames[1]
    branches = subprocess.run(
        ["git", "--git-dir", str(remote), "branch", "--list"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    assert [branch.strip().lstrip("* ") for branch in branches] == ["main"]


def test_worker_rejects_analysis_that_changes_the_worktree(tmp_path, remote_git, monkeypatch):
    from app.repository_action_runner import execute_repository_action
    from app.runtime.events import RunnerEventEmitter

    remote, _ = remote_git
    monkeypatch.setattr(
        "app.repository_action_runner.create_configured_agents",
        lambda *args, **kwargs: {"reviewer": _Agent(mutate=True)},
    )
    request = _worker_request(tmp_path, remote)
    result = execute_repository_action(
        request, tmp_path / "cancel", RunnerEventEmitter("event-token", request.execution.execution_id)
    )
    assert result.status == "FAILED"
    assert "modificó el worktree" in result.error


@pytest.mark.parametrize("identity", [None, ("Orders Lab Bot", "orders-lab@example.test")])
def test_worker_tests_commits_and_pushes_corrections_without_forge_credentials(
    tmp_path, remote_git, monkeypatch, identity
):
    from app.repository_action_runner import execute_repository_action
    from app.runtime.events import RunnerEventEmitter

    remote, _ = remote_git
    monkeypatch.setattr(
        "app.repository_action_runner.create_configured_agents",
        lambda *args, **kwargs: {"implementer": _Agent()},
    )

    class PassingProfile:
        agent_test_command = ("pytest",)
        managed_test_runtime = False
        test_writer_context = None

        async def prepare(self, *args, **kwargs):
            return ProcessResult(0, "", "", 0)

        async def validate_repository(self, *args, **kwargs):
            return ProcessResult(0, "tests passed", "", 0)

    monkeypatch.setattr(
        "app.repository_action_runner.create_repository_test_profile",
        lambda *args, **kwargs: PassingProfile(),
    )
    request = _worker_request(
        tmp_path,
        remote,
        action="corrections",
        base_sha=git(remote.parent, "--git-dir", str(remote), "rev-parse", "refs/heads/main"),
    )
    for name in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    if identity:
        request.docker.configuration["agent_runner"] = {
            "git_author_name": identity[0], "git_author_email": identity[1]
        }
    result = execute_repository_action(
        request, tmp_path / "cancel", RunnerEventEmitter("event-token", request.execution.execution_id)
    )
    assert result.status == "SUCCESS"
    assert result.branch_pushed is True
    assert result.branch
    assert result.commit_sha == git(remote.parent, "--git-dir", str(remote), "rev-parse", f"refs/heads/{result.branch}")
    expected = identity or ("Frog Agent", "frog-agent@users.noreply.github.com")
    assert git(remote.parent, "--git-dir", str(remote), "show", "-s", "--format=%an|%ae|%cn|%ce", result.commit_sha) == "|".join((*expected, *expected))


def test_correction_passes_only_configured_git_identity_from_runner_settings(tmp_path):
    runner, store, _, _ = _runner(tmp_path, _ActionRuntime())
    try:
        runner._configuration["agent_runner"] = {
            "git_author_name": "Orders Lab Bot", "git_author_email": "orders-lab@example.test",
            "kubernetes": {"secrets": {"DATABASE_URL": "must-not-forward"}}, "image": "runner-image",
        }
        correction = runner._worker_configuration("service", "reviewer", "corrections")
        assert correction["agent_runner"] == {
            "git_author_name": "Orders Lab Bot", "git_author_email": "orders-lab@example.test"
        }
        assert "agent_runner" not in runner._worker_configuration("service", "reviewer", "code-review")
    finally:
        store.close()


def test_failed_runtime_preserves_validated_worker_failure_reason(tmp_path, monkeypatch):
    runtime = _ActionRuntime()
    runner, store, job, repository = _runner(tmp_path, runtime)

    def observe(handle, on_output, cancel_event=None):
        spec = runtime.request.execution
        payload = RepositoryActionWorkerResult(
            execution_id=spec.execution_id, action_id=spec.action_id, attempt=spec.attempt,
            status="FAILED", base_sha="a" * 40, error="Git author identity is not configured",
        )
        event = RunnerEvent(execution_id=spec.execution_id, sequence=1, type="repository_action_result", payload=payload.model_dump(mode="json"))
        on_output("stdout", f"{EVENT_MARKER}event-token:{event.model_dump_json()}\n")
        return RuntimeStatus("FAILED", 2, error="Kubernetes worker exited with code 2")

    monkeypatch.setattr(runtime, "observe", observe)
    try:
        result = runner.run(job, None, repository)
        assert result.status == "FAILED"
        assert result.error == "Git author identity is not configured"
        assert store.get_repository_action_execution(result.execution_id)["result"]["error"] == result.error
        assert runtime.cleanups == 1
    finally:
        store.close()


def test_worker_adopts_a_pushed_correction_branch_after_runtime_loss(
    tmp_path, remote_git, monkeypatch
):
    from app.repository_action_runner import execute_repository_action
    from app.runtime.events import RunnerEventEmitter

    remote, _ = remote_git
    monkeypatch.setattr(
        "app.repository_action_runner.create_configured_agents",
        lambda *args, **kwargs: {"implementer": _Agent()},
    )

    class PassingProfile:
        agent_test_command = ("pytest",)
        managed_test_runtime = False
        test_writer_context = None

        async def prepare(self, *args, **kwargs):
            return ProcessResult(0, "", "", 0)

        async def validate_repository(self, *args, **kwargs):
            return ProcessResult(0, "tests passed", "", 0)

    monkeypatch.setattr(
        "app.repository_action_runner.create_repository_test_profile",
        lambda *args, **kwargs: PassingProfile(),
    )
    base_sha = git(remote.parent, "--git-dir", str(remote), "rev-parse", "refs/heads/main")
    first = _worker_request(tmp_path / "first", remote, action="corrections", base_sha=base_sha)
    pushed = execute_repository_action(
        first, tmp_path / "first-cancel", RunnerEventEmitter("event-token", first.execution.execution_id)
    )
    second = _worker_request(
        tmp_path / "recovery", remote, action="corrections", base_sha=base_sha, attempt=2
    )
    recovered = execute_repository_action(
        second, tmp_path / "recovery-cancel", RunnerEventEmitter("event-token", second.execution.execution_id)
    )
    assert pushed.status == recovered.status == "SUCCESS"
    assert pushed.commit_sha == recovered.commit_sha
    assert recovered.branch_pushed is True
    assert "Recovered" in recovered.report



@pytest.mark.parametrize("payload", [
    {"step_id": "analyze", "stream": "invalid", "text": "log"},
    {"step_id": "analyze", "stream": "stdout", "text": "x" * 16001},
    {"step_id": "analyze", "stream": "stdout", "text": "log", "report": "fake"},
])
def test_remote_output_is_validated_before_persistence(tmp_path, payload):
    from app.repositories.remote_action import RepositoryActionResultChannel

    runner, store, job, repository = _runner(tmp_path, _ActionRuntime())
    try:
        spec = runner._spec(job, None, repository, 1)
        store.create_repository_action_execution(spec.execution_id, spec.action_id, 1, spec.model_dump(mode="json"))
        channel = RepositoryActionResultChannel(store, "event-token", spec)
        event = RunnerEvent(execution_id=spec.execution_id, sequence=1, type="repository_action_output", payload=payload)
        with pytest.raises(ObservationPaused, match="output is invalid"):
            channel.receive("stdout", f"{EVENT_MARKER}event-token:{event.model_dump_json()}\n")
        assert store.repository_action_execution_events(spec.execution_id) == []
    finally:
        store.close()


@pytest.mark.parametrize(
    "action,forwarded",
    [("corrections", True), ("bug-search", False), ("code-review", False)],
)
def test_package_index_references_only_forwarded_for_corrections(
    tmp_path, action, forwarded
):
    runtime = _ActionRuntime()
    runner, store, job, repository = _runner(tmp_path, runtime)
    try:
        runner._configuration["python_package_indexes"] = [
            {
                "url": "https://packages.example.test/simple",
                "username_env": "ARTIFACTORY_USERNAME",
                "password_env": "ARTIFACTORY_PASSWORD",
            }
        ]
        runner.environment.update(
            ARTIFACTORY_USERNAME="package-user", ARTIFACTORY_PASSWORD="package-secret"
        )
        job["action"] = action
        parent = None
        if action == "corrections":
            job["base_sha"] = "a" * 40
            parent = {"report": "# Pinned findings"}
        result = runner.run(job, parent, repository)
        assert result.status == "SUCCESS"
        assert (
            "ARTIFACTORY_PASSWORD" in runtime.request.docker.credential_environment
        ) is forwarded
        assert (
            "python_package_indexes" in runtime.request.docker.configuration
        ) is forwarded
        assert "package-secret" not in runtime.request.model_dump_json()
    finally:
        store.close()
