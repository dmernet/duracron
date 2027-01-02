"""Read-only access to the bundled agent skills under ``skills/``.

Powers the tools server's ``/skills/`` section:

  GET /skills/                       static browser page (skills/index.html)
  GET /skills/index.json             list of skills, files and download links
  GET /skills/<name>.zip             ZIP archive with a top-level <name>/ folder
  GET /skills/<name>/<relpath>       raw SKILL.md, references/*.md, scripts/*.py

Only files listed for a known skill are served; everything else is 404, so the
endpoint can never expose files outside a skill directory.
"""
from __future__ import annotations

import io
import zipfile
from pathlib import Path

SKILLS_ROOT = Path(__file__).resolve().parent

TEXT_TYPES = {
    ".md": "text/markdown; charset=utf-8",
    ".py": "text/plain; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
}

EXCLUDED_PARTS = {"__pycache__", ".DS_Store", ".pytest_cache"}


def _frontmatter(text: str) -> dict[str, str]:
    """Parse the small ``key: value`` YAML frontmatter used by SKILL.md files."""
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end == -1:
        return {}
    meta: dict[str, str] = {}
    for line in text[3:end].splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, sep, value = line.partition(":")
        if not sep:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        meta[key.strip()] = value
    return meta


def _heading(text: str) -> str:
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return ""


def _skill_files(folder: Path) -> list[str]:
    files: list[str] = []
    for path in folder.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(folder)
        if any(part in EXCLUDED_PARTS for part in rel.parts):
            continue
        if path.suffix.lower() not in TEXT_TYPES:
            continue
        files.append(rel.as_posix())
    return sorted(files)


def skill_names() -> list[str]:
    if not SKILLS_ROOT.is_dir():
        return []
    return sorted(p.name for p in SKILLS_ROOT.iterdir() if p.is_dir() and (p / "SKILL.md").is_file())


def skill_info(name: str) -> dict | None:
    if name not in skill_names():
        return None
    folder = SKILLS_ROOT / name
    skill_md = (folder / "SKILL.md").read_text(encoding="utf-8")
    meta = _frontmatter(skill_md)
    files = _skill_files(folder)
    docs = [f for f in files if f.endswith(".md") and f != "SKILL.md"]
    scripts = [f for f in files if f.endswith(".py")]
    return {
        "name": name,
        "title": _heading(skill_md) or name,
        "description": meta.get("description", ""),
        "files": files,
        "docs": docs,
        "scripts": scripts,
        "skill_md": f"/skills/{name}/SKILL.md",
        "zip": f"/skills/{name}.zip",
    }


def list_skills() -> list[dict]:
    return [info for name in skill_names() if (info := skill_info(name)) is not None]


def index_payload() -> dict:
    return {
        "root": "skills/",
        "index": "/skills/index.json",
        "skills": list_skills(),
    }


def zip_bytes(name: str) -> bytes | None:
    info = skill_info(name)
    if info is None:
        return None
    folder = SKILLS_ROOT / name
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel in info["files"]:
            data = (folder / rel).read_bytes()
            entry = zipfile.ZipInfo(f"{name}/{rel}", date_time=(2020, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.external_attr = 0o644 << 16
            zf.writestr(entry, data)
    return buf.getvalue()


def file_bytes(name: str, relpath: str) -> tuple[bytes, str] | None:
    info = skill_info(name)
    if info is None:
        return None
    if relpath not in info["files"]:
        return None
    target = SKILLS_ROOT / name / relpath
    ctype = TEXT_TYPES.get(target.suffix.lower(), "text/plain; charset=utf-8")
    return target.read_bytes(), ctype
