import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import tomllib

from app.integrations.trackers.jira.resume_mcp import create_resume_mcp_configuration


class ResumeMcpConfigurationTest(unittest.TestCase):
    def test_claude_receives_only_a_ticket_scoped_mcp_config(self):
        config = create_resume_mcp_configuration(
            "claude_code",
            "ABC-123",
            "http://127.0.0.1:8000/api/resume-mcp/jira-comment",
            "temporary-capability",
        )
        self.addCleanup(config.cleanup)

        self.assertEqual(config.cli_arguments[0], "--mcp-config")
        content = json.loads(Path(config.cli_arguments[1]).read_text(encoding="utf-8"))
        server = content["mcpServers"][config.server_name]
        self.assertIn("ABC-123", server["args"])
        self.assertIn("temporary-capability", server["args"])
        self.assertNotIn("JIRA_TOKEN", json.dumps(content))
        self.assertTrue(config.cleanup_directory)

    def test_codex_uses_a_temporary_profile_without_changing_user_config(self):
        with tempfile.TemporaryDirectory() as directory:
            codex_home = Path(directory)
            base_config = codex_home / "config.toml"
            base_config.write_text('model = "existing"\n', encoding="utf-8")
            with patch.dict(os.environ, {"CODEX_HOME": str(codex_home)}):
                config = create_resume_mcp_configuration(
                    "codex_cli",
                    "ABC-123",
                    "http://127.0.0.1:8000/api/resume-mcp/jira-comment",
                    "temporary-capability",
                    followup_endpoint=(
                        "http://127.0.0.1:8000/api/resume-mcp/bug-follow-up"
                    ),
                    followup_capability="temporary-followup-capability",
                )
            self.addCleanup(config.cleanup)

            self.assertEqual(config.cli_arguments[0], "--profile")
            profile = codex_home / f"{config.cli_arguments[1]}.config.toml"
            self.assertEqual(profile, config.cleanup_path)
            text = profile.read_text(encoding="utf-8")
            server = tomllib.loads(text)["mcp_servers"][config.server_name]
            self.assertIn("temporary-capability", text)
            self.assertIn("temporary-followup-capability", text)
            self.assertIn("ABC-123", text)
            self.assertNotIn("JIRA_TOKEN", text)
            self.assertEqual(server["command"], sys.executable)
            self.assertIn(
                "http://127.0.0.1:8000/api/resume-mcp/jira-comment",
                server["args"],
            )
            self.assertIn(
                "http://127.0.0.1:8000/api/resume-mcp/bug-follow-up",
                server["args"],
            )
            self.assertEqual(
                base_config.read_text(encoding="utf-8"), 'model = "existing"\n'
            )

    def test_followup_configuration_requires_a_separate_capability(self):
        with self.assertRaisesRegex(ValueError, "configured together"):
            create_resume_mcp_configuration(
                "codex_cli",
                "ABC-123",
                "http://127.0.0.1:8000/api/resume-mcp/jira-comment",
                "temporary-capability",
                followup_endpoint=(
                    "http://127.0.0.1:8000/api/resume-mcp/bug-follow-up"
                ),
            )


if __name__ == "__main__":
    unittest.main()
