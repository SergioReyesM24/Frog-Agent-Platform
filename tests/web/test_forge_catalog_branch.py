from app.web.setup import _sync_forge_repository_catalog


def test_forge_catalog_preserves_explicit_repository_base_across_saves(tmp_path):
    alias = "bitbucket-4-TEAM-service"
    remote = {
        "id": "TEAM/service",
        "external_id": "TEAM/service",
        "name": "service",
        "project_key": "TEAM",
        "slug": "service",
        "clone_url": "https://git.example/team/service.git",
        "default_branch": "main",
        "private": "true",
    }
    configuration = {
        "workspace_root": str(tmp_path / "workspaces"),
        "repositories": {
            alias: {"local_path": str(tmp_path / "service"), "base_branch": "develop"}
        },
        "bitbucket": {"available_repositories": [remote]},
        "native_api": {"repositories": [alias]},
    }
    _sync_forge_repository_catalog(configuration, tmp_path)
    assert configuration["repositories"][alias]["base_branch"] == "develop"
    configuration["repositories"][alias]["base_branch"] = "release"
    _sync_forge_repository_catalog(configuration, tmp_path)
    assert configuration["repositories"][alias]["base_branch"] == "release"
