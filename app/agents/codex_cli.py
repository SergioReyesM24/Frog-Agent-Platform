"""Provider settings used to launch Codex CLI without persisting API keys."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit, urlunsplit


@dataclass(frozen=True)
class CodexCliSettings:
    provider: Literal["openai", "azure"] = "openai"
    model: str | None = None
    base_url: str | None = None

    @classmethod
    def from_configuration(cls, value: object = None) -> CodexCliSettings:
        if value is None:
            return cls()
        if not isinstance(value, Mapping):
            raise ValueError("codex_cli must be an object")
        unknown = value.keys() - {"provider", "model", "base_url"}
        if unknown:
            raise ValueError(f"Unknown codex_cli settings: {sorted(unknown)}")
        provider = value.get("provider", "openai")
        if provider == "openai":
            model = value.get("model")
            if model is None:
                return cls()
            if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]+", model.strip()):
                raise ValueError("codex_cli.model must be a model identifier")
            return cls(model=model.strip())
        if provider != "azure":
            raise ValueError("codex_cli.provider must be openai or azure")

        model = value.get("model")
        if (
            not isinstance(model, str)
            or not model.strip()
            or not re.fullmatch(r"[A-Za-z0-9_.-]+", model.strip())
        ):
            raise ValueError("codex_cli.model must be a deployment name")
        base_url = _azure_base_url(value.get("base_url"))
        return cls(provider="azure", model=model.strip(), base_url=base_url)

    @property
    def credential_environment(self) -> str:
        return (
            "AZURE_OPENAI_API_KEY"
            if self.provider == "azure"
            else "OPENAI_API_KEY"
        )

    def config_overrides(self) -> tuple[str, ...]:
        # Codex needs its provider key in its own environment, but shell tools
        # should not inherit variables named like credentials into transcripts.
        values: tuple[tuple[str, str | bool], ...] = (
            ("shell_environment_policy.ignore_default_excludes", False),
        )
        if self.model is not None:
            values += (("model", self.model),)
        if self.provider == "azure":
            assert self.model is not None and self.base_url is not None
            values += (
                ("model_provider", "azure"),
                ("model_providers.azure.name", "Azure OpenAI"),
                ("model_providers.azure.base_url", self.base_url),
                ("model_providers.azure.env_key", self.credential_environment),
                ("model_providers.azure.wire_api", "responses"),
                ("model_providers.azure.requires_openai_auth", False),
            )
        return tuple(
            argument
            for key, value in values
            for argument in ("-c", f"{key}={_toml_value(value)}")
        )


def _azure_base_url(value: object) -> str:
    if not isinstance(value, str) or value != value.strip():
        raise ValueError("codex_cli.base_url must be a valid Azure endpoint")
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("codex_cli.base_url must be an HTTPS Azure endpoint")
    path = parsed.path.rstrip("/")
    if path not in {"", "/openai/v1"}:
        raise ValueError(
            "codex_cli.base_url must be a resource URL or end in /openai/v1"
        )
    return urlunsplit(
        (parsed.scheme, parsed.netloc, path or "/openai/v1", "", "")
    )


def _toml_value(value: str | bool) -> str:
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    return str(value).lower()
