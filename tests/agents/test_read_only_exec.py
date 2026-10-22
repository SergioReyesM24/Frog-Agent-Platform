import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.agents.read_only_exec import restrict_writes


class ReadOnlyExecTest(unittest.TestCase):
    def test_missing_kernel_support_fails_before_executing_command(self):
        with (
            patch("app.agents.read_only_exec.sys.platform", "linux"),
            patch("app.agents.read_only_exec.ctypes.CDLL") as library,
        ):
            library.return_value.syscall.return_value = -1
            with self.assertRaisesRegex(RuntimeError, "Landlock ABI 3"):
                restrict_writes(Path.cwd())
            library.return_value.prctl.assert_not_called()

    def test_unsupported_platform_fails_closed(self):
        with (
            patch("app.agents.read_only_exec.sys.platform", "unsupported"),
            self.assertRaisesRegex(RuntimeError, "requires Linux Landlock"),
        ):
            restrict_writes(Path.cwd())

    @unittest.skipUnless(sys.platform == "linux", "Requires Linux Landlock")
    def test_kernel_denies_repository_mutations_in_cli_and_children(self):
        # The repository must be outside the allowed scratch roots.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "repository"
            workspace.mkdir()
            original = workspace / "original.txt"
            original.write_text("original")
            home = root / "home"
            home.mkdir()
            scratch = root / "tmp"
            scratch.mkdir()
            script = '''
import errno, os, pathlib, subprocess, sys
root = pathlib.Path.cwd()
assert (root / 'original.txt').read_text() == 'original'
for operation in [
    lambda: (root / 'original.txt').write_text('changed'),
    lambda: (root / 'new.txt').write_text('new'),
    lambda: (root / 'original.txt').unlink(),
    lambda: (root / 'original.txt').rename(root / 'renamed.txt'),
    lambda: os.truncate(root / 'original.txt', 0),
]:
    try:
        operation()
    except PermissionError:
        pass
    else:
        raise AssertionError('repository mutation was permitted')
try:
    os.link(root / 'original.txt', pathlib.Path(os.environ['HOME'], 'linked.txt'))
except OSError as error:
    assert error.errno in (errno.EPERM, errno.EACCES, errno.EXDEV)
else:
    raise AssertionError('hardlink bypassed read-only protection')
pathlib.Path(os.environ['HOME'], 'state').write_text('ok')
pathlib.Path(os.environ['TMPDIR'], 'submission').write_text('ok')
escape = pathlib.Path(os.environ['HOME'], 'escape')
escape.symlink_to(root, target_is_directory=True)
try:
    (escape / 'symlink.txt').write_text('bad')
except PermissionError:
    pass
else:
    raise AssertionError('symlink bypassed read-only protection')
child = subprocess.run([sys.executable, '-c', "open('child.txt', 'w').write('bad')"], capture_output=True)
assert child.returncode != 0
assert b'PermissionError' in child.stderr
'''
            environment = {**os.environ, "HOME": str(home), "TMPDIR": str(scratch),
                           "PYTHONPATH": str(Path(__file__).resolve().parents[2])}
            result = subprocess.run(
                [sys.executable, "-m", "app.agents.read_only_exec", sys.executable, "-c", script],
                cwd=workspace, env=environment, capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(original.read_text(), "original")
            self.assertEqual(sorted(p.name for p in workspace.iterdir()), ["original.txt"])

    @unittest.skipUnless(sys.platform == "linux", "Requires Linux Landlock")
    def test_writable_scratch_cannot_contain_repository(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            self.assertRaisesRegex(RuntimeError, "separate from writable"),
        ):
            restrict_writes(Path(directory))
