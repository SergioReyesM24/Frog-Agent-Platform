import os
import unittest
from unittest.mock import patch

from app.runtime.environment import (
    agent_environment,
    repository_command_environment,
    repository_setup_environment,
)


class ProcessEnvironmentTest(unittest.TestCase):
    def test_registry_credentials_reach_setup_but_not_agents_or_tests(self):
        values = {
            "JIRA_TOKEN": "jira-secret",
            "BITBUCKET_API_TOKEN": "bitbucket-secret",
            "ELASTIC_TOKEN": "elastic-secret",
            "GIT_PASSWORD": "git-secret",
            "JFROG_TOKEN": "jfrog-secret",
            "PIP_INDEX_URL": "https://user:secret@example.invalid/simple",
            "PIP_EXTRA_INDEX_URL": "https://extra.invalid/simple",
            "UV_INDEX_PRIVATE_USERNAME": "private-user",
            "OPENAI_API_KEY": "agent-auth",
            "GITHUB_TOKEN": "github-secret",
            "LINEAR_API_KEY": "linear-secret",
            "KEEP": "value",
        }
        with patch.dict(os.environ, values, clear=True):
            setup = repository_setup_environment()
            command = repository_command_environment()
            agent = agent_environment()

        self.assertEqual(setup["PIP_INDEX_URL"], values["PIP_INDEX_URL"])
        self.assertEqual(setup["PIP_EXTRA_INDEX_URL"], values["PIP_EXTRA_INDEX_URL"])
        self.assertEqual(setup["UV_DEFAULT_INDEX"], values["PIP_INDEX_URL"])
        self.assertEqual(setup["UV_EXTRA_INDEX_URL"], values["PIP_EXTRA_INDEX_URL"])
        self.assertEqual(setup["JFROG_TOKEN"], "jfrog-secret")
        for name in (
            "JIRA_TOKEN",
            "BITBUCKET_API_TOKEN",
            "ELASTIC_TOKEN",
            "GIT_PASSWORD",
            "GITHUB_TOKEN",
            "LINEAR_API_KEY",
        ):
            self.assertNotIn(name, setup)
        for environment in (command, agent):
            for name in (
                "JIRA_TOKEN",
                "BITBUCKET_API_TOKEN",
                "ELASTIC_TOKEN",
                "GIT_PASSWORD",
                "JFROG_TOKEN",
                "PIP_INDEX_URL",
                "PIP_EXTRA_INDEX_URL",
                "UV_DEFAULT_INDEX",
                "UV_EXTRA_INDEX_URL",
                "UV_INDEX_PRIVATE_USERNAME",
                "GITHUB_TOKEN",
                "LINEAR_API_KEY",
            ):
                self.assertNotIn(name, environment)
            self.assertNotIn("OPENAI_API_KEY", environment)
            self.assertEqual(environment["KEEP"], "value")

    def test_explicit_uv_indexes_take_precedence_over_pip_indexes(self):
        setup = repository_setup_environment(
            {
                "PIP_INDEX_URL": "https://pip.invalid/simple",
                "PIP_EXTRA_INDEX_URL": "https://extra-pip.invalid/simple",
                "UV_INDEX_URL": "https://uv.invalid/simple",
                "UV_EXTRA_INDEX_URL": "https://extra-uv.invalid/simple",
            }
        )

        self.assertNotIn("UV_DEFAULT_INDEX", setup)
        self.assertEqual(setup["UV_INDEX_URL"], "https://uv.invalid/simple")
        self.assertEqual(setup["UV_EXTRA_INDEX_URL"], "https://extra-uv.invalid/simple")
