import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from app.agents.backend import (
    ClaudeCodeBackend,
    CodexCliBackend,
    CommandCliBackend,
    FakeAgentBackend,
    _ClaudeStreamOutput,
    _CodexStreamOutput,
    available_backends,
    configured_agents,
)
from app.agents.codex_cli import CodexCliSettings
from app.agents.policy import (
    AgentAccess,
    AgentPolicy,
    SessionPersistence,
    SubmissionContract,
    SubmissionMode,
)
from app.domain import AgentRequest, AgentResult, WorkItem
from app.runtime.execution import ExecutionSpec
from app.runtime.process_runner import ProcessCancelled


class AgentBackendTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        workspace = Path(directory.name) / "review-184"
        workspace.mkdir()
        self.item = WorkItem(
            source="bitbucket_pr",
            external_id="backend#184",
            type="code_review",
            state="ready",
            title="Review changes",
            description="Check the diff",
            repository="backend",
            branch="agent/review-184",
            workspace=workspace,
            source_revision="a83cd12",
        )
        self.request = AgentRequest(
            work_item=self.item,
            role="reviewer",
            prompt="Review these changes",
            cwd=self.item.workspace,
            policy=AgentPolicy(
                access=AgentAccess.READ_ONLY,
                submission=SubmissionContract(SubmissionMode.REVIEW, required=True),
                log_stem=workspace / "review-184",
            ),
        )

    async def test_work_item_metadata_is_independent_and_external_id_is_generic(self):
        other = WorkItem(
            source="jira",
            external_id="IAGAVSEG-723",
            type="bug",
            state="ready",
            title="Fix bug",
            description="Steps to reproduce",
            repository="backend",
            branch="agent/IAGAVSEG-723",
            workspace=Path("workspaces/IAGAVSEG-723"),
        )
        self.item.source_metadata["pull_request_id"] = 184
        self.assertEqual(other.source_metadata, {})
        self.assertIsNone(other.id)
        self.assertIsNone(other.source_revision)
        self.assertEqual(self.item.external_id, "backend#184")

    async def test_pr_fix_uses_workspace_write_and_staged_fix_submission(self):
        self.item.type = "code_fix"
        self.request.role = "implementer"
        self.request.policy = AgentPolicy(
            access=AgentAccess.WORKSPACE_WRITE,
            submission=SubmissionContract(SubmissionMode.PR_FIX, required=True),
        )
        runner = SimpleNamespace(
            run=AsyncMock(
                return_value=SimpleNamespace(
                    exit_code=0,
                    stdout="",
                    stderr="",
                    duration_seconds=0.1,
                    timed_out=False,
                )
            )
        )
        session = MagicMock()
        session.read_result.return_value = SimpleNamespace(
            value={
                "kind": "pr_fix",
                "payload": {"status": "fixed", "summary": "Corrected"},
            },
            error=None,
        )
        with patch("app.agents.backend.submission_session_for") as open_session:
            open_session.return_value.__enter__.return_value = session
            result = await CodexCliBackend(runner, executable="codex.cmd").execute(
                self.request
            )
        self.assertEqual(
            runner.run.await_args.args[0].args[:3],
            ("exec", "--sandbox", "workspace-write"),
        )
        self.assertEqual(result.parsed_output["kind"], "pr_fix")

    async def test_fake_backend_records_requests_and_returns_configured_result(self):
        for result in (
            AgentResult(True, 0, "done", "", "done", {"status": "ok"}),
            AgentResult(False, 3, "", "failed", "failed"),
        ):
            with self.subTest(success=result.success):
                backend = FakeAgentBackend(result)
                self.assertEqual(backend.name, "fake")
                self.assertIs(await backend.execute(self.request), result)
                self.assertEqual(backend.calls, [self.request])

    async def test_codex_uses_read_only_sandbox_and_filters_integration_credentials(
        self,
    ):
        runner = SimpleNamespace(
            run=AsyncMock(
                return_value=SimpleNamespace(
                    exit_code=0,
                    stdout="answer",
                    stderr="progress",
                    duration_seconds=0.1,
                    timed_out=False,
                )
            )
        )
        backend = CodexCliBackend(runner, executable="codex.cmd")
        self.item.external_id = "../untrusted"
        with patch.dict(
            os.environ,
            {
                "JIRA_URL": "secret",
                "JIRA_TOKEN": "secret",
                "BITBUCKET_API_TOKEN": "secret",
                "JFROG_TOKEN": "private-package-token",
                "PIP_INDEX_URL": "https://user:private-package-token@example.invalid/simple",
                "KEEP": "value",
            },
            clear=True,
        ):
            session = MagicMock()
            session.codex_config_override.return_value = (
                "mcp_servers={orchestrator_submission={tools={submit_review="
                '{approval_mode="approve"}}}}'
            )
            session.read_result.return_value = SimpleNamespace(
                value={"kind": "review", "payload": {}}, error=None
            )
            with patch("app.agents.backend.submission_session_for") as open_session:
                open_session.return_value.__enter__.return_value = session
                result = await backend.execute(self.request)

        process_request = runner.run.await_args.args[0]
        self.assertIsInstance(process_request, ExecutionSpec)
        self.assertEqual(process_request.executable, "codex.cmd")
        self.assertEqual(
            process_request.args[:7],
            ("exec", "--sandbox", "read-only", "--json", "-c", "shell_environment_policy.ignore_default_excludes=false", "--ephemeral"),
        )
        self.assertEqual(process_request.args[7], "-c")
        self.assertIn("submit_review", process_request.args[8])
        self.assertEqual(process_request.cwd, self.request.cwd)
        self.assertEqual(process_request.stdin, self.request.prompt)
        self.assertEqual(process_request.env, {"KEEP": "value"})
        self.assertTrue(result.success)
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.raw_output, "answer\nprogress")
        self.assertEqual(result.parsed_output, {"kind": "review", "payload": {}})
        self.assertEqual(
            (self.request.cwd / "review-184-codex_cli-stdout.log").read_text(
                encoding="utf-8"
            ),
            "answer",
        )
        self.assertEqual(
            (self.request.cwd / "review-184-codex_cli-proof.log").read_text(
                encoding="utf-8"
            ),
            "progress",
        )
        self.assertTrue(list(self.request.cwd.glob("*codex_cli*.log")))
        self.assertFalse(
            (self.request.cwd.parent.parent / "untrusted-codex-proof.log").exists()
        )

    async def test_remote_codex_enforces_read_only_before_launching_cli(self):
        runner = SimpleNamespace(
            run=AsyncMock(
                return_value=SimpleNamespace(
                    exit_code=0,
                    stdout="answer",
                    stderr="",
                    duration_seconds=0.1,
                    timed_out=False,
                )
            )
        )
        backend = CodexCliBackend(
            runner, executable="codex.cmd", externally_sandboxed=True
        )

        self.request.policy = AgentPolicy(access=AgentAccess.WORKSPACE_WRITE)
        await backend.execute(self.request)
        self.assertEqual(
            runner.run.await_args.args[0].args[:3],
            (
                "exec",
                "--dangerously-bypass-approvals-and-sandbox",
                "--json",
            ),
        )

        self.request.policy = AgentPolicy(access=AgentAccess.READ_ONLY)
        await backend.execute(self.request)
        execution = runner.run.await_args.args[0]
        self.assertEqual(execution.executable, sys.executable)
        self.assertEqual(
            (Path(execution.args[0]).name, execution.args[1]),
            ("read_only_exec.py", "codex.cmd"),
        )
        self.assertIn("--dangerously-bypass-approvals-and-sandbox", execution.args)

    async def test_jira_sessions_are_saved_for_later_cli_resume(self):
        request = AgentRequest(
            work_item=WorkItem(
                source="jira",
                external_id="ABC-1",
                type="task",
                state="ready",
                title="Fix issue",
                description="Details",
                repository="backend",
                branch="agent/ABC-1",
                workspace=self.item.workspace,
            ),
            role="implementer",
            prompt="Fix it",
            cwd=self.item.workspace,
            policy=AgentPolicy(
                access=AgentAccess.WORKSPACE_WRITE,
                session=SessionPersistence.RESUMABLE,
                submission=SubmissionContract(SubmissionMode.ISSUE_COMMENT, required=False),
            ),
        )
        events = [
            '{"type":"thread.started","thread_id":"123e4567-e89b-12d3-a456-426614174000"}',
            '{"type":"item.completed","item":{"type":"agent_message","text":"Done"}}',
        ]

        async def run(process_request):
            for event in events:
                process_request.on_output("stdout", event + "\n")
            return SimpleNamespace(
                exit_code=0,
                stdout="\n".join(events),
                stderr="",
                duration_seconds=0.1,
                timed_out=False,
            )

        runner = SimpleNamespace(run=AsyncMock(side_effect=run))
        result = await CodexCliBackend(runner, executable="codex.cmd").execute(request)
        process_request = runner.run.await_args.args[0]
        self.assertEqual(
            process_request.args[:4], ("exec", "--sandbox", "workspace-write", "--json")
        )
        self.assertNotIn("--ephemeral", process_request.args)
        self.assertEqual(result.stdout, "Done")
        self.assertEqual(result.session_id, "123e4567-e89b-12d3-a456-426614174000")

        claude_events = [
            '{"type":"system","subtype":"init","session_id":"123e4567-e89b-12d3-a456-426614174001"}',
            '{"type":"result","result":"Done"}',
        ]

        async def run_claude(process_request):
            for event in claude_events:
                process_request.on_output("stdout", event + "\n")
            return SimpleNamespace(
                exit_code=0,
                stdout="\n".join(claude_events),
                stderr="",
                duration_seconds=0.1,
                timed_out=False,
            )

        runner.run = AsyncMock(side_effect=run_claude)
        result = await ClaudeCodeBackend(runner, executable="claude.cmd").execute(
            request
        )
        self.assertEqual(result.session_id, "123e4567-e89b-12d3-a456-426614174001")
        self.assertNotIn("--no-session-persistence", runner.run.await_args.args[0].args)

    async def test_provider_name_does_not_change_access_or_session_policy(self):
        runner = SimpleNamespace(
            run=AsyncMock(
                return_value=SimpleNamespace(
                    exit_code=0,
                    stdout="done",
                    stderr="",
                    duration_seconds=0.1,
                    timed_out=False,
                )
            )
        )
        backend = CodexCliBackend(runner, executable="codex.cmd")
        for source in ("jira", "linear", "github"):
            self.item.source = source
            result = await backend.execute(self.request)
            process_request = runner.run.await_args.args[0]
            self.assertEqual(
                process_request.args[:7],
                ("exec", "--sandbox", "read-only", "--json", "-c", "shell_environment_policy.ignore_default_excludes=false", "--ephemeral"),
            )
            self.assertIsNone(result.session_id)

    async def test_command_cli_uses_explicit_argv_and_rejects_unenforced_read_only(self):
        runner = SimpleNamespace(
            run=AsyncMock(
                return_value=SimpleNamespace(
                    exit_code=0,
                    stdout="answer",
                    stderr="progress",
                    duration_seconds=0.1,
                    timed_out=False,
                )
            )
        )
        backend = CommandCliBackend(runner, ["my-agent", "--format", "plain"])
        with self.assertRaisesRegex(ValueError, "does not guarantee read-only"):
            await backend.execute(self.request)
        self.request.policy = AgentPolicy()
        result = await backend.execute(self.request)
        process_request = runner.run.await_args.args[0]
        self.assertEqual(process_request.executable, "my-agent")
        self.assertEqual(process_request.args, ("--format", "plain"))
        self.assertEqual(result.stdout, "answer")

    async def test_backend_registry_accepts_explicit_additional_backends(self):
        backend = FakeAgentBackend(AgentResult(True, 0, "", "", ""))
        with patch("app.agents.backend.shutil.which", return_value=None):
            self.assertEqual(available_backends(MagicMock(), {"local": backend}), {"local": backend})
            with self.assertRaisesRegex(ValueError, "empty"):
                available_backends(MagicMock(), {" ": backend})
        with (
            patch("app.agents.backend.shutil.which", side_effect=["codex", "claude"]),
            self.assertRaisesRegex(ValueError, "codex_cli"),
        ):
            available_backends(MagicMock(), {"codex_cli": backend})

    def test_provider_stream_parsers_extract_session_ids_and_answer(self):
        codex_output = _CodexStreamOutput(None)
        codex_output(
            "stdout",
            '{"type":"thread.started","thread_id":"123e4567-e89b-12d3-a456-426614174000"}\n',
        )
        codex_output(
            "stdout",
            '{"type":"item.completed","item":{"type":"agent_message","text":"Done"}}',
        )
        self.assertEqual(codex_output.finish(""), "Done")
        self.assertEqual(
            codex_output.session_id, "123e4567-e89b-12d3-a456-426614174000"
        )

        claude_output = _ClaudeStreamOutput(None)
        claude_output(
            "stdout",
            '{"type":"system","subtype":"init","session_id":"123e4567-e89b-12d3-a456-426614174001"}\n',
        )
        claude_output("stdout", '{"type":"result","result":"Done"}')
        self.assertEqual(claude_output.finish(""), "Done")
        self.assertEqual(
            claude_output.session_id, "123e4567-e89b-12d3-a456-426614174001"
        )

    def test_reports_are_separate_from_streamed_logs(self):
        codex = _CodexStreamOutput(None)
        codex("stdout", '{"type":"item.completed","item":{"type":"agent_message","text":"Progress"}}\n')
        codex("stdout", '{"type":"item.completed","item":{"type":"agent_message","text":"# Report"}}')
        self.assertIn("Progress", codex.finish(""))
        self.assertEqual(codex.final_response, "# Report")
        claude = _ClaudeStreamOutput(None)
        claude("stdout", '{"type":"stream_event","event":{"type":"content_block_delta","delta":{"type":"text_delta","text":"Progress"}}}\n')
        claude("stdout", '{"type":"assistant","message":{"content":[{"type":"tool_use","id":"1","name":"Bash"}]}}\n')
        claude("stdout", '{"type":"result","result":"# Report"}')
        logs = claude.finish("")
        self.assertIn("Progress", logs)
        self.assertIn("Bash", logs)
        self.assertEqual(claude.final_response, "# Report")

    def test_empty_final_response_does_not_fall_back_to_logs(self):
        result = AgentResult(True, 0, "progress", "diagnostics", "raw", final_response="")
        self.assertEqual(result.response_text, "")
        self.assertEqual(AgentResult(True, 0, "plain answer", "", "").response_text, "plain answer")

    def test_codex_activity_parser_skips_unhashable_item_types(self):
        activities = []
        output = _CodexStreamOutput(None, activities.append)

        output(
            "stdout",
            '{"type":"item.started","item":{"type":[]}}\n'
            '{"type":"item.started","item":{"type":"command_execution",'
            '"command":"git status"}}\n',
        )

        self.assertEqual(len(activities), 1)
        self.assertEqual(activities[0]["type"], "command")
        self.assertEqual(activities[0]["summary"], "git status")

    async def test_codex_reports_exit_failures_and_timeouts(self):
        runner = SimpleNamespace(run=AsyncMock())
        with patch("app.agents.backend.shutil.which", return_value=None):
            backend = CodexCliBackend(runner)
        for code, timed_out in ((7, False), (None, True)):
            with self.subTest(code=code, timed_out=timed_out):
                runner.run.return_value = SimpleNamespace(
                    exit_code=code, stdout="", stderr="failed", timed_out=timed_out
                )
                result = await backend.execute(self.request)
                self.assertFalse(result.success)
                self.assertEqual(result.exit_code, code)
                self.assertEqual(result.raw_output, "failed")
                self.assertEqual(
                    (self.request.cwd / "review-184-codex_cli-proof.log").read_text(
                        encoding="utf-8"
                    ),
                    "failed",
                )
        self.assertEqual(runner.run.await_args.args[0].executable, "codex")

    async def test_codex_logs_redact_jira_credentials(self):
        runner = SimpleNamespace(
            run=AsyncMock(
                return_value=SimpleNamespace(
                    exit_code=0,
                    stdout="answer private-token",
                    stderr="progress private-token",
                    timed_out=False,
                )
            )
        )
        with patch.dict(os.environ, {"JIRA_TOKEN": "private-token"}):
            await CodexCliBackend(runner, executable="codex.cmd").execute(self.request)
        for name in ("stdout", "proof"):
            log = self.request.cwd / f"review-184-codex_cli-{name}.log"
            self.assertNotIn("private-token", log.read_text(encoding="utf-8"))

    async def test_codex_propagates_process_errors_and_cancellation(self):
        runner = SimpleNamespace(run=AsyncMock())
        with patch("app.agents.backend.shutil.which", return_value="codex.cmd"):
            backend = CodexCliBackend(runner)
        for error in (OSError("not found"), ProcessCancelled()):
            with self.subTest(error=type(error).__name__):
                runner.run.side_effect = error
                with self.assertRaises(type(error)):
                    await backend.execute(self.request)

    async def test_configured_agents_resolves_roles_and_rejects_unknown_backends(self):
        backend = FakeAgentBackend(AgentResult(True, 0, "", "", ""))
        available = {"codex_cli": backend}
        self.assertEqual(
            configured_agents(
                {
                    "implementer": {"backend": "codex_cli"},
                    "reviewer": {"backend": "codex_cli"},
                },
                available,
            ),
            {"implementer": backend, "reviewer": backend},
        )
        with self.assertRaisesRegex(
            ValueError, "Unknown agent backend 'claude_cli' for role 'reviewer'"
        ):
            configured_agents({"reviewer": {"backend": "claude_cli"}}, available)
        with self.assertRaisesRegex(
            ValueError, "Unknown agent backend None for role 'implementer'"
        ):
            configured_agents({"implementer": {}}, available)

    async def test_codex_azure_uses_deployment_and_only_forwards_azure_key(self):
        runner = SimpleNamespace(
            run=AsyncMock(
                return_value=SimpleNamespace(
                    exit_code=0,
                    stdout="answer",
                    stderr="",
                    duration_seconds=0.1,
                    timed_out=False,
                )
            )
        )
        settings = CodexCliSettings.from_configuration(
            {
                "provider": "azure",
                "base_url": "https://resource.openai.azure.com/",
                "model": "deployment-name",
            }
        )
        with patch.dict(
            os.environ,
            {
                "AZURE_OPENAI_API_KEY": "azure-test-key",
                "OPENAI_API_KEY": "openai-test-key",
            },
        ):
            await CodexCliBackend(
                runner, executable="codex", settings=settings
            ).execute(self.request)

        execution = runner.run.await_args.args[0]
        self.assertEqual(execution.env["AZURE_OPENAI_API_KEY"], "azure-test-key")
        self.assertNotIn("OPENAI_API_KEY", execution.env)
        self.assertIn('model="deployment-name"', execution.args)
        self.assertIn('model_provider="azure"', execution.args)
        self.assertIn(
            'model_providers.azure.base_url="https://resource.openai.azure.com/openai/v1"',
            execution.args,
        )
        self.assertIn(
            'model_providers.azure.env_key="AZURE_OPENAI_API_KEY"', execution.args
        )


if __name__ == "__main__":
    unittest.main()

