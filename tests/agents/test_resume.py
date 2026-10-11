import unittest
from pathlib import Path, PurePosixPath
from unittest.mock import patch

from app.agents.configuration import create_resume_configuration
from app.agents.resume import (
    LinuxTerminalLauncher,
    ResumeBackendRegistry,
    ResumeCommand,
    ResumeError,
    create_terminal_launcher,
    valid_session_id,
)


class ResumeAdaptersTest(unittest.TestCase):
    def test_backend_commands_accept_opaque_valid_session_ids(self):
        session_id = "5c64e20c-2cb1-4c62-b587-9a0fd3696c94"
        registry, _environment = create_resume_configuration({})

        self.assertEqual(
            registry.command("codex_cli", session_id).arguments,
            ("resume", "--include-non-interactive", session_id),
        )
        self.assertEqual(
            registry.command("claude_code", session_id).arguments,
            ("--resume", session_id),
        )
        self.assertTrue(valid_session_id(session_id))
        self.assertTrue(valid_session_id("session-token-without-uuid"))
        self.assertFalse(valid_session_id(""))
        self.assertFalse(valid_session_id("session\x00token"))
        self.assertFalse(valid_session_id(None))

    def test_builtin_resume_adapters_reject_non_uuid_session_ids(self):
        registry, _environment = create_resume_configuration({})

        for backend in ("codex_cli", "claude_code"):
            with self.subTest(backend=backend), self.assertRaises(ResumeError):
                registry.command(backend, "session-token-without-uuid")

    def test_composed_resume_environment_only_includes_backend_credentials(self):
        registry, environment_for = create_resume_configuration(
            {
                "OPENAI_API_KEY": "openai-secret",
                "ANTHROPIC_API_KEY": "anthropic-secret",
                "JIRA_TOKEN": "jira-secret",
                "KEEP": "safe",
            }
        )

        codex = environment_for("codex_cli")
        claude = environment_for("claude_code")

        valid_uuid = "5c64e20c-2cb1-4c62-b587-9a0fd3696c94"
        self.assertEqual(registry.command("codex_cli", valid_uuid).executable, "codex")
        self.assertEqual(codex["OPENAI_API_KEY"], "openai-secret")
        self.assertNotIn("ANTHROPIC_API_KEY", codex)
        self.assertNotIn("JIRA_TOKEN", codex)
        self.assertEqual(codex["KEEP"], "safe")
        self.assertEqual(claude["ANTHROPIC_API_KEY"], "anthropic-secret")
        self.assertNotIn("OPENAI_API_KEY", claude)
        self.assertNotIn("JIRA_TOKEN", claude)
        self.assertTrue(registry.can_resume("codex_cli", valid_uuid))
        self.assertFalse(registry.can_resume("codex_cli", "session-token"))

    def test_unknown_backend_is_a_clear_not_found_error(self):
        with self.assertRaises(ResumeError) as failure:
            ResumeBackendRegistry().command("other", "session")
        self.assertEqual(failure.exception.status_code, 404)

    def test_core_resume_registry_has_no_provider_defaults(self):
        with self.assertRaises(ResumeError) as failure:
            ResumeBackendRegistry().command("codex_cli", "session")
        self.assertEqual(failure.exception.status_code, 404)

    def test_linux_launcher_uses_argv_without_a_shell(self):
        command = ResumeCommand("codex", ("resume", "session; echo unsafe"), "Codex")
        environment = {"PATH": "/bin", "SAFE": "yes"}
        patcher = patch("app.agents.resume.subprocess.Popen")
        popen = patcher.start()
        self.addCleanup(patcher.stop)
        popen.return_value = object()
        launcher = LinuxTerminalLauncher(
            lambda name: {
                "codex": "/usr/bin/codex",
                "xterm": "/usr/bin/xterm",
            }.get(name),
            environment={"DISPLAY": ":1"},
        )

        process = launcher.launch(
            command, cwd=Path("/workspace/project"), environment=environment
        )

        self.assertIs(process, popen.return_value)
        argv = popen.call_args.args[0]
        self.assertEqual(
            argv,
            [
                "/usr/bin/xterm",
                "-e",
                "/usr/bin/codex",
                "resume",
                "session; echo unsafe",
            ],
        )
        self.assertEqual(popen.call_args.kwargs["cwd"], Path("/workspace/project"))
        self.assertEqual(popen.call_args.kwargs["env"], environment)
        self.assertNotIn("shell", popen.call_args.kwargs)
        self.assertTrue(popen.call_args.kwargs["start_new_session"])

    def test_launcher_availability_uses_same_cli_and_terminal_resolution_as_launch(self):
        command = ResumeCommand("third-cli", ("resume", "token"), "Third CLI")
        linux = LinuxTerminalLauncher(
            lambda name: {
                "third-cli": "/usr/bin/third-cli",
                "xterm": "/usr/bin/xterm",
            }.get(name),
            environment={"WAYLAND_DISPLAY": "wayland-0"},
        )
        headless = LinuxTerminalLauncher(
            lambda name: {
                "third-cli": "/usr/bin/third-cli",
                "xterm": "/usr/bin/xterm",
            }.get(name),
            environment={},
        )
        missing_terminal = LinuxTerminalLauncher(
            lambda name: "/usr/bin/third-cli" if name == "third-cli" else None,
            environment={"DISPLAY": ":1"},
        )
        missing_cli = LinuxTerminalLauncher(
            lambda name: "/usr/bin/xterm" if name == "xterm" else None,
            environment={"DISPLAY": ":1"},
        )
        self.assertTrue(linux.can_launch(command))
        self.assertFalse(headless.can_launch(command))
        self.assertFalse(missing_terminal.can_launch(command))
        self.assertFalse(missing_cli.can_launch(command))

        windows = create_terminal_launcher(
            "nt",
            which=lambda name: {
                "third-cli": "C:/bin/third-cli.exe",
                "pwsh": "C:/bin/pwsh.exe",
            }.get(name),
        )
        missing_shell = create_terminal_launcher(
            "nt", which=lambda name: "C:/bin/third-cli.exe" if name == "third-cli" else None
        )
        missing_windows_cli = create_terminal_launcher(
            "nt", which=lambda name: "C:/bin/pwsh.exe" if name == "pwsh" else None
        )
        self.assertTrue(windows.can_launch(command))
        self.assertFalse(missing_shell.can_launch(command))
        self.assertFalse(missing_windows_cli.can_launch(command))

    def test_headless_linux_error_includes_safe_resume_command(self):
        launcher = create_terminal_launcher(
            "posix", which=lambda _name: None, environment={}
        )
        command = ResumeCommand("codex", ("resume", "session; echo unsafe"), "Codex")

        with self.assertRaises(ResumeError) as failure:
            launcher.launch(
                command,
                cwd=PurePosixPath("/workspace/my project"),
                environment={},
            )

        self.assertIn("cd '/workspace/my project'", str(failure.exception))
        self.assertIn("'session; echo unsafe'", str(failure.exception))
        self.assertIn("Resume this session", str(failure.exception))

    def test_windows_launcher_quotes_arguments_as_powershell_literals(self):
        launcher = create_terminal_launcher(
            "nt",
            which=lambda name: {
                "codex": "C:/bin/codex.exe",
                "pwsh": "C:/bin/pwsh.exe",
            }.get(name),
        )
        command = ResumeCommand("codex", ("resume", "a'; Write-Host bad"), "Codex")
        patcher = patch("app.agents.resume.subprocess.Popen")
        popen = patcher.start()
        self.addCleanup(patcher.stop)
        popen.return_value = object()
        with patch("app.agents.resume.subprocess.CREATE_NEW_CONSOLE", 16, create=True):
            launcher.launch(
                command, cwd=Path("C:/workspace"), environment={"SAFE": "yes"}
            )

        invocation = popen.call_args.args[0]
        self.assertEqual(invocation[:3], ["C:/bin/pwsh.exe", "-NoLogo", "-NoProfile"])
        self.assertIn("'a''; Write-Host bad'", invocation[-1])
        self.assertEqual(popen.call_args.kwargs["cwd"], Path("C:/workspace"))
        self.assertEqual(popen.call_args.kwargs["env"], {"SAFE": "yes"})


if __name__ == "__main__":
    unittest.main()
