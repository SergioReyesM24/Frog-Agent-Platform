"""Package the editable project and generated audio, excluding dependencies/caches."""
from pathlib import Path
from os import walk
from zipfile import ZipFile, ZIP_DEFLATED

root = Path(__file__).resolve().parents[1]
target = root.parent / "output" / "frog-agent-platform-source.zip"
with ZipFile(target, "w", ZIP_DEFLATED, compresslevel=6) as archive:
    for directory, folders, files in walk(root):
        folders[:] = [folder for folder in folders if folder not in {"node_modules", "build", ".cache", ".venv", "__pycache__"}]
        for name in sorted(files):
            item = Path(directory) / name
            relative = item.relative_to(root)
            archive.write(item, Path("promo") / relative)
print(f"Source archive: {target} ({target.stat().st_size:,} bytes)")
