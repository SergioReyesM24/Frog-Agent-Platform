"""Container entry point for a single isolated PR review."""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import threading
from pathlib import Path

from app.agents.backend import available_backends, configured_agents
from app.agents.claude_code import ClaudeCodeSettings
from app.agents.codex_cli import CodexCliSettings
from app.agents.configuration import command_backends, configured_execution_backend
from app.repositories.git.auth import GitCredentials, git_auth_environment
from app.reviews.execution import execute_pr_review
from app.reviews.runtime import DockerReviewRequest, ReviewWorkerResult
from app.runtime.async_bridge import run_coroutine_sync
from app.runtime.environment import repository_command_environment
from app.runtime.events import RunnerEventEmitter
from app.runtime.input import download_review_runtime_input
from app.runtime.process_runner import ProcessRequest, ProcessRunner
from app.runtime.redaction import redact_output
from app.storage.persistence import RunStore


def _git_command(
    runner: ProcessRunner,
    repo: Path,
    args: list[str],
    environment: dict[str, str],
    cancel_event: threading.Event | None,
) -> str:
    result = run_coroutine_sync(runner.run(ProcessRequest(
        executable="git",
        args=args,
        cwd=repo,
        env=environment,
        cancel_event=cancel_event,
        timeout_seconds=300,
    )))
    if result.exit_code != 0 or result.timed_out:
        raise RuntimeError("Git review checkout failed: " + (result.stderr[-2000:] or "unknown git error"))
    return result.stdout


def execute_review(
    request: DockerReviewRequest,
    cancel_file: Path,
    emitter: RunnerEventEmitter,
) -> ReviewWorkerResult:
    spec = request.execution
    context = request.docker
    snapshot = spec.snapshot.to_snapshot()
    repository = Path(context.repository_path)
    workspace = Path(context.workspace_path)
    shutil.rmtree(repository, ignore_errors=True)
    shutil.rmtree(workspace, ignore_errors=True)
    repository.parent.mkdir(parents=True, exist_ok=True)
    workspace.parent.mkdir(parents=True, exist_ok=True)
    stop = threading.Event()

    def watch_cancel() -> None:
        while not stop.wait(0.1):
            if cancel_file.exists():
                stop.set()

    watcher = threading.Thread(target=watch_cancel, daemon=True)
    watcher.start()
    git_runner = ProcessRunner(cancel_event=stop)
    try:
        git = GitCredentials(
            os.environ[context.git_username_environment],
            os.environ[context.git_password_environment],
        ) if context.git_username_environment and context.git_password_environment else None
        auth = git_auth_environment(git) if git is not None else _plain_git_environment()
        with auth as environment:
            _git_command(git_runner, repository.parent,
                         ["clone", "--no-checkout", spec.repository_url, str(repository)],
                         environment, stop)
            _git_command(git_runner, repository,
                         ["fetch", "--no-tags", "origin", snapshot.base_sha, snapshot.head_sha],
                         environment, stop)
            _git_command(git_runner, repository,
                         ["worktree", "add", "--detach", str(workspace), snapshot.head_sha],
                         environment, stop)
        for name in (context.git_username_environment, context.git_password_environment):
            if name:
                os.environ.pop(name, None)

        process_runner = ProcessRunner(cancel_event=stop)
        execution_backend = configured_execution_backend(process_runner, context.configuration)
        agents = available_backends(
            execution_backend,
            command_backends(execution_backend, context.configuration.get("cli_backends", {})),
            codex_cli_settings=CodexCliSettings.from_configuration(
                context.configuration.get("codex_cli")
            ),
            claude_code_settings=ClaudeCodeSettings.from_configuration(context.configuration.get("claude_code")),
            codex_cli_externally_sandboxed=True,
        )
        configured = configured_agents(
            {"reviewer": context.configuration.get("agents", {}).get("reviewer", {"backend": "codex_cli"})},
            agents,
        )
        store = RunStore(Path("/tmp/frog-review.db"))
        try:
            def report_change(change: dict) -> None:
                emitter.emit("review_progress", {"change": change})

            execution = run_coroutine_sync(execute_pr_review(
                snapshot,
                workspace,
                spec.workflow,
                process_runner,
                configured,
                store,
                on_change=report_change,
                cancel_event=stop,
            ))
        finally:
            store.close()
        if execution.error or execution.submission is None:
            if execution.workflow_result is not None:
                for agent in execution.workflow_result.agent_results.values():
                    print("PR reviewer failure diagnostic: " + redact_output(agent.raw_output)[-8192:],
                          file=sys.stderr, flush=True)
            return ReviewWorkerResult(
                execution_id=spec.execution_id,
                status="FAILED",
                base_sha=snapshot.base_sha,
                head_sha=snapshot.head_sha,
                error=execution.error or "Review returned no submission",
            )
        publication_diff = _git_command(git_runner, workspace,
            ["-c", "core.quotepath=false", "diff", "--no-ext-diff", "--no-color", "--unified=0",
             f"{snapshot.base_sha}...{snapshot.head_sha}", "--"], repository_command_environment(), stop)
        return ReviewWorkerResult(
            execution_id=spec.execution_id,
            status="SUCCESS",
            publication_diff=publication_diff,
            submission=execution.submission,
            base_sha=snapshot.base_sha,
            head_sha=snapshot.head_sha,
        )
    finally:
        stop.set()
        watcher.join(timeout=1)


def _plain_git_environment():
    from contextlib import contextmanager

    @contextmanager
    def environment():
        env = repository_command_environment()
        env["GIT_TERMINAL_PROMPT"] = "0"
        yield env

    return environment()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execution-id", required=True)
    parser.add_argument("--control-plane-url", required=True)
    parser.add_argument("--event-token", required=True)
    parser.add_argument("--cancel-file", default="/tmp/frog-review-cancel", type=Path)
    args = parser.parse_args(argv)
    emitter = None
    request = None
    try:
        token = os.environ.pop("FROG_RUNTIME_TOKEN")
        request = download_review_runtime_input(
            args.control_plane_url, args.execution_id, token
        )
        emitter = RunnerEventEmitter(args.event_token, request.execution.execution_id)
        assert emitter is not None
        _prepare_cli_home_directories()
        result = execute_review(request, args.cancel_file, emitter)
        emitter.emit("review_result", result.model_dump(mode="json"))
        return 0 if result.status == "SUCCESS" else 1
    except Exception as error:  # noqa: BLE001 - redact unexpected worker failures
        message = redact_output(str(error))
        print(f"PR review worker failed: {message}", file=sys.stderr, flush=True)
        if request is not None and emitter is not None:
            emitter.emit("review_result", ReviewWorkerResult(
                execution_id=request.execution.execution_id,
                status="FAILED",
                base_sha=request.execution.snapshot.base_sha,
                head_sha=request.execution.snapshot.head_sha,
                error=message or type(error).__name__,
            ).model_dump(mode="json"))
        return 2


def _prepare_cli_home_directories() -> None:
    home = Path.home()
    for directory in (".codex", ".claude"):
        target = home / directory
        target.mkdir(parents=True, exist_ok=True)
        if directory == ".codex":
            (target / "skills").mkdir(exist_ok=True)
            (target / "plugins").mkdir(exist_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
