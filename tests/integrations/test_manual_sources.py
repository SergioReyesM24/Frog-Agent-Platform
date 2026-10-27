import os
import sys
from unittest.mock import ANY, patch

from app.__main__ import load_env, main
from app.runtime.agent_runner import LocalAgentRunner


def test_environment_loader_accepts_adapter_names_and_keeps_existing_values(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "export MY_TRACKER_AUTH='private'\nMY_CLI_AUTH=other\n"
        "EXISTING=changed\nINVALID-NAME=value\n",
        encoding="utf-8",
    )
    with patch.dict(os.environ, {"EXISTING": "original"}, clear=True):
        load_env(env_file)
        assert os.environ["MY_TRACKER_AUTH"] == "private"
        assert os.environ["MY_CLI_AUTH"] == "other"
        assert os.environ["EXISTING"] == "original"
        assert "INVALID-NAME" not in os.environ


def test_linear_dispatch_does_not_construct_jira_client(tmp_path):
    config = tmp_path / "config.json"
    config.write_text("{}", encoding="utf-8")
    with (
        patch.object(
            sys,
            "argv",
            ["app", "TEAM-1", "--source", "linear", "--config", str(config)],
        ),
        patch("app.__main__.load_env"),
        patch("app.__main__.open_run_store") as store,
        patch(
            "app.integrations.trackers.linear.composition.run_linear_issue",
            return_value=True,
        ) as execute,
        patch("app.__main__.JiraClient.from_environment") as jira,
    ):
        assert main() == 0
        execute.assert_called_once_with(
            "TEAM-1",
            {},
            config.resolve().parent,
            repository_name=None,
            store=store.return_value,
            config_path=config,
            agent_runner=ANY,
        )
        assert isinstance(execute.call_args.kwargs["agent_runner"], LocalAgentRunner)
        jira.assert_not_called()


def test_linear_source_can_start_the_configured_polling_server():
    with (
        patch.object(sys, "argv", ["app", "run", "--source", "linear"]),
        patch("app.__main__.load_env"),
        patch("app.__main__.run_application") as serve,
    ):
        assert main() == 0
        serve.assert_called_once()
