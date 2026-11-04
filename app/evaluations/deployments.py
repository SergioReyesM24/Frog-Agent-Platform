"""CI-scoped deployment identities, URL policy and credential separation."""
from datetime import UTC, datetime
from collections.abc import Mapping
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator


def deployment_url(value: str) -> str:
    parsed = urlsplit(value)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment):
        raise ValueError("El destino requiere una URL HTTP(S) sin credenciales ni parámetros")
    _ = parsed.port
    return value.rstrip("/")


class CIDeploymentSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    token_env: str = Field(pattern=r"^FROG_DEPLOYMENT_[A-Z0-9_]{1,100}$")
    url_templates: list[str] = Field(min_length=1, max_length=20)
    max_age_seconds: int = Field(default=3600, ge=60, le=86400)

    @field_validator("url_templates")
    @classmethod
    def templates(cls, values):
        for value in values:
            if len(value) > 2048:
                raise ValueError("La plantilla supera 2048 caracteres")
            rendered = value.replace("{pull_request}", "1").replace("{head_sha}", "a" * 40)
            if "{" in rendered or "}" in rendered:
                raise ValueError("Las plantillas solo admiten {pull_request} y {head_sha}")
            deployment_url(rendered)
        return values

    def allows(self, url, number, sha):
        return any(deployment_url(pattern.replace("{pull_request}", str(number)).replace("{head_sha}", sha)) == url
                   for pattern in self.url_templates)


class DeploymentIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(pattern=r"^[a-f0-9]{64}$")
    url: str = Field(max_length=2048)
    head_sha: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    image_digest: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    expires_at: str = Field(max_length=80)
    deployed_at: str = Field(max_length=80)

    @field_validator("url")
    @classmethod
    def valid_url(cls, value):
        return deployment_url(value)

    @field_validator("expires_at", "deployed_at")
    @classmethod
    def timestamp(cls, value):
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            raise ValueError("La caducidad requiere zona horaria")
        return parsed.astimezone(UTC).isoformat()

    def require_current(self):
        if datetime.fromisoformat(self.expires_at) <= datetime.now(UTC):
            raise ValueError("El despliegue del CI ha caducado")


class DeploymentNotification(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    repository: str = Field(min_length=1, max_length=200)
    environment: str = Field(min_length=1, max_length=100)
    deployment_id: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,200}$")
    pull_request: int = Field(ge=1)
    head_sha: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    url: str = Field(max_length=2048)
    image_digest: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    expires_at: str = Field(max_length=80)
    deployed_at: str = Field(max_length=80)

    @field_validator("url")
    @classmethod
    def valid_url(cls, value):
        return deployment_url(value)

    @field_validator("expires_at", "deployed_at")
    @classmethod
    def timestamp(cls, value):
        return DeploymentIdentity.timestamp(value)


def ci_credential_names(configuration):
    names = []
    for repository in configuration.get("repositories", {}).values():
        settings = repository.get("evaluation", {}) if isinstance(repository, Mapping) else {}
        for target in settings.get("environments", {}).values():
            ci = target.get("ci") if isinstance(target, Mapping) else None
            if isinstance(ci, Mapping) and isinstance(ci.get("token_env"), str):
                names.append(ci["token_env"])
    return names


def validate_ci_credentials(configuration, environment):
    names = ci_credential_names(configuration)
    if len(names) != len(set(names)):
        raise ValueError("Cada entorno CI requiere su propia referencia de credencial")
    for name in names:
        token = environment.get(name)
        if not token or len(token) < 32 or any(c.isspace() for c in token):
            raise ValueError("Configura una credencial CI exclusiva de al menos 32 caracteres")
        if any(value == token for key, value in environment.items() if key != name):
            raise ValueError("La credencial CI debe ser distinta de las demás credenciales")
