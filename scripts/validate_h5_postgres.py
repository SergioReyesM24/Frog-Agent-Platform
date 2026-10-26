"""Prove managed settings with local PostgreSQL, migration and backup restoration."""

import json
import os
import secrets
import subprocess
import tempfile
import time
from pathlib import Path

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app.configuration import BOOTSTRAP_FIELDS
from app.product_configuration import ProductConfiguration
from app.web.server import create_app


def run(arguments, input_text=None):
    completed = subprocess.run(arguments, input=input_text, capture_output=True, text=True, check=False)
    if completed.returncode:
        raise RuntimeError(f"Local PostgreSQL validation command failed ({completed.returncode})")
    return completed.stdout.strip()


def main():
    container = "frog-h5-pg-" + secrets.token_hex(4)
    results = {"engine": "PostgreSQL 16 (local Docker)", "checks": {}}
    with tempfile.TemporaryDirectory(prefix="frog-h5-postgres-") as temporary:
        root = Path(temporary).resolve()
        assert root.name.startswith("frog-h5-postgres-") and root.parent == Path(tempfile.gettempdir()).resolve()
        config = root / "config.json"
        config.write_text(json.dumps({"workspace_root": "legacy-workspaces", "agents": {"implementer": {"backend": "codex_cli"}}}))
        original_file = config.read_bytes()
        source_env = root / "legacy.env"
        original_secret = "h5-imported-" + secrets.token_urlsafe(24)
        source_env.write_text(f"OPENAI_API_KEY={original_secret}\nFROG_ADMIN_TOKEN=must-not-import\n")
        config.chmod(0o444)
        product = None
        try:
            run(["docker", "run", "-d", "--name", container, "--memory", "512m", "--cpus", "1",
                 "-e", "POSTGRES_USER=frog", "-e", "POSTGRES_DB=frog_h5", "-e", "POSTGRES_HOST_AUTH_METHOD=trust",
                 "-p", "127.0.0.1::5432", "postgres:16-alpine"])
            port = run(["docker", "port", container, "5432/tcp"]).rsplit(":", 1)[1]
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                check = subprocess.run(["docker", "exec", container, "pg_isready", "-U", "frog", "-d", "frog_h5"],
                                       capture_output=True, check=False)
                if check.returncode == 0:
                    break
                time.sleep(0.2)
            else:
                raise AssertionError("Local PostgreSQL did not become ready")
            url = f"postgresql+psycopg://frog@127.0.0.1:{port}/frog_h5"
            key = Fernet.generate_key().decode()
            admin = secrets.token_urlsafe(32)
            os.environ.update(FROG_DATABASE_URL=url, FROG_CONFIG_ENCRYPTION_KEY=key,
                              FROG_ADMIN_TOKEN=admin, FROG_CONFIGURATION_MODE="database", FROG_DATA_DIR=str(root / "data"))
            product = ProductConfiguration(config)
            product.import_legacy(config, source_env)
            product.activate()
            assert product.secret("OPENAI_API_KEY") == original_secret
            replacement = "h5-replaced-" + secrets.token_urlsafe(24)
            with TestClient(create_app(store=product.store, setup_path=config)) as client:
                assert client.get("/api/setup/options").status_code == 401
                headers = {"Authorization": f"Bearer {admin}"}
                saved = client.put("/api/setup/credentials/OPENAI_API_KEY", headers=headers, json={"value": replacement})
                assert saved.status_code == 200
                assert replacement not in saved.text
                editable = {name: value for name, value in product.editable_configuration().items() if name not in BOOTSTRAP_FIELDS}
                editable["workspace_root"] = "ui-updated-workspaces"
                revision = client.get("/api/setup/configuration", headers=headers).json()["revision"]
                updated = client.put("/api/setup/configuration", headers={**headers, "If-Match": str(revision)}, json=editable)
                assert updated.status_code == 200 and updated.json()["restart_required"]
                response = client.get("/api/setup/configuration", headers=headers)
                assert replacement not in response.text and key not in response.text and admin not in response.text
            product.import_legacy(config, source_env)
            assert product.editable_configuration()["workspace_root"] == "ui-updated-workspaces"
            assert product.configuration()["workspace_root"] == "legacy-workspaces"
            product.close()
            product = ProductConfiguration(config)
            product.activate()
            assert product.configuration()["workspace_root"] == "ui-updated-workspaces"
            assert product.secret("OPENAI_API_KEY") == replacement
            assert config.read_bytes() == original_file and source_env.is_file()
            assert not (root / "data/configuration.key").exists()
            results["checks"]["import_ui_edits_replay_restart_and_readonly_source"] = "PASS"
            product.close()
            product = None
            os.environ["FROG_CONFIG_ENCRYPTION_KEY"] = Fernet.generate_key().decode()
            try:
                ProductConfiguration(config)
            except ValueError as error:
                assert "incorrect" in str(error)
            else:
                raise AssertionError("Wrong key was accepted")
            del os.environ["FROG_CONFIG_ENCRYPTION_KEY"]
            try:
                ProductConfiguration(config)
            except ValueError as error:
                assert "requires" in str(error)
            else:
                raise AssertionError("Missing PostgreSQL key was regenerated")
            assert not (root / "data/configuration.key").exists()
            os.environ["FROG_CONFIG_ENCRYPTION_KEY"] = key
            results["checks"]["wrong_or_missing_key_fails_closed"] = "PASS"

            backup = run(["docker", "exec", container, "pg_dump", "-U", "frog", "-d", "frog_h5"])
            assert all(value not in backup for value in (original_secret, replacement, key, admin))
            run(["docker", "exec", container, "createdb", "-U", "frog", "frog_h5_restored"])
            run(["docker", "exec", "-i", container, "psql", "-v", "ON_ERROR_STOP=1", "-U", "frog", "-d", "frog_h5_restored"], backup)
            os.environ["FROG_DATABASE_URL"] = url.replace("/frog_h5", "/frog_h5_restored")
            product = ProductConfiguration(config)
            assert product.secret("OPENAI_API_KEY") == replacement
            assert product.configuration()["workspace_root"] == "ui-updated-workspaces"
            results["checks"]["database_backup_restore_with_original_external_key"] = "PASS"
            results["checks"]["no_plaintext_credentials_or_bootstrap_key_in_dump"] = "PASS"
        finally:
            if product is not None:
                product.close()
            run(["docker", "rm", "--force", "--volumes", container])
            config.chmod(0o600)
    results["checks"]["owned_container_volume_and_temp_cleanup"] = "PASS"
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
