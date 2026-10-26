"""Build child environments without forwarding orchestration or registry secrets."""

import os
import re
from collections.abc import Mapping

from app.configuration import BOOTSTRAP_ENV_NAMES
from app.runtime.redaction import (
    CONTROL_ENV_PREFIXES,
    PACKAGE_ENV_PREFIXES,
    SECRET_ENV_SUFFIXES,
    redactions,
    register_configured_environment,
)

_GIT_CREDENTIALS = {"GIT_USERNAME", "GIT_PASSWORD"}


def _environment_without(
    source: Mapping[str, str], prefixes: tuple[str, ...], names: set[str]
) -> dict[str, str]:
    return {
        name: value
        for name, value in source.items()
        if not name.startswith(prefixes) and name not in names
    }


def _register_environment_secrets(source: Mapping[str, str]) -> None:
    register_configured_environment(
        source, purpose="repository child process filtering"
    )


def _secret_names(source: Mapping[str, str]) -> set[str]:
    return set(redactions.secret_environment_names()) | {
        name
        for name in source
        if name.endswith((*SECRET_ENV_SUFFIXES, "_USERNAME"))
        or name in {"OPENAI_API_KEY", "ANTHROPIC_API_KEY"}
    }


def repository_setup_environment(
    source: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Keep package registry credentials for dependency installation only."""
    values = os.environ if source is None else source
    _register_environment_secrets(values)
    package_credentials = {name for name in values if name.startswith(PACKAGE_ENV_PREFIXES)}
    environment = _environment_without(
        values,
        CONTROL_ENV_PREFIXES,
        _GIT_CREDENTIALS | (_secret_names(values) - package_credentials) | BOOTSTRAP_ENV_NAMES,
    )
    package_index = environment.pop("PIP_INDEX_URL", None)
    if (
        package_index
        and not environment.get("UV_DEFAULT_INDEX")
        and not environment.get("UV_INDEX_URL")
    ):
        environment["UV_DEFAULT_INDEX"] = package_index
    extra_indexes = environment.pop("PIP_EXTRA_INDEX_URL", None)
    if extra_indexes and not environment.get("UV_EXTRA_INDEX_URL"):
        environment["UV_EXTRA_INDEX_URL"] = extra_indexes
    return environment


def repository_command_environment(
    source: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Run commands without integration, API, or package registry secrets."""
    values = os.environ if source is None else source
    _register_environment_secrets(values)
    return _environment_without(
        values,
        CONTROL_ENV_PREFIXES + PACKAGE_ENV_PREFIXES,
        _GIT_CREDENTIALS | _secret_names(values) | BOOTSTRAP_ENV_NAMES,
    )


def agent_environment(
    source: Mapping[str, str] | None = None,
    *, credential_names: tuple[str, ...] = (),
) -> dict[str, str]:
    """Expose only the authentication credentials declared by the CLI adapter."""
    values = os.environ if source is None else source
    environment = repository_command_environment(values)
    for name in credential_names:
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name)
            or name.startswith(CONTROL_ENV_PREFIXES + PACKAGE_ENV_PREFIXES)
            or name in _GIT_CREDENTIALS
            or name in BOOTSTRAP_ENV_NAMES
        ):
            raise ValueError("Agent authentication must not use orchestration or package credentials")
        if name in values:
            environment[name] = values[name]
            redactions.register_authentication_environment(values, names=(name,), purpose="Agent backend authentication")
    return environment
