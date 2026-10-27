import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from app.agents.backend import FakeAgentBackend
from app.agents.configuration import create_resume_configuration
from app.domain import AgentResult
from app.integrations.trackers.linear.client import LinearClient
from app.integrations.trackers.linear.composition import run_linear_issue
from app.repositories.retention import WorkspaceRetention
from app.storage.persistence import RunStore


def git(cwd: Path, *arguments: str) -> None:
    subprocess.run(
        ["git", *arguments], cwd=cwd, capture_output=True, text=True, check=True
    )


class LinearGithubRepositoryFlowTest(unittest.TestCase):
    def test_linear_issue_executes_against_real_git_repo_and_reports_without_github_api(
        self,
    ):
        writes = []

        def handle(request):
            body = json.loads(request.content)
            if "AgentIssue" in body["query"]:
                return httpx.Response(
                    200,
                    json={
                        "data": {
                            "issue": {
                                "id": "issue-uuid",
                                "identifier": "ENG-42",
                                "title": "Set the payment bound",
                                "description": "Update the value.",
                                "url": "https://linear.app/acme/issue/ENG-42",
                                "team": {
                                    "id": "team-uuid",
                                    "name": "Engineering",
                                    "key": "ENG",
                                },
                                "project": {"id": "project-uuid", "name": "Payments"},
                                "state": {
                                    "id": "state-uuid",
                                    "name": "Todo",
                                    "type": "unstarted",
                                },
                                "labels": {
                                    "nodes": [{"id": "label", "name": "Change"}]
                                },
                                "comments": {
                                    "nodes": [],
                                    "pageInfo": {
                                        "hasNextPage": False,
                                        "endCursor": None,
                                    },
                                },
                            }
                        }
                    },
                )
            if "AgentCommentCreate" in body["query"]:
                writes.append(body["variables"]["input"])
                return httpx.Response(
                    200,
                    json={
                        "data": {
                            "commentCreate": {
                                "success": True,
                                "comment": {
                                    "id": "outcome",
                                    "body": body["variables"]["input"]["body"],
                                },
                            }
                        }
                    },
                )
            return httpx.Response(400)

        class WritingBackend(FakeAgentBackend):
            async def execute(self, request):
                result = await super().execute(request)
                (request.cwd / "result.txt").write_text(
                    "published from Linear\n", encoding="utf-8"
                )
                return result

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.dict(
                os.environ,
                {
                    "CUSTOM_LINEAR_AUTH": "test-linear-key",
                    "GIT_AUTHOR_NAME": "Linear Test",
                    "GIT_AUTHOR_EMAIL": "linear-test@example.com",
                    "GIT_COMMITTER_NAME": "Linear Test",
                    "GIT_COMMITTER_EMAIL": "linear-test@example.com",
                },
            ),
        ):
            retained_options = []
            root = Path(directory)
            remote = root / "remote.git"
            seed = root / "seed"
            git(root, "init", "--bare", str(remote))
            git(root, "init", "-b", "main", str(seed))
            git(seed, "config", "user.email", "test@example.com")
            git(seed, "config", "user.name", "Test")
            (seed / "README.md").write_text("seed\n", encoding="utf-8")
            git(seed, "add", "README.md")
            git(seed, "commit", "-m", "Initial")
            git(seed, "remote", "add", "origin", str(remote))
            git(seed, "push", "origin", "main")
            (root / "linear.yaml").write_text(
                "name: linear-change\nsteps:\n  - id: implement\n    type: agent\n    agent: implementer\n",
                encoding="utf-8",
            )

            def client_factory(token, **kwargs):
                return LinearClient(
                    token,
                    transport=httpx.MockTransport(handle),
                    **kwargs,
                )

            backend = WritingBackend(AgentResult(True, 0, "changed", "", "changed"))

            def retention_factory(*args, **kwargs):
                retained_options.append(kwargs)
                return WorkspaceRetention(*args, **kwargs)

            resume_configurations = []

            def resume_configuration_factory(environment, *, claude_code_settings=None):
                result = create_resume_configuration(environment, claude_code_settings=claude_code_settings)
                resume_configurations.append(result)
                return result

            with (
                patch(
                    "app.integrations.trackers.linear.composition.LinearClient",
                    side_effect=client_factory,
                ),
                patch(
                    "app.integrations.trackers.linear.composition.create_configured_agents",
                    return_value={"implementer": backend},
                ),
                patch(
                    "app.integrations.trackers.linear.composition.create_resume_configuration",
                    side_effect=resume_configuration_factory,
                ) as resume_factory,
                patch(
                    "app.integrations.trackers.linear.composition.WorkspaceRetention",
                    side_effect=retention_factory,
                ),
            ):
                result = run_linear_issue(
                    "ENG-42",
                    {
                        "claude_code": {"base_url": "https://models.example/claude", "model": "gateway-model"},
                        "linear": {
                            "token_env": "CUSTOM_LINEAR_AUTH",
                            "connection_id": "acme-prod",
                            "repositories": [
                                {
                                    "team_id": "team-uuid",
                                    "project_id": "project-uuid",
                                    "repository": "payments",
                                }
                            ],
                        },
                        "workspace_root": str(root / "workspaces"),
                        "repositories": {
                            "payments": {
                                "local_path": str(seed),
                                "remote_url": str(remote),
                                "base_branch": "main",
                                "test_command": ["python", "-m", "pytest"],
                            }
                        },
                        "routing": {"default": "linear.yaml"},
                        "database_path": str(root / "runs.db"),
                    },
                    root,
                    store=RunStore(root / "runs.db"),
                )

            self.assertTrue(result)
            resume_factory.assert_called_once()
            resume_environment = resume_configurations[0][1]("claude_code")
            self.assertEqual(resume_environment["ANTHROPIC_BASE_URL"], "https://models.example/claude")
            self.assertEqual(resume_environment["ANTHROPIC_MODEL"], "gateway-model")
            self.assertEqual(
                resume_factory.call_args.args[0]["CUSTOM_LINEAR_AUTH"],
                "test-linear-key",
            )
            self.assertEqual(len(retained_options), 1)
            self.assertIs(
                retained_options[0]["resume_backends"], resume_configurations[0][0]
            )
            self.assertIs(
                retained_options[0]["resume_environment_factory"],
                resume_configurations[0][1],
            )
            self.assertEqual(len(backend.calls), 1)
            self.assertEqual(len(writes), 1)
            self.assertEqual(writes[0]["issueId"], "issue-uuid")
            self.assertIn("Execution: SUCCESS", writes[0]["body"])
            self.assertEqual(
                RunStore(root / "runs.db").find_latest_run(
                    "linear", "ENG-42", connection_id="acme-prod"
                )["status"],
                "SUCCESS",
            )


if __name__ == "__main__":
    unittest.main()
