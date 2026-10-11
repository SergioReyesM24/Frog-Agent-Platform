"""Neutral credentials and askpass support for authenticated Git commands."""

import os
import re
import shutil
import stat
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from app.runtime.environment import repository_command_environment
from app.runtime.redaction import redactions


@dataclass(frozen=True)
class GitCredentials:
    username: str
    password: str = field(repr=False)


class GitCredentialSource(Protocol):
    @property
    def username(self) -> str: ...

    @property
    def password(self) -> str: ...


def configured_git_credentials(
    settings: object, environment: Mapping[str, str]
) -> GitCredentials | None:
    """Resolve explicit Git authentication without knowing the repository host."""
    if settings is None:
        return None
    if not isinstance(settings, Mapping):
        raise TypeError("Git credentials must be an object")
    if settings.keys() != {"username_env", "password_env"}:
        raise ValueError("Git credentials require username_env and password_env")
    names = tuple(settings[key] for key in ("username_env", "password_env"))
    if any(not isinstance(name, str) or not name.isidentifier() for name in names):
        raise ValueError("Git credential environment names must be valid identifiers")
    redactions.register_authentication_environment(
        environment, names=names, purpose="Repository Git authentication"
    )
    username, password = (environment.get(name) for name in names)
    if not username or not password:
        raise ValueError(
            "Configured Git credential environment variables must be nonempty"
        )
    return GitCredentials(username, password)


@contextmanager
def git_auth_environment(credentials: GitCredentialSource) -> Iterator[dict[str, str]]:
    """Expose credentials to Git without putting them in URLs or shell source."""
    windows = os.name == "nt"
    if windows:
        helper_directory = Path(tempfile.mkdtemp(prefix="orchestrator-git-askpass-"))
        credential_helper = helper_directory / "credential_helper.vbs"
        descriptor = None
    else:
        descriptor, filename = tempfile.mkstemp(
            prefix="orchestrator-git-askpass-", suffix=".sh", text=True
        )
        askpass = Path(filename)
        helper_directory = None
        credential_helper = None
    try:
        if windows:
            # Git's credential protocol carries the request over stdin. This avoids
            # passing its URL-bearing prompt through cmd.exe argument expansion.
            assert credential_helper is not None
            credential_helper.write_text(
                'Set shell = CreateObject("WScript.Shell")\r\n'
                'WScript.StdOut.WriteLine "username=" & shell.Environment("PROCESS")("GIT_USERNAME")\r\n'
                'WScript.StdOut.WriteLine "password=" & shell.Environment("PROCESS")("GIT_PASSWORD")\r\n'
                "WScript.StdOut.WriteLine\r\n",
                encoding="utf-8",
                newline="",
            )
        else:
            assert descriptor is not None
            with os.fdopen(descriptor, "w", newline="\n") as handle:
                handle.write("#!/bin/sh\n")
                handle.write(
                    'case "$1" in *Username*) printf "%s\\n" "$GIT_USERNAME" ;; '
                    '*) printf "%s\\n" "$GIT_PASSWORD" ;; esac\n'
                )
            askpass.chmod(askpass.stat().st_mode | stat.S_IXUSR)
        environment = repository_command_environment()
        redactions.register_secret(credentials.username, purpose="Git authentication")
        redactions.register_secret(credentials.password, purpose="Git authentication")
        environment.update(
            {
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_USERNAME": credentials.username,
                "GIT_PASSWORD": credentials.password,
            }
        )
        if windows:
            # Environment config has higher priority than global/system Git config.
            # An empty first helper resets configured helpers before ours is added.
            assert credential_helper is not None
            for name in tuple(environment):
                if (
                    name == "GIT_ASKPASS"
                    or name in {"GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS"}
                    or re.fullmatch(r"GIT_CONFIG_(?:KEY|VALUE)_\d+", name)
                ):
                    environment.pop(name)
            command = f'!cscript.exe //nologo "{credential_helper.as_posix()}"'
            environment.update(
                {
                    "GIT_CONFIG_COUNT": "2",
                    "GIT_CONFIG_KEY_0": "credential.helper",
                    "GIT_CONFIG_VALUE_0": "",
                    "GIT_CONFIG_KEY_1": "credential.helper",
                    "GIT_CONFIG_VALUE_1": command,
                }
            )
        else:
            environment["GIT_ASKPASS"] = str(askpass)
        yield environment
    finally:
        if helper_directory is not None:
            shutil.rmtree(helper_directory, ignore_errors=True)
        else:
            with suppress(FileNotFoundError):
                askpass.unlink()
