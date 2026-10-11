import pytest

from app.repositories.git.auth import configured_git_credentials
from app.runtime.environment import repository_command_environment
from app.runtime.redaction import redact_output


def test_git_authentication_is_explicit_and_does_not_escape_into_repo_commands():
    environment = {
        "CUSTOM_REPO_USER": "test-login",
        "CUSTOM_REPO_AUTH": "test-private-auth",
        "PATH": "safe",
    }
    credentials = configured_git_credentials(
        {"username_env": "CUSTOM_REPO_USER", "password_env": "CUSTOM_REPO_AUTH"},
        environment,
    )
    assert credentials.username == "test-login"
    assert credentials.password == "test-private-auth"
    assert repository_command_environment(environment) == {"PATH": "safe"}
    assert "test-private-auth" not in redact_output("test-private-auth")


@pytest.mark.parametrize(
    "settings", [{}, {"token": "inline"}, {"username_env": "U", "password_env": "P"}]
)
def test_git_authentication_rejects_missing_or_inline_credentials(settings):
    with pytest.raises(ValueError):
        configured_git_credentials(settings, {})


def test_absent_git_authentication_does_not_require_any_host_provider():
    assert configured_git_credentials(None, {}) is None
