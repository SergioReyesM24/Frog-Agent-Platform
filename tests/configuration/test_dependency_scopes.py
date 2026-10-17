import re
import unittest
from pathlib import Path

from app.paths import PROJECT_ROOT


def _requirements(path: Path) -> set[str]:
    names = set()
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("-r "):
            names.update(_requirements(path.parent / line[3:].strip()))
            continue
        name = re.split(r"[<>=!~;\[]", line, maxsplit=1)[0]
        names.add(name.lower().replace("_", "-"))
    return names


class DependencyScopesTest(unittest.TestCase):
    def test_developer_manifest_keeps_typecheck_tools_out_of_runner_scope(self):
        runner = _requirements(PROJECT_ROOT / "requirements-runner.txt")
        development = _requirements(PROJECT_ROOT / "requirements.txt")

        self.assertTrue(
            {
                "fastapi",
                "uvicorn",
                "httpx",
                "pytest",
                "pydantic",
                "pyyaml",
                "sqlalchemy",
                "psycopg",
                "mcp",
                "uv",
            }.issubset(runner)
        )
        self.assertTrue({"pytest", "mypy", "types-pyyaml"}.issubset(development))
        self.assertTrue({"mypy", "types-pyyaml"}.isdisjoint(runner))

        runner_dockerfile = (PROJECT_ROOT / "Dockerfile.runner").read_text(
            encoding="utf-8"
        )
        self.assertIn(
            "COPY requirements-runner.txt /opt/runner-requirements.txt",
            runner_dockerfile,
        )
        self.assertNotIn(
            "COPY requirements.txt /opt/runner-requirements.txt",
            runner_dockerfile,
        )
        dockerignore = (PROJECT_ROOT / ".dockerignore").read_text(encoding="utf-8")
        self.assertIn("!requirements-runner.txt", dockerignore)
