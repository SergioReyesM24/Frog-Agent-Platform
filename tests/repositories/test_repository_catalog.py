from unittest.mock import patch

import pytest

from app.__main__ import load_jira_repository_resolver
from app.integrations.trackers.jira.repository_routing import (
    ConfiguredJiraRepositoryResolver,
)
from app.repositories.catalog import RepositoryCatalog


def configuration(tmp_path):
    return {
        "workspace_root": str(tmp_path / "worktrees"),
        "repositories": {"api": {
            "url": "https://github.com/example/api.git",
            "local_path": str(tmp_path / "api"),
            "base_branch": "main",
            "test_command": ["npm", "test"],
        }},
    }


def test_catalog_needs_no_tracker_configuration_or_network(tmp_path):
    config = configuration(tmp_path)
    with patch("subprocess.run", side_effect=AssertionError("unexpected process")):
        catalog = RepositoryCatalog(config)
        assert catalog.repository("api").test_command == ["npm", "test"]
        assert "api" in catalog
    with pytest.raises(ValueError, match="Unknown repository"):
        catalog.repository("missing")


def test_explicit_jira_bindings_need_no_bitbucket_credentials(tmp_path):
    config = configuration(tmp_path)
    config["jira_projects"] = {"ABC": {"repository": "api"}}
    with patch("app.__main__.BitbucketCredentials.load", side_effect=AssertionError("credentials")):
        resolver = load_jira_repository_resolver(config)
    assert isinstance(resolver, ConfiguredJiraRepositoryResolver)
    assert resolver.for_issue("ABC-1").git.url == config["repositories"]["api"]["url"]
