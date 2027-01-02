"""Read-only access to the example plugins and Tasks shipped with DuraCron."""
from __future__ import annotations

from html import escape
import io
import json
import zipfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES_DIR = ROOT / "examples"
PLUGINS_DIR = EXAMPLES_DIR / "plugins"
TASKS_DIR = EXAMPLES_DIR / "tasks"


def _write_plugin_zip(directory: Path, top: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(directory.rglob("*")):
            if not path.is_file():
                continue
            if "__pycache__" in path.parts or path.suffix in (".pyc", ".pyo"):
                continue
            if path.name == ".DS_Store":
                continue
            rel = path.relative_to(directory).as_posix()
            entry = zipfile.ZipInfo(f"{top}/{rel}")
            zf.writestr(entry, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
    return buf.getvalue()


def example_plugins() -> list[dict[str, Any]]:
    """Return metadata for each example plugin directory."""
    items: list[dict[str, Any]] = []
    if not PLUGINS_DIR.is_dir():
        return items
    for directory in sorted(p for p in PLUGINS_DIR.iterdir() if p.is_dir()):
        manifest_path = directory / "manifest.json"
        if not manifest_path.is_file():
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(manifest, dict) or not manifest.get("plugin_id"):
            continue
        methods = manifest.get("methods") if isinstance(manifest.get("methods"), list) else []
        items.append({
            "plugin_id": manifest["plugin_id"],
            "name": manifest.get("name") or manifest["plugin_id"],
            "version": manifest.get("version") or "",
            "description": manifest.get("description") or "",
            "method_count": len(methods),
            "methods": [
                {"method_id": m.get("method_id"), "version": m.get("version"), "name": m.get("name")}
                for m in methods
                if isinstance(m, dict)
            ],
            "filename": f"{directory.name}.zip",
        })
    return items


def build_example_plugin_zip(plugin_id: str) -> tuple[str, bytes] | None:
    """Build the uploadable ZIP for one example plugin, or None when unknown."""
    if not PLUGINS_DIR.is_dir():
        return None
    for directory in sorted(p for p in PLUGINS_DIR.iterdir() if p.is_dir()):
        manifest_path = directory / "manifest.json"
        if not manifest_path.is_file():
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(manifest, dict) and manifest.get("plugin_id") == plugin_id:
            return f"{directory.name}.zip", _write_plugin_zip(directory, directory.name)
    return None


def example_tasks() -> list[dict[str, Any]]:
    """Return the bundled example Task definitions."""
    items: list[dict[str, Any]] = []
    if not TASKS_DIR.is_dir():
        return items
    files: list[Path] = []
    for sub in (TASKS_DIR, TASKS_DIR / "plugin"):
        if sub.is_dir():
            files.extend(sorted(p for p in sub.iterdir() if p.is_file() and p.suffix == ".json"))
    for path in files:
        try:
            definition = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(definition, dict) or not definition.get("task_id"):
            continue
        metadata = definition.get("metadata") if isinstance(definition.get("metadata"), dict) else {}
        items.append({
            "task_id": definition["task_id"],
            "name": definition.get("name") or definition["task_id"],
            "version": definition.get("version") or "",
            "description": definition.get("description") or "",
            "trigger_types": definition.get("trigger_types") or [],
            "category": metadata.get("category") or "",
            "requires_plugin": metadata.get("requires_plugin") or "",
            "source": path.relative_to(EXAMPLES_DIR).as_posix(),
            "definition": definition,
        })
    return items


def examples_catalog() -> dict[str, Any]:
    return {"plugins": example_plugins(), "tasks": example_tasks()}


if __name__ == "__main__":
    target = ROOT / "console/assets/examples"
    target.mkdir(parents=True, exist_ok=True)
    catalog = examples_catalog()
    for plugin in catalog["plugins"]:
        filename, content = build_example_plugin_zip(plugin["plugin_id"])
        (target / filename).write_bytes(content)
    (target / "catalog.json").write_text(json.dumps(catalog, indent=2) + "\n", encoding="utf-8")
    page = [
        '<!doctype html><html lang="en"><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        '<title>Examples · DuraCron Console</title>',
        '<style>body{font:16px/1.6 system-ui;max-width:48rem;margin:3rem auto;padding:0 1rem;color:#203047}a{color:#165db9}li{margin-bottom:.8rem}</style>',
        '<a href="/">Back to Console</a><h1>Examples</h1>',
        '<p>Download sample files here. Connect to an instance to create drafts or upload plugins.</p>',
        '<h2>Plugins</h2><ul>',
    ]
    for plugin in catalog["plugins"]:
        name = escape(plugin["filename"])
        page.append(f'<li><a download href="{name}">{name}</a></li>')
    page.append('</ul><h2>Tasks</h2><ul>')
    for task in catalog["tasks"]:
        name = Path(task["source"]).name
        (target / name).write_text(json.dumps(task["definition"], indent=2) + "\n", encoding="utf-8")
        page.append(f'<li><a download href="{escape(name)}">{escape(name)}</a><br>{escape(task["description"])}</li>')
    page.append('</ul></html>')
    (target / "index.html").write_text("\n".join(page), encoding="utf-8")
