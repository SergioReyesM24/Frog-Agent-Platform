"""Distribution must contain usable browser docs/tools and exclude operational data."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


@pytest.mark.parametrize("public_layout", [False, True])
def test_clean_export_uses_committed_curated_guides_and_supports_public_checkouts(tmp_path, public_layout):
    source = tmp_path / "source"
    (source / "scripts").mkdir(parents=True)
    shutil.copyfile(Path(__file__).parents[1] / "scripts/prepare_alpha_candidate.py", source / "scripts/prepare_alpha_candidate.py")
    files = {"app/version.py": "VERSION = 'test'", "deploy/runners/Dockerfile.browser": "FROM example:test",
        "config.json": "operational fixture", "docs_local/private.txt": "private fixture",
        "docs/validation/private.md": "private fixture", "infra/private.txt": "private fixture"}
    files["docs/guides/change-evaluations.md" if public_layout else "docs/public/change-evaluations.md"] = "Public evaluation guide"
    if not public_layout:
        files["docs/guides/change-evaluations.md"] = "Private operational guide"
    for name, value in files.items():
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value, encoding="utf8")
    def git(*args):
        return subprocess.check_output(["git", "-C", str(source), *args], stderr=subprocess.PIPE)
    git("init")
    git("add", ".")
    git("-c", "user.name=Export test", "-c", "user.email=export@example.test", "commit", "-m", "fixture")
    # Uncommitted input must not silently become a release artifact.
    (source / "app/version.py").write_text("uncommitted", encoding="utf8")
    destination = tmp_path / "candidate"
    subprocess.run([sys.executable, str(source / "scripts/prepare_alpha_candidate.py"), str(destination)], check=True, capture_output=True)
    assert (destination / "app/version.py").read_text() == "VERSION = 'test'"
    assert (destination / "docs/guides/change-evaluations.md").read_text() == "Public evaluation guide"
    assert (destination / "deploy/runners/Dockerfile.browser").exists()
    assert (destination / "scripts/prepare_alpha_candidate.py").exists()
    for name in [".git", "config.json", "docs_local", "docs/validation", "infra"]:
        assert not (destination / name).exists()
    manifest = json.loads((destination / "SOURCE_MANIFEST.json").read_text())
    for name, digest in manifest["sha256"].items():
        assert hashlib.sha256((destination / name).read_bytes()).hexdigest() == digest
