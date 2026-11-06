"""Prepare a Python worktree using an explicit, repository-owned dependency lock."""

import os
import re
import shutil
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from app.runtime.environment import (
    repository_command_environment,
    repository_setup_environment,
)
from app.runtime.process_runner import ProcessRequest, ProcessResult, ProcessRunner


async def prepare_python_workspace(
    workspace: Path,
    runner: ProcessRunner,
    environment: dict[str, str] | None,
    on_output: Callable[[str, str], None],
    timeout_seconds: float | None,
    cancel_event: threading.Event | None,
    python_version: str | None = None,
) -> ProcessResult:
    """Create a worktree-local venv and install from a recognized lock or manifest."""
    started = time.monotonic()
    virtual_environment = workspace / ".venv"
    interpreter = virtual_environment / (
        "Scripts/python.exe" if os.name == "nt" else "bin/python"
    )
    output: list[str] = []
    errors: list[str] = []

    async def run(
        executable: str, args: list[str], process_environment: dict[str, str] | None
    ) -> ProcessResult:
        remaining = (
            None
            if timeout_seconds is None
            else max(0, timeout_seconds - (time.monotonic() - started))
        )
        if remaining == 0:
            return ProcessResult(
                None,
                "",
                "",
                time.monotonic() - started,
                timed_out=True,
            )
        return await runner.run(
            ProcessRequest(
                executable=executable,
                args=args,
                cwd=workspace,
                timeout_seconds=remaining,
                env=process_environment,
                on_output=on_output,
                cancel_event=cancel_event,
            )
        )

    existing_version = _venv_python_version(virtual_environment)
    rebuild = not interpreter.is_file() or (
        python_version is not None and existing_version != python_version
    )
    if rebuild:
        if virtual_environment.is_symlink():
            return ProcessResult(
                1,
                "",
                "Worktree .venv must not be a symbolic link",
                time.monotonic() - started,
            )
        creator, args = _venv_creation_command(virtual_environment, python_version)
        if virtual_environment.exists():
            args.insert(-1, "--clear")
        result = await run(
            creator,
            args,
            repository_command_environment(environment),
        )
        output.append(result.stdout)
        errors.append(result.stderr)
        if result.exit_code != 0 or result.timed_out:
            return ProcessResult(
                result.exit_code,
                "".join(output),
                "".join(errors),
                time.monotonic() - started,
                result.timed_out,
            )

    uv_lock = workspace / "uv.lock"
    project_manifest = workspace / "pyproject.toml"
    if uv_lock.exists() or uv_lock.is_symlink():
        if not project_manifest.is_file() or project_manifest.is_symlink():
            return ProcessResult(
                1,
                "".join(output),
                "uv.lock requires a regular pyproject.toml in the repository",
                time.monotonic() - started,
            )
        if not _regular_repository_file(uv_lock, workspace):
            return ProcessResult(
                1,
                "".join(output),
                "uv.lock must be a regular file inside the repository",
                time.monotonic() - started,
            )
        installer = _uv_executable()
        if installer is None:
            return ProcessResult(
                1,
                "".join(output),
                "uv is not installed; install the orchestrator requirements",
                time.monotonic() - started,
            )
        result = await run(
            installer,
            ["--system-certs", "sync", "--locked", "--python", str(interpreter)],
            repository_setup_environment(environment),
        )
        output.append(result.stdout)
        errors.append(result.stderr)
        return ProcessResult(
            result.exit_code,
            "".join(output),
            "".join(errors),
            time.monotonic() - started,
            result.timed_out,
        )

    requirements_lock = workspace / "requirements.lock"
    requirements = (
        requirements_lock if requirements_lock.exists() else workspace / "requirements.txt"
    )
    if not _regular_repository_file(requirements, workspace):
        return ProcessResult(
            1,
            "".join(output),
            "".join(errors)
            + "Python local setup requires requirements.lock, requirements.txt, or a locked uv project",
            time.monotonic() - started,
        )

    installer = _uv_executable()
    if installer is None:
        return ProcessResult(
            1,
            "".join(output),
            "uv is not installed; install the orchestrator requirements",
            time.monotonic() - started,
        )

    result = await run(
        installer,
        [
            "--system-certs",
            "pip",
            "install",
            "--python",
            str(interpreter),
            "-r",
            requirements.name,
        ],
        repository_setup_environment(environment),
    )
    output.append(result.stdout)
    errors.append(result.stderr)
    return ProcessResult(
        result.exit_code,
        "".join(output),
        "".join(errors),
        time.monotonic() - started,
        result.timed_out,
    )


def _regular_repository_file(path: Path, workspace: Path) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    try:
        path.resolve(strict=True).relative_to(workspace.resolve(strict=True))
    except (OSError, ValueError):
        return False
    return True


def _uv_executable() -> str | None:
    name = "uv.exe" if os.name == "nt" else "uv"
    directory = "Scripts" if os.name == "nt" else "bin"
    installed = Path(sys.prefix) / directory / name
    if installed.is_file():
        return str(installed)
    return shutil.which(name)


def _venv_python_version(virtual_environment: Path) -> str | None:
    configuration = virtual_environment / "pyvenv.cfg"
    if not configuration.is_file():
        return None
    for line in configuration.read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(r"\s*version\s*=\s*(\d+\.\d+)(?:\.\d+)?\s*", line)
        if match:
            return match.group(1)
    return None


def _venv_creation_command(
    virtual_environment: Path, python_version: str | None
) -> tuple[str, list[str]]:
    prefix: list[str] = []
    executable = sys.executable
    if python_version is not None:
        if not re.fullmatch(r"\d+\.\d+", python_version):
            raise ValueError("python_version must use MAJOR.MINOR format")
        if os.name == "nt":
            executable = "py"
            prefix = [f"-{python_version}"]
        else:
            executable = f"python{python_version}"
    return executable, [*prefix, "-m", "venv", str(virtual_environment)]
