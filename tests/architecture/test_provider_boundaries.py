"""Keep concrete tracker and forge adapters out of provider-neutral code."""

import ast
from pathlib import Path

import pytest

PROTECTED_PATHS = (
    "app/domain.py",
    "app/runtime",
    "app/workflows",
    "app/reviews",
    "app/storage",
)
FORBIDDEN_PROVIDER_MODULES = (
    "app.integrations.trackers.jira",
    "app.integrations.trackers.linear",
    "app.integrations.forges.github",
    "app.integrations.forges.bitbucket",
)


def _module_name(path: Path, root: Path) -> str:
    module = path.relative_to(root).with_suffix("").as_posix().replace("/", ".")
    return module.removesuffix(".__init__")


def _resolve_from_module(module_name: str, node: ast.ImportFrom, is_package: bool) -> str:
    if node.level == 0:
        return node.module or ""

    package = module_name if is_package else module_name.rpartition(".")[0]
    parts = package.split(".") if package else []
    parents_to_remove = node.level - 1
    if parents_to_remove > len(parts):
        return ""
    base = parts[: len(parts) - parents_to_remove]
    if node.module:
        base.extend(node.module.split("."))
    return ".".join(base)


def _is_forbidden(module: str) -> bool:
    return any(
        module == prefix or module.startswith(prefix + ".")
        for prefix in FORBIDDEN_PROVIDER_MODULES
    )


def _provider_imports(root: Path) -> list[tuple[str, int, str]]:
    """Return forbidden imports under the explicit provider-neutral roots."""
    paths = []
    for relative_path in PROTECTED_PATHS:
        path = root / relative_path
        paths.extend([path] if path.is_file() else path.rglob("*.py"))

    violations = []
    for path in sorted(set(paths)):
        if not path.is_file():
            continue
        module_name = _module_name(path, root)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        is_package = path.name == "__init__.py"
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported_modules = (alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                base = _resolve_from_module(module_name, node, is_package)
                imported_modules = (
                    base if alias.name == "*" or not base else f"{base}.{alias.name}"
                    for alias in node.names
                )
                # Importing a symbol from a concrete provider module is also a dependency.
                imported_modules = iter((base, *imported_modules))
            else:
                continue

            for imported_module in imported_modules:
                if _is_forbidden(imported_module):
                    violations.append(
                        (path.relative_to(root).as_posix(), node.lineno, imported_module)
                    )
    return violations


@pytest.mark.parametrize(
    ("relative_path", "source", "expected_module"),
    [
        (
            "app/runtime/worker.py",
            "import app.integrations.forges.github.client as forge",
            "app.integrations.forges.github.client",
        ),
        (
            "app/runtime/provider.py",
            "import app.integrations.forges.github",
            "app.integrations.forges.github",
        ),
        (
            "app/reviews/publisher.py",
            "from app.integrations.trackers import jira as tracker",
            "app.integrations.trackers.jira",
        ),
        (
            "app/runtime/plugins/__init__.py",
            "from ...integrations.trackers import linear as tracker",
            "app.integrations.trackers.linear",
        ),
        (
            "app/reviews/nested/worker.py",
            "def load():\n    from ...integrations.forges import bitbucket as forge\n",
            "app.integrations.forges.bitbucket",
        ),
    ],
)
def test_provider_imports_are_found_across_import_forms(
    tmp_path, relative_path, source, expected_module
):
    path = tmp_path / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")

    assert _provider_imports(tmp_path) == [(relative_path, 1 if "def load" not in source else 2, expected_module)]


def test_provider_neutral_lifecycle_and_composition_imports_are_allowed(tmp_path):
    (tmp_path / "app/runtime").mkdir(parents=True)
    (tmp_path / "app/integrations/forges").mkdir(parents=True)
    (tmp_path / "app/web").mkdir(parents=True)
    (tmp_path / "app/runtime/worker.py").write_text(
        "from app.integrations.trackers import lifecycle\n"
        "import app.integrations.forges.github_like\n",
        encoding="utf-8",
    )
    # Composition modules may select concrete adapters outside protected roots.
    for relative_path in (
        "app/__main__.py",
        "app/runner.py",
        "app/web/composition.py",
        "app/integrations/forges/publication.py",
    ):
        path = tmp_path / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "from app.integrations.forges.github import GitHubReviewProvider\n",
            encoding="utf-8",
        )

    assert _provider_imports(tmp_path) == []


def test_repository_provider_neutral_modules_have_no_concrete_provider_imports():
    repository_root = Path(__file__).resolve().parents[2]

    assert _provider_imports(repository_root) == []
