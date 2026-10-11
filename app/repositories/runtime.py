"""Run repository tests inside an explicitly configured Linux Docker image."""

from __future__ import annotations

import asyncio
import hashlib
import re
import shutil
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path, PurePosixPath
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.runtime.environment import repository_command_environment
from app.runtime.process_runner import (
    ProcessRequest,
    ProcessResult,
    ProcessRunner,
    RunCancelled,
)
from app.runtime.redaction import CONTROL_ENV_PREFIXES, redactions


class RepositoryRuntime(Protocol):
    """Semantic interface for preparing a repository runtime and running tests."""

    @property
    def test_command(self) -> list[str]: ...

    async def prepare(
        self,
        workspace: Path,
        *,
        timeout_seconds: float | None,
        cancel_event: threading.Event | None,
        on_output: Callable[[str, str], None] | None = None,
    ) -> ProcessResult: ...

    async def run_tests(
        self,
        workspace: Path,
        command: list[str] | None = None,
        *,
        timeout_seconds: float | None,
        cancel_event: threading.Event | None,
        on_output: Callable[[str, str], None] | None = None,
        report_directory: Path | None = None,
    ) -> ProcessResult: ...


class _RuntimeSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    mode: Literal["local", "docker"]


class _DockerSettings(_RuntimeSettings):
    mode: Literal["docker"]
    image: str | None = None
    dockerfile: str = "Dockerfile"
    build_target: str | None = None
    container_workspace: str = "/workspace"
    test_command: list[str]
    environment: list[str] = Field(default_factory=list)
    dependency_directories: list[str] = Field(default_factory=list)
    writable_directories: list[str] = Field(default_factory=list)

    @field_validator("image", "build_target")
    @classmethod
    def optional_values_must_be_nonblank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("must be a non-empty string when provided")
        return value

    @field_validator("dockerfile")
    @classmethod
    def dockerfile_must_be_relative(cls, value: str) -> str:
        _relative_path(value, "dockerfile")
        return value

    @field_validator("container_workspace")
    @classmethod
    def container_workspace_must_be_absolute(cls, value: str) -> str:
        path = PurePosixPath(value)
        if (
            not value.startswith("/")
            or ".." in path.parts
            or any(character in value for character in (",", "\\", "\0"))
        ):
            raise ValueError("must be an absolute container path without '..' or ','")
        normalized = value.rstrip("/") or "/"
        if normalized == "/" or normalized == "/reports" or normalized.startswith("/reports/"):
            raise ValueError("must not use the container root or reserved /reports path")
        if normalized == "/tmp" or normalized.startswith("/tmp/"):
            raise ValueError("must not use the reserved /tmp path")
        return normalized

    @field_validator("test_command")
    @classmethod
    def command_must_have_arguments(cls, value: list[str]) -> list[str]:
        if not value or any(not part.strip() or "\0" in part for part in value):
            raise ValueError("must be a non-empty argv list of non-blank strings")
        return value

    @field_validator("environment")
    @classmethod
    def environment_names_must_be_valid(cls, value: list[str]) -> list[str]:
        if any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) for name in value):
            raise ValueError("must contain environment variable names only")
        if len(set(value)) != len(value):
            raise ValueError("must not contain duplicate environment names")
        return value

    @field_validator("dependency_directories", "writable_directories")
    @classmethod
    def mount_paths_must_be_relative(cls, value: list[str]) -> list[str]:
        for path in value:
            _relative_path(path, "mount directory")
        return value


def _relative_path(value: str, field: str) -> PurePosixPath:
    if not value or "\0" in value or "," in value:
        raise ValueError(f"{field} must be a relative path without ','")
    path = PurePosixPath(value.replace("\\", "/"))
    if (
        path.is_absolute()
        or re.match(r"^[A-Za-z]:", value)
        or ".." in path.parts
        or not path.parts
    ):
        raise ValueError(f"{field} must stay within the workspace")
    return path


def create_repository_runtime(
    config: Mapping[str, object],
    repository: str,
    workspace: Path,
    runner: ProcessRunner,
    command_environment: Mapping[str, str],
) -> RepositoryRuntime | None:
    """Select repository-specific runtime settings, falling back to global ones.

    The repository override is a complete settings block. An absent block or an
    explicit local mode retains the application's existing host Python workflow.
    """
    global_settings = config.get("repository_runtime")
    repositories = config.get("repositories", {})
    repository_settings: object = None
    repository_override_present = False
    if isinstance(repositories, Mapping):
        selected = repositories.get(repository)
        if isinstance(selected, Mapping) and "runtime" in selected:
            repository_override_present = True
            repository_settings = selected.get("runtime")
    raw_settings = repository_settings if repository_override_present else global_settings
    if raw_settings is None:
        if repository_override_present:
            raise ValueError(f"repositories[{repository!r}].runtime must be an object")
        return None
    if not isinstance(raw_settings, Mapping):
        raise TypeError("repository runtime configuration must be an object")
    if raw_settings.get("image") is not None and "dockerfile" in raw_settings:
        raise ValueError("Configure either image or dockerfile, not both")
    try:
        mode = raw_settings.get("mode")
        if mode == "local":
            _RuntimeSettings.model_validate(raw_settings)
            return None
        settings = _DockerSettings.model_validate(raw_settings)
    except ValidationError as error:
        raise ValueError(f"Invalid repository runtime configuration: {error}") from error

    _validate_mount_directories(settings)
    for directory in [*settings.dependency_directories, *settings.writable_directories]:
        _workspace_path(workspace, directory, "mount directory")

    if settings.image is None:
        dockerfile = _workspace_path(workspace, settings.dockerfile, "Dockerfile")
        if not dockerfile.is_file():
            alternatives = _missing_dockerfile_alternatives(workspace)
            raise ValueError(
                f"Docker runtime for repository {repository!r} has no configured image, "
                f"and {settings.dockerfile!r} does not exist in {workspace}. "
                f"{alternatives} Configure repository_runtime.image with a prepared image, "
                "or add and explicitly select a Dockerfile. Set mode to local to retain "
                "the existing host Python workflow."
            )
    if settings.image is not None and settings.build_target is not None:
        raise ValueError("build_target can be used only when building from a Dockerfile")
    environment = repository_command_environment(command_environment)
    for name in settings.environment:
        if (name.startswith(CONTROL_ENV_PREFIXES)
                or name in {"GIT_USERNAME", "GIT_PASSWORD", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"}
                or name in redactions.authentication_environment_names()):
            raise ValueError(f"Docker runtime must not receive orchestration credentials: {name}")
        if name in command_environment:
            environment[name] = command_environment[name]
    return DockerRepositoryRuntime(settings, runner, environment)


def _missing_dockerfile_alternatives(workspace: Path) -> str:
    manifests = {
        "requirements.txt": "Python requirements.txt",
        "pyproject.toml": "Python pyproject.toml",
        "package.json": "Node package.json",
        "pom.xml": "Java Maven pom.xml",
        "go.mod": "Go go.mod",
    }
    found = [label for name, label in manifests.items() if (workspace / name).is_file()]
    if found:
        return "Detected " + ", ".join(found) + "; no Dockerfile was generated automatically."
    return "No supported dependency manifest was detected."


def _validate_mount_directories(settings: _DockerSettings) -> None:
    paths = [
        (kind, _relative_path(value, f"{kind} entry"))
        for kind, values in (
            ("dependency_directories", settings.dependency_directories),
            ("writable_directories", settings.writable_directories),
        )
        for value in values
    ]
    for index, (kind, path) in enumerate(paths):
        for other_kind, other in paths[index + 1 :]:
            if path == other or path in other.parents or other in path.parents:
                raise ValueError(
                    f"Mount directories overlap: {kind} {str(path)!r} and "
                    f"{other_kind} {str(other)!r}"
                )


def _workspace_path(workspace: Path, relative: str, label: str) -> Path:
    root = workspace.resolve(strict=True)
    candidate = root.joinpath(*_relative_path(relative, label).parts)
    return _resolve_within_workspace(candidate, root, label)


def _ensure_mountpoints(workspace: Path, directories: list[str]) -> list[Path]:
    """Create only absent directory mountpoints so Docker can mount over a RO bind."""
    root = workspace.resolve(strict=True)
    created: list[Path] = []
    try:
        for relative in directories:
            parts = _relative_path(relative, "mount directory").parts
            candidate = root.joinpath(*parts)
            _resolve_within_workspace(candidate, root, "mount directory")
            current = root
            for part in parts:
                current = current / part
                _resolve_within_workspace(current, root, "mount directory")
                if current.exists() or current.is_symlink():
                    if not current.is_dir():
                        raise ValueError(
                            f"Docker mount directory {relative!r} collides with a file at {current}"
                        )
                    continue
                try:
                    current.mkdir()
                except FileExistsError:
                    if not current.is_dir():
                        raise ValueError(
                            f"Docker mount directory {relative!r} collides with a file at {current}"
                        )
                else:
                    created.append(current)
        return created
    except BaseException:
        _remove_mountpoints(created)
        raise


def _resolve_within_workspace(path: Path, workspace: Path, label: str) -> Path:
    resolved = path.resolve(strict=False)
    try:
        resolved.relative_to(workspace)
    except ValueError as error:
        raise ValueError(f"{label} must resolve within the repository workspace") from error
    return resolved


def _remove_mountpoints(created: list[Path]) -> None:
    for directory in reversed(created):
        try:
            directory.rmdir()
        except OSError:
            # Preserve anything created by the repository or another process.
            pass


class DockerRepositoryRuntime:
    """Prepare and execute repository tests in a disposable constrained container."""

    def __init__(
        self,
        settings: _DockerSettings,
        runner: ProcessRunner,
        command_environment: Mapping[str, str],
    ) -> None:
        self._settings = settings
        self._runner = runner
        self._command_environment = dict(command_environment)
        self._prepared_image: str | None = None

    @property
    def test_command(self) -> list[str]:
        return list(self._settings.test_command)

    async def prepare(
        self,
        workspace: Path,
        *,
        timeout_seconds: float | None,
        cancel_event: threading.Event | None,
        on_output: Callable[[str, str], None] | None = None,
    ) -> ProcessResult:
        started = time.monotonic()
        self._prepared_image = None
        deadline = None if timeout_seconds is None else started + timeout_seconds

        def remaining() -> float | None:
            return None if deadline is None else max(0.0, deadline - time.monotonic())

        info = await self._run_docker(
            ["info", "--format", "{{.OSType}}"],
            workspace,
            remaining(),
            cancel_event,
            on_output,
        )
        if not _succeeded(info):
            detail = info.stderr.strip() or info.stdout.strip()
            if info.timed_out:
                message = "Timed out while checking Docker."
            else:
                message = "Docker daemon is unavailable or docker info failed. Ensure a Linux Docker daemon is running."
            if detail:
                message += f" Details: {detail}"
            return ProcessResult(info.exit_code, info.stdout, message, time.monotonic() - started, info.timed_out)
        if info.stdout.strip().lower() != "linux":
            return _failure("Docker daemon must report OS type linux", started)

        if self._settings.image is not None:
            result = await self._run_docker(
                ["pull", self._settings.image], workspace, remaining(), cancel_event, on_output
            )
            if not _succeeded(result):
                return _with_elapsed(result, started)
            self._prepared_image = self._settings.image
        else:
            try:
                dockerfile = _workspace_path(workspace, self._settings.dockerfile, "Dockerfile")
                identity = "\0".join(
                    [str(workspace.resolve()), str(dockerfile), self._settings.build_target or ""]
                )
                image = f"frog-agent-repository-{hashlib.sha256(identity.encode()).hexdigest()[:16]}:local"
                with tempfile.TemporaryDirectory(prefix="frog-docker-context-") as temporary:
                    context = Path(temporary)
                    _copy_build_context(workspace.resolve(), context)
                    if cancel_event is not None and cancel_event.is_set():
                        raise RunCancelled("Work item cancelled")
                    if remaining() == 0:
                        return ProcessResult(
                            None, "", "Timed out while preparing Docker build context",
                            time.monotonic() - started, timed_out=True,
                        )
                    context_dockerfile = context / dockerfile.relative_to(workspace.resolve())
                    args = ["build", "--tag", image]
                    if self._settings.build_target:
                        args.extend(["--target", self._settings.build_target])
                    args.extend(["--file", str(context_dockerfile), str(context)])
                    result = await self._run_docker(
                        args, workspace, remaining(), cancel_event, on_output
                    )
            except (OSError, ValueError, shutil.Error) as error:
                return _failure(f"Could not prepare Docker build context: {error}", started)
            if not _succeeded(result):
                return _with_elapsed(result, started)
            self._prepared_image = image
        return ProcessResult(0, "", "", time.monotonic() - started)

    async def run_tests(
        self,
        workspace: Path,
        command: list[str] | None = None,
        *,
        timeout_seconds: float | None,
        cancel_event: threading.Event | None,
        on_output: Callable[[str, str], None] | None = None,
        report_directory: Path | None = None,
    ) -> ProcessResult:
        started = time.monotonic()
        if self._prepared_image is None:
            return _failure("Docker runtime is not prepared; call prepare() first", started)
        argv = list(self.test_command if command is None else command)
        if not argv or any(not part.strip() or "\0" in part for part in argv):
            return _failure("Test command must be a non-empty argv list", started)
        try:
            root = workspace.resolve(strict=True)
        except OSError as error:
            return _failure(str(error), started)

        name: str | None = None
        created_mountpoints: list[Path] = []
        try:
            try:
                args = self._container_args(root, argv, report_directory)
                created_mountpoints = _ensure_mountpoints(
                    root,
                    [
                        *self._settings.dependency_directories,
                        *self._settings.writable_directories,
                    ],
                )
            except (OSError, ValueError) as error:
                return _failure(str(error), started)
            name = f"frog-repository-test-{uuid.uuid4().hex}"
            args[args.index("--name") + 1] = name
            result = await self._run_docker(
                args, root, timeout_seconds, cancel_event, on_output
            )
            return _with_elapsed(result, started)
        finally:
            try:
                if name is not None:
                    await self._remove_container(name, root)
            finally:
                _remove_mountpoints(created_mountpoints)

    async def _remove_container(self, name: str, workspace: Path) -> None:
        # Killing the Docker CLI does not necessarily stop its daemon's container.
        # Use a fresh runner and finish cleanup even if this task is cancelled.
        cleanup = ProcessRunner()
        try:
            cleanup_task = asyncio.create_task(cleanup.run(
                ProcessRequest(
                    "docker", ["rm", "--force", "--volumes", name], cwd=workspace,
                    timeout_seconds=15, env=self._command_environment,
                )
            ))
            try:
                await asyncio.shield(cleanup_task)
            except asyncio.CancelledError:
                await cleanup_task
                raise
        except OSError:
            pass

    def _container_args(
        self, workspace: Path, command: list[str], report_directory: Path | None
    ) -> list[str]:
        workspace = workspace.resolve(strict=True)
        if "," in str(workspace):
            raise ValueError("Workspace paths containing ',' cannot be mounted by Docker")
        container_workspace = self._settings.container_workspace
        args = [
            "run", "--rm", "--init", "--name", "pending-name",
            "--cpus", "2", "--memory", "2g", "--pids-limit", "256",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--tmpfs", "/tmp:rw,nosuid,size=64m",
            "--workdir", container_workspace,
            "--mount", f"type=bind,source={workspace},target={container_workspace},readonly",
        ]
        if report_directory is not None:
            if container_workspace == "/reports":
                raise ValueError("Container workspace must not overlap the reports mount")
            report = report_directory.resolve(strict=False)
            if "," in str(report):
                raise ValueError("Report paths containing ',' cannot be mounted by Docker")
            if report.is_relative_to(workspace) or workspace.is_relative_to(report):
                raise ValueError("Report directory must not overlap the repository workspace")
            report.mkdir(parents=True, exist_ok=True)
            args.extend(["--mount", f"type=bind,source={report},target=/reports"])
            command = [_translate_report_path(part, report) for part in command]
        for directory in self._settings.dependency_directories:
            relative = _relative_path(directory, "dependency_directories entry")
            target = str(PurePosixPath(container_workspace).joinpath(relative))
            args.extend(["--mount", f"type=volume,target={target}"])
        for directory in self._settings.writable_directories:
            relative = _relative_path(directory, "writable_directories entry")
            target = str(PurePosixPath(container_workspace).joinpath(relative))
            args.extend(["--mount", f"type=volume,target={target}"])
        for name in self._settings.environment:
            args.extend(["--env", name])
        args.extend(["--env", "PYTHONDONTWRITEBYTECODE=1"])
        args.extend(["--entrypoint", command[0], self._prepared_image or ""])
        args.extend(command[1:])
        return args

    async def _run_docker(
        self,
        args: list[str],
        cwd: Path,
        timeout_seconds: float | None,
        cancel_event: threading.Event | None,
        on_output: Callable[[str, str], None] | None,
    ) -> ProcessResult:
        try:
            return await self._runner.run(
                ProcessRequest(
                    "docker", args, cwd=cwd, timeout_seconds=timeout_seconds,
                    env=self._command_environment, on_output=on_output,
                    cancel_event=cancel_event,
                )
            )
        except OSError as error:
            return ProcessResult(127, "", f"Docker CLI unavailable: {error}", 0)


def _copy_build_context(source: Path, destination: Path) -> None:
    """Copy a sanitized context; Docker still applies the repository .dockerignore."""
    ignored_directories = {
        ".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache",
        ".mypy_cache", ".ruff_cache", ".tox", "logs", "log", "dist", "build",
    }
    def ignore(directory: str, names: list[str]) -> set[str]:
        current = Path(directory)
        rejected: set[str] = set()
        for name in names:
            path = current / name
            if name in ignored_directories or name.startswith(".env"):
                rejected.add(name)
                continue
            # Windows junctions are directories but are not always symlinks.
            # Both kinds of links must stay inside the submitted repository.
            if path.is_symlink() or path.is_dir():
                try:
                    path.resolve(strict=False).relative_to(source)
                except ValueError:
                    rejected.add(name)
        return rejected

    shutil.copytree(source, destination, dirs_exist_ok=True, symlinks=True, ignore=ignore)


def _translate_report_path(argument: str, report_directory: Path) -> str:
    candidate = str(report_directory)
    variants = {candidate, candidate.replace("\\", "/")}
    translated = argument
    for value in variants:
        offset = 0
        while True:
            index = translated.casefold().find(value.casefold(), offset)
            if index < 0:
                break
            end = index + len(value)
            before_ok = index == 0 or translated[index - 1] in "=:"
            after_ok = end == len(translated) or translated[end] in "\\/"
            if before_ok and after_ok:
                translated = (
                    translated[:index] + "/reports" + translated[end:].replace("\\", "/")
                )
                offset = index + len("/reports")
            else:
                offset = end
    return translated


def _succeeded(result: ProcessResult) -> bool:
    return result.exit_code == 0 and not result.timed_out


def _failure(message: str, started: float) -> ProcessResult:
    return ProcessResult(1, "", message, time.monotonic() - started)


def _with_elapsed(result: ProcessResult, started: float) -> ProcessResult:
    return ProcessResult(
        result.exit_code, result.stdout, result.stderr,
        time.monotonic() - started, result.timed_out,
    )
