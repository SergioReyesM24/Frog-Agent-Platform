"""Synchronous Git process execution with bounded timeout and cancellation cleanup."""

import os
import signal
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class GitCommandResult:
    returncode: int
    stdout: str
    stderr: str


class GitCommandTimeout(TimeoutError):
    pass


class GitCommandCancelled(RuntimeError):
    pass


class GitCommandRunner:
    def __init__(self, *, cleanup_timeout: float = 2.0) -> None:
        self.cleanup_timeout = cleanup_timeout

    def run(
        self,
        cwd: Path,
        environment: dict[str, str],
        *arguments: str,
        timeout: float = 180,
        cancel_event: threading.Event | None = None,
    ) -> GitCommandResult:
        if cancel_event is not None and cancel_event.is_set():
            raise GitCommandCancelled("Git operation cancelled")
        command = ["git"]
        if os.name == "nt":
            # Support long checkout paths without changing global Git config.
            # Generated refs and cache paths are separately kept compact.
            command.extend(["-c", "core.longpaths=true"])
        command.extend(arguments)
        process = subprocess.Popen(
            command,
            cwd=cwd,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=(
                subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
            ),
            start_new_session=os.name != "nt",
        )
        stop_monitor = threading.Event()
        cancellation = threading.Thread(
            target=self._watch_cancellation,
            args=(process, cancel_event, stop_monitor),
            daemon=True,
        )
        cancellation.start()
        try:
            try:
                stdout, stderr = process.communicate(timeout=timeout)
            except subprocess.TimeoutExpired as error:
                self._finish_cleanup(process)
                raise GitCommandTimeout("Git operation timed out") from error
            if cancel_event is not None and cancel_event.is_set():
                raise GitCommandCancelled("Git operation cancelled")
            return GitCommandResult(process.returncode, stdout, stderr)
        finally:
            stop_monitor.set()
            cancellation.join(timeout=self.cleanup_timeout)
            if process.poll() is None:
                self._finish_cleanup(process)

    def _watch_cancellation(
        self,
        process: subprocess.Popen[str],
        cancel_event: threading.Event | None,
        stop_monitor: threading.Event,
    ) -> None:
        if cancel_event is None:
            return
        while not stop_monitor.is_set():
            if cancel_event.wait(0.05):
                self._stop(process)
                return

    def _stop(self, process: subprocess.Popen[str]) -> None:
        if process.poll() is not None:
            return
        if os.name == "nt":
            try:
                killer = subprocess.Popen(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                killer.wait(timeout=self.cleanup_timeout)
                if killer.returncode == 0:
                    return
            except (OSError, subprocess.TimeoutExpired):
                if "killer" in locals() and killer.poll() is None:
                    killer.kill()
                    try:
                        killer.wait(timeout=self.cleanup_timeout)
                    except subprocess.TimeoutExpired:
                        pass
        else:
            kill_group = getattr(os, "killpg", None)
            kill_signal = getattr(signal, "SIGKILL", None)
            if kill_group is None or kill_signal is None:
                if process.poll() is None:
                    process.kill()
                return
            try:
                kill_group(process.pid, kill_signal)
                return
            except ProcessLookupError:
                return
        if process.poll() is None:
            process.kill()

    def _finish_cleanup(self, process: subprocess.Popen[str]) -> None:
        self._stop(process)
        try:
            process.communicate(timeout=self.cleanup_timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            try:
                process.communicate(timeout=self.cleanup_timeout)
            except subprocess.TimeoutExpired:
                pass
