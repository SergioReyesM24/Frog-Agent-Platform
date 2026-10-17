"""Local first-run configuration for the supported CLI and integrations."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from app.agents.codex_cli import CodexCliSettings
from app.configuration import load_configuration
from app.repositories.git.auth import GitCredentials, git_auth_environment
from app.runtime.redaction import redact_output, redactions
from app.web.presentation import platform_page

_CLI_COMMANDS = {
    "codex_cli": ("codex", ("login", "status")),
    "claude_code": ("claude", ("auth", "status")),
}
_ROLES = ("implementer", "investigator", "test_writer", "reviewer")
_DEFAULT_JIRA_URL = "https://your-domain.atlassian.net"
_DEFAULT_BITBUCKET_URL = "https://bitbucket.example.com"
_DEFAULT_LINEAR_URL = "https://api.linear.app/graphql"
_DEFAULT_GITHUB_API_URL = "https://api.github.com"


def create_setup_router(config_path: Path, repository_actions=None) -> APIRouter:
    router = APIRouter()
    static_dir = Path(__file__).with_name("static")
    if static_dir.is_dir():
        router.mount(
            "/assets", StaticFiles(directory=static_dir / "assets"), name="setup-assets"
        )

    @router.get("/setup", response_class=HTMLResponse)
    def setup_page() -> HTMLResponse:
        index = static_dir / "index.html"
        if not index.is_file():
            raise HTTPException(status_code=503, detail="Setup frontend is not built")
        return platform_page(index, section="setup")

    @router.get("/api/setup/options")
    def setup_options() -> dict[str, Any]:
        configuration = _existing_configuration(config_path)
        jira = configuration.get("jira", {})
        bitbucket = configuration.get("bitbucket", {})
        linear = configuration.get("linear", {})
        github = configuration.get("github", {})
        repositories = configuration.get("repositories", {})
        repository_items = _repository_items(config_path, configuration)
        repository_name = (
            next(iter(repositories), "my-repository")
            if isinstance(repositories, dict)
            else "my-repository"
        )
        repository = (
            repositories.get(repository_name, {})
            if isinstance(repositories, dict)
            else {}
        )
        agents = configuration.get("agents", {})
        selected_cli = "codex_cli"
        if isinstance(agents, dict):
            selected = agents.get("implementer", {})
            if isinstance(selected, dict) and selected.get("backend") in _CLI_COMMANDS:
                selected_cli = selected["backend"]
        codex_settings = configuration.get("codex_cli", {})
        if not isinstance(codex_settings, dict):
            codex_settings = {}
        return {
            "config_exists": config_path.is_file(),
            "config_path": str(config_path),
            "workspace_root": configuration.get("workspace_root", "./workspaces"),
            "repository": {
                "name": repository_name,
                "local_path": repository.get(
                    "local_path", "./repositories/my-repository"
                )
                if isinstance(repository, dict)
                else "./repositories/my-repository",
                "url": repository.get(
                    "url",
                    repository.get(
                        "remote_url", "https://github.com/company/repository.git"
                    ),
                )
                if isinstance(repository, dict)
                else "https://github.com/company/repository.git",
                "base_branch": repository.get("base_branch", "main")
                if isinstance(repository, dict)
                else "main",
                "credentials_configured": _repository_credentials_configured(
                    config_path, repository
                ),
            },
            "repositories": repository_items,
            "cli": {
                name: {"installed": shutil.which(executable) is not None}
                for name, (executable, _) in _CLI_COMMANDS.items()
            },
            "selected_cli": selected_cli,
            "codex_cli": {
                "provider": codex_settings.get("provider", "openai"),
                "base_url": codex_settings.get("base_url", ""),
                "model": codex_settings.get("model", ""),
                "azure_credentials_configured": bool(
                    _existing_env(config_path, "AZURE_OPENAI_API_KEY")
                ),
            },
            "jira": {
                "enabled": isinstance(jira, dict) and "jira" in configuration,
                "base_url": _clean_url(
                    _existing_env(config_path, "JIRA_URL") or _DEFAULT_JIRA_URL,
                    _DEFAULT_JIRA_URL,
                ),
                "project_key": _first_jira_project(configuration),
                "repository": _jira_repository(configuration),
                "jql": jira.get("jql", "project = PROJECT")
                if isinstance(jira, dict)
                else "project = PROJECT",
                "ready_label": jira.get("ready_label", "agent-ready")
                if isinstance(jira, dict)
                else "agent-ready",
                "poll_interval_seconds": jira.get("poll_interval_seconds", 30)
                if isinstance(jira, dict)
                else 30,
                "credentials_configured": bool(
                    _existing_env(config_path, "JIRA_TOKEN")
                ),
            },
            "bitbucket": {
                "enabled": "bitbucket" in configuration,
                "base_url": _clean_url(
                    bitbucket.get("base_url")
                    or os.environ.get("BITBUCKET_URL")
                    or _DEFAULT_BITBUCKET_URL,
                    _DEFAULT_BITBUCKET_URL,
                )
                if isinstance(bitbucket, dict)
                else _DEFAULT_BITBUCKET_URL,
                "poll_interval_seconds": bitbucket.get("poll_interval_seconds", 60)
                if isinstance(bitbucket, dict)
                else 60,
                "credentials_configured": bool(
                    _existing_env(config_path, "BITBUCKET_API_TOKEN")
                    or _existing_env(config_path, "BITBUCKET_TOKEN")
                ),
                "username_configured": bool(
                    _existing_env(config_path, "BITBUCKET_USERNAME")
                    or _existing_env(config_path, "BITBUCKET_EMAIL")
                ),
            },
            "linear": {
                "enabled": "linear" in configuration,
                "endpoint": _clean_url(
                    linear.get("endpoint", _DEFAULT_LINEAR_URL), _DEFAULT_LINEAR_URL
                )
                if isinstance(linear, dict)
                else _DEFAULT_LINEAR_URL,
                "team_id": linear.get("team_id", "")
                if isinstance(linear, dict)
                else "",
                "project_id": linear.get("project_id", "")
                if isinstance(linear, dict)
                else "",
                "repository": _linear_repository(linear),
                "ready_label": linear.get("ready_label", "agent-ready")
                if isinstance(linear, dict)
                else "agent-ready",
                "poll_interval_seconds": linear.get("poll_interval_seconds", 30)
                if isinstance(linear, dict)
                else 30,
                "credentials_configured": bool(
                    _existing_env(config_path, "LINEAR_API_KEY")
                ),
            },
            "github": {
                "enabled": "github" in configuration,
                "api_url": _clean_url(
                    github.get("api_url", _DEFAULT_GITHUB_API_URL),
                    _DEFAULT_GITHUB_API_URL,
                )
                if isinstance(github, dict)
                else _DEFAULT_GITHUB_API_URL,
                "owner": github.get("owner", "") if isinstance(github, dict) else "",
                "repository": github.get("repository", "")
                if isinstance(github, dict)
                else "",
                "poll_interval_seconds": github.get("poll_interval_seconds", 60)
                if isinstance(github, dict)
                else 60,
                "credentials_configured": bool(
                    _existing_env(config_path, "GITHUB_TOKEN")
                ),
            },
            "capabilities": {
                "jira_board": "available",
                "linear_board": "available",
                "bitbucket_reviews": "available",
                "github_reviews": "available",
            },
        }

    @router.post("/api/setup/check-cli")
    def check_cli(body: dict[str, Any]) -> dict[str, Any]:
        name = body.get("backend")
        if name not in _CLI_COMMANDS:
            raise HTTPException(status_code=400, detail="CLI no reconocido")
        executable, auth_args = _CLI_COMMANDS[name]
        path = shutil.which(executable)
        if path is None:
            return {
                "installed": False,
                "authenticated": False,
                "message": f"No se encuentra {executable} en PATH.",
            }
        version = _run_cli((path, "--version"))
        if version[0] != 0:
            return {
                "installed": True,
                "authenticated": False,
                "message": "El CLI está instalado, pero no responde a --version.",
            }
        if name == "codex_cli" and body.get("codex_provider") == "azure":
            try:
                codex_settings = CodexCliSettings.from_configuration(
                    {
                        "provider": "azure",
                        "base_url": body.get("codex_base_url"),
                        "model": body.get("codex_model"),
                    }
                )
            except ValueError as error:
                raise HTTPException(status_code=400, detail=str(error)) from error
            api_key = _required_secret(
                body.get("azure_openai_api_key")
                or _existing_env(config_path, "AZURE_OPENAI_API_KEY"),
                "azure_openai_api_key",
            )
            redactions.register_secret(api_key, purpose="Azure OpenAI authentication")
            try:
                response = httpx.post(
                    f"{codex_settings.base_url}/responses",
                    headers={"api-key": api_key},
                    json={
                        "model": codex_settings.model,
                        "input": "Reply with OK.",
                        "max_output_tokens": 16,
                        "store": False,
                    },
                    timeout=45,
                )
                response.raise_for_status()
            except httpx.HTTPStatusError as error:
                return {
                    "installed": True,
                    "authenticated": False,
                    "version": version[1][:120],
                    "message": (
                        "Azure OpenAI rechazó la clave, el deployment o la solicitud "
                        f"(HTTP {error.response.status_code})."
                    ),
                }
            except httpx.RequestError:
                return {
                    "installed": True,
                    "authenticated": False,
                    "version": version[1][:120],
                    "message": "No se pudo conectar con el endpoint de Azure OpenAI.",
                }
            return {
                "installed": True,
                "authenticated": True,
                "version": version[1][:120],
                "message": "Codex CLI y conexión Azure OpenAI verificados.",
            }
        auth = _run_cli((path, *auth_args))
        return {
            "installed": True,
            "authenticated": auth[0] == 0,
            "version": version[1][:120],
            "message": _safe_cli_message(auth[1], auth[2], auth[0]),
        }

    @router.post("/api/setup/check-integration")
    def check_integration(body: dict[str, Any]) -> dict[str, str]:
        provider = body.get("provider")
        if provider not in {"jira", "bitbucket", "linear", "github"}:
            raise HTTPException(status_code=400, detail="Proveedor no reconocido")
        try:
            if provider == "jira":
                base_url = _validate_base_url(body.get("base_url"))
                token = _required_secret(
                    body.get("token") or _existing_env(config_path, "JIRA_TOKEN"),
                    "token",
                )
                response = httpx.get(
                    f"{base_url}/rest/api/2/myself",
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Accept": "application/json",
                    },
                    timeout=12,
                )
            elif provider == "bitbucket":
                base_url = _validate_base_url(body.get("base_url"))
                token = _required_secret(
                    body.get("token")
                    or _existing_env(config_path, "BITBUCKET_API_TOKEN"),
                    "token",
                )
                username = _required_secret(
                    body.get("username")
                    or _existing_env(config_path, "BITBUCKET_USERNAME"),
                    "username",
                )
                response = httpx.get(
                    f"{base_url}/rest/api/1.0/dashboard/pull-requests?role=REVIEWER&state=OPEN",
                    auth=(username, token),
                    headers={"Accept": "application/json"},
                    timeout=12,
                )
            elif provider == "linear":
                endpoint = _validate_http_endpoint(
                    body.get("endpoint"), _DEFAULT_LINEAR_URL
                )
                token = _required_secret(
                    body.get("token") or _existing_env(config_path, "LINEAR_API_KEY"),
                    "token",
                )
                auth_scheme = body.get("auth_scheme", "api_key")
                if auth_scheme not in {"api_key", "bearer"}:
                    raise HTTPException(
                        status_code=400, detail="Auth Linear no válido."
                    )
                response = httpx.post(
                    endpoint,
                    headers={
                        "Authorization": f"Bearer {token}"
                        if auth_scheme == "bearer"
                        else token,
                        "Content-Type": "application/json",
                    },
                    json={"query": "query { viewer { id } }"},
                    timeout=12,
                )
                response.raise_for_status()
                payload = response.json()
                if (
                    not isinstance(payload, dict)
                    or payload.get("errors")
                    or not (
                        isinstance(payload.get("data"), dict)
                        and isinstance(payload["data"].get("viewer"), dict)
                    )
                ):
                    raise HTTPException(
                        status_code=400,
                        detail="Linear rechazó el token o no devolvió el usuario actual.",
                    )
            elif provider == "github":
                base_url = _validate_base_url(body.get("api_url"))
                owner = _required_identifier(body.get("owner"), "owner")
                repository = _required_identifier(body.get("repository"), "repository")
                token = _required_secret(
                    body.get("token") or _existing_env(config_path, "GITHUB_TOKEN"),
                    "token",
                )
                headers = {
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                }
                httpx.get(
                    f"{base_url}/user", headers=headers, timeout=12
                ).raise_for_status()
                response = httpx.get(
                    f"{base_url}/repos/{owner}/{repository}/pulls?state=open&per_page=1",
                    headers=headers,
                    timeout=12,
                )
            else:
                raise HTTPException(status_code=400, detail="Proveedor no reconocido")
            response.raise_for_status()
        except httpx.HTTPStatusError as error:
            if error.response.status_code in (401, 403):
                raise HTTPException(
                    status_code=400,
                    detail="El servicio rechazó las credenciales o sus permisos.",
                ) from error
            raise HTTPException(
                status_code=400,
                detail=f"El servicio respondió HTTP {error.response.status_code}.",
            ) from error
        except httpx.RequestError as error:
            raise HTTPException(
                status_code=400,
                detail=f"No se pudo conectar con el servicio: {type(error).__name__}.",
            ) from error
        return {"message": "Conexión y autenticación correctas."}

    @router.post("/api/setup/check-repository")
    def check_repository(body: dict[str, Any]) -> dict[str, str]:
        repository_url = _validate_git_url(body.get("url"))
        username = body.get("username")
        token = body.get("token")
        repository_name = body.get("repository_name")
        configuration = _existing_configuration(config_path)
        repositories = configuration.get("repositories")
        selected = (
            repositories.get(repository_name)
            if isinstance(repositories, dict) and isinstance(repository_name, str)
            else None
        )
        credentials = selected.get("credentials") if isinstance(selected, dict) else None
        if not isinstance(credentials, dict):
            credentials = {
                "username_env": "REPOSITORY_GIT_USER",
                "password_env": "REPOSITORY_GIT_TOKEN",
            }
        if not username:
            env_name = credentials.get("username_env")
            username = _existing_env(config_path, env_name) if isinstance(env_name, str) else None
        if not token:
            env_name = credentials.get("password_env")
            token = _existing_env(config_path, env_name) if isinstance(env_name, str) else None
        if bool(username) != bool(token):
            raise HTTPException(
                status_code=400,
                detail="Para probar un repositorio privado, indica usuario y token Git juntos.",
            )
        if username and token:
            username = _required_secret(username, "username")
            token = _required_secret(token, "token")
        command = ["git", "ls-remote", "--heads", repository_url]
        try:
            if username and token:
                with git_auth_environment(
                    GitCredentials(username, token)
                ) as environment:
                    result = subprocess.run(
                        command,
                        capture_output=True,
                        text=True,
                        timeout=25,
                        check=False,
                        env=environment,
                    )
            else:
                environment = os.environ.copy()
                environment["GIT_TERMINAL_PROMPT"] = "0"
                result = subprocess.run(
                    command,
                    capture_output=True,
                    text=True,
                    timeout=25,
                    check=False,
                    env=environment,
                )
        except subprocess.TimeoutExpired as error:
            raise HTTPException(
                status_code=400,
                detail="La comprobación del remoto agotó el tiempo de espera.",
            ) from error
        except OSError as error:
            raise HTTPException(
                status_code=400,
                detail="No se pudo ejecutar Git para comprobar el remoto.",
            ) from error
        if result.returncode != 0:
            raise HTTPException(
                status_code=400,
                detail="No se pudo leer el remoto. Comprueba la URL y los permisos Git.",
            )
        return {"message": "Remoto Git accesible."}

    @router.put("/api/setup/repositories")
    def save_repository(body: dict[str, Any]) -> dict[str, Any]:
        name = _required_identifier(body.get("name"), "name")
        url = _validate_git_url(body.get("url"))
        local_path = _required_text(body.get("local_path"), "local_path")
        base_branch = _required_branch(body.get("base_branch", "main"))
        if not body.get("verified"):
            raise HTTPException(
                status_code=400, detail="Comprueba el acceso al remoto antes de guardar."
            )

        configuration = _existing_configuration(config_path)
        repositories = configuration.get("repositories")
        if not isinstance(repositories, dict):
            repositories = {}
        if any(key.casefold() == name.casefold() and key != name for key in repositories):
            raise HTTPException(status_code=400, detail="Ya existe un repositorio con ese nombre.")
        path_key = os.path.normcase(os.path.normpath(local_path))
        for existing_name, settings in repositories.items():
            if existing_name != name and isinstance(settings, dict):
                existing_path = settings.get("local_path")
                if isinstance(existing_path, str) and os.path.normcase(
                    os.path.normpath(existing_path)
                ) == path_key:
                    raise HTTPException(
                        status_code=400,
                        detail=f"La carpeta local ya está asignada a {existing_name}.",
                    )

        current = repositories.get(name, {})
        if not isinstance(current, dict):
            current = {}
        updated = {
            **configuration,
            "workspace_root": _required_text(
                body.get("workspace_root", configuration.get("workspace_root", "./workspaces")),
                "workspace_root",
            ),
            "repositories": {
                **repositories,
                name: {
                    **current,
                    "local_path": local_path,
                    "url": url,
                    "base_branch": base_branch,
                },
            },
        }
        username, token = body.get("git_username"), body.get("git_token")
        env_values: dict[str, str] = {}
        if username or token:
            if not username or not token:
                raise HTTPException(
                    status_code=400,
                    detail="Para repositorios privados, configura usuario y token juntos.",
                )
            digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:12].upper()
            username_env, token_env = f"FROG_REPO_{digest}_GIT_USER", f"FROG_REPO_{digest}_GIT_TOKEN"
            env_values[username_env] = _required_secret(username, "git_username")
            env_values[token_env] = _required_secret(token, "git_token")
            updated["repositories"][name]["credentials"] = {
                "username_env": username_env,
                "password_env": token_env,
            }
        if repository_actions is not None:
            try:
                repository_actions.validate_configuration_change(updated)
            except ValueError as error:
                raise HTTPException(status_code=409, detail=str(error)) from error
        _write_configuration(config_path, updated)
        if env_values:
            _write_env(config_path.parent / ".env", env_values)
            os.environ.update(env_values)
        if repository_actions is not None:
            repository_actions.reload_configuration(updated)
        return {
            "repository": next(
                item
                for item in _repository_items(config_path, updated)
                if item["name"] == name
            ),
            "message": (
                "Repositorio guardado. Las acciones del catálogo ya están actualizadas."
                if repository_actions is not None
                else "Repositorio guardado. Reinicia la plataforma para cargarlo."
            ),
        }

    @router.delete("/api/setup/repositories/{name}")
    def delete_repository(name: str) -> dict[str, str]:
        configuration = _existing_configuration(config_path)
        repositories = configuration.get("repositories")
        if not isinstance(repositories, dict) or name not in repositories:
            raise HTTPException(status_code=404, detail="Repositorio no encontrado.")
        if len(repositories) == 1:
            raise HTTPException(
                status_code=409,
                detail="Debe quedar al menos un repositorio configurado.",
            )
        references = _repository_bindings(configuration, name)
        if references:
            raise HTTPException(
                status_code=409,
                detail="Desvincula primero este repositorio de " + ", ".join(references) + ".",
            )
        updated = {**configuration, "repositories": {key: value for key, value in repositories.items() if key != name}}
        if repository_actions is not None:
            try:
                repository_actions.validate_configuration_change(updated)
            except ValueError as error:
                raise HTTPException(status_code=409, detail=str(error)) from error
        _write_configuration(config_path, updated)
        if repository_actions is not None:
            repository_actions.reload_configuration(updated)
        return {"message": "Repositorio eliminado. Se conservan los informes y sus prompts personalizados."}

    @router.post("/api/setup/save")
    def save_setup(body: dict[str, Any]) -> dict[str, str]:
        cli = body.get("backend")
        if cli not in _CLI_COMMANDS or shutil.which(_CLI_COMMANDS[cli][0]) is None:
            raise HTTPException(status_code=400, detail="Selecciona un CLI instalado.")
        if not body.get("cli_authenticated"):
            raise HTTPException(
                status_code=400,
                detail="Verifica la autenticación del CLI antes de guardar.",
            )

        configuration = _existing_configuration(config_path)
        env_values: dict[str, str] = {}
        agents = configuration.get("agents")
        if not isinstance(agents, dict):
            agents = {}
        for role in _ROLES:
            current = agents.get(role)
            agents[role] = {
                **(current if isinstance(current, dict) else {}),
                "backend": cli,
            }
        configuration["agents"] = agents

        if cli == "codex_cli":
            codex_provider = body.get("codex_provider", "openai")
            if codex_provider == "azure":
                try:
                    codex_settings = CodexCliSettings.from_configuration(
                        {
                            "provider": "azure",
                            "base_url": body.get("codex_base_url"),
                            "model": body.get("codex_model"),
                        }
                    )
                except ValueError as error:
                    raise HTTPException(status_code=400, detail=str(error)) from error
                api_key = _required_secret(
                    body.get("azure_openai_api_key")
                    or _existing_env(config_path, "AZURE_OPENAI_API_KEY"),
                    "azure_openai_api_key",
                )
                configuration["codex_cli"] = {
                    "provider": "azure",
                    "base_url": codex_settings.base_url,
                    "model": codex_settings.model,
                }
                env_values["AZURE_OPENAI_API_KEY"] = api_key
            elif codex_provider == "openai":
                configuration.pop("codex_cli", None)
            else:
                raise HTTPException(
                    status_code=400,
                    detail="El proveedor de Codex debe ser OpenAI o Azure OpenAI.",
                )
        else:
            configuration.pop("codex_cli", None)

        for enabled_key, verified_key, provider_name in (
            ("jira_enabled", "jira_verified", "Jira"),
            ("bitbucket_enabled", "bitbucket_verified", "Bitbucket"),
            ("linear_enabled", "linear_verified", "Linear"),
            ("github_enabled", "github_verified", "GitHub"),
        ):
            if body.get(enabled_key) and not body.get(verified_key):
                raise HTTPException(
                    status_code=400,
                    detail=f"Prueba la conexión {provider_name} antes de guardar.",
                )
        repository_name = None
        managed_repositories = bool(body.get("repositories_managed"))
        if (
            body.get("jira_enabled")
            or body.get("linear_enabled")
            or body.get("github_enabled")
        ):
            repositories = configuration.get("repositories")
            if managed_repositories:
                for enabled, field in (
                    ("jira_enabled", "jira_repository_name"),
                    ("linear_enabled", "linear_repository_name"),
                    ("github_enabled", "github_repository_name"),
                ):
                    if not body.get(enabled):
                        continue
                    selected_name = _required_identifier(
                        body.get(field) or body.get("repository_name"), field
                    )
                    if not isinstance(repositories, dict) or selected_name not in repositories:
                        raise HTTPException(
                            status_code=400,
                            detail=f"Selecciona un repositorio configurado para {field.removesuffix('_repository_name')}.",
                        )
                repository_name = (
                    body.get("jira_repository_name")
                    if body.get("jira_enabled")
                    else body.get("linear_repository_name")
                    if body.get("linear_enabled")
                    else body.get("github_repository_name")
                    if body.get("github_enabled")
                    else None
                )
            else:
                repository_url = _validate_git_url(body.get("repository_url"))
                if not body.get("repository_verified"):
                    raise HTTPException(
                        status_code=400,
                        detail="Prueba el acceso al repositorio Git antes de guardar.",
                    )
                repository_name = _required_identifier(
                    body.get("repository_name"), "repository_name"
                )
                repository_local_path = _required_text(
                    body.get("repository_local_path"), "repository_local_path"
                )
                base_branch = _required_branch(body.get("base_branch", "main"))
                workspace_root = _required_text(
                    body.get("workspace_root"), "workspace_root"
                )
                current = (
                    repositories.get(repository_name, {})
                    if isinstance(repositories, dict)
                    else {}
                )
                configuration.update(
                    {
                        "workspace_root": workspace_root,
                        "repositories": {
                            **(repositories if isinstance(repositories, dict) else {}),
                            repository_name: {
                                **(current if isinstance(current, dict) else {}),
                                "local_path": repository_local_path,
                                "url": repository_url,
                                "base_branch": base_branch,
                            },
                        },
                    }
                )

        if body.get("jira_enabled"):
            if not body.get("jira_verified"):
                raise HTTPException(
                    status_code=400, detail="Prueba la conexión Jira antes de guardar."
                )
            jira_url = _validate_base_url(body.get("jira_base_url"))
            jira_token = _required_secret(
                body.get("jira_token") or _existing_env(config_path, "JIRA_TOKEN"),
                "jira_token",
            )
            project_key = _required_identifier(
                body.get("jira_project_key"), "jira_project_key"
            )
            jql = body.get("jira_jql")
            ready_label = body.get("jira_ready_label", "agent-ready")
            interval = body.get("jira_poll_interval_seconds", 30)
            if (
                not isinstance(jql, str)
                or not jql.strip()
                or not isinstance(ready_label, str)
                or not ready_label.strip()
            ):
                raise HTTPException(
                    status_code=400,
                    detail="Completa el filtro y la etiqueta de trabajo lista.",
                )
            if (
                isinstance(interval, bool)
                or not isinstance(interval, int)
                or interval < 5
            ):
                raise HTTPException(
                    status_code=400,
                    detail="El intervalo de consulta debe ser de al menos 5 segundos.",
                )
            configuration.update(
                {
                    "jira_projects": {
                        **(
                            configuration.get("jira_projects", {})
                            if isinstance(configuration.get("jira_projects"), dict)
                            else {}
                        ),
                        project_key: {
                            "repository": (
                                body.get("jira_repository_name") or repository_name
                            )
                        },
                    },
                    "jira": {
                        **(
                            configuration.get("jira", {})
                            if isinstance(configuration.get("jira"), dict)
                            else {}
                        ),
                        "jql": jql.strip(),
                        "ready_label": ready_label.strip(),
                        "poll_interval_seconds": interval,
                    },
                }
            )
            env_values.update({"JIRA_URL": jira_url, "JIRA_TOKEN": jira_token})
        else:
            configuration.pop("jira", None)

        if body.get("bitbucket_enabled"):
            if not body.get("bitbucket_verified"):
                raise HTTPException(
                    status_code=400,
                    detail="Prueba la conexión Bitbucket antes de guardar.",
                )
            bitbucket_url = _validate_base_url(body.get("bitbucket_base_url"))
            username = _required_secret(
                body.get("bitbucket_username")
                or _existing_env(config_path, "BITBUCKET_USERNAME"),
                "bitbucket_username",
            )
            token = _required_secret(
                body.get("bitbucket_token")
                or _existing_env(config_path, "BITBUCKET_API_TOKEN"),
                "bitbucket_token",
            )
            interval = body.get("bitbucket_poll_interval_seconds", 60)
            if (
                isinstance(interval, bool)
                or not isinstance(interval, int)
                or interval < 5
            ):
                raise HTTPException(
                    status_code=400,
                    detail="El intervalo de consulta debe ser de al menos 5 segundos.",
                )
            configuration["bitbucket"] = {
                **(
                    configuration.get("bitbucket", {})
                    if isinstance(configuration.get("bitbucket"), dict)
                    else {}
                ),
                "base_url": bitbucket_url,
                "poll_interval_seconds": interval,
                "cache_root": "workspaces/bitbucket-pr-review",
            }
            env_values.update(
                {
                    "BITBUCKET_USERNAME": username,
                    "BITBUCKET_API_TOKEN": token,
                    "BITBUCKET_URL": bitbucket_url,
                }
            )
        else:
            configuration.pop("bitbucket", None)

        if body.get("linear_enabled"):
            if not body.get("linear_verified"):
                raise HTTPException(
                    status_code=400,
                    detail="Prueba la conexión Linear antes de guardar.",
                )
            endpoint = _validate_http_endpoint(
                body.get("linear_endpoint"), _DEFAULT_LINEAR_URL
            )
            token = _required_secret(
                body.get("linear_token")
                or _existing_env(config_path, "LINEAR_API_KEY"),
                "linear_token",
            )
            auth_scheme = body.get("linear_auth_scheme", "api_key")
            if auth_scheme not in {"api_key", "bearer"}:
                raise HTTPException(status_code=400, detail="Auth Linear no válido.")
            team_id = _required_identifier(body.get("linear_team_id"), "linear_team_id")
            project_id = body.get("linear_project_id") or None
            if project_id is not None:
                project_id = _required_identifier(project_id, "linear_project_id")
            ready_label = _required_text(
                body.get("linear_ready_label"), "linear_ready_label"
            )
            interval = body.get("linear_poll_interval_seconds", 30)
            if (
                isinstance(interval, bool)
                or not isinstance(interval, int)
                or interval < 5
            ):
                raise HTTPException(
                    status_code=400,
                    detail="El intervalo Linear debe ser de al menos 5 segundos.",
                )
            bindings = (
                configuration.get("linear", {}).get("repositories", [])
                if isinstance(configuration.get("linear"), dict)
                else []
            )
            if not isinstance(bindings, list):
                bindings = []
            bindings = [
                binding
                for binding in bindings
                if not isinstance(binding, dict)
                or (binding.get("team_id"), binding.get("project_id"))
                != (team_id, project_id)
            ]
            bindings.append(
                {
                    "team_id": team_id,
                    "project_id": project_id,
                    "repository": (
                        body.get("linear_repository_name") or repository_name
                    ),
                }
            )
            configuration["linear"] = {
                **(
                    configuration.get("linear", {})
                    if isinstance(configuration.get("linear"), dict)
                    else {}
                ),
                "connection_id": body.get("linear_connection_id") or "linear-workspace",
                "token_env": "LINEAR_API_KEY",
                "endpoint": endpoint,
                "auth_scheme": auth_scheme,
                "team_id": team_id,
                "project_id": project_id,
                "ready_label": ready_label,
                "poll_interval_seconds": interval,
                "repositories": bindings,
            }
            env_values["LINEAR_API_KEY"] = token
        else:
            configuration.pop("linear", None)

        if body.get("github_enabled"):
            if not body.get("github_verified"):
                raise HTTPException(
                    status_code=400,
                    detail="Prueba la conexión GitHub antes de guardar.",
                )
            api_url = _validate_base_url(body.get("github_api_url"))
            owner = _required_identifier(body.get("github_owner"), "github_owner")
            repository = _required_identifier(
                body.get("github_repository"), "github_repository"
            )
            token = _required_secret(
                body.get("github_token") or _existing_env(config_path, "GITHUB_TOKEN"),
                "github_token",
            )
            interval = body.get("github_poll_interval_seconds", 60)
            if (
                isinstance(interval, bool)
                or not isinstance(interval, int)
                or interval < 5
            ):
                raise HTTPException(
                    status_code=400,
                    detail="El intervalo GitHub debe ser de al menos 5 segundos.",
                )
            configuration["github"] = {
                **(
                    configuration.get("github", {})
                    if isinstance(configuration.get("github"), dict)
                    else {}
                ),
                "owner": owner,
                "repository": repository,
                "api_url": api_url,
                "clone_url": repository_url,
                "connection_id": f"{api_url.rstrip('/')}/{owner}/{repository}",
                "token_env": "GITHUB_TOKEN",
                "poll_interval_seconds": interval,
                "cache_root": "workspaces/github-pr-review",
            }
            env_values["GITHUB_TOKEN"] = token
        else:
            configuration.pop("github", None)

        if not any(
            name in configuration for name in ("jira", "linear", "bitbucket", "github")
        ) and not configuration.get("repositories"):
            raise HTTPException(
                status_code=400,
                detail="Configura al menos un repositorio, tablero o integración de revisión.",
            )
        if "workspace_root" not in configuration:
            configuration["workspace_root"] = _required_text(
                body.get("workspace_root"), "workspace_root"
            )
        git_username = body.get("git_username")
        git_token = body.get("git_token")
        if git_username or git_token:
            if not git_username or not git_token:
                raise HTTPException(
                    status_code=400,
                    detail="Para repositorios privados, configura usuario y token Git juntos.",
                )
            env_values["REPOSITORY_GIT_USER"] = _required_secret(
                git_username, "git_username"
            )
            env_values["REPOSITORY_GIT_TOKEN"] = _required_secret(
                git_token, "git_token"
            )
            repositories = configuration.get("repositories")
            configured_repository_name = repository_name or body.get("repository_name")
            if (
                isinstance(repositories, dict)
                and isinstance(configured_repository_name, str)
                and isinstance(repositories.get(configured_repository_name), dict)
            ):
                repositories[configured_repository_name]["credentials"] = {
                    "username_env": "REPOSITORY_GIT_USER",
                    "password_env": "REPOSITORY_GIT_TOKEN",
                }
        if repository_actions is not None:
            try:
                repository_actions.validate_configuration_change(configuration)
            except ValueError as error:
                raise HTTPException(status_code=409, detail=str(error)) from error
        _write_configuration(config_path, configuration)
        _write_env(config_path.parent / ".env", env_values)
        os.environ.update(env_values)
        if repository_actions is not None:
            repository_actions.reload_configuration(configuration)
        return {
            "message": "Configuración guardada.",
            "config_path": str(config_path),
            "next_command": f'python -m app run --config "{config_path}"',
            "restart_required": True,
        }

    return router


def _existing_configuration(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    return load_configuration(path)


def _existing_env(config_path: Path, name: str) -> str | None:
    value = os.environ.get(name)
    if value:
        return value
    env_path = config_path.parent / ".env"
    if not env_path.is_file():
        return None
    for line in env_path.read_text(encoding="utf-8").splitlines():
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, separator, value = line.partition("=")
        if separator and key.strip() == name:
            return value.strip().strip("'\"")
    return None


def _repository_credentials_configured(config_path: Path, repository: Any) -> bool:
    settings = repository.get("credentials") if isinstance(repository, dict) else None
    if not isinstance(settings, dict):
        settings = {
            "username_env": "REPOSITORY_GIT_USER",
            "password_env": "REPOSITORY_GIT_TOKEN",
        }
    username_name = settings.get("username_env")
    password_name = settings.get("password_env")
    if not isinstance(username_name, str) or not isinstance(password_name, str):
        return False
    return bool(
        _existing_env(config_path, username_name)
        and _existing_env(config_path, password_name)
    )


def _run_cli(command: tuple[str, ...]) -> tuple[int, str, str]:
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=15, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return 1, "", type(error).__name__
    return result.returncode, result.stdout.strip(), result.stderr.strip()


def _safe_cli_message(stdout: str, stderr: str, return_code: int) -> str:
    if return_code == 0:
        return "Sesión autenticada."
    detail = redact_output(stderr or stdout).splitlines()
    if detail:
        return detail[0][:180]
    return "El CLI no confirma una sesión autenticada."


def _validate_base_url(value: Any) -> str:
    if not isinstance(value, str) or value != value.strip():
        raise HTTPException(status_code=400, detail="Introduce una URL HTTP(S) válida.")
    parsed = urlsplit(value)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise HTTPException(
            status_code=400,
            detail="La URL debe ser HTTP(S), sin credenciales, query ni fragmento.",
        )
    return value.rstrip("/")


def _validate_http_endpoint(value: Any, default: str) -> str:
    endpoint = value if isinstance(value, str) and value.strip() else default
    parsed = urlsplit(endpoint)
    if (
        parsed.scheme not in {"https", "http"}
        or not parsed.netloc
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise HTTPException(
            status_code=400, detail="El endpoint debe ser una URL HTTP(S) válida."
        )
    return endpoint.rstrip("/") if endpoint.endswith("/") else endpoint


def _validate_git_url(value: Any) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise HTTPException(
            status_code=400, detail="Introduce la URL Git del repositorio."
        )
    parsed = urlsplit(value)
    if (
        value.startswith("https://")
        and parsed.netloc
        and not parsed.username
        and not parsed.password
    ):
        return value
    if value.startswith("ssh://") and parsed.netloc and not parsed.password:
        return value
    if value.startswith("git@") and ":" in value:
        return value
    raise HTTPException(
        status_code=400, detail="Usa una URL HTTPS o SSH sin token embebido."
    )


def _required_secret(value: Any, field: str) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or "\n" in value
        or "\r" in value
    ):
        raise HTTPException(status_code=400, detail=f"{field} es obligatorio.")
    return value.strip()


def _required_text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise HTTPException(status_code=400, detail=f"{field} es obligatorio.")
    return value.strip()


def _required_identifier(value: Any, field: str) -> str:
    value = _required_text(value, field)
    if not all(character.isalnum() or character in "_.-" for character in value):
        raise HTTPException(
            status_code=400,
            detail=f"{field} solo puede contener letras, números, punto, guion o guion bajo.",
        )
    return value


def _required_branch(value: Any) -> str:
    branch = _required_text(value, "base_branch")
    if branch.startswith("-") or "\x00" in branch:
        raise HTTPException(status_code=400, detail="La rama base no es válida.")
    return branch


def _first_jira_project(configuration: dict[str, Any]) -> str:
    projects = configuration.get("jira_projects")
    return next(iter(projects), "PROJECT") if isinstance(projects, dict) else "PROJECT"


def _repository_items(config_path: Path, configuration: dict[str, Any]) -> list[dict[str, Any]]:
    repositories = configuration.get("repositories")
    if not isinstance(repositories, dict):
        return []
    return [
        {
            "name": name,
            "local_path": settings.get("local_path", ""),
            "url": settings.get("url", settings.get("remote_url", "")),
            "base_branch": settings.get("base_branch", "main"),
            "credentials_configured": _repository_credentials_configured(
                config_path, settings
            ),
        }
        for name, settings in repositories.items()
        if isinstance(name, str) and isinstance(settings, dict)
    ]


def _jira_repository(configuration: dict[str, Any]) -> str:
    project_key = _first_jira_project(configuration)
    projects = configuration.get("jira_projects")
    project = projects.get(project_key) if isinstance(projects, dict) else None
    if isinstance(project, dict) and isinstance(project.get("repository"), str):
        return project["repository"]
    repositories = configuration.get("repositories")
    return next(iter(repositories), "") if isinstance(repositories, dict) else ""


def _linear_repository(settings: Any) -> str:
    if not isinstance(settings, dict):
        return ""
    bindings = settings.get("repositories")
    if isinstance(bindings, list):
        team_id, project_id = settings.get("team_id"), settings.get("project_id")
        selected = next(
            (
                item
                for item in bindings
                if isinstance(item, dict)
                and item.get("team_id") == team_id
                and item.get("project_id") == project_id
            ),
            None,
        )
        if selected is None:
            selected = next((item for item in bindings if isinstance(item, dict)), None)
        if isinstance(selected, dict) and isinstance(selected.get("repository"), str):
            return selected["repository"]
    return ""


def _repository_bindings(configuration: dict[str, Any], name: str) -> list[str]:
    references = []
    projects = configuration.get("jira_projects")
    if isinstance(projects, dict):
        for key, settings in projects.items():
            if not isinstance(settings, dict):
                continue
            if settings.get("repository") == name or name in (
                settings.get("component_repositories", {}).values()
                if isinstance(settings.get("component_repositories"), dict)
                else ()
            ):
                references.append(f"el proyecto Jira {key}")
    linear = configuration.get("linear")
    bindings = linear.get("repositories") if isinstance(linear, dict) else None
    if isinstance(bindings, list):
        for binding in bindings:
            if isinstance(binding, dict) and binding.get("repository") == name:
                references.append(
                    "el binding de Linear "
                    + "/".join(
                        str(value)
                        for value in (binding.get("team_id"), binding.get("project_id"))
                        if value
                    )
                )
    return references


def _write_configuration(path: Path, configuration: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(configuration, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def _clean_url(value: str, fallback: str) -> str:
    parsed = urlsplit(value)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        return fallback
    return value.rstrip("/")


def _write_env(path: Path, updates: dict[str, str]) -> None:
    lines = (
        path.read_text(encoding="utf-8").splitlines(keepends=True)
        if path.is_file()
        else []
    )
    seen: set[str] = set()
    content_lines: list[str] = []
    for line in lines:
        key, separator, _ = line.partition("=")
        name = key.strip()
        if name.startswith("export "):
            name = name[7:].strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            name = ""
        if separator and name in updates:
            content_lines.append(f"{name}={updates[name]}\n")
            seen.add(name)
        else:
            content_lines.append(line)
    if content_lines and not content_lines[-1].endswith(("\n", "\r")):
        content_lines[-1] += "\n"
    content_lines.extend(
        f"{name}={value}\n" for name, value in updates.items() if name not in seen
    )
    content = "".join(content_lines)
    path.write_text(content, encoding="utf-8")
    if os.name != "nt":
        path.chmod(0o600)
