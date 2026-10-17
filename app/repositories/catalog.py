"""A provider-independent catalog of configured Git repositories."""

import os
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

from app.configuration import load_configuration
from app.repositories.git.auth import configured_git_credentials
from app.repositories.git.workspace import GitWorkspace
from app.testing.profiles import default_python_test_command


@dataclass
class Repository:
    name: str
    git: GitWorkspace
    test_command: list[str]
    branch_name: str | None = None
    branch_is_explicit: bool = False


class RepositoryCatalog:
    def __init__(
        self, source: Path | str | dict, *, environment: Mapping[str, str] | None = None
    ):
        environment = os.environ if environment is None else environment
        config = (
            load_configuration(source) if isinstance(source, (Path, str)) else source
        )
        if not isinstance(config, dict):
            raise TypeError("Configuration must be a JSON object")

        workspace_root = config.get("workspace_root")
        if not isinstance(workspace_root, str) or not workspace_root.strip():
            raise ValueError("workspace_root must be a nonempty path")

        default_command = self._validate_command(
            config.get("test_command", default_python_test_command()),
            "test_command",
        )

        repositories = config.get("repositories")
        if not isinstance(repositories, dict):
            raise TypeError("repositories must be a mapping")
        if not repositories:
            raise ValueError("repositories must be a nonempty mapping")
        self._repositories: dict[str, Repository] = {}
        for name, settings in repositories.items():
            if not isinstance(name, str) or not name.strip():
                raise ValueError("Repository names must be nonempty strings")
            if not isinstance(settings, dict):
                raise TypeError(f"repositories.{name} must be an object")

            local_path = settings.get("local_path")
            if not isinstance(local_path, str) or not local_path.strip():
                raise ValueError(
                    f"repositories.{name}.local_path must be a nonempty path"
                )
            base_branch = settings.get("base_branch")
            if (
                not isinstance(base_branch, str)
                or not base_branch.strip()
                or base_branch.startswith("-")
            ):
                raise ValueError(
                    f"repositories.{name}.base_branch must be a branch name"
                )
            remote_url = settings.get("remote_url", settings.get("url"))
            if not isinstance(remote_url, str) or not remote_url.strip():
                raise ValueError(
                    f"repositories.{name}.url or remote_url must be a nonempty Git URL"
                )
            if (
                "url" in settings
                and "remote_url" in settings
                and settings["url"] != remote_url
            ):
                raise ValueError(f"repositories.{name}.url and remote_url must match")

            command = self._validate_command(
                settings.get("test_command", default_command),
                f"repositories.{name}.test_command",
            )
            git = GitWorkspace(
                Path(local_path).expanduser(),
                base_branch,
                Path(workspace_root).expanduser(),
                remote_url,
                git_credentials=configured_git_credentials(
                    settings.get("credentials"), environment
                ),
            )
            self._repositories[name] = Repository(name, git, list(command))

    @staticmethod
    def _validate_command(command: object, field: str) -> list[str]:
        if (
            not isinstance(command, list)
            or not command
            or any(
                not isinstance(argument, str) or not argument.strip()
                for argument in command
            )
        ):
            raise ValueError(f"{field} must be a nonempty list of arguments")
        return command

    def repository(self, name: str) -> Repository:
        try:
            return self._repositories[name]
        except KeyError:
            raise ValueError(f"Unknown repository: {name}") from None

    def __contains__(self, name: str) -> bool:
        return name in self._repositories

    def __iter__(self) -> Iterator[str]:
        return iter(self._repositories)
