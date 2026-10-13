import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.agents.resume import process_exists
from app.repositories.git.auth import GitCredentials, git_auth_environment
from app.repositories.git.execution import (
    GitCommandCancelled,
    GitCommandRunner,
    GitCommandTimeout,
)
from app.runtime.redaction import RedactionRegistry


class GitBoundaryTest(unittest.TestCase):
    def test_auth_helper_reads_credentials_from_environment_on_each_platform(self):
        for platform in ("nt", "posix"):
            with (
                self.subTest(platform=platform),
                patch(
                    "app.repositories.git.auth.os", SimpleNamespace(name=platform, fdopen=os.fdopen)
                ),
            ):
                credentials = GitCredentials("git-user", "git-password-secret")
                with git_auth_environment(credentials) as environment:
                    if platform == "nt":
                        helper_command = environment["GIT_CONFIG_VALUE_1"]
                        helper = Path(helper_command.split('"')[1])
                        source = helper.read_text(encoding="utf-8")
                        self.assertTrue(
                            helper_command.startswith("!cscript.exe //nologo")
                        )
                        self.assertIn('WScript.StdOut.WriteLine "username="', source)
                        self.assertIn('Environment("PROCESS")', source)
                        self.assertIn('"password="', source)
                        self.assertNotIn(credentials.username, source)
                        self.assertNotIn(credentials.password, source)
                        self.assertNotIn("cmd.exe", helper_command)
                        self.assertEqual(environment["GIT_CONFIG_COUNT"], "2")
                        self.assertNotIn("GIT_ASKPASS", environment)
                    else:
                        self.assertNotIn("GIT_ASKPASS", environment)
                        self.assertEqual(environment["GIT_CONFIG_COUNT"], "2")
                        helper_command = environment["GIT_CONFIG_VALUE_1"]
                        self.assertIn("$GIT_USERNAME", helper_command)
                        self.assertIn("$GIT_PASSWORD", helper_command)
                        self.assertNotIn(credentials.username, helper_command)
                        self.assertNotIn(credentials.password, helper_command)
                    self.assertEqual(environment["GIT_USERNAME"], credentials.username)
                    self.assertEqual(environment["GIT_PASSWORD"], credentials.password)
                if platform == "nt":
                    self.assertFalse(helper.exists())
                    self.assertFalse(helper.parent.exists())

    @unittest.skipUnless(os.name == "posix", "requires a POSIX shell")
    def test_posix_credential_helper_returns_metacharacters_as_data(self):
        credentials = GitCredentials("git-user", "dummy& echo PWNED > marker |<>$()")
        with git_auth_environment(credentials) as environment:
            with tempfile.TemporaryDirectory() as directory:
                result = subprocess.run(
                    ["git", "credential", "fill"],
                    cwd=directory,
                    env=environment,
                    check=True,
                    capture_output=True,
                    text=True,
                    input="protocol=https\nhost=example.test\n\n",
                )
                self.assertIn("username=git-user\n", result.stdout)
                self.assertIn(f"password={credentials.password}\n", result.stdout)
                self.assertFalse(Path(directory, "marker").exists())

    @unittest.skipUnless(os.name == "nt", "requires Windows Git and cscript.exe")
    def test_windows_credential_helper_treats_url_and_secrets_as_data(self):
        marker = Path(tempfile.gettempdir()) / f"git-askpass-marker-{os.getpid()}"
        marker.unlink(missing_ok=True)
        password = f'dummy& echo PWNED > "{marker}" |<>'
        credentials = GitCredentials("git-user", password)
        with git_auth_environment(credentials) as environment:
            host = f'example.test& echo PWNED > "{marker}" |<>'
            result = subprocess.run(
                ["git", "credential", "fill"],
                env=environment,
                input=f"protocol=https\nhost={host}\n\n",
                check=False,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("username=git-user\n", result.stdout)
            self.assertIn(f"password={password}\n", result.stdout)
            self.assertFalse(marker.exists())
            helper = Path(environment["GIT_CONFIG_VALUE_1"].split('"')[1])
        self.assertFalse(helper.exists())
        self.assertFalse(helper.parent.exists())

    def test_redaction_registers_future_integration_secrets_by_explicit_prefix(self):
        registry = RedactionRegistry()
        registry.register_environment(
            {
                "GITHUB_TOKEN": "github-secret",
                "LINEAR_API_KEY": "linear-secret",
                "UNRELATED": "keep",
            },
            prefixes=("GITHUB_", "LINEAR_"),
            purpose="integration credentials",
        )

        output = registry.redact("github-secret linear-secret keep")

        self.assertEqual(output, "[redacted] [redacted] keep")

    def test_git_timeout_and_cancellation_stop_long_running_child(self):
        class FakeProcess:
            pid = 101

            def __init__(self):
                self.killed = threading.Event()
                self.returncode = None

            def poll(self):
                return self.returncode

            def kill(self):
                self.returncode = -9
                self.killed.set()

            def communicate(self, timeout=None):
                if self.killed.wait(timeout):
                    return "", "stopped"
                raise subprocess.TimeoutExpired("git", timeout)

        runner = GitCommandRunner(cleanup_timeout=0.05)
        for cancel in (False, True):
            with (
                self.subTest(cancel=cancel),
                tempfile.TemporaryDirectory() as directory,
            ):
                process = FakeProcess()
                cancel_event = threading.Event() if cancel else None
                if cancel_event is not None:
                    threading.Timer(0.02, cancel_event.set).start()

                def kill_group(_pid, _signal, process=process):
                    process.kill()

                with (
                    patch("app.repositories.git.execution.subprocess.Popen", return_value=process),
                    patch(
                        "app.repositories.git.execution.os.killpg",
                        side_effect=kill_group,
                        create=True,
                    ),
                    patch("app.repositories.git.execution.signal.SIGKILL", 9, create=True),
                    patch("app.repositories.git.execution.os.name", "posix"),
                ):
                    exception = GitCommandCancelled if cancel else GitCommandTimeout
                    with self.assertRaises(exception):
                        runner.run(
                            Path(directory),
                            {},
                            "status",
                            timeout=0.05 if not cancel else 1,
                            cancel_event=cancel_event,
                        )

    def test_platform_cleanup_stops_a_real_process_tree(self):
        runner = GitCommandRunner(cleanup_timeout=1)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pid_file = root / "child.pid"
            parent_code = (
                "import pathlib, subprocess, sys, time; "
                "child = subprocess.Popen([sys.executable, '-c', "
                "'import time; time.sleep(60)']); "
                "pathlib.Path(sys.argv[1]).write_text(str(child.pid)); "
                "time.sleep(60)"
            )
            parent = subprocess.Popen(
                [sys.executable, "-c", parent_code, str(pid_file)],
                cwd=root,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=(
                    subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
                ),
                start_new_session=os.name != "nt",
            )
            child_pid = None
            try:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and not pid_file.exists():
                    if parent.poll() is not None:
                        self.fail(
                            "Process-tree fixture exited before creating its child"
                        )
                    time.sleep(0.02)
                self.assertTrue(pid_file.exists(), "Process-tree fixture did not start")
                child_pid = int(pid_file.read_text(encoding="ascii"))

                runner._stop(parent)
                parent.wait(timeout=3)

                deadline = time.monotonic() + 3
                while time.monotonic() < deadline and process_exists(child_pid):
                    time.sleep(0.02)
                self.assertFalse(process_exists(child_pid))
            finally:
                if parent.poll() is None:
                    runner._stop(parent)
                    parent.wait(timeout=3)
                if child_pid is not None and process_exists(child_pid):
                    try:
                        os.kill(child_pid, 9)
                    except OSError:
                        pass


if __name__ == "__main__":
    unittest.main()
