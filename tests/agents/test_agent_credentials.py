import pytest

from app.runtime.environment import agent_environment, repository_command_environment


def test_adapter_selected_credentials_do_not_reach_repository_tests():
    values = {"OPENAI_API_KEY": "openai", "ANTHROPIC_API_KEY": "anthropic", "CUSTOM_AUTH": "custom", "JIRA_TOKEN": "jira", "KEEP": "value"}
    environment = agent_environment(values, credential_names=("OPENAI_API_KEY",))
    assert environment["OPENAI_API_KEY"] == "openai"
    assert "ANTHROPIC_API_KEY" not in environment
    assert "JIRA_TOKEN" not in environment
    assert "OPENAI_API_KEY" not in repository_command_environment(values)
    assert agent_environment(values, credential_names=("CUSTOM_AUTH",))["CUSTOM_AUTH"] == "custom"
    assert "CUSTOM_AUTH" not in repository_command_environment(values)


@pytest.mark.parametrize("name", ["JIRA_TOKEN", "BITBUCKET_API_TOKEN", "GITHUB_TOKEN", "GIT_PASSWORD", "UV_INDEX_PRIVATE_PASSWORD", "bad name"])
def test_backend_cannot_claim_integration_or_package_credentials(name):
    with pytest.raises(ValueError):
        agent_environment({name: "secret"}, credential_names=(name,))
