"""Control-plane ownership of encrypted product settings and explicit migration."""

import argparse
import hashlib
import json
import os
import re
import secrets
import subprocess
from collections.abc import Mapping
from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from typing import Any, ClassVar
from urllib.parse import urlsplit

from cryptography.fernet import Fernet, InvalidToken

from app.configuration import (
    BOOTSTRAP_ENV_NAMES,
    BOOTSTRAP_FIELDS,
    ConfigurationConflict,
    data_directory,
    managed_configuration,
    read_configuration_file,
    read_environment_file,
)
from app.runtime.redaction import CONTROL_ENV_PREFIXES, PACKAGE_ENV_PREFIXES, redactions
from app.storage.persistence import RunStore
from app.version import RUNNER_IMAGE


def _editable_credential_name(name: object) -> bool:
    return (isinstance(name, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", name) is not None
            and name not in BOOTSTRAP_ENV_NAMES
            and (not name.startswith("FROG_") or name.startswith(("FROG_NATIVE_API_", "FROG_DEPLOYMENT_"))))


def _configured(configuration: Mapping[str, Any]) -> bool:
    return bool(configuration.get("agents") and (
        configuration.get("repositories") or any(source in configuration for source in ("jira", "linear", "github", "bitbucket"))
    ))


def _protected_file(path: Path, content: bytes) -> bytes:
    """Generate once, and restrict access before returning a bootstrap credential."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("Bootstrap credential files must not be symbolic links")
    created = False
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
        created = True
    if os.name == "nt":
        user_sid = subprocess.check_output(["whoami", "/user", "/fo", "csv", "/nh"], text=True).strip().rsplit(",", 1)[1].strip('"')
        subprocess.run(["icacls", str(path), "/reset"], check=True, capture_output=True)
        subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", f"*{user_sid}:(F)"],
                       check=True, capture_output=True)
    else:
        path.chmod(0o600)
    return content if created else path.read_bytes()


class ProductConfiguration:
    """One concrete SQL-backed product store; no runner receives this capability."""

    _initialized_databases: ClassVar[set[str]] = set()
    _schema_lock = RLock()

    def __init__(self, config_path: Path):
        self.config_path = config_path.resolve()
        self.data_dir = data_directory(config_path)
        database = os.environ.get("FROG_DATABASE_URL")
        location = database or self.data_dir / "orchestrator.db"
        # UI projections resolve several credential references per request. Schema
        # migration belongs to first open, not each of those SQL reads.
        with self._schema_lock:
            identity = str(location)
            self.store = RunStore(location, initialize_schema=identity not in self._initialized_databases)
            self._initialized_databases.add(identity)
        try:
            existing = self.store.get_product_configuration()
            key = os.environ.get("FROG_CONFIG_ENCRYPTION_KEY")
            key_path = self.data_dir / "configuration.key"
            if key is None:
                if database and not database.startswith("sqlite"):
                    raise ValueError("PostgreSQL product configuration requires FROG_CONFIG_ENCRYPTION_KEY")
                if existing is not None and not key_path.is_file():
                    raise ValueError("Configuration encryption key is missing; restore the original key")
                key_bytes = _protected_file(key_path, Fernet.generate_key())
            else:
                key_bytes = key.encode()
            try:
                self.cipher = Fernet(key_bytes)
                if existing is not None:
                    self._secrets(existing)
            except (InvalidToken, ValueError):
                raise ValueError("Configuration encryption key is incorrect or encrypted data is invalid") from None
        except Exception:
            self.store.close()
            raise

    def close(self) -> None:
        self.store.close()

    def _secrets(self, row: dict[str, Any] | None) -> dict[str, str]:
        if row is None:
            return {}
        payload = json.loads(self.cipher.decrypt(bytes(row["encrypted_secrets"])))
        if not isinstance(payload, dict) or payload.get("purpose") != "product-secrets":
            raise ValueError("Invalid encrypted configuration purpose")
        payload = payload.get("values")
        if not isinstance(payload, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in payload.items()):
            raise ValueError("Invalid encrypted configuration payload")
        return payload

    def configuration(self) -> dict[str, Any]:
        row = self.store.get_product_configuration()
        return self._with_bootstrap(row["active_configuration"] if row and row["active_configuration"] is not None else None)

    def editable_configuration(self) -> dict[str, Any]:
        row = self.store.get_product_configuration()
        return self._with_bootstrap(row["configuration"] if row else None)

    def _with_bootstrap(self, configuration: dict[str, Any] | None) -> dict[str, Any]:
        settings = dict(configuration) if configuration is not None else {
            "workspace_root": str(self.data_dir / "workspaces"),
            "agent_runner": {"backend": "docker", "image": RUNNER_IMAGE},
        }
        # These values belong to startup, never to the editable configuration row.
        if os.environ.get("FROG_DATABASE_URL"):
            settings["database_url_env"] = "FROG_DATABASE_URL"
        else:
            settings["database_path"] = str(self.data_dir / "orchestrator.db")
        return settings

    def secret(self, name: str) -> str | None:
        row = self.store.get_product_configuration()
        value = self._secrets(row).get(name)
        if value is None and row is not None and name in row["configuration"].get("external_credentials", []):
            value = os.environ.get(name)
        redactions.register_secret(value, purpose="product configuration")
        return value

    def editable_environment(self) -> dict[str, str]:
        """Resolve one editing snapshot for control-plane composition only."""
        row = self.store.get_product_configuration()
        values = self._secrets(row)
        for name in row["configuration"].get("external_credentials", []) if row else ():
            if name not in values and os.environ.get(name):
                values[name] = os.environ[name]
        for value in values.values():
            redactions.register_secret(value, purpose="product configuration")
        return values

    def describe(self) -> dict[str, Any]:
        row = self.store.get_product_configuration()
        return self._description(row)

    def editable_snapshot(self) -> dict[str, Any]:
        row = self.store.get_product_configuration()
        configuration = self._with_bootstrap(row["configuration"] if row else None)
        return {"configuration": {k: v for k, v in configuration.items() if k not in BOOTSTRAP_FIELDS},
                **self._description(row)}

    def _description(self, row: dict[str, Any] | None) -> dict[str, Any]:
        configuration = row["configuration"] if row else {}
        active = row["active_configuration"] if row and row["active_configuration"] else {}
        pending = bool(row and row["active_revision"] != row["revision"])
        return {"storage": "database", "revision": row["revision"] if row else 0,
                "active_configured": _configured(active),
                "configured": _configured(configuration),
                "credentials": sorted(self._secrets(row)),
                "activation_required": pending,
                "restart_required": pending}

    def save(self, configuration: dict[str, Any], updates: Mapping[str, str | None], *,
             import_digest: str | None = None, expected_revision: int | None = None) -> None:
        if any(name in configuration for name in BOOTSTRAP_FIELDS):
            raise ValueError("Database connection and listener are bootstrap settings")
        if len(json.dumps(configuration).encode()) > 2 * 1024 * 1024:
            raise ValueError("Configuration exceeds 2 MiB")
        row = self.store.get_product_configuration()
        if expected_revision is not None and expected_revision != (row["revision"] if row else 0):
            raise ConfigurationConflict("Configuration changed concurrently; reload and retry")
        if import_digest is not None and row is not None and row["import_digest"] is not None:
            if row["import_digest"] == import_digest:
                return
            raise ValueError("Legacy configuration was already imported; source differs")
        values = self._secrets(row)
        for name, value in updates.items():
            if not _editable_credential_name(name):
                raise ValueError("Reserved or invalid credential name")
            if value is None:
                values.pop(name, None)
            elif not isinstance(value, str) or not value or len(value.encode()) > 16384 or "\x00" in value:
                raise ValueError("Credential must contain 1–16384 bytes without NUL")
            else:
                values[name] = value
        self._validate(configuration, values)
        encrypted = self.cipher.encrypt(json.dumps({"purpose": "product-secrets", "values": values}).encode())
        self.store.commit_product_configuration(configuration, encrypted,
                                                row["revision"] if row else None,
                                                import_digest if import_digest is not None else row["import_digest"] if row else None)

    def _validate(self, configuration: dict[str, Any], secrets: dict[str, str]) -> None:
        from app.agents.backend import (
            AgentBackend,
            ClaudeCodeBackend,
            CodexCliBackend,
            configured_agents,
        )
        from app.agents.claude_code import ClaudeCodeSettings
        from app.agents.codex_cli import CodexCliSettings
        from app.agents.configuration import (
            command_backends,
            configured_execution_backend,
        )
        from app.native_tasks import NativeTasks
        from app.repositories.catalog import RepositoryCatalog
        from app.run_registry import RunRegistry
        from app.runtime.docker_runner import DockerRunnerSettings
        from app.runtime.kubernetes_jobs import KubernetesJobSettings
        from app.runtime.process_runner import ProcessRunner
        from app.runtime.task_input import RemoteTaskSettings
        from app.workflows.router import WorkflowRouter

        def reject_inline_credentials(value):
            if isinstance(value, dict):
                for name, item in value.items():
                    if name.lower() in {"token", "api_key", "password", "client_secret", "private_key", "secret_key", "authorization"} and item:
                        raise ValueError("Store credentials separately and use environment references")
                    if isinstance(item, str) and (name.endswith("url") or name == "endpoint"):
                        parsed = urlsplit(item)
                        if parsed.username is not None or parsed.password is not None:
                            raise ValueError("Endpoint credentials must use separate references")
                    reject_inline_credentials(item)
            elif isinstance(value, list):
                for item in value:
                    reject_inline_credentials(item)

        reject_inline_credentials(configuration)
        from app.testing.package_indexes import python_package_index_credentials

        python_package_index_credentials(configuration)
        for repository_name in configuration.get("repositories", {}):
            python_package_index_credentials(configuration, repository_name)
        external = configuration.get("external_credentials", [])
        if not isinstance(external, list) or any(not _editable_credential_name(name) for name in external):
            raise ValueError("external_credentials must contain non-bootstrap credential references")
        if set(external) & secrets.keys():
            raise ValueError("A credential must have exactly one source: stored or external")
        environment = {name: value for name, value in os.environ.items() if name in external}
        environment.update(secrets)
        # Validate adapter settings without requiring their executables on the
        # control plane: remote task images own CLI installation and execution.
        execution = configured_execution_backend(ProcessRunner(), configuration)
        adapters: dict[str, AgentBackend] = {
            "codex_cli": CodexCliBackend(execution, settings=CodexCliSettings.from_configuration(configuration.get("codex_cli"))),
            "claude_code": ClaudeCodeBackend(execution, settings=ClaudeCodeSettings.from_configuration(configuration.get("claude_code"))),
        }
        custom = command_backends(execution, configuration.get("cli_backends", {}))
        if adapters.keys() & custom.keys():
            raise ValueError("Custom CLI backends must not replace built-in adapters")
        adapters.update(custom)
        agents = configuration.get("agents", {})
        if not isinstance(agents, dict) or any(not isinstance(value, dict) for value in agents.values()):
            raise TypeError("agents must map roles to configuration objects")
        configured_agents(agents, adapters)
        WorkflowRouter(self.config_path.parent, configuration.get("routing"))
        if configuration.get("repositories"):
            RepositoryCatalog(configuration, environment=environment)
        settings = configuration.get("agent_runner", {})
        if not isinstance(settings, dict):
            raise TypeError("agent_runner must be an object")
        backend = settings.get("backend", "local")
        if backend == "docker":
            DockerRunnerSettings.model_validate(settings).validate_environment_names()
        elif backend == "kubernetes":
            KubernetesJobSettings.model_validate(settings.get("kubernetes", {}))
            RemoteTaskSettings.model_validate({key: value for key, value in settings.items()
                                               if key not in {"backend", "kubernetes"}}).validate_environment_names()
        elif backend != "local":
            raise ValueError("Unsupported task runtime")
        from app.evaluations.models import evaluation_automation
        for repository_name in configuration.get("repositories", {}):
            evaluation_automation(configuration, repository_name)
        from app.evaluations.deployments import validate_ci_credentials
        from app.evaluations.models import EvaluationEnvironment
        for repository_settings in configuration.get("repositories", {}).values():
            for target in repository_settings.get("evaluation", {}).get("environments", {}).values():
                EvaluationEnvironment.model_validate(target)
        validate_ci_credentials(configuration, environment)
        if "native_api" in configuration:
            NativeTasks(configuration, self.config_path, self.store, RunRegistry(), environment=environment)

    def activate(self) -> None:
        """Activate only after work using the preceding revision has drained."""
        row = self.store.get_product_configuration()
        if row is None:
            return
        values = self._secrets(row)
        previous = self._secrets({"encrypted_secrets": row["active_encrypted_secrets"]}) if row["active_encrypted_secrets"] else {}
        self.store.activate_product_configuration(row["revision"])
        self._install_environment(row["configuration"], values, previous)

    def restore_active_environment(self) -> None:
        """Boot the last active revision; a saved draft is not an apply request."""
        row = self.store.get_product_configuration()
        if row is None:
            return
        values = self._secrets({"encrypted_secrets": row["active_encrypted_secrets"]}) if row["active_encrypted_secrets"] else {}
        self._install_environment(row["active_configuration"] or {}, values, self._secrets(row))

    @staticmethod
    def _install_environment(configuration: dict, values: dict[str, str], previous: dict[str, str]) -> None:
        from app.runtime.task_input import _credential_references

        references = _credential_references(configuration)
        external = set(configuration.get("external_credentials", []))
        owned_names = set(previous) | references | {
            name for name in os.environ if name.startswith(CONTROL_ENV_PREFIXES + PACKAGE_ENV_PREFIXES) or name.endswith("_API_KEY")
        }
        for name in owned_names - values.keys() - external - BOOTSTRAP_ENV_NAMES:
            os.environ.pop(name, None)
        for name, value in values.items():
            redactions.register_secret(value, purpose="product configuration")
            os.environ[name] = value

    @contextmanager
    def activation(self, expected_revision: int):
        """Keep the previous active revision recoverable until composition succeeds."""
        previous = self.store.get_product_configuration()
        if previous is None or previous["revision"] != expected_revision:
            raise ConfigurationConflict("Saved configuration changed before activation")
        environment = os.environ.copy()
        try:
            self.activate()
            yield
        except BaseException:
            try:
                current = self.store.get_product_configuration()
                if current is not None and current["active_revision"] == expected_revision:
                    self.store.restore_active_product_configuration(previous, expected_revision)
            finally:
                for name in os.environ.keys() | environment.keys():
                    if os.environ.get(name) != environment.get(name):
                        if name in environment:
                            os.environ[name] = environment[name]
                        else:
                            os.environ.pop(name, None)
            raise

    def import_legacy(self, configuration_path: Path, environment_path: Path, *, external_credentials: tuple[str, ...] = ()) -> None:
        configuration = read_configuration_file(configuration_path)
        values = read_environment_file(environment_path)
        editable = {name: value for name, value in configuration.items() if name not in BOOTSTRAP_FIELDS}
        if external_credentials:
            editable["external_credentials"] = sorted(set(editable.get("external_credentials", [])) | set(external_credentials))
        imported = {name: value for name, value in values.items() if value and _editable_credential_name(name)
                    and name not in editable.get("external_credentials", [])
                    }
        digest = hashlib.sha256(json.dumps([editable, imported], sort_keys=True).encode()).hexdigest()
        row = self.store.get_product_configuration()
        if row is not None and row["import_digest"] is None and row["configuration"]:
            raise ValueError("Managed settings already exist; import cannot replace them")
        self.save(editable, imported, import_digest=digest)
        if os.environ.get("FROG_CONFIGURATION_MODE") != "database":
            (self.data_dir / "configuration.enabled").touch(exist_ok=True)

    def admin_token(self) -> str:
        token = os.environ.get("FROG_ADMIN_TOKEN")
        if token is None:
            if os.environ.get("FROG_DATABASE_URL") and not os.environ["FROG_DATABASE_URL"].startswith("sqlite"):
                raise ValueError("PostgreSQL administration requires FROG_ADMIN_TOKEN")
            token = _protected_file(self.data_dir / "admin-token", secrets.token_urlsafe(32).encode()).decode()
        if len(token) < 32:
            raise ValueError("Administrative token must contain at least 32 characters")
        redactions.register_secret(token, purpose="configuration administration")
        return token


def initialize_product_configuration(config_path: Path) -> bool:
    """Enable DB authority only for new installations or explicitly selected mode."""
    if os.environ.get("FROG_CONFIGURATION_MODE") == "legacy":
        return False
    if not managed_configuration(config_path) and config_path.is_file():
        database = data_directory(config_path) / "orchestrator.db"
        if not database.is_file():
            return False
        probe = RunStore(database, initialize_schema=False)
        try:
            if not probe.product_configuration_exists():
                return False
        finally:
            probe.close()
    product = ProductConfiguration(config_path)
    try:
        product.admin_token()
        product.restore_active_environment()
        if os.environ.get("FROG_CONFIGURATION_MODE") != "database":
            product.data_dir.mkdir(parents=True, exist_ok=True)
            (product.data_dir / "configuration.enabled").touch(exist_ok=True)
    finally:
        product.close()
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description="Explicitly import legacy settings; never delete source files")
    parser.add_argument("operation", choices=("import",))
    parser.add_argument("--config", type=Path, default=Path("config.json"), help="installation configuration identity")
    parser.add_argument("--source-config", type=Path, required=True)
    parser.add_argument("--source-env", type=Path, help="optional legacy environment file")
    parser.add_argument("--external-credential", action="append", default=[], help="credential supplied explicitly by deployment, never copied")
    args = parser.parse_args()
    product = ProductConfiguration(args.config)
    try:
        product.import_legacy(args.source_config, args.source_env or args.source_config.parent / ".env",
                              external_credentials=tuple(args.external_credential))
        print(json.dumps(product.describe(), indent=2))
    finally:
        product.close()


if __name__ == "__main__":
    main()
