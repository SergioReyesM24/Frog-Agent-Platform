"""Run external commands with bounded execution and process-tree cleanup."""

import asyncio
import codecs
import os
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ProcessRequest:
    executable: str
    args: list[str]
    cwd: Path
    timeout_seconds: float | None = None
    env: dict[str, str] | None = None
    stdin: str | None = None
    on_output: Callable[[str, str], None] | None = None
    cancel_event: threading.Event | None = None


@dataclass(frozen=True)
class ProcessResult:
    exit_code: int | None
    stdout: str
    stderr: str
    duration_seconds: float
    timed_out: bool = False


class ProcessCancelled(Exception):
    """An external stop event interrupted the command."""


class RunCancelled(ProcessCancelled):
    """A user cancelled this work item while its process was running."""


class ProcessRunner:
    def __init__(self, cancel_event: threading.Event | None = None) -> None:
        self._cancel_event = cancel_event

    async def _wait_for_stop(self, stop_event: threading.Event) -> None:
        while not stop_event.is_set():
            await asyncio.sleep(0.05)

    async def _terminate(self, process: asyncio.subprocess.Process) -> None:
        if os.name == "nt":
            if process.returncode is not None:
                return
            try:
                killer = await asyncio.create_subprocess_exec(
                    "taskkill",
                    "/PID",
                    str(process.pid),
                    "/T",
                    "/F",
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                await killer.wait()
                if killer.returncode == 0:
                    return
            except OSError:
                pass
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
        else:
            try:
                os.kill(-process.pid, 9)
            except ProcessLookupError:
                pass

    async def _communicate(
        self, process: asyncio.subprocess.Process, request: ProcessRequest
    ) -> tuple[str, str]:
        async def read_stream(name: str, stream: asyncio.StreamReader) -> str:
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            chunks: list[str] = []
            while chunk := await stream.read(4096):
                text = decoder.decode(chunk)
                if text:
                    chunks.append(text)
                    if request.on_output is not None:
                        request.on_output(name, text)
            tail = decoder.decode(b"", final=True)
            if tail:
                chunks.append(tail)
                if request.on_output is not None:
                    request.on_output(name, tail)
            return "".join(chunks)

        async def write_stdin() -> None:
            stdin = process.stdin
            if request.stdin is None or stdin is None:
                return
            try:
                stdin.write(request.stdin.encode("utf-8"))
                await stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                stdin.close()
                try:
                    await stdin.wait_closed()
                except (BrokenPipeError, ConnectionResetError):
                    pass

        assert process.stdout is not None and process.stderr is not None
        stdout_task = asyncio.create_task(read_stream("stdout", process.stdout))
        stderr_task = asyncio.create_task(read_stream("stderr", process.stderr))
        stdin_task = asyncio.create_task(write_stdin())
        try:
            stdout, stderr, _ = await asyncio.gather(
                stdout_task, stderr_task, stdin_task
            )
            await process.wait()
            return stdout, stderr
        except BaseException:
            for task in (stdout_task, stderr_task, stdin_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(
                stdout_task, stderr_task, stdin_task, return_exceptions=True
            )
            raise

    async def run(self, request: ProcessRequest) -> ProcessResult:
        if request.cancel_event is not None and request.cancel_event.is_set():
            raise RunCancelled("Work item cancelled")
        if self._cancel_event is not None and self._cancel_event.is_set():
            raise ProcessCancelled("Process cancelled")

        started = time.monotonic()
        try:
            process = await asyncio.create_subprocess_exec(
                request.executable,
                *request.args,
                cwd=request.cwd,
                env=request.env,
                stdin=(
                    asyncio.subprocess.PIPE
                    if request.stdin is not None
                    else asyncio.subprocess.DEVNULL
                ),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                creationflags=(
                    subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
                ),
                start_new_session=os.name != "nt",
            )
        except OSError as error:
            raise OSError(
                f"Cannot start {request.executable!r} in {request.cwd}: {error}"
            ) from error

        communication = asyncio.create_task(self._communicate(process, request))
        stop_waiters: dict[asyncio.Task[None], str] = {}
        if self._cancel_event is not None:
            stop_waiters[
                asyncio.create_task(self._wait_for_stop(self._cancel_event))
            ] = "shutdown"
        if request.cancel_event is not None:
            stop_waiters[
                asyncio.create_task(self._wait_for_stop(request.cancel_event))
            ] = "run"
        try:
            pending: set[asyncio.Task[object]] = {communication}
            pending.update(stop_waiters)
            done, _ = await asyncio.wait(
                pending,
                timeout=request.timeout_seconds,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if request.cancel_event is not None and (
                request.cancel_event.is_set()
                or any(
                    waiter in done and scope == "run"
                    for waiter, scope in stop_waiters.items()
                )
            ):
                raise RunCancelled("Work item cancelled")
            if any(
                waiter in done and scope == "shutdown"
                for waiter, scope in stop_waiters.items()
            ):
                raise ProcessCancelled("Process cancelled")
            if communication not in done:
                await self._terminate(process)
                stdout, stderr = await communication
                return ProcessResult(
                    None,
                    stdout,
                    stderr,
                    time.monotonic() - started,
                    timed_out=True,
                )
            stdout, stderr = await communication
            return ProcessResult(
                process.returncode,
                stdout,
                stderr,
                time.monotonic() - started,
            )
        except BaseException:
            if process.returncode is None:
                await self._terminate(process)
            await asyncio.gather(communication, return_exceptions=True)
            raise
        finally:
            for waiter in stop_waiters:
                waiter.cancel()
            await asyncio.gather(*stop_waiters, return_exceptions=True)
