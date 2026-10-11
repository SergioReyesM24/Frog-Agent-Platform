import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import parse_qs, urlparse

import httpx
from fastapi.testclient import TestClient

from app.configuration import load_configuration
from app.integrations.trackers.jira.client import (
    JIRA_AUTOMATION_COMMENT_MARKER,
    JiraClient,
    JiraIssue,
    validate_poll_config,
)
from app.integrations.trackers.jira.orchestrator import process_ready_issue
from app.integrations.trackers.jira.poller import JiraPoller
from app.web.composition import create_composed_app as create_app


def jira_response(method, url, payload=None, status=200):
    request = httpx.Request(method, url)
    if payload is None:
        return httpx.Response(status, request=request)
    return httpx.Response(status, json=payload, request=request)


class JiraApiTest(unittest.TestCase):
    def setUp(self):
        self.client = JiraClient("https://jira.example", "secret")

    def test_client_loads_credentials_from_environment(self):
        with patch.dict(
            os.environ,
            {"JIRA_URL": "https://jira.example", "JIRA_TOKEN": "secret"},
        ):
            client = JiraClient.from_environment()
        self.assertEqual(client.base_url, "https://jira.example")
        self.assertEqual(client.token, "secret")
        self.assertNotIn("secret", repr(client))

    def test_connection_id_canonicalizes_the_endpoint_without_merging_contexts(self):
        first = JiraClient("HTTPS://JIRA.EXAMPLE:443/jira/", "secret")
        equivalent = JiraClient("https://jira.example/jira", "other-secret")
        different_context = JiraClient("https://jira.example/other", "secret")
        different_port = JiraClient("https://jira.example:8443/jira", "secret")
        self.assertEqual(first.connection_id, "https://jira.example/jira")
        self.assertEqual(first.connection_id, equivalent.connection_id)
        self.assertNotEqual(first.connection_id, different_context.connection_id)
        self.assertNotEqual(first.connection_id, different_port.connection_id)

    def test_connection_identity_rejects_non_base_url_components(self):
        for url in (
            "https://jira.example/jira?tenant=secret",
            "https://jira.example/jira#fragment",
            "https://user:jira-token@jira.example",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                JiraClient(url, "secret")

    def test_manual_issue_fetch_and_comment_still_use_jira(self):
        requests = []

        def respond(method, url, **kwargs):
            requests.append((method, url, kwargs))
            if method == "GET":
                if "/comment?" in url:
                    return jira_response(
                        method,
                        url,
                        {"startAt": 0, "maxResults": 100, "total": 0, "comments": []},
                    )
                return jira_response(
                    method,
                    url,
                    {
                        "key": "ABC-1",
                        "fields": {
                            "summary": "Title",
                            "description": "Request",
                            "issuetype": {"name": "Bug"},
                            "components": [{"name": "API"}],
                        },
                    },
                )
            return jira_response(method, url, status=204)

        with (
            patch("httpx.Client.request", side_effect=respond),
        ):
            self.assertEqual(
                self.client.fetch_issue("ABC-1"),
                JiraIssue("ABC-1", "Title", "Request", "Bug", ("API",)),
            )
            self.client.comment_on_issue("ABC-1", "Tests PASS")
            tagged = f"{JIRA_AUTOMATION_COMMENT_MARKER}\nAlready tagged"
            self.client.comment_on_issue("ABC-1", tagged)
            legacy_tagged = "<!-- codex-jira:v1 -->\nAlready tagged"
            self.client.comment_on_issue("ABC-1", legacy_tagged)
        self.assertIn("fields=summary,description,issuetype,components", requests[0][1])
        self.assertEqual(requests[0][2]["headers"]["Authorization"], "Bearer secret")
        self.assertIn("/comment?startAt=0&maxResults=100", requests[1][1])
        self.assertEqual(requests[2][0], "POST")
        self.assertEqual(
            requests[2][2]["json"],
            {"body": f"{JIRA_AUTOMATION_COMMENT_MARKER}\nTests PASS"},
        )
        self.assertNotIn("codex", requests[2][2]["json"]["body"])
        self.assertEqual(requests[3][2]["json"], {"body": tagged})
        self.assertEqual(requests[4][2]["json"], {"body": legacy_tagged})

    def test_fetch_issue_pages_comments_and_filters_only_tagged_flow_comments(self):
        requests = []
        pages = {
            0: {
                "startAt": 0,
                "maxResults": 100,
                "total": 5,
                "comments": [
                    {"body": "First human comment"},
                    {"body": f"{JIRA_AUTOMATION_COMMENT_MARKER}\nExecution: SUCCESS"},
                    {"body": "<!-- codex-jira:v1 -->\nExecution: SUCCESS"},
                    {
                        "body": (
                            "A human quoted "
                            f"{JIRA_AUTOMATION_COMMENT_MARKER} in the text"
                        )
                    },
                ],
            },
            4: {
                "startAt": 4,
                "maxResults": 100,
                "total": 5,
                "comments": [{"body": "New human clarification"}],
            },
        }

        def respond(method, url, **kwargs):
            requests.append((method, url, kwargs))
            if "/comment?" in url:
                start_at = int(parse_qs(urlparse(url).query)["startAt"][0])
                return jira_response(method, url, pages[start_at])
            return jira_response(
                method,
                url,
                {
                    "key": "ABC-1",
                    "fields": {
                        "summary": "Title",
                        "description": "Request",
                        "issuetype": {"name": "Bug"},
                        "components": [{"name": "API"}],
                    },
                },
            )

        with patch("httpx.Client.request", side_effect=respond):
            issue = self.client.fetch_issue("ABC-1")

        self.assertEqual(
            issue.comments,
            (
                "First human comment",
                f"A human quoted {JIRA_AUTOMATION_COMMENT_MARKER} in the text",
                "New human clarification",
            ),
        )
        comment_requests = [
            request for request in requests if "/comment?" in request[1]
        ]
        self.assertEqual(len(comment_requests), 2)
        self.assertEqual(
            [
                parse_qs(urlparse(request[1]).query)["startAt"][0]
                for request in comment_requests
            ],
            ["0", "4"],
        )

    def test_fetch_non_bug_issue_includes_human_comments(self):
        requests = []

        def respond(method, url, **kwargs):
            requests.append((method, url, kwargs))
            if "/comment?" in url:
                return jira_response(
                    method,
                    url,
                    {"comments": [{"body": "Human follow-up"}], "total": 1},
                )
            return jira_response(
                method,
                url,
                {
                    "key": "ABC-2",
                    "fields": {
                        "summary": "Task",
                        "description": "Request",
                        "issuetype": {"name": "Task"},
                        "components": [],
                    },
                },
            )

        with patch("httpx.Client.request", side_effect=respond):
            issue = self.client.fetch_issue("ABC-2")

        self.assertEqual(issue.comments, ("Human follow-up",))
        self.assertEqual(len(requests), 2)

    def test_search_uses_jql_and_paginates(self):
        pages = [
            {"issues": [{"key": "ABC-1"}], "total": 2},
            {"issues": [{"key": "ABC-2"}], "total": 2},
        ]
        requests = []

        async def respond(method, url, **kwargs):
            requests.append((method, url, kwargs))
            return jira_response(method, url, pages.pop(0))

        async def search():
            with patch(
                "httpx.AsyncClient.request",
                new_callable=AsyncMock,
                side_effect=respond,
            ):
                return await self.client.ready_issues_async("project = ABC")

        self.assertEqual(asyncio.run(search()), ["ABC-1", "ABC-2"])
        self.assertEqual(len(requests), 2)
        query = parse_qs(urlparse(requests[0][1]).query)
        self.assertEqual(query["jql"], ['(project = ABC) AND labels = "agent-ready"'])
        self.assertEqual(query["fields"], ["labels"])
        self.assertEqual(parse_qs(urlparse(requests[1][1]).query)["startAt"], ["1"])
        self.assertEqual(requests[0][2]["headers"]["Authorization"], "Bearer secret")

    def test_no_ready_tickets(self):
        async def search():
            with patch(
                "httpx.AsyncClient.request",
                new_callable=AsyncMock,
                return_value=jira_response(
                    "GET",
                    "https://jira.example/rest/api/2/search",
                    {"issues": [], "total": 0},
                ),
            ):
                return await self.client.ready_issues_async("project = ABC")

        self.assertEqual(asyncio.run(search()), [])

    def test_search_uses_configured_ready_label(self):
        requests = []

        async def respond(method, url, **kwargs):
            requests.append((method, url, kwargs))
            return jira_response(method, url, {"issues": [], "total": 0})

        async def search():
            with patch(
                "httpx.AsyncClient.request",
                new_callable=AsyncMock,
                side_effect=respond,
            ):
                return await self.client.ready_issues_async(
                    "project = ABC", "equipo-ready"
                )

        self.assertEqual(asyncio.run(search()), [])
        query = parse_qs(urlparse(requests[0][1]).query)
        self.assertEqual(query["jql"], ['(project = ABC) AND labels = "equipo-ready"'])

    def test_claim_and_skip_when_not_ready(self):
        requests = []
        labels = ["agent-ready", "other"]

        async def respond(method, url, **kwargs):
            requests.append((method, url, kwargs))
            if method == "GET":
                return jira_response(method, url, {"fields": {"labels": labels}})
            return jira_response(method, url, status=204)

        async def update_labels():
            with patch(
                "httpx.AsyncClient.request",
                new_callable=AsyncMock,
                side_effect=respond,
            ):
                self.assertTrue(
                    await self.client.change_issue_label_async(
                        "ABC-1", "agent-ready", "agent-processing"
                    )
                )
                labels[:] = ["agent-done"]
                self.assertFalse(
                    await self.client.change_issue_label_async(
                        "ABC-1", "agent-ready", "agent-processing"
                    )
                )

        asyncio.run(update_labels())
        self.assertEqual([request[0] for request in requests], ["GET", "PUT", "GET"])
        self.assertEqual(
            requests[1][2]["json"],
            {
                "update": {
                    "labels": [{"remove": "agent-ready"}, {"add": "agent-processing"}]
                }
            },
        )

    def test_async_polling_requests_use_httpx(self):
        requests = []

        async def respond(method, url, **kwargs):
            requests.append((method, url, kwargs))
            if "search?" in url:
                return jira_response(
                    method, url, {"issues": [{"key": "ABC-1"}], "total": 1}
                )
            if method == "GET":
                return jira_response(
                    method, url, {"fields": {"labels": ["agent-ready"]}}
                )
            return jira_response(method, url, status=204)

        async def exercise():
            with patch(
                "httpx.AsyncClient.request",
                new_callable=AsyncMock,
                side_effect=respond,
            ):
                self.assertEqual(
                    await self.client.ready_issues_async("project = ABC"), ["ABC-1"]
                )
                self.assertTrue(
                    await self.client.change_issue_label_async(
                        "ABC-1", "agent-ready", "agent-processing"
                    )
                )

        asyncio.run(exercise())
        self.assertEqual([request[0] for request in requests], ["GET", "GET", "PUT"])
        self.assertEqual(
            requests[2][2]["json"],
            {
                "update": {
                    "labels": [{"remove": "agent-ready"}, {"add": "agent-processing"}]
                }
            },
        )

    def test_poll_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.json"
            config.write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Set jira.jql"):
                validate_poll_config(load_configuration(config))
            config.write_text(
                json.dumps(
                    {"jira": {"jql": "project = ABC", "poll_interval_seconds": 5}}
                )
            )
            self.assertEqual(
                validate_poll_config(load_configuration(config)),
                (5.0, "project = ABC", "agent-ready"),
            )
            config.write_text(
                json.dumps(
                    {"jira": {"jql": "project = ABC", "ready_label": "equipo-ready"}}
                )
            )
            self.assertEqual(
                validate_poll_config(load_configuration(config)),
                (30.0, "project = ABC", "equipo-ready"),
            )
            for invalid in (
                'ready" OR labels = "other',
                "agent-processing",
                "codex-processing",
            ):
                config.write_text(
                    json.dumps(
                        {"jira": {"jql": "project = ABC", "ready_label": invalid}}
                    )
                )
                with self.assertRaisesRegex(ValueError, "jira.ready_label"):
                    validate_poll_config(load_configuration(config))
            config.write_text(
                json.dumps(
                    {"jira": {"jql": "project = ABC", "poll_interval_seconds": 0}}
                )
            )
            with self.assertRaisesRegex(ValueError, "must be positive"):
                validate_poll_config(load_configuration(config))


class PollingTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = JiraClient("https://jira.example", "secret")

    async def test_shutdown_waits_for_active_issue(self):
        started = asyncio.Event()
        finish = asyncio.Event()

        async def process(issue_key):
            started.set()
            await finish.wait()

        async def search():
            return ["ABC-1"]

        poller = JiraPoller(60, search, process)
        task = asyncio.create_task(poller.run())
        await asyncio.wait_for(started.wait(), timeout=2)
        poller.stop()
        self.assertFalse(task.done())
        finish.set()
        await asyncio.wait_for(task, timeout=2)
        self.assertFalse(poller.running)

    async def test_failed_ticket_does_not_block_next_issue(self):
        seen = []
        poller = None

        async def process(issue_key):
            seen.append(issue_key)
            if issue_key == "ABC-1":
                raise RuntimeError("ticket failed")
            poller.stop()

        async def search():
            return ["ABC-1", "ABC-2"]

        poller = JiraPoller(60, search, process)
        with self.assertLogs(level="ERROR"):
            await asyncio.wait_for(poller.run(), timeout=2)
        self.assertEqual(seen, ["ABC-1", "ABC-2"])

    async def test_no_issues_means_no_processing(self):
        calls = []
        poller = None

        async def search():
            poller.stop()
            return []

        async def process(issue):
            calls.append(issue)

        poller = JiraPoller(1, search, process)
        await poller.run()
        self.assertEqual(calls, [])
        self.assertIsNotNone(poller.last_poll)
        self.assertEqual(poller.last_ready_issues, [])

    async def test_sequential_issues_and_clean_stop(self):
        seen = []
        started = asyncio.Event()
        poller = None

        async def process(issue_key):
            seen.append(issue_key)
            if len(seen) == 2:
                poller.stop()
                started.set()

        async def search():
            return ["ABC-1", "ABC-2"]

        poller = JiraPoller(0.01, search, process)
        task = asyncio.create_task(poller.run())
        await asyncio.wait_for(started.wait(), timeout=2)
        await task
        self.assertEqual(seen, ["ABC-1", "ABC-2"])
        self.assertEqual(poller.last_ready_issues, ["ABC-1", "ABC-2"])
        self.assertFalse(poller.running)
        self.assertIsNone(poller.current_issue)

    async def test_jira_error_does_not_stop_polling(self):
        called = 0
        poller = None

        async def search():
            nonlocal called
            called += 1
            if called == 1:
                raise ConnectionError("unavailable")
            poller.stop()
            return []

        async def process(issue):
            pass

        poller = JiraPoller(0.01, search, process)
        with self.assertLogs(level="ERROR"):
            await asyncio.wait_for(poller.run(), timeout=2)
        self.assertEqual(called, 2)

    async def test_processing_precedes_work_and_done_or_failed(self):
        for result, expected in ((True, "agent-done"), (False, "agent-failed")):
            with self.subTest(result=result):
                actions = []

                def label(issue, previous, next_label, actions=actions):
                    actions.append(("label", previous, next_label))
                    return True

                def process(
                    issue,
                    git,
                    tests,
                    registry,
                    *,
                    actions=actions,
                    result=result,
                    **kwargs,
                ):
                    actions.append(("work", issue))
                    return result

                with (
                    patch(
                        "app.integrations.trackers.jira.client.JiraClient.change_issue_label_async",
                        side_effect=label,
                    ),
                    patch("app.integrations.trackers.jira.orchestrator.run", side_effect=process),
                ):
                    await process_ready_issue(
                        "ABC-1", None, [], jira_client=self.client
                    )
                self.assertEqual(
                    actions,
                    [
                        ("label", "agent-ready", "agent-processing"),
                        ("work", "ABC-1"),
                        ("label", "agent-processing", expected),
                    ],
                )

    async def test_needs_evidence_receives_distinct_jira_label(self):
        registry = Mock()
        registry.get.return_value = {"status": "NEEDS_EVIDENCE"}
        with (
            patch(
                "app.integrations.trackers.jira.client.JiraClient.change_issue_label_async",
                return_value=True,
            ) as label,
            patch("app.integrations.trackers.jira.orchestrator.run", return_value=False),
        ):
            await process_ready_issue(
                "ABC-1", None, [], registry=registry, jira_client=self.client
            )
        self.assertEqual(
            label.await_args_list[-1].args,
            ("ABC-1", "agent-processing", "agent-needs-evidence"),
        )

    async def test_red_confirmation_receives_distinct_jira_label(self):
        registry = Mock()
        registry.get.return_value = {"status": "RED_CONFIRMED"}
        with (
            patch(
                "app.integrations.trackers.jira.client.JiraClient.change_issue_label_async",
                return_value=True,
            ) as label,
            patch("app.integrations.trackers.jira.orchestrator.run", return_value=True),
        ):
            await process_ready_issue(
                "ABC-1", None, [], registry=registry, jira_client=self.client
            )
        self.assertEqual(
            label.await_args_list[-1].args,
            ("ABC-1", "agent-processing", "agent-red-confirmed"),
        )

    async def test_not_ready_is_not_processed(self):
        with (
            patch(
                "app.integrations.trackers.jira.client.JiraClient.change_issue_label_async",
                return_value=False,
            ) as label,
            patch("app.integrations.trackers.jira.orchestrator.run") as process,
        ):
            await process_ready_issue("ABC-1", None, [], jira_client=self.client)
        label.assert_called_once_with("ABC-1", "agent-ready", "agent-processing")
        process.assert_not_called()

    async def test_configured_label_is_claimed_before_processing(self):
        actions = []

        def label(issue, previous, new_label):
            actions.append((previous, new_label))
            return True

        with (
            patch(
                "app.integrations.trackers.jira.client.JiraClient.change_issue_label_async", side_effect=label
            ),
            patch("app.integrations.trackers.jira.orchestrator.run", return_value=True) as process,
        ):
            await process_ready_issue(
                "ABC-1", None, [], "equipo-ready", jira_client=self.client
            )
        self.assertEqual(
            actions,
            [
                ("equipo-ready", "agent-processing"),
                ("agent-processing", "agent-done"),
            ],
        )
        process.assert_called_once_with(
            "ABC-1",
            None,
            [],
            None,
            cancellation=None,
            config_path=None,
            store=None,
            workspace_retention=None,
            jira_client=self.client,
        )

    async def test_processing_exception_marks_failed(self):
        labels = []

        def label(issue, previous, next_label):
            labels.append(next_label)
            return True

        with (
            patch(
                "app.integrations.trackers.jira.client.JiraClient.change_issue_label_async", side_effect=label
            ),
            patch("app.integrations.trackers.jira.orchestrator.run", side_effect=RuntimeError("oops")),
            patch("app.integrations.trackers.jira.client.JiraClient.comment_on_issue") as comment,
            self.assertLogs(level="ERROR"),
        ):
            await process_ready_issue("ABC-1", None, [], jira_client=self.client)
        self.assertEqual(labels, ["agent-processing", "agent-failed"])
        self.assertIn("Execution: FAILED", comment.call_args.args[1])


class LocalApiTest(unittest.TestCase):
    def test_health_and_status_lifecycle(self):
        async def search():
            return []

        async def process(issue):
            pass

        poller = JiraPoller(60, search, process)
        with TestClient(create_app(poller)) as client:
            self.assertEqual(client.get("/health").json(), {"status": "ok"})
            status = client.get("/status").json()
            self.assertEqual(status["poller_running"], True)
            self.assertEqual(status["last_ready_issues"], [])
        self.assertFalse(poller.running)


if __name__ == "__main__":
    unittest.main()
