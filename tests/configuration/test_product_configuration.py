import json
import shutil
from unittest.mock import patch

import pytest
from cryptography.fernet import Fernet

from app.configuration import load_configuration
from app.product_configuration import (
    ProductConfiguration,
    initialize_product_configuration,
)
from app.runtime.environment import (
    agent_environment,
    repository_command_environment,
    repository_setup_environment,
)
from app.runtime.task_input import _validate_environment_name


def test_first_boot_without_env_preserves_key_and_ciphertext_across_restart(tmp_path):
    path = tmp_path / "config.json"
    assert initialize_product_configuration(path)
    product = ProductConfiguration(path)
    key = (tmp_path / "data/configuration.key").read_bytes()
    try:
        product.save({"workspace_root": "workspaces"}, {"OPENAI_API_KEY": "a-private-api-key"})
        product.activate()
        record = product.store.get_product_configuration()
        assert b"a-private-api-key" not in record["encrypted_secrets"]
        assert "a-private-api-key" not in json.dumps(record["configuration"])
        assert product.describe()["credentials"] == ["OPENAI_API_KEY"]
    finally:
        product.close()
    assert not path.exists() and not (tmp_path / ".env").exists()
    assert initialize_product_configuration(path)
    reopened = ProductConfiguration(path)
    try:
        assert reopened.secret("OPENAI_API_KEY") == "a-private-api-key"
        assert (tmp_path / "data/configuration.key").read_bytes() == key
        assert load_configuration(path)["workspace_root"] == "workspaces"
    finally:
        reopened.close()


def test_edit_preserves_secret_and_explicit_delete_removes_it(tmp_path):
    product = ProductConfiguration(tmp_path / "config.json")
    try:
        product.save({}, {"GITHUB_TOKEN": "github-private-token"})
        product.save({"workspace_root": "new"}, {})
        assert product.secret("GITHUB_TOKEN") == "github-private-token"
        product.save({"workspace_root": "new"}, {"GITHUB_TOKEN": None})
        assert product.secret("GITHUB_TOKEN") is None
    finally:
        product.close()


@pytest.mark.parametrize("name", ["FROG_CONFIG_ENCRYPTION_KEY", "FROG_ADMIN_TOKEN", "FROG_DATABASE_URL", "DATABASE_URL"])
def test_bootstrap_credentials_cannot_be_saved_or_forwarded(tmp_path, name):
    product = ProductConfiguration(tmp_path / "config.json")
    try:
        with pytest.raises(ValueError, match="Reserved"):
            product.save({}, {name: "protected-value"})
        assert product.store.get_product_configuration() is None
        with pytest.raises(ValueError, match="protected"):
            _validate_environment_name(name)
        with pytest.raises(ValueError, match="orchestration"):
            agent_environment({name: "protected-value"}, credential_names=(name,))
        assert name not in repository_command_environment({name: "protected-value"})
        assert name not in repository_setup_environment({name: "protected-value"})
    finally:
        product.close()


def test_missing_or_wrong_key_fails_without_regeneration(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    product = ProductConfiguration(path)
    product.save({}, {"TOKEN": "private-value"})
    product.close()
    key_path = tmp_path / "data/configuration.key"
    key = key_path.read_bytes()
    key_path.unlink()
    with pytest.raises(ValueError, match="missing"):
        ProductConfiguration(path)
    assert not key_path.exists()
    key_path.write_bytes(key)
    monkeypatch.setenv("FROG_CONFIG_ENCRYPTION_KEY", Fernet.generate_key().decode())
    with pytest.raises(ValueError, match="incorrect"):
        ProductConfiguration(path)
    assert key_path.read_bytes() == key


def test_invalid_configuration_and_persistence_failure_are_atomic(tmp_path):
    product = ProductConfiguration(tmp_path / "config.json")
    try:
        product.save({}, {"TOKEN": "original"})
        original = product.store.get_product_configuration()
        with pytest.raises(ValueError):
            product.save({"agent_runner": {"backend": "unknown"}}, {"TOKEN": "replacement"})
        assert product.store.get_product_configuration() == original
        with (
            patch.object(product.store, "commit_product_configuration", side_effect=RuntimeError("DB failure")),
            pytest.raises(RuntimeError),
        ):
            product.save({"workspace_root": "new"}, {"TOKEN": "replacement"})
        assert product.store.get_product_configuration() == original
    finally:
        product.close()


def test_import_is_explicit_and_replay_preserves_later_ui_edits(tmp_path):
    path = tmp_path / "config.json"
    env_path = tmp_path / ".env"
    path.write_text('{"workspace_root":"legacy", "database_path":"old.db"}')
    env_path.write_text('TOKEN="legacy-token"\nFROG_ADMIN_TOKEN=do-not-import\n')
    assert not initialize_product_configuration(path)
    product = ProductConfiguration(path)
    try:
        product.import_legacy(path, env_path)
        assert product.secret("TOKEN") == "legacy-token"
        assert product.secret("FROG_ADMIN_TOKEN") is None
        product.save({"workspace_root": "UI-edited"}, {"TOKEN": "updated-token"})
        product.import_legacy(path, env_path)
        assert product.editable_configuration()["workspace_root"] == "UI-edited"
        assert product.secret("TOKEN") == "updated-token"
        assert path.is_file() and env_path.is_file()
        path.write_text('{"workspace_root":"outdated-file"}')
        product.activate()
        assert load_configuration(path)["workspace_root"] == "UI-edited"
        with pytest.raises(ValueError, match="differs"):
            product.import_legacy(path, env_path)
    finally:
        product.close()


@pytest.mark.parametrize("credential_name", ["FROG_NATIVE_API_TOKEN", "FROG_DEPLOYMENT_PREVIEW_TOKEN"])
def test_native_api_credential_is_editable_and_external_secret_reference_is_explicit(tmp_path, monkeypatch, credential_name):
    monkeypatch.setenv("EXTERNAL_TOKEN", "deployment-value")
    product = ProductConfiguration(tmp_path / "config.json")
    try:
        product.save({}, {credential_name: "native-client-token"})
        assert product.secret(credential_name) == "native-client-token"
        assert "native-client-token" not in str(product.store.get_product_configuration())
        assert product.secret("EXTERNAL_TOKEN") is None
        product.save({"external_credentials": ["EXTERNAL_TOKEN"]}, {})
        assert product.secret("EXTERNAL_TOKEN") == "deployment-value"
        assert "deployment-value" not in str(product.store.get_product_configuration())
    finally:
        product.close()


def test_active_configuration_is_stable_until_restart_and_removed_credentials_do_not_reappear(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "old-host-value")
    product = ProductConfiguration(tmp_path / "config.json")
    try:
        product.save({"workspace_root": "first"}, {"OPENAI_API_KEY": "stored-value"})
        product.activate()
        product.save({"workspace_root": "pending"}, {"OPENAI_API_KEY": None})
        assert product.configuration()["workspace_root"] == "first"
        assert product.editable_configuration()["workspace_root"] == "pending"
        assert product.describe()["restart_required"] is True
        product.activate()
        assert product.configuration()["workspace_root"] == "pending"
        assert product.describe()["restart_required"] is False
        import os
        assert "OPENAI_API_KEY" not in os.environ
    finally:
        product.close()


@pytest.mark.parametrize("configuration", [
    {"github": {"token": "plaintext-credential"}},
    {"github": {"api_url": "https://user:password@github.example/api"}},
])
def test_plaintext_credentials_are_rejected_from_configuration_json(tmp_path, configuration):
    product = ProductConfiguration(tmp_path / "config.json")
    try:
        with pytest.raises(ValueError):
            product.save(configuration, {})
        assert product.store.get_product_configuration() is None
    finally:
        product.close()


def test_restore_detects_managed_database_without_marker_and_does_not_use_legacy_file(tmp_path):
    path = tmp_path / "config.json"
    initialize_product_configuration(path)
    product = ProductConfiguration(path)
    product.save({"workspace_root": "managed"}, {})
    product.activate()
    product.close()
    (tmp_path / "data/configuration.enabled").unlink()
    path.write_text('{"workspace_root":"old-file"}')
    assert initialize_product_configuration(path)
    assert load_configuration(path)["workspace_root"] == "managed"


def test_sqlite_offline_backup_restores_with_original_key(tmp_path):
    original = tmp_path / "original"
    original.mkdir()
    product = ProductConfiguration(original / "config.json")
    product.save({"workspace_root": "portable-workspaces"}, {"OPENAI_API_KEY": "backup-only-secret"})
    product.activate()
    product.close()
    restored = tmp_path / "restored"
    shutil.copytree(original / "data", restored / "data")
    assert initialize_product_configuration(restored / "config.json")
    product = ProductConfiguration(restored / "config.json")
    try:
        assert product.configuration()["workspace_root"] == "portable-workspaces"
        assert product.secret("OPENAI_API_KEY") == "backup-only-secret"
        assert product.describe()["restart_required"] is False
    finally:
        product.close()


def test_remote_agent_configuration_does_not_require_cli_on_control_plane(tmp_path):
    product = ProductConfiguration(tmp_path / "config.json")
    try:
        with patch("app.agents.backend.shutil.which", return_value=None):
            product.save({"agents": {"implementer": {"backend": "codex_cli"}},
                          "agent_runner": {"backend": "kubernetes"}}, {})
        assert product.describe()["configured"] is False  # incomplete drafts reopen setup
        with pytest.raises(ValueError, match="Unknown agent backend"):
            product.save({"agents": {"implementer": {"backend": "missing-cli"}}}, {})
    finally:
        product.close()


@pytest.mark.parametrize("configuration", [
    {"agents": []}, {"agents": {"implementer": "codex_cli"}},
    {"cli_backends": {"codex_cli": {"argv": ["replacement"]}}},
])
def test_invalid_agent_catalog_cannot_replace_last_valid_configuration(tmp_path, configuration):
    product = ProductConfiguration(tmp_path / "config.json")
    try:
        product.save({"workspace_root": "valid"}, {})
        with pytest.raises((TypeError, ValueError)):
            product.save(configuration, {})
        assert product.editable_configuration()["workspace_root"] == "valid"
    finally:
        product.close()


def test_python_indexes_validate_references_and_encrypt_separate_credentials(tmp_path):
    product = ProductConfiguration(tmp_path / "config.json")
    try:
        index = {
            "url": "https://packages.example.test/simple",
            "username_env": "ARTIFACTORY_USERNAME",
            "password_env": "ARTIFACTORY_PASSWORD",
        }
        product.save(
            {"python_package_indexes": [index]},
            {
                "ARTIFACTORY_USERNAME": "package-user",
                "ARTIFACTORY_PASSWORD": "package-secret",
            },
        )
        record = product.store.get_product_configuration()
        assert "package-secret" not in json.dumps(record["configuration"])
        assert b"package-secret" not in record["encrypted_secrets"]
        assert product.secret("ARTIFACTORY_PASSWORD") == "package-secret"
        with pytest.raises(ValueError):
            product.save(
                {
                    "repositories": {
                        "service": {
                            "python_package_indexes": [
                                {
                                    "url": "https://user:secret@packages.example.test/simple"
                                }
                            ]
                        }
                    }
                },
                {},
            )
        assert product.secret("ARTIFACTORY_PASSWORD") == "package-secret"
    finally:
        product.close()
