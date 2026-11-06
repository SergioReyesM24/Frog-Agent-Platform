"""Resolve repository Python indexes without persisting authenticated URLs."""

import re
from collections.abc import Mapping
from ipaddress import ip_address
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

from app.runtime.environment import repository_setup_environment
from app.runtime.redaction import PACKAGE_ENV_PREFIXES, redactions


def configured_python_package_indexes(
    configuration: Mapping[str, Any],
    repository: str | None = None,
) -> list[dict[str, str]]:
    """A repository's complete list overrides the installation's list."""
    raw = configuration.get("python_package_indexes", [])
    repositories = configuration.get("repositories", {})
    if repository is not None and isinstance(repositories, Mapping):
        settings = repositories.get(repository)
        if isinstance(settings, Mapping) and "python_package_indexes" in settings:
            raw = settings["python_package_indexes"]
    if not isinstance(raw, list):
        raise TypeError("python_package_indexes must be a list")
    result = []
    for entry in raw:
        if not isinstance(entry, Mapping) or entry.keys() - {
            "url",
            "username_env",
            "password_env",
        }:
            raise ValueError(
                "Python package indexes accept url, username_env and password_env"
            )
        url = entry.get("url")
        if not isinstance(url, str) or any(character.isspace() for character in url):
            raise ValueError(
                "Python package index URL must be an HTTPS URL without whitespace"
            )
        try:
            parsed = urlsplit(url)
            host = parsed.hostname or ""
            try:
                ip_address(host)
                valid_host = True
            except ValueError:
                valid_host = bool(host) and all(
                    re.fullmatch(r"(?!-)[A-Za-z0-9-]{1,63}(?<!-)", label)
                    for label in host.encode("idna")
                    .decode("ascii")
                    .rstrip(".")
                    .split(".")
                )
            valid = (
                parsed.scheme == "https"
                and valid_host
                and parsed.username is None
                and parsed.password is None
                and not parsed.query
                and not parsed.fragment
            )
            _ = parsed.port
        except (ValueError, UnicodeError):
            valid = False
        if not valid:
            raise ValueError(
                "Python package index URL must use HTTPS without inline credentials, query or fragment"
            )
        index = {"url": url.rstrip("/")}
        if ("username_env" in entry) != ("password_env" in entry):
            raise ValueError(
                "Python package index authentication requires both credential references"
            )
        for key in ("username_env", "password_env"):
            if key not in entry:
                continue
            name = entry[key]
            if (
                not isinstance(name, str)
                or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name)
                or not name.startswith(PACKAGE_ENV_PREFIXES)
            ):
                raise ValueError(
                    "Python package index credentials must reference PIP_, UV_, JFROG_ or ARTIFACTORY_ variables"
                )
            index[key] = name
        result.append(index)
    return result


def python_package_index_credentials(
    configuration: Mapping[str, Any],
    repository: str | None = None,
) -> set[str]:
    """Credential names needed by the selected repository's installation step."""
    return {
        index[key]
        for index in configured_python_package_indexes(configuration, repository)
        for key in ("username_env", "password_env")
        if key in index
    }


def python_package_index_environment(
    configuration: Mapping[str, Any],
    repository: str,
    source: Mapping[str, str],
) -> dict[str, str]:
    """Inject indexes into pip/uv only for setup; credentials remain in memory."""
    environment = repository_setup_environment(source)
    urls = []
    for index in configured_python_package_indexes(configuration, repository):
        url = index["url"]
        if "username_env" in index:
            values = []
            for key in ("username_env", "password_env"):
                name = index[key]
                value = environment.get(name)
                if not value or any(character in value for character in "\r\n\0"):
                    raise ValueError(
                        f"Python package index credential {name} is missing or invalid"
                    )
                redactions.register_secret(
                    value, purpose="Python package index authentication"
                )
                values.append(quote(value, safe=""))
            parsed = urlsplit(url)
            url = urlunsplit(
                (
                    parsed.scheme,
                    f"{values[0]}:{values[1]}@{parsed.netloc}",
                    parsed.path,
                    "",
                    "",
                )
            )
            redactions.register_secret(
                url, purpose="Authenticated Python package index URL"
            )
        urls.append(url)
    if urls:
        for name in ("PIP_EXTRA_INDEX_URL", "UV_EXTRA_INDEX_URL"):
            previous = environment.get(name)
            environment[name] = " ".join([*urls, *([previous] if previous else [])])
    return environment
