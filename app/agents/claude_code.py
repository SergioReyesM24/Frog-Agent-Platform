"""Claude Code endpoint settings shared by setup and CLI composition."""

from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

DEFAULT_ANTHROPIC_URL = "https://api.anthropic.com"


@dataclass(frozen=True)
class ClaudeCodeSettings:
    base_url: str | None = None
    model: str | None = None

    @classmethod
    def from_configuration(cls, value: object = None) -> "ClaudeCodeSettings":
        if value is None:
            return cls()
        if not isinstance(value, Mapping):
            raise TypeError("claude_code must be an object")
        if value.keys() - {"base_url", "model"}:
            raise ValueError("Unknown claude_code settings")
        model = value.get("model")
        if model is not None and (not isinstance(model, str) or not model or model.startswith("-")
                                  or len(model) > 200 or any(character.isspace() or ord(character) < 32 for character in model)):
            raise ValueError("claude_code.model must be a model identifier")
        url = value.get("base_url", DEFAULT_ANTHROPIC_URL)
        if not isinstance(url, str) or not url.strip():
            raise ValueError("claude_code.base_url must be an HTTP(S) endpoint")
        url = url.strip().rstrip("/")
        try:
            parsed = urlsplit(url)
            valid = parsed.scheme in {"http", "https"} and parsed.hostname and parsed.port != 0
        except ValueError:
            valid = False
        if (not valid or parsed.username is not None or parsed.password is not None
                or parsed.query or parsed.fragment or any(character.isspace() or ord(character) < 32 for character in url)):
            raise ValueError("claude_code.base_url must be an HTTP(S) endpoint without credentials, query or fragment")
        if parsed.path.endswith(("/v1/messages", "/v1/models")):
            raise ValueError("Usa la URL base de Claude Code, sin /v1/messages ni /v1/models")
        return cls(url, model)
