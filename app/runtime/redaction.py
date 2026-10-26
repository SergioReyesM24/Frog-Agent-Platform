"""Central registry for secret values and output redaction rules."""

import os
import re
import threading
from collections.abc import Callable, Mapping

from app.configuration import BOOTSTRAP_SECRET_ENV_NAMES

CONTROL_ENV_PREFIXES = (
    "JIRA_",
    "BITBUCKET_",
    "ELASTIC_",
    "GITHUB_",
    "LINEAR_",
)
PACKAGE_ENV_PREFIXES = ("JFROG_", "ARTIFACTORY_", "PIP_", "UV_")
SECRET_ENV_SUFFIXES = (
    "_TOKEN",
    "_PASSWORD",
    "_SECRET",
    "_API_KEY",
    "_ACCESS_KEY",
    "_PRIVATE_KEY",
)
_EXPLICIT_SECRET_NAMES = BOOTSTRAP_SECRET_ENV_NAMES | {
    "GIT_USERNAME",
    "GIT_PASSWORD",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
}


class RedactionRegistry:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._secrets: dict[str, set[str]] = {}
        self._filters: list[Callable[[str], str]] = []
        self._environment_names: set[str] = set()
        self._authentication_names: set[str] = set()

    def register_authentication_environment(
        self, source: Mapping[str, str], *, names: tuple[str, ...], purpose: str
    ) -> None:
        """Remember adapter authentication names that repository code must not receive."""
        with self._lock:
            self._authentication_names.update(names)
        self.register_environment(source, names=names, purpose=purpose)

    def authentication_environment_names(self) -> frozenset[str]:
        with self._lock:
            return frozenset(self._authentication_names)

    def register_secret(self, value: str | None, *, purpose: str) -> None:
        if value:
            with self._lock:
                self._secrets.setdefault(value, set()).add(purpose)

    def register_environment(
        self,
        source: Mapping[str, str] | None = None,
        *,
        names: tuple[str, ...] = (),
        prefixes: tuple[str, ...] = (),
        purpose: str,
    ) -> None:
        values = os.environ if source is None else source
        with self._lock:
            self._environment_names.update(names)
        for name, value in values.items():
            if name in names or name.startswith(prefixes):
                with self._lock:
                    self._environment_names.add(name)
                self.register_secret(value, purpose=purpose)

    def secret_environment_names(self) -> frozenset[str]:
        with self._lock:
            return frozenset(self._environment_names)

    def register_filter(self, callback: Callable[[str], str]) -> None:
        with self._lock:
            if callback not in self._filters:
                self._filters.append(callback)

    def redact(self, output: str, remote_url: str | None = None) -> str:
        with self._lock:
            secrets = tuple(self._secrets)
            filters = tuple(self._filters)
        if remote_url:
            output = output.replace(remote_url, "[remote URL redacted]")
        for secret in sorted(secrets, key=len, reverse=True):
            if secret:
                output = output.replace(secret, "[redacted]")
        output = re.sub(r"https?://[^\s\x27\x22<>]+", "[remote URL redacted]", output)
        for callback in filters:
            output = callback(output)
        return output


redactions = RedactionRegistry()


def register_configured_environment(
    source: Mapping[str, str] | None = None, *, purpose: str
) -> None:
    """Register configured integration and credential values for redaction."""
    values = os.environ if source is None else source
    names = _EXPLICIT_SECRET_NAMES | {
        name
        for name in values
        if name.endswith(SECRET_ENV_SUFFIXES) or name.endswith("_USERNAME")
    }
    redactions.register_environment(
        values,
        names=tuple(names),
        prefixes=CONTROL_ENV_PREFIXES + PACKAGE_ENV_PREFIXES,
        purpose=purpose,
    )


def redact_output(output: str, remote_url: str | None = None) -> str:
    register_configured_environment(purpose="output redaction")
    return redactions.redact(output, remote_url)
