"""Enforce remote Codex read-only access without nested Linux namespaces.

The whole CLI, including its command children, inherits this restriction. Its
private home and temporary directory remain writable for provider state and MCP
submissions; repository files and Git metadata do not. Unsupported kernels fail
closed rather than silently running an unrestricted reviewer.
"""

import ctypes
import os
import sys
import tempfile
from pathlib import Path


def restrict_writes(workspace: Path) -> None:
    if sys.platform != "linux":
        raise RuntimeError("Remote read-only execution requires Linux Landlock")
    libc = ctypes.CDLL(None, use_errno=True)
    create_ruleset, add_rule, restrict_self = 444, 445, 446
    abi = libc.syscall(create_ruleset, 0, 0, 1)
    if abi < 3:
        raise RuntimeError("Remote read-only execution requires Landlock ABI 3")
    # All filesystem mutation rights through ABI 3, including cross-directory
    # rename/link (REFER) and truncation. Read/execute remain unrestricted.
    writes = sum(1 << bit for bit in (1, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14))

    class Ruleset(ctypes.Structure):
        _fields_ = [("handled_access_fs", ctypes.c_uint64)]

    class PathRule(ctypes.Structure):
        _pack_ = 1
        _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]

    def checked(value: int, operation: str) -> int:
        if value < 0:
            error = ctypes.get_errno()
            raise OSError(error, f"Landlock {operation}: {os.strerror(error)}")
        return value

    workspace = workspace.resolve(strict=True)
    writable = (Path.home().resolve(strict=True), Path(tempfile.gettempdir()).resolve(strict=True))
    if any(workspace.is_relative_to(path) or path.is_relative_to(workspace) for path in writable):
        raise RuntimeError("Read-only workspace must be separate from writable home/tmp")
    attr = Ruleset(writes)
    fd = checked(libc.syscall(create_ruleset, ctypes.byref(attr), ctypes.sizeof(attr), 0), "create")
    try:
        for path in (*writable, Path("/dev/null")):
            path_fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
            try:
                rights = writes if path.is_dir() else (1 << 1) | (1 << 14)
                rule = PathRule(rights, path_fd)
                checked(libc.syscall(add_rule, fd, 1, ctypes.byref(rule), 0), "add path")
            finally:
                os.close(path_fd)
        checked(libc.prctl(38, 1, 0, 0, 0), "no new privileges")
        checked(libc.syscall(restrict_self, fd, 0), "restrict")
    finally:
        os.close(fd)


def main() -> int:
    try:
        command = sys.argv[1:]
        if not command:
            raise ValueError("Read-only execution requires a command")
        restrict_writes(Path.cwd())
        os.execvpe(command[0], command, os.environ)
    except (OSError, RuntimeError, ValueError) as error:
        print(f"Read-only execution failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
