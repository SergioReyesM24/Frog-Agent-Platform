"""Helpers for repository test fixtures."""

import os
import tempfile
from pathlib import Path

from app.repositories.catalog import default_python_test_command


def temporary_workspace_directory() -> tempfile.TemporaryDirectory:
    """Put executable test workspaces on the runner's exec-enabled workspace mount."""
    workspace_root = Path("/workspace")
    if (
        os.name != "nt"
        and workspace_root.is_dir()
        and os.access(workspace_root, os.W_OK | os.X_OK)
    ):
        return tempfile.TemporaryDirectory(dir=workspace_root)
    return tempfile.TemporaryDirectory()


def create_fake_worktree_python(workspace: Path) -> Path:
    """Create an executable placeholder for tests that only validate its path.

    Tests that execute Python should create a real virtual environment instead.
    """
    interpreter = workspace / default_python_test_command()[0]
    interpreter.parent.mkdir(parents=True, exist_ok=True)
    interpreter.touch()
    if os.name != "nt":
        interpreter.chmod(0o755)
    return interpreter
