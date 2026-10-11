"""Validation and typed view of the optional evidence configuration block."""

import math
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qsl, urlsplit

_ENVIRONMENT_VARIABLE = re.compile(r"^ELASTIC_[A-Za-z0-9_]+$")
_FIELD_NAME = re.compile(r"^[A-Za-z_@][A-Za-z0-9_@.-]*$")
_IDENTIFIER_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")
_ENVIRONMENTS = {"dev", "pre", "pro"}
_CREDENTIAL_QUERY_PART = re.compile(
    r"(?:^|_)(?:token|api_key|apikey|password|passwd|secret|authorization|auth)(?:$|_)"
)
_SOURCE_KEYS = {
    "type",
    "url",
    "urls",
    "index",
    "token_env",
    "auth_scheme",
    "verify_tls",
    "identifier_mapping",
    "static_filters",
    "timestamp_field",
    "lookback_hours",
    "max_records",
    "human_url",
    "timeout_seconds",
    "path",
}


@dataclass(frozen=True)
class ElasticSourceConfig:
    type: Literal["elasticsearch"]
    url: str
    index: str
    token_env: str | None = field(repr=False)
    identifier_mapping: dict[str, str]
    username_env: str | None = field(default=None, repr=False)
    password_env: str | None = field(default=None, repr=False)
    urls: dict[str, str] = field(default_factory=dict, repr=False)
    static_filters: dict[str, str | int | float | bool] = field(default_factory=dict)
    timestamp_field: str = "@timestamp"
    lookback_hours: float = 72
    max_records: int = 100
    human_url: str | None = None
    timeout_seconds: float = 10
    auth_scheme: Literal["bearer", "api_key", "basic"] = "bearer"
    verify_tls: bool = True

    def for_environment(self, environment: str) -> "ElasticSourceConfig | None":
        """Return this source configured for an environment, if it has a URL."""
        if not self.urls:
            return self
        url = self.urls.get(environment)
        if url is None:
            return None
        if self.auth_scheme != "basic":
            return replace(self, url=url)
        prefix = f"ELASTIC_{environment.upper()}"
        return replace(
            self,
            url=url,
            username_env=f"{prefix}_USERNAME",
            password_env=f"{prefix}_PASSWORD",
        )


@dataclass(frozen=True)
class JsonFileSourceConfig:
    type: Literal["json_file"]
    path: Path
    identifier_mapping: dict[str, str]
    max_records: int = 100


@dataclass(frozen=True)
class EvidenceConfig:
    identifier_patterns: dict[str, list[str]] = field(default_factory=dict)
    projects: dict[str, str] = field(default_factory=dict)
    sources: dict[str, ElasticSourceConfig | JsonFileSourceConfig] = field(default_factory=dict)


def load_evidence_config(config: dict[str, Any]) -> EvidenceConfig:
    """Validate and parse the optional ``evidence`` block from app config.

    An absent block is an empty configuration so existing installations can
    use the application before configuring evidence sources.
    """
    if not isinstance(config, dict):
        raise TypeError("Configuration must be an object")
    if "evidence" not in config:
        return EvidenceConfig()

    block = _mapping(config["evidence"], "evidence")
    _known_keys(block, {"identifier_patterns", "projects", "sources"}, "evidence")

    patterns = _parse_patterns(block.get("identifier_patterns", {}))
    sources = _parse_sources(block.get("sources", {}), set(patterns))
    projects = _parse_projects(block.get("projects", {}), set(sources))
    return EvidenceConfig(patterns, projects, sources)


def _parse_patterns(value: Any) -> dict[str, list[str]]:
    mapping = _mapping(value, "evidence.identifier_patterns")
    patterns: dict[str, list[str]] = {}
    for identifier, expressions in mapping.items():
        path = f"evidence.identifier_patterns.{identifier}"
        _identifier_name(identifier, path)
        if not isinstance(expressions, list) or not expressions:
            raise ValueError(f"{path} must be a non-empty list of regular expressions")
        validated: list[str] = []
        for index, expression in enumerate(expressions):
            expression_path = f"{path}[{index}]"
            if not isinstance(expression, str) or not expression:
                raise ValueError(f"{expression_path} must be a non-empty string")
            try:
                compiled = re.compile(expression)
            except re.error as exc:
                raise ValueError(f"{expression_path} is invalid: {exc}") from exc
            if "value" not in compiled.groupindex:
                raise ValueError(f"{expression_path} must define a named 'value' group")
            validated.append(expression)
        patterns[identifier] = validated
    return patterns


def _parse_sources(
    value: Any, known_identifiers: set[str]
) -> dict[str, ElasticSourceConfig | JsonFileSourceConfig]:
    mapping = _mapping(value, "evidence.sources")
    sources: dict[str, ElasticSourceConfig | JsonFileSourceConfig] = {}
    for name, source_value in mapping.items():
        path = f"evidence.sources.{name}"
        _nonblank(name, "evidence.sources key")
        source = _mapping(source_value, path)
        source_type = source.get("type", "elasticsearch")
        if source_type == "json_file":
            _known_keys(source, {"type", "path", "identifier_mapping", "max_records"}, path)
            source_path = Path(_nonblank(source.get("path"), f"{path}.path"))
            identifier_mapping = _parse_identifier_mapping(
                source.get("identifier_mapping"),
                known_identifiers,
                f"{path}.identifier_mapping",
            )
            max_records = _positive_integer(
                source.get("max_records", 100), f"{path}.max_records"
            )
            sources[name] = JsonFileSourceConfig(
                "json_file", source_path, identifier_mapping, max_records
            )
            continue
        if source_type != "elasticsearch":
            raise ValueError(f"{path}.type must be 'elasticsearch' or 'json_file'")
        _known_keys(source, _SOURCE_KEYS - {"path"}, path)

        url, urls = _source_urls(source, path)
        assert url is not None
        index = _nonblank(source.get("index"), f"{path}.index")
        auth_scheme = source.get("auth_scheme", "bearer")
        if auth_scheme not in ("bearer", "api_key", "basic"):
            raise ValueError(
                f"{path}.auth_scheme must be 'bearer', 'api_key', or 'basic'"
            )

        token_env: str | None
        username_env: str | None = None
        password_env: str | None = None
        if auth_scheme == "basic":
            if "token_env" in source:
                raise ValueError(f"{path}.token_env is not used with basic auth")
            token_env = None
            if urls:
                username_env = "ELASTIC_PRO_USERNAME"
                password_env = "ELASTIC_PRO_PASSWORD"
            else:
                username_env = "ELASTIC_USERNAME"
                password_env = "ELASTIC_PASSWORD"
        else:
            token_env = _nonblank(source.get("token_env"), f"{path}.token_env")
            if not _ENVIRONMENT_VARIABLE.fullmatch(token_env):
                raise ValueError(
                    f"{path}.token_env must be an ELASTIC_ environment variable name"
                )
        verify_tls = source.get("verify_tls", True)
        if not isinstance(verify_tls, bool):
            raise TypeError(f"{path}.verify_tls must be a boolean")

        identifier_mapping = _parse_identifier_mapping(
            source.get("identifier_mapping"),
            known_identifiers,
            f"{path}.identifier_mapping",
        )
        static_filters = _parse_static_filters(
            source.get("static_filters", {}), f"{path}.static_filters"
        )
        timestamp_field = _field_name(
            source.get("timestamp_field", "@timestamp"), f"{path}.timestamp_field"
        )
        lookback_hours = _positive_number(
            source.get("lookback_hours", 72), f"{path}.lookback_hours"
        )
        max_records = _positive_integer(
            source.get("max_records", 100), f"{path}.max_records"
        )
        human_url = _url(source.get("human_url"), f"{path}.human_url", required=False)
        timeout_seconds = _positive_number(
            source.get("timeout_seconds", 10), f"{path}.timeout_seconds"
        )

        sources[name] = ElasticSourceConfig(
            type="elasticsearch",
            url=url,
            index=index,
            token_env=token_env,
            username_env=username_env,
            password_env=password_env,
            urls=urls,
            auth_scheme=auth_scheme,
            verify_tls=verify_tls,
            identifier_mapping=identifier_mapping,
            static_filters=static_filters,
            timestamp_field=timestamp_field,
            lookback_hours=lookback_hours,
            max_records=max_records,
            human_url=human_url,
            timeout_seconds=timeout_seconds,
        )
    return sources


def _source_urls(source: dict[str, Any], path: str) -> tuple[str, dict[str, str]]:
    if "url" in source and "urls" in source:
        raise ValueError(f"{path} must define either url or urls, not both")
    if "urls" not in source:
        url = _url(source.get("url"), f"{path}.url", required=True)
        assert url is not None
        return url, {}

    values = _mapping(source["urls"], f"{path}.urls")
    _known_keys(values, _ENVIRONMENTS, f"{path}.urls")
    if "pro" not in values:
        raise ValueError(f"{path}.urls must define 'pro' as the default environment")
    urls: dict[str, str] = {}
    for environment, value in values.items():
        url = _url(value, f"{path}.urls.{environment}", required=True)
        assert url is not None
        urls[environment] = url
    return urls["pro"], urls


def _parse_identifier_mapping(
    value: Any, known_identifiers: set[str], path: str
) -> dict[str, str]:
    mapping = _mapping(value, path)
    if not mapping:
        raise ValueError(f"{path} must contain at least one identifier mapping")
    result: dict[str, str] = {}
    for identifier, field_name in mapping.items():
        _identifier_name(identifier, f"{path} key")
        if identifier not in known_identifiers:
            raise ValueError(f"{path}.{identifier} has no matching identifier pattern")
        result[identifier] = _field_name(field_name, f"{path}.{identifier}")
    return result


def _parse_static_filters(value: Any, path: str) -> dict[str, str | int | float | bool]:
    mapping = _mapping(value, path)
    filters: dict[str, str | int | float | bool] = {}
    for name, expected in mapping.items():
        _field_name(name, f"{path} key")
        if isinstance(expected, (str, bool, int)) or (
            isinstance(expected, float) and math.isfinite(expected)
        ):
            filters[name] = expected
        else:
            raise ValueError(f"{path}.{name} must be a string, number, or boolean")
    return filters


def _parse_projects(value: Any, source_names: set[str]) -> dict[str, str]:
    mapping = _mapping(value, "evidence.projects")
    projects: dict[str, str] = {}
    for project, source_name in mapping.items():
        path = f"evidence.projects.{project}"
        _nonblank(project, "evidence.projects key")
        source_name = _nonblank(source_name, path)
        if source_name not in source_names:
            raise ValueError(f"{path} references unknown source '{source_name}'")
        projects[project] = source_name
    return projects


def _mapping(value: Any, path: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TypeError(f"{path} must be an object")
    return value


def _known_keys(value: dict[str, Any], allowed: set[str], path: str) -> None:
    unknown = value.keys() - allowed
    if unknown:
        raise ValueError(
            f"{path} contains unknown key(s): {', '.join(sorted(unknown))}"
        )


def _nonblank(value: Any, path: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{path} must be a non-empty string")
    return value


def _identifier_name(value: Any, path: str) -> str:
    name = _nonblank(value, path)
    if not _IDENTIFIER_NAME.fullmatch(name):
        raise ValueError(f"{path} must be a valid identifier name")
    return name


def _field_name(value: Any, path: str) -> str:
    name = _nonblank(value, path)
    if not _FIELD_NAME.fullmatch(name):
        raise ValueError(f"{path} must be a valid Elasticsearch field name")
    return name


def _positive_number(value: Any, path: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{path} must be a number")
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{path} must be a positive number")
    return number


def _positive_integer(value: Any, path: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{path} must be a positive integer")
    return value


def _url(value: Any, path: str, *, required: bool) -> str | None:
    if value is None and not required:
        return None
    url = _nonblank(value, path)
    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname
    except ValueError as exc:
        raise ValueError(f"{path} must be a valid HTTP(S) URL") from exc
    if (
        parsed.scheme not in {"http", "https"}
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError(f"{path} must be an HTTP(S) URL without embedded credentials")
    is_base_url = path.endswith(".url") or ".urls." in path
    if is_base_url and (parsed.query or parsed.fragment):
        raise ValueError(f"{path} must be a base URL without query or fragment")
    query_parts = parse_qsl(parsed.query, keep_blank_values=True)
    if "?" in parsed.fragment:
        query_parts.extend(
            parse_qsl(parsed.fragment.split("?", 1)[1], keep_blank_values=True)
        )
    if any(
        _CREDENTIAL_QUERY_PART.search(name.lower().replace("-", "_"))
        for name, _value in query_parts
    ):
        raise ValueError(f"{path} must not include credential query parameters")
    return url.rstrip("/") if is_base_url else url
