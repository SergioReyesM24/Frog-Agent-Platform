import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from app.__main__ import _server_host, _server_port, load_env
from app.integrations.forges.bitbucket.client import (
    BitbucketClient,
    BitbucketCredentials,
    PullRequestContext,
    load_bitbucket_config,
)


class BitbucketConfigurationTest(unittest.TestCase):
    def test_credentials_repr_does_not_expose_token(self):
        credentials = BitbucketCredentials("reviewer", "dummy-secret-token")

        self.assertNotIn("dummy-secret-token", repr(credentials))

    def test_server_host_defaults_and_validates_override(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(_server_host(), "127.0.0.1")
        with patch.dict(os.environ, {"ORCHESTRATOR_HOST": "0.0.0.0"}):
            self.assertEqual(_server_host(), "0.0.0.0")
        with (
            patch.dict(os.environ, {"ORCHESTRATOR_HOST": " "}),
            self.assertRaisesRegex(ValueError, "ORCHESTRATOR_HOST"),
        ):
            _server_host()

    def test_server_port_defaults_and_validates_override(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(_server_port(), 8000)
            self.assertEqual(_server_port({"server": {"port": 8123}}), 8123)
            self.assertEqual(_server_port({}), 8000)
        with patch.dict(os.environ, {"ORCHESTRATOR_PORT": "8001"}):
            self.assertEqual(_server_port(), 8001)
            self.assertEqual(_server_port({"server": {"port": 8123}}), 8001)
        for value in ("invalid", "0", "65536"):
            with (
                self.subTest(value=value),
                patch.dict(os.environ, {"ORCHESTRATOR_PORT": value}),
                self.assertRaisesRegex(ValueError, "ORCHESTRATOR_PORT"),
            ):
                _server_port()

        for value in (True, "8001", 0, 65536):
            with (
                self.subTest(configured_port=value),
                patch.dict(os.environ, {}, clear=True),
                self.assertRaisesRegex(ValueError, "server.port"),
            ):
                _server_port({"server": {"port": value}})
        with (
            patch.dict(os.environ, {}, clear=True),
            self.assertRaisesRegex(TypeError, "server must be an object"),
        ):
            _server_port({"server": []})

    def test_project_env_loader_reads_bitbucket_names_and_quoted_values(self):
        with tempfile.TemporaryDirectory() as directory:
            env_file = Path(directory) / ".env"
            env_file.write_text(
                'export BITBUCKET_URL="https://bitbucket.example/context"\n'
                "BITBUCKET_USERNAME=reviewer\n"
                "BITBUCKET_TOKEN='project-token'\n"
                "PIP_INDEX_URL=https://user:private-token@example.invalid/simple\n"
                "ORCHESTRATOR_HOST=0.0.0.0\n"
                "ORCHESTRATOR_PORT=8001\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {}, clear=True):
                load_env(env_file)
                self.assertEqual(
                    os.environ["BITBUCKET_URL"],
                    "https://bitbucket.example/context",
                )
                self.assertEqual(os.environ["ORCHESTRATOR_PORT"], "8001")
                self.assertEqual(os.environ["ORCHESTRATOR_HOST"], "0.0.0.0")
                self.assertEqual(
                    os.environ["PIP_INDEX_URL"],
                    "https://user:private-token@example.invalid/simple",
                )
                credentials = BitbucketCredentials.load(environment=os.environ.copy())
            self.assertEqual(
                credentials, BitbucketCredentials("reviewer", "project-token")
            )

    def test_credentials_load_from_explicit_env_file_and_environment_precedence(self):
        with tempfile.TemporaryDirectory() as directory:
            env_file = Path(directory) / "credentials.env"
            env_file.write_text(
                "BITBUCKET_USERNAME=file-user\nBITBUCKET_API_TOKEN=file-token\n",
                encoding="utf-8",
            )
            credentials = BitbucketCredentials.load(env_file, environment={})
            self.assertEqual(
                credentials, BitbucketCredentials("file-user", "file-token")
            )

            credentials = BitbucketCredentials.load(
                env_file,
                environment={
                    "BITBUCKET_USERNAME": "process-user",
                    "BITBUCKET_API_TOKEN": "process-token",
                },
            )
            self.assertEqual(
                credentials, BitbucketCredentials("process-user", "process-token")
            )

    def test_credentials_loader_does_not_search_codex_home_implicitly(self):
        with tempfile.TemporaryDirectory() as directory:
            codex_home = Path(directory)
            (codex_home / ".env").write_text(
                "BITBUCKET_USERNAME=legacy-user\nBITBUCKET_API_TOKEN=legacy-token\n",
                encoding="utf-8",
            )
            with (
                patch.dict(os.environ, {"CODEX_HOME": directory}, clear=True),
                self.assertRaisesRegex(ValueError, "explicitly configured env file"),
            ):
                BitbucketCredentials.load(environment={})

    def test_bitbucket_configuration_validates_url_interval_and_cache_root(self):
        self.assertEqual(
            load_bitbucket_config({"base_url": "https://bitbucket.example/context/"}),
            (
                "https://bitbucket.example/context",
                60.0,
                Path(tempfile.gettempdir()) / "agent-orchestrator-bitbucket",
            ),
        )
        self.assertEqual(
            load_bitbucket_config(
                {
                    "base_url": "https://bitbucket.example",
                    "poll_interval_seconds": 5,
                    "cache_root": "~/review-cache",
                }
            )[1:],
            (5.0, Path("~/review-cache").expanduser()),
        )
        with patch.dict(
            os.environ, {"BITBUCKET_URL": "https://bitbucket.example/from-env"}
        ):
            self.assertEqual(
                load_bitbucket_config({})[0],
                "https://bitbucket.example/from-env",
            )
        for settings in (
            [],
            {"base_url": ""},
            {"base_url": "file:///tmp/bitbucket"},
            {"base_url": "https://bitbucket.example", "poll_interval_seconds": True},
            {"base_url": "https://bitbucket.example", "poll_interval_seconds": 0},
        ):
            with (
                self.subTest(settings=settings),
                self.assertRaises((TypeError, ValueError)),
            ):
                load_bitbucket_config(settings)


class BitbucketClientTest(unittest.TestCase):
    def setUp(self):
        self.client = BitbucketClient(
            "https://bitbucket.example/context",
            BitbucketCredentials("reviewer", "token"),
        )

    def test_reads_repository_clone_url_and_default_branch(self):
        repository = {
            "slug": "payments-api",
            "project": {"key": "PAY"},
            "links": {
                "clone": [
                    {"name": "ssh", "href": "ssh://git@example/payments-api.git"},
                    {
                        "name": "http",
                        "href": "https://bitbucket.example/scm/pay/payments-api.git",
                    },
                ]
            },
        }
        with patch.object(
            self.client,
            "_request",
            side_effect=(repository, {"displayId": "master"}),
        ) as request:
            result = self.client.repository("PAY", "payments-api")

        self.assertEqual(result.project_key, "PAY")
        self.assertEqual(result.slug, "payments-api")
        self.assertEqual(
            result.clone_url,
            "https://bitbucket.example/scm/pay/payments-api.git",
        )
        self.assertEqual(result.default_branch, "master")
        self.assertEqual(
            [call.args[0] for call in request.call_args_list],
            [
                "/rest/api/1.0/projects/PAY/repos/payments-api",
                "/rest/api/1.0/projects/PAY/repos/payments-api/branches/default",
            ],
        )

    def test_lists_branches_filtered_by_issue_key(self):
        with patch.object(
            self.client,
            "_paged",
            return_value=[
                {"displayId": "feature/PAY-1-work"},
                {"id": "refs/heads/agent/PAY-1"},
            ],
        ) as paged:
            branches = self.client.branches_for_issue("PAY", "payments-api", "PAY-1")

        self.assertEqual(branches, ["feature/PAY-1-work", "agent/PAY-1"])
        self.assertEqual(
            paged.call_args.args[0],
            "/rest/api/1.0/projects/PAY/repos/payments-api/branches?filterText=PAY-1",
        )

    def test_lists_open_prs_assigned_to_authenticated_user(self):
        response = {
            "values": [
                {
                    "id": 42,
                    "toRef": {
                        "repository": {
                            "slug": "payments-api",
                            "project": {"key": "PAY"},
                        }
                    },
                }
            ],
            "isLastPage": True,
        }
        requests = []

        async def respond(method, url, **kwargs):
            requests.append((method, url, kwargs))
            return httpx.Response(200, json=response)

        async def assigned():
            with patch(
                "httpx.AsyncClient.request",
                new_callable=AsyncMock,
                side_effect=respond,
            ):
                return await self.client.assigned_open_pull_requests_async()

        refs = asyncio.run(assigned())
        self.assertEqual(
            requests[0][1],
            "https://bitbucket.example/context/rest/api/1.0/dashboard/pull-requests?role=REVIEWER&state=OPEN&limit=100&start=0",
        )
        self.assertEqual(len(refs), 1)
        self.assertEqual(refs[0].external_id, "PAY:payments-api#42")
        self.assertEqual(
            refs[0].url,
            "https://bitbucket.example/context/projects/PAY/repos/payments-api/pull-requests/42",
        )
        self.assertEqual(self.client.pull_request_ref(refs[0].external_id), refs[0])

    def test_paged_response_uses_server_next_page_start(self):
        with patch.object(
            self.client,
            "_request",
            side_effect=(
                {"values": [{"id": 1}], "isLastPage": False, "nextPageStart": 25},
                {"values": [{"id": 2}], "isLastPage": True},
            ),
        ) as request:
            values = self.client._paged("/rest/api/1.0/example")
        self.assertEqual(values, [{"id": 1}, {"id": 2}])
        self.assertEqual(
            [call.args[0] for call in request.call_args_list],
            [
                "/rest/api/1.0/example?limit=100&start=0",
                "/rest/api/1.0/example?limit=100&start=25",
            ],
        )

    def test_context_orders_comments_and_uses_activity_cursor(self):
        context = PullRequestContext(
            self.client.pull_request_ref("PAY:payments-api#42"),
            {},
            [
                {
                    "id": 15,
                    "createdDate": 200,
                    "comment": {"id": 115, "text": "second"},
                },
                {
                    "id": 11,
                    "createdDate": 100,
                    "comment": {"id": 111, "text": "first"},
                },
                {"id": 18, "createdDate": 300, "action": "APPROVED"},
            ],
            [],
            [],
        )
        self.assertEqual([comment["id"] for comment in context.comments], [111, 115])
        self.assertEqual(
            [comment["activity_id"] for comment in context.comments], [11, 15]
        )
        self.assertEqual(context.latest_activity_cursor, (300, 18))

    def test_context_separates_root_comments_from_thread_replies(self):
        context = PullRequestContext(
            self.client.pull_request_ref("PAY:payments-api#42"),
            {},
            [
                {
                    "id": 11,
                    "createdDate": 100,
                    "comment": {
                        "id": 111,
                        "createdDate": 100,
                        "text": "root",
                        "comments": [
                            {
                                "id": 112,
                                "createdDate": 400,
                                "text": "reply",
                                "comments": [
                                    {
                                        "id": 113,
                                        "createdDate": 500,
                                        "text": "nested reply",
                                    }
                                ],
                            }
                        ],
                    },
                },
                {"id": 18, "createdDate": 300, "action": "APPROVED"},
            ],
            [],
            [],
        )

        self.assertEqual([comment["id"] for comment in context.comments], [111])
        self.assertEqual(
            [comment["id"] for comment in context.thread_comments], [111, 112, 113]
        )
        self.assertEqual(
            [comment["activity_id"] for comment in context.thread_comments],
            [11, 11, 11],
        )
        self.assertEqual(
            [comment["activity_cursor"] for comment in context.thread_comments],
            [(100, 11), (400, 112), (500, 113)],
        )
        self.assertEqual(context.thread_comments[1]["parent"], {"id": 111})
        self.assertEqual(context.thread_comments[2]["parent"], {"id": 112})
        self.assertEqual(context.latest_activity_cursor, (300, 18))

    def test_post_comment_sends_thread_parent_and_inline_anchor(self):
        requests = []

        def respond(method, url, **kwargs):
            requests.append((method, url, kwargs))
            return httpx.Response(201, json={"id": 77, "version": 0})

        with patch("httpx.Client.request", side_effect=respond):
            result = self.client.add_comment(
                self.client.pull_request_ref("PAY:payments-api#42"),
                "response",
                parent_comment_id=12,
                anchor={
                    "path": "src/pay.py",
                    "line": 4,
                    "lineType": "ADDED",
                    "fileType": "TO",
                },
            )
        self.assertEqual(requests[0][0], "POST")
        self.assertEqual(
            requests[0][2]["json"],
            {
                "text": "response",
                "parent": {"id": 12},
                "anchor": {
                    "path": "src/pay.py",
                    "line": 4,
                    "lineType": "ADDED",
                    "fileType": "TO",
                },
            },
        )
        self.assertEqual(
            requests[0][2]["headers"]["Authorization"], "Basic cmV2aWV3ZXI6dG9rZW4="
        )
        self.assertEqual(result["id"], 77)

    def test_async_poller_reads_use_httpx(self):
        requests = []

        async def respond(method, url, **kwargs):
            requests.append((method, url, kwargs))
            if "/dashboard/pull-requests" in url:
                return httpx.Response(
                    200,
                    json={
                        "values": [
                            {
                                "id": 42,
                                "toRef": {
                                    "repository": {
                                        "slug": "payments-api",
                                        "project": {"key": "PAY"},
                                    }
                                },
                            }
                        ],
                        "isLastPage": True,
                    },
                )
            if "/activities" in url:
                return httpx.Response(200, json={"values": [], "isLastPage": True})
            if "/users/" in url:
                return httpx.Response(200, json={"slug": "reviewer"})
            return httpx.Response(200, json={"state": "OPEN"})

        async def exercise():
            with patch(
                "httpx.AsyncClient.request",
                new_callable=AsyncMock,
                side_effect=respond,
            ):
                self.assertEqual(
                    await self.client.current_user_slug_async(), "reviewer"
                )
                refs = await self.client.assigned_open_pull_requests_async()
                context = await self.client.pull_request_activity_async(refs[0])
            self.assertEqual(context.details["state"], "OPEN")
            self.assertEqual(context.activities, [])

        asyncio.run(exercise())
        self.assertEqual(len(requests), 4)
        self.assertTrue(
            all(
                request[2]["headers"]["Authorization"] == "Basic cmV2aWV3ZXI6dG9rZW4="
                for request in requests
            )
        )

    def test_resolved_activity_fetches_missing_resolution_date_from_comment(self):
        ref = self.client.pull_request_ref("PAY:payments-api#42")
        comment = {
            "id": 42,
            "text": "<!-- agent-review:v1:rereview-0-0 -->",
            "threadResolved": True,
            "threadResolvedDate": None,
        }

        async def respond(method, url, **kwargs):
            if "/activities" in url:
                return httpx.Response(
                    200,
                    json={
                        "values": [{"id": 1, "createdDate": 100, "comment": comment}],
                        "isLastPage": True,
                    },
                )
            if "/comments/42" in url:
                return httpx.Response(200, json={**comment, "threadResolvedDate": 3000})
            return httpx.Response(200, json={"state": "OPEN"})

        async def exercise():
            with patch(
                "httpx.AsyncClient.request", new_callable=AsyncMock, side_effect=respond
            ):
                context = await self.client.pull_request_activity_async(ref)
            self.assertEqual(context.comments[0]["threadResolvedDate"], 3000)

        asyncio.run(exercise())


if __name__ == "__main__":
    unittest.main()
