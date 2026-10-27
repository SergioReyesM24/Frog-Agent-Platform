"""Load application configuration files with full-line ``//`` comments."""

import json
import os
import re
from pathlib import Path
from typing import Any

_COMMENT_LINE = re.compile(r"(?m)^[ \t]*//[^\r\n]*(?:\r?\n|$)")
BOOTSTRAP_SECRET_ENV_NAMES = frozenset({
    "FROG_DATABASE_URL", "DATABASE_URL", "FROG_CONFIG_ENCRYPTION_KEY", "FROG_ADMIN_TOKEN",
})
BOOTSTRAP_ENV_NAMES = BOOTSTRAP_SECRET_ENV_NAMES | frozenset({
    "FROG_DATA_DIR", "FROG_CONFIGURATION_MODE", "ORCHESTRATOR_HOST", "ORCHESTRATOR_PORT",
})
BOOTSTRAP_FIELDS = frozenset({"database_url", "database_url_env", "database_path", "server"})


class ConfigurationConflict(ValueError):
    """A configuration revision changed before an atomic update could commit."""


def data_directory(config_path: Path) -> Path:
    return Path(os.environ.get("FROG_DATA_DIR", str(config_path.resolve().parent / "data"))).resolve()


def managed_configuration(config_path: Path) -> bool:
    mode = os.environ.get("FROG_CONFIGURATION_MODE")
    if mode is not None and mode not in {"database", "legacy"}:
        raise ValueError("FROG_CONFIGURATION_MODE must be database or legacy")
    return mode == "database" or (mode != "legacy" and (data_directory(config_path) / "configuration.enabled").is_file())


def load_configuration(path: Path | str) -> dict[str, Any]:
    """Read the active SQL revision, or the explicit legacy JSON source."""
    if managed_configuration(Path(path)):
        from app.product_configuration import ProductConfiguration

        product = ProductConfiguration(Path(path))
        try:
            return product.configuration()
        finally:
            product.close()
    return read_configuration_file(Path(path))


def read_configuration_file(path: Path) -> dict[str, Any]:
    """Read an explicit legacy source without consulting managed state."""
    content = path.read_text(encoding="utf-8-sig")
    configuration = json.loads(_COMMENT_LINE.sub("", content))
    if not isinstance(configuration, dict):
        raise TypeError("Configuration must be a JSON object")
    return configuration


def read_environment_file(path: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    if path.is_file():
        for raw in path.read_text(encoding="utf-8-sig").splitlines():
            line = raw.strip()
            if line.startswith("export "):
                line = line[7:].lstrip()
            name, separator, value = line.partition("=")
            name = name.strip()
            if separator and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
                result.setdefault(name, value.strip().strip("'\""))
    return result
