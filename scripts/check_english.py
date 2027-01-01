"""Detect CJK remnants and alternate locale markers in project text."""
import re
import sys
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
MARKER = re.compile(
    r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3000-\u303f\uff01-\uff60]"
    r"|\bzh[-_](?:cn|tw|hk|hans|hant)\b", re.I
)
SKIP = {".git", ".workbuddy", ".venv", "node_modules", "__pycache__", ".pytest_cache",
        ".mypy_cache", ".ruff_cache", ".tmp", ".codex", ".agents"}


def check(name, data):
    if MARKER.search(name):
        yield name
    if b"\0" in data:
        return
    for number, line in enumerate(data.decode("utf-8", "ignore").splitlines(), 1):
        if MARKER.search(line):
            yield f"{name}:{number}"


def findings():
    for path in ROOT.rglob("*"):
        relative = path.relative_to(ROOT)
        if SKIP.intersection(relative.parts) or relative.parts[0] == "data":
            continue
        if path.is_symlink() or not path.is_file():
            continue
        if path.suffix == ".zip":
            with ZipFile(path) as archive:
                for entry in archive.infolist():
                    yield from check(f"{relative}/{entry.filename}", archive.read(entry))
        else:
            yield from check(str(relative), path.read_bytes())


if __name__ == "__main__":
    issues = sorted(findings())
    print("\n".join(issues) if issues else "English marker check passed.")
    sys.exit(bool(issues))
