"""Portable worker settings shared by both remote review runtimes."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.runtime.input import validate_control_plane_url


class RemoteReviewSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    image: str = "frog-agent-runner:latest"
    control_plane_url: str = "http://host.docker.internal:8000"
    timeout_seconds: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    git_credentials: dict[str, str] | None = None

    @model_validator(mode="after")
    def validate_worker_settings(self):
        validate_control_plane_url(self.control_plane_url)
        if not self.image.strip():
            raise ValueError("Review worker image must be nonempty")
        if self.git_credentials is not None:
            if self.git_credentials.keys() != {"username_env", "password_env"}:
                raise ValueError("review_runner.git_credentials requires username_env and password_env")
            for name in self.git_credentials.values():
                _validate_environment_name(name)
            if len(set(self.git_credentials.values())) != 2:
                raise ValueError("Review Git username and password variables must differ")
        return self



def _validate_repository_url(value: str) -> None:
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Remote PR review requires a portable HTTPS repository URL")


def _validate_environment_name(name: str) -> None:
    if not isinstance(name, str) or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) is None:
        raise ValueError("Review runtime environment names must be valid identifiers")
