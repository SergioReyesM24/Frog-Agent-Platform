"""Agent session commands and interactive terminal launchers by platform."""

import ctypes
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259
_ERROR_INVALID_PARAMETER = 87


class ResumeError(RuntimeError):
    def __init__(self, message: str, status_code: int = 503) -> None:
        self.status_code = status_code
        super().__init__(message)


@dataclass(frozen=True)
class ResumeCommand:
    executable: str
    arguments: tuple[str, ...]
    display_name: str


@dataclass(frozen=True)
class ResumeAttachment:
    """Provider-owned CLI arguments and resources attached to a resumed session."""

    arguments: tuple[str, ...] = ()
    cleanup: Callable[[], None] | None = None


class ResumeBackend(Protocol):
    def command(self, session_id: str) -> ResumeCommand: ...

    def can_resume(self, session_id: str) -> bool: ...


class TerminalLauncher(Protocol):
    def can_launch(self, command: ResumeCommand) -> bool: ...

    def launch(
        self,
        command: ResumeCommand,
        *,
        cwd: Path,
        environment: Mapping[str, str],
    ) -> subprocess.Popen: ...


class ResumeBackendRegistry:
    def __init__(self, backends: Mapping[str, ResumeBackend] | None = None) -> None:
        self._backends = dict(backends or {})

    def can_resume(self, backend: str, session_id: str) -> bool:
        adapter = self._backends.get(backend)
        return (
            adapter is not None
            and valid_session_id(session_id)
            and adapter.can_resume(session_id)
        )

    def command(self, backend: str, session_id: str) -> ResumeCommand:
        if not valid_session_id(session_id):
            raise ResumeError("Saved agent session ID is invalid", 409)
        adapter = self._backends.get(backend)
        if adapter is None:
            raise ResumeError("Unknown agent backend", 404)
        return adapter.command(session_id)

    def display_name(self, backend: str) -> str:
        adapter = self._backends.get(backend)
        return getattr(adapter, "display_name", "agent")


class WindowsTerminalLauncher:
    def __init__(self, which: Callable[[str], str | None] = shutil.which) -> None:
        self._which = which

    def launch(
        self,
        command: ResumeCommand,
        *,
        cwd: Path,
        environment: Mapping[str, str],
    ) -> subprocess.Popen:
        resolved = self._resolve(command)
        if resolved is None:
            raise ResumeError(
                f"Could not find {command.executable} or PowerShell in PATH"
            )
        executable, shell = resolved
        invocation = "& " + " ".join(
            _powershell_literal(value) for value in (executable, *command.arguments)
        )
        return subprocess.Popen(
            [shell, "-NoLogo", "-NoProfile", "-Command", invocation],
            cwd=cwd,
            env=dict(environment),
            creationflags=subprocess.CREATE_NEW_CONSOLE,
        )

    def can_launch(self, command: ResumeCommand) -> bool:
        return self._resolve(command) is not None

    def _resolve(self, command: ResumeCommand) -> tuple[str, str] | None:
        executable = self._which(command.executable)
        shell = self._which("pwsh") or self._which("powershell")
        if executable is None or shell is None:
            return None
        return executable, shell


class LinuxTerminalLauncher:
    def __init__(
        self,
        which: Callable[[str], str | None] = shutil.which,
        *,
        environment: Mapping[str, str] | None = None,
    ) -> None:
        self._which = which
        self._environment = dict(os.environ if environment is None else environment)

    def launch(
        self,
        command: ResumeCommand,
        *,
        cwd: Path,
        environment: Mapping[str, str],
    ) -> subprocess.Popen:
        invocation = (command.executable, *command.arguments)
        resolved = self._resolve(command)
        if resolved is None:
            argv = " ".join(_shell_literal(value) for value in invocation)
            raise ResumeError(
                "No resumable CLI executable or interactive terminal is available. "
                "Resume this session in the "
                f"workspace with: cd {_shell_literal(str(cwd))} && {argv}"
            )
        invocation, terminal = resolved
        executable, style = terminal
        if style == "gnome":
            arguments = [executable, "--wait", "--", *invocation]
        elif style == "xfce":
            arguments = [executable, "--disable-server", "--execute", *invocation]
        elif style == "xterm":
            arguments = [executable, "-e", *invocation]
        else:
            arguments = [executable, "-e", *invocation]
        return subprocess.Popen(
            arguments,
            cwd=cwd,
            env=dict(environment),
            start_new_session=True,
        )

    def can_launch(self, command: ResumeCommand) -> bool:
        return self._resolve(command) is not None

    def _resolve(
        self, command: ResumeCommand
    ) -> tuple[tuple[str, ...], tuple[str, str]] | None:
        if not (
            self._environment.get("DISPLAY")
            or self._environment.get("WAYLAND_DISPLAY")
        ):
            return None
        agent = self._which(command.executable)
        terminal = self._find_terminal()
        if agent is None or terminal is None:
            return None
        return (agent, *command.arguments), terminal

    def _find_terminal(self) -> tuple[str, str] | None:
        for name, style in (
            ("gnome-terminal", "gnome"),
            ("xfce4-terminal", "xfce"),
            ("konsole", "simple"),
            ("xterm", "xterm"),
            ("x-terminal-emulator", "simple"),
        ):
            executable = self._which(name)
            if executable:
                return executable, style
        return None


def create_terminal_launcher(
    system: str | None = None,
    *,
    which: Callable[[str], str | None] = shutil.which,
    environment: Mapping[str, str] | None = None,
) -> TerminalLauncher:
    platform = os.name if system is None else system
    if platform == "nt":
        return WindowsTerminalLauncher(which)
    if platform == "posix":
        return LinuxTerminalLauncher(which, environment=environment)
    raise ResumeError(f"Interactive terminals are unsupported on {platform}")


def process_exists(pid: int) -> bool:
    """Return whether a process can still run, excluding Linux zombies."""
    if os.name == "nt":
        return _windows_process_exists(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    if sys.platform.startswith("linux"):
        try:
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
        except FileNotFoundError:
            return False
        except OSError:
            return True
        state = stat.rsplit(")", 1)[1].split(maxsplit=1)[0]
        if state in {"Z", "X"}:
            return False
    return True


def _windows_process_exists(pid: int) -> bool:
    """Query process state without sending a signal on Windows."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = (
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.DWORD,
    )
    kernel32.OpenProcess.restype = wintypes.HANDLE
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ctypes.get_last_error() != _ERROR_INVALID_PARAMETER
    try:
        exit_code = wintypes.DWORD()
        kernel32.GetExitCodeProcess.argtypes = (
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.DWORD),
        )
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            return True
        return exit_code.value == _STILL_ACTIVE
    finally:
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.CloseHandle(handle)


def _powershell_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _shell_literal(value: str) -> str:
    return "'" + value.replace("'", "'\\''") + "'"


def valid_session_id(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and "\x00" not in value
