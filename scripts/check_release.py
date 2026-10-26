"""Run local candidate quality checks; never publish, tag or create cloud resources."""

import shutil
import subprocess
import sys
from pathlib import Path


def main():
    root = Path(__file__).resolve().parents[1]
    npm = shutil.which("npm")
    if npm is None:
        raise SystemExit("Release checks require Node/npm in the developer environment")
    commands = [
        [sys.executable, "-m", "pytest", "tests", "-q"],
        [sys.executable, "-m", "mypy", "app"],
        [npm, "ci", "--prefix", "frontend"],
        [npm, "--prefix", "frontend", "test"],
        [npm, "--prefix", "frontend", "run", "build"],
    ]
    for arguments in commands:
        subprocess.run(arguments, cwd=root, check=True)


if __name__ == "__main__":
    main()
