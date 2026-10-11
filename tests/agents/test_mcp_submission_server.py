import asyncio
import tempfile
import unittest
from pathlib import Path

from app.agents.mcp.server import _server


class SubmissionToolDescriptionTest(unittest.TestCase):
    def test_work_item_tools_describe_provider_neutral_contracts(self):
        with tempfile.TemporaryDirectory() as directory:
            result_file = Path(directory) / "submission.json"
            for mode, expected_name, expected_phrase in (
                ("bug_review", "submit_bug_review", "verified bug fix"),
                ("investigation", "submit_investigation", "current bug"),
                ("issue_comment", "submit_issue_comment", "current work item"),
            ):
                with self.subTest(mode=mode):
                    tools = asyncio.run(_server(mode, result_file).list_tools())
                    selected = next(tool for tool in tools if tool.name == expected_name)
                    self.assertNotIn("Jira", selected.description)
                    self.assertIn(expected_phrase, selected.description)

