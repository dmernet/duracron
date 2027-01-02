#!/usr/bin/env python3
"""DuraCron plugin-kit: scaffold, validate, test, package and upload Python plugins.

Commands (all standard library only):
  init        Create a plugin from a template (basic | multi | rest | function)
  add-method  Add a method module and manifest entry to an existing plugin
  validate    Check manifest rules, entrypoints, Python syntax and package hygiene
  test        Import the plugin with a simulated MethodContext and call methods
  build       Validate and produce a ZIP with manifest.json at the archive root
  upload      POST a ZIP to /api/v1/plugins/upload (enabling is separate, explicit)

Run `python3 plugin_kit.py <command> --help` for options.
"""
from __future__ import annotations

import argparse
import ast
import importlib
import json
import re
import shutil
import sys
import tempfile
import types
import urllib.error
import urllib.request
import uuid
import zipfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
TEMPLATES_DIR = HERE / "templates"

PLUGIN_ID_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
METHOD_ID_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,254}$")
SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
MODULE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")
ENTRYPOINT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*:[A-Za-z_][A-Za-z0-9_]*$")
IDEMPOTENCY_VALUES = {"none", "client_key", "execution_id"}

EXCLUDED_DIRS = {"__pycache__", ".git", ".hg", ".svn", ".venv", "venv", "node_modules",
                 ".mypy_cache", ".pytest_cache", ".ruff_cache", ".idea", ".vscode"}
EXCLUDED_FILES = {".DS_Store", "Thumbs.db", ".env", ".env.local", "id_rsa", "id_ed25519"}
EXCLUDED_SUFFIXES = {".pyc", ".pyo", ".pyd", ".so", ".o", ".pem", ".key", ".p12", ".pfx"}
CREDENTIAL_NAMES = {".env", ".env.local", "id_rsa", "id_ed25519"}
CREDENTIAL_SUFFIXES = {".pem", ".key", ".p12", ".pfx"}


# --------------------------------------------------------------------------
# manifest rules (mirrors the engine so local checks match upload results)
# --------------------------------------------------------------------------
def parse_semver(value: Any) -> tuple[int, int, int] | None:
    if not isinstance(value, str):
        return None
    m = SEMVER_RE.match(value)
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def _parse_loose(text: str) -> tuple[int, int, int] | None:
    if re.match(r"^\d+\.\d+$", text):
        a, b = text.split(".")
        return int(a), int(b), 0
    return parse_semver(text)


def engine_api_compatible(expr: Any, current: str = "1.0") -> bool:
    if not isinstance(expr, str) or not expr.strip():
        return False
    cur = parse_semver(current if current.count(".") == 2 else current + ".0")
    if cur is None:
        return False
    for token in expr.strip().split():
        if not _compat_single(token, cur):
            return False
    return True


def _compat_single(token: str, cur: tuple[int, int, int]) -> bool:
    if token == "*":
        return True
    for prefix, test in (
        ("^", lambda b: cur[0] == b[0] and cur >= b),
        ("~", lambda b: cur[0] == b[0] and cur[1] == b[1] and cur >= b),
        (">=", lambda b: cur >= b),
        ("<=", lambda b: cur <= b),
        (">", lambda b: cur > b),
        ("<", lambda b: cur < b),
        ("=", lambda b: cur == b),
    ):
        if token.startswith(prefix):
            base = _parse_loose(token[len(prefix):])
            return base is not None and test(base)
    if token.count(".") == 1:
        m = re.match(r"^(\d+)\.(\d+)$", token)
        if not m:
            return False
        return cur[0] == int(m.group(1)) and cur[1] == int(m.group(2))
    base = _parse_loose(token)
    return base is not None and cur == base


def validate_manifest(manifest: Any, api_version: str = "1.0") -> list[str]:
    errors: list[str] = []

    def err(field: str, message: str) -> None:
        errors.append(f"{field}: {message}")

    if not isinstance(manifest, dict):
        return ["manifest: manifest.json must contain a JSON object"]
    pid = manifest.get("plugin_id")
    if not isinstance(pid, str) or not PLUGIN_ID_RE.match(pid):
        err("plugin_id", "required and must match [A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
    name = manifest.get("name")
    if not isinstance(name, str) or not name.strip():
        err("name", "required and must be a non-empty string")
    if parse_semver(manifest.get("version")) is None:
        err("version", "must be a semantic version like 1.0.0")
    if "description" in manifest and manifest["description"] is not None and not isinstance(manifest["description"], str):
        err("description", "must be a string")
    api_expr = manifest.get("engine_api_version")
    if api_expr is None:
        err("engine_api_version", "required (e.g. ^1.0)")
    elif not engine_api_compatible(api_expr, api_version):
        err("engine_api_version", f"{api_expr!r} is not compatible with engine API {api_version}")
    entrypoint = manifest.get("entrypoint", "__init__.py")
    if not isinstance(entrypoint, str) or not entrypoint.strip():
        err("entrypoint", "must be a non-empty string")
    elif not entrypoint.endswith(".py"):
        err("entrypoint", "must reference a .py file (default __init__.py)")

    revision = manifest.get("manifest_version", 1)
    if type(revision) is not int or revision not in (1, 2):
        err("manifest_version", "must be 1 or 2")
    if "functions" in manifest and revision != 2:
        err("manifest_version", "function exports require manifest_version 2")
    functions = manifest.get("functions", [])
    if revision == 2:
        if not isinstance(functions, list):
            err("functions", "must be an array")
            functions = []
        seen_f: set[tuple[str, str]] = set()
        reserved = {"core", "system", "engine"}
        for i, f in enumerate(functions):
            base = f"functions[{i}]"
            if not isinstance(f, dict):
                err(base, "must be an object")
                continue
            fid = f.get("function_id")
            if not isinstance(fid, str) or not re.fullmatch(r"[A-Za-z_]\w*\.[A-Za-z_]\w*", fid, re.ASCII) or fid.split(".")[0] in reserved:
                err(f"{base}.function_id", "must look like 'namespace.name' and avoid reserved namespaces")
            if parse_semver(f.get("version")) is None:
                err(f"{base}.version", "must be a semantic version")
            if isinstance(fid, str) and isinstance(f.get("version"), str):
                key = (fid, f["version"])
                if key in seen_f:
                    err(f"{base}.function_id", f"duplicate function {fid}@{f['version']}")
                seen_f.add(key)
            ep = f.get("entrypoint")
            if not isinstance(ep, str) or not re.fullmatch(r"\w+(?:\.\w+)*:\w+", ep):
                err(f"{base}.entrypoint", "must look like 'functions.module:name'")
            for required_key in ("parameters", "return_schema", "errors", "examples"):
                if required_key not in f:
                    err(f"{base}.{required_key}", "missing (function descriptors must be complete)")
            params = f.get("parameters")
            if isinstance(params, list):
                names = set()
                optional_seen = False
                for j, p in enumerate(params):
                    if not isinstance(p, dict) or not isinstance(p.get("name"), str) or not p["name"].strip():
                        err(f"{base}.parameters[{j}]", "each parameter needs a name and schema")
                        continue
                    if p["name"] in names:
                        err(f"{base}.parameters[{j}]", f"duplicate parameter {p['name']}")
                    names.add(p["name"])
                    if "default" in p:
                        optional_seen = True
                    elif optional_seen:
                        err(f"{base}.parameters[{j}]", "required parameter after a defaulted parameter")
            elif "parameters" in f:
                err(f"{base}.parameters", "must be an array")
            errors_list = f.get("errors")
            if "errors" in f and (not isinstance(errors_list, list) or not errors_list
                                  or not all(isinstance(x, str) and x.strip() for x in errors_list)):
                err(f"{base}.errors", "must be a non-empty array of error codes")
            examples = f.get("examples")
            if "examples" in f:
                if not isinstance(examples, list) or not examples:
                    err(f"{base}.examples", "must be a non-empty array of {args, result} objects")
                else:
                    for j, ex in enumerate(examples):
                        if not isinstance(ex, dict) or not isinstance(ex.get("args"), list) or "result" not in ex:
                            err(f"{base}.examples[{j}]", "must be {args: [...], result: ...}")

    methods = manifest.get("methods", [])
    if not isinstance(methods, list):
        err("methods", "must be an array")
        return errors
    if not methods and not functions:
        return errors + ["methods: provide at least one method or function export"]
    seen: set[tuple[str, str]] = set()
    for i, m in enumerate(methods):
        base = f"methods[{i}]"
        if not isinstance(m, dict):
            err(base, "must be an object")
            continue
        mid = m.get("method_id")
        if not isinstance(mid, str) or not METHOD_ID_RE.match(mid):
            err(f"{base}.method_id", "required and must be a valid identifier")
        mver = m.get("version")
        if parse_semver(mver) is None:
            err(f"{base}.version", "must be a semantic version like 1.0.0")
        if isinstance(mid, str) and isinstance(mver, str):
            if (mid, mver) in seen:
                err(f"{base}.method_id", f"duplicate method {mid}@{mver} in manifest")
            seen.add((mid, mver))
        ep = m.get("entrypoint")
        if not isinstance(ep, str) or not ENTRYPOINT_RE.match(ep):
            err(f"{base}.entrypoint", "required and must look like 'methods.module:function'")
        for sk in ("input_schema", "output_schema"):
            if m.get(sk) is not None and not isinstance(m[sk], dict):
                err(f"{base}.{sk}", "must be an object")
        if "timeout" in m and m["timeout"] is not None:
            if isinstance(m["timeout"], bool) or not isinstance(m["timeout"], (int, float)) or m["timeout"] <= 0:
                err(f"{base}.timeout", "must be a positive number")
        if "retry_policy" in m and m["retry_policy"] is not None:
            rp = m["retry_policy"]
            if not isinstance(rp, dict):
                err(f"{base}.retry_policy", "must be an object")
            else:
                ma = rp.get("max_attempts")
                if "max_attempts" in rp and (isinstance(ma, bool) or not isinstance(ma, int) or ma < 1):
                    err(f"{base}.retry_policy.max_attempts", "must be an integer >= 1")
                ds = rp.get("delay_seconds")
                if "delay_seconds" in rp and (isinstance(ds, bool) or not isinstance(ds, (int, float)) or ds < 0):
                    err(f"{base}.retry_policy.delay_seconds", "must be a number >= 0")
        if m.get("idempotency") is not None and m["idempotency"] not in IDEMPOTENCY_VALUES:
            err(f"{base}.idempotency", "must be one of none | client_key | execution_id")
        if "side_effect" in m and m["side_effect"] is not None and not isinstance(m["side_effect"], bool):
            err(f"{base}.side_effect", "must be a boolean")
    return errors


# --------------------------------------------------------------------------
# package loading helpers
# --------------------------------------------------------------------------
def _is_excluded(rel: Path) -> bool:
    if any(part in EXCLUDED_DIRS for part in rel.parts):
        return True
    name = rel.name
    if name in EXCLUDED_FILES:
        return True
    return rel.suffix.lower() in EXCLUDED_SUFFIXES


class Package:
    """In-memory view of a plugin directory or ZIP."""

    def __init__(self, files: dict[str, bytes], root: Path | None = None):
        self.files = files          # posix rel path (below plugin root) -> bytes
        self.root = root            # on-disk root when loaded from a directory
        self.zip_error: str | None = None

    def text(self, rel: str) -> str:
        return self.files[rel].decode("utf-8", errors="replace")

    def manifest(self) -> dict:
        return json.loads(self.text("manifest.json"))


def load_package(target: Path) -> Package:
    if target.is_file():
        return _load_zip(target)
    if not target.is_dir():
        raise SystemExit(f"Not a plugin directory or ZIP: {target}")
    files: dict[str, bytes] = {}
    for path in sorted(target.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(target)
        if any(part in EXCLUDED_DIRS for part in rel.parts) or rel.suffix.lower() in (".pyc", ".pyo"):
            continue
        files[rel.as_posix()] = path.read_bytes()
    # single enclosing folder
    if "manifest.json" not in files:
        manifests = [p for p in files if p.endswith("/manifest.json") and p.count("/") == 1]
        if len(manifests) == 1:
            prefix = manifests[0].split("/", 1)[0] + "/"
            files = {p[len(prefix):]: b for p, b in files.items() if p.startswith(prefix)}
    return Package(files, target)


def _load_zip(target: Path) -> Package:
    files: dict[str, bytes] = {}
    with zipfile.ZipFile(target) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            name = info.filename.replace("\\", "/")
            parts = [p for p in name.split("/") if p not in ("", ".")]
            if name.startswith("/") or ".." in parts or ":" in parts[0]:
                raise SystemExit(f"Unsafe path in ZIP: {info.filename}")
            rel = Path(*parts)
            if any(part in EXCLUDED_DIRS for part in rel.parts) or rel.suffix.lower() in (".pyc", ".pyo"):
                continue
            files[rel.as_posix()] = zf.read(info)
    if "manifest.json" not in files:
        manifests = [p for p in files if p.endswith("/manifest.json") and p.count("/") == 1]
        if len(manifests) == 1:
            prefix = manifests[0].split("/", 1)[0] + "/"
            files = {p[len(prefix):]: b for p, b in files.items() if p.startswith(prefix)}
    return Package(files)


def _find_py_definition(root_files: dict[str, bytes], module_path: str, func_name: str) -> tuple[bool, str | None]:
    rel = module_path.replace(".", "/") + ".py"
    candidates = [rel, rel[:-3] + "/__init__.py"]
    if rel + "/__init__.py" in root_files:
        candidates.append(rel + "/__init__.py")
    for candidate in candidates:
        if candidate in root_files:
            try:
                tree = ast.parse(root_files[candidate].decode("utf-8", errors="replace"))
            except SyntaxError as exc:
                return False, f"syntax error in {candidate}: {exc}"
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == func_name:
                    if isinstance(node, ast.AsyncFunctionDef):
                        return False, f"{candidate}:{func_name} is async; functions/methods must be synchronous"
                    return True, None
            return False, f"{candidate}: no function named {func_name}"
    return False, f"module file not found: {rel}"


def check_package(package: Package, api_version: str = "1.0") -> tuple[list[str], list[str], list[str]]:
    """Return (errors, warnings, notes)."""
    errors: list[str] = []
    warnings: list[str] = []
    notes: list[str] = []
    files = package.files
    if "manifest.json" not in files:
        return ["manifest.json not found at the package root (or one enclosing folder)."], [], []
    try:
        manifest = json.loads(package.text("manifest.json"))
    except ValueError as exc:
        return [f"manifest.json is not valid JSON: {exc}"], [], []
    errors.extend(validate_manifest(manifest, api_version))

    # syntax check every Python file
    for rel, data in files.items():
        if rel.endswith(".py"):
            try:
                ast.parse(data.decode("utf-8", errors="replace"))
            except SyntaxError as exc:
                errors.append(f"{rel}: Python syntax error: {exc}")

    # entrypoints resolve to real synchronous functions
    if isinstance(manifest, dict):
        entrypoint = manifest.get("entrypoint", "__init__.py")
        if isinstance(entrypoint, str) and entrypoint.endswith(".py") and entrypoint not in files:
            errors.append(f"entrypoint: {entrypoint} not found in package")
        for i, m in enumerate(manifest.get("methods", []) if isinstance(manifest.get("methods"), list) else []):
            if not isinstance(m, dict):
                continue
            ep = m.get("entrypoint")
            if isinstance(ep, str) and ENTRYPOINT_RE.match(ep):
                mod, fn = ep.split(":", 1)
                ok, err = _find_py_definition(files, mod, fn)
                if not ok:
                    errors.append(f"methods[{i}].entrypoint: {err}")
        for i, f in enumerate(manifest.get("functions", []) if isinstance(manifest.get("functions"), list) else []):
            if not isinstance(f, dict):
                continue
            ep = f.get("entrypoint")
            if isinstance(ep, str) and ":" in ep:
                mod, fn = ep.split(":", 1)
                ok, err = _find_py_definition(files, mod, fn)
                if not ok:
                    errors.append(f"functions[{i}].entrypoint: {err}")

    # package hygiene
    for rel in files:
        rel_path = Path(rel)
        if rel_path.name in CREDENTIAL_NAMES or rel_path.suffix.lower() in CREDENTIAL_SUFFIXES:
            errors.append(f"{rel}: looks like a credential file; remove it before packaging")
        elif any(part in EXCLUDED_DIRS for part in rel_path.parts) or rel_path.suffix.lower() == ".pyc":
            warnings.append(f"{rel}: development cache should not be shipped")
    if any(rel.startswith("methods/") and rel.endswith(".py") and rel != "methods/__init__.py" for rel in files) \
            and "methods/__init__.py" not in files:
        warnings.append("methods/__init__.py is missing (recommended package marker)")
    if "requirements.txt" in files:
        reqs = [line.strip() for line in package.text("requirements.txt").splitlines()
                if line.strip() and not line.strip().startswith("#")]
        if reqs:
            notes.append("requirements.txt declares: " + ", ".join(reqs)
                         + " — these must already exist in the target engine image")
    # lightweight schema warnings
    if isinstance(manifest, dict) and isinstance(manifest.get("methods"), list):
        for i, m in enumerate(manifest["methods"]):
            if not isinstance(m, dict):
                continue
            tag = m.get("method_id") or f"methods[{i}]"
            if not m.get("description"):
                warnings.append(f"{tag}: no description (agents use it to select methods)")
            if m.get("side_effect") and m.get("idempotency") in (None, "none"):
                warnings.append(f"{tag}: side_effect=true with idempotency='none' may repeat on retries")
            if not m.get("side_effect") and m.get("idempotency") in (None, "none"):
                warnings.append(f"{tag}: read-only methods usually use idempotency='execution_id'")
            schema = m.get("input_schema")
            if isinstance(schema, dict) and schema.get("type") not in (None, "object"):
                warnings.append(f"{tag}: input_schema.type should be 'object'")
    return errors, warnings, notes


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------
PLACEHOLDER_RE = re.compile(r"__PLUGIN_ID__|__PLUGIN_NAME__|__VERSION__|__DESCRIPTION__")


def _render_template(text: str, values: dict[str, str]) -> str:
    for key, value in values.items():
        text = text.replace(f"__{key}__", value)
    return text


def cmd_init(args: argparse.Namespace) -> int:
    template = TEMPLATES_DIR / args.template
    if not template.is_dir():
        print(f"Unknown template {args.template!r}; available: {', '.join(sorted(p.name for p in TEMPLATES_DIR.iterdir() if p.is_dir()))}", file=sys.stderr)
        return 2
    target = Path(args.target).resolve()
    if target.exists() and any(target.iterdir()):
        if not args.force:
            print(f"Target {target} is not empty; pass --force to overwrite template files.", file=sys.stderr)
            return 1
    target.mkdir(parents=True, exist_ok=True)
    values = {
        "PLUGIN_ID": args.plugin_id,
        "PLUGIN_NAME": args.name or args.plugin_id,
        "VERSION": args.version,
        "DESCRIPTION": args.description or "",
        "METHOD_ID": f"{args.plugin_id}.query",
        "MODULE": "query",
    }
    for src in sorted(template.rglob("*")):
        if not src.is_file():
            continue
        rel = src.relative_to(template)
        dest = target / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if src.suffix in (".json", ".py", ".txt", ".md"):
            dest.write_text(_render_template(src.read_text(encoding="utf-8"), values), encoding="utf-8")
        else:
            shutil.copyfile(src, dest)
    manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
    manifest["plugin_id"] = args.plugin_id
    manifest["name"] = args.name or args.plugin_id
    manifest["version"] = args.version
    manifest["description"] = args.description or ""
    for m in manifest.get("methods", []):
        m["method_id"] = m["method_id"].replace("__PLUGIN_ID__", args.plugin_id)
        m["name"] = m.get("name", "").replace("__PLUGIN_NAME__", args.name or args.plugin_id)
    (target / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Created {args.template} plugin at {target}")
    print("Next: edit manifest.json and methods/*.py, then run: plugin_kit.py validate " + str(target))
    return 0


def cmd_add_method(args: argparse.Namespace) -> int:
    root = Path(args.target).resolve()
    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        print(f"No manifest.json in {root}", file=sys.stderr)
        return 1
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    module = args.module or args.method_id.rsplit(".", 1)[-1].replace("-", "_")
    if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", module):
        print(f"Module name {module!r} is not a Python identifier; pass --module", file=sys.stderr)
        return 2
    dest = root / "methods" / f"{module}.py"
    if dest.exists():
        print(f"{dest} already exists", file=sys.stderr)
        return 1
    dest.parent.mkdir(parents=True, exist_ok=True)
    init = root / "methods" / "__init__.py"
    if not init.exists():
        init.write_text('"""Method modules for the plugin."""\n', encoding="utf-8")
    source = (TEMPLATES_DIR / "basic" / "methods" / "query.py").read_text(encoding="utf-8")
    source = (source.replace("__PLUGIN_ID__", manifest.get("plugin_id", "plugin"))
              .replace("__METHOD_ID__", args.method_id)
              .replace("__MODULE__", module))
    dest.write_text(source, encoding="utf-8")
    method = {
        "method_id": args.method_id,
        "name": args.name or args.method_id,
        "version": args.version,
        "description": args.description or "",
        "entrypoint": f"methods.{module}:execute",
        "input_schema": {
            "type": "object",
            "properties": {"example": {"type": "string", "description": "Replace with real input fields."}},
            "required": ["example"],
            "additionalProperties": False,
        },
        "output_schema": {"type": "object", "properties": {}},
        "timeout": 10,
        "retry_policy": {"max_attempts": 2 if args.side_effect else 1, "delay_seconds": 1 if args.side_effect else 0},
        "idempotency": args.idempotency or ("client_key" if args.side_effect else "execution_id"),
        "side_effect": bool(args.side_effect),
    }
    manifest.setdefault("methods", []).append(method)
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Added method {args.method_id}@{args.version} -> {dest}")
    print("Next: update input_schema/output_schema in manifest.json and implement execute() in " + str(dest.name))
    return 0


def _report(errors: list[str], warnings: list[str], notes: list[str]) -> int:
    for note in notes:
        print(f"note: {note}")
    for warning in warnings:
        print(f"warning: {warning}")
    for error in errors:
        print(f"error: {error}")
    if errors:
        print(f"\n{len(errors)} error(s), {len(warnings)} warning(s)", file=sys.stderr)
        return 1
    print(f"OK — 0 errors, {len(warnings)} warning(s)")
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    package = load_package(Path(args.target))
    errors, warnings, notes = check_package(package, args.api_version)
    return _report(errors, warnings, notes)


# -- local simulated execution ---------------------------------------------
def _install_app_stub() -> None:
    """Provide app.methods.base so method modules import outside the engine."""
    if "app.methods.base" in sys.modules:
        return
    try:
        import app.methods.base  # noqa: F401
        return
    except Exception:  # noqa: BLE001
        pass
    app = types.ModuleType("app")
    app.__path__ = []
    methods = types.ModuleType("app.methods")
    methods.__path__ = []
    base = types.ModuleType("app.methods.base")

    class MethodBusinessError(Exception):
        def __init__(self, code: str = "BUSINESS_ERROR", message: str = "business rule rejected", details: list | None = None):
            super().__init__(message)
            self.code = code
            self.message = message
            self.details = details or []

    class MethodExecutionError(Exception):
        def __init__(self, code: str = "METHOD_EXECUTION_ERROR", message: str = "method execution failed", details: list | None = None):
            super().__init__(message)
            self.code = code
            self.message = message
            self.details = details or []

    base.MethodBusinessError = MethodBusinessError
    base.MethodExecutionError = MethodExecutionError
    sys.modules["app"] = app
    sys.modules["app.methods"] = methods
    sys.modules["app.methods.base"] = base


class FakeContext:
    """Minimal MethodContext surface for local smoke tests."""

    def __init__(self, plugin_id: str = "local"):
        self.run_id = "local-run"
        self.node_id = "local-node"
        self.execution_id = "local-execution"
        self.attempt = 1
        self.task_id = "local-task"
        self.task_version = "0.0.0"
        self.trigger_source = "manual"
        self.idempotency_key = f"local-{uuid.uuid4()}"
        self.plugin_id = plugin_id
        self.logs: list[tuple[str, str, dict]] = []

    def log(self, message: str, *, level: str = "info", **data: Any) -> None:
        self.logs.append((level, message, data))

    def is_cancelled(self) -> bool:
        return False

    def raise_if_cancelled(self) -> None:
        return None

    def get_secret(self, name: str) -> str:
        from app.methods.base import MethodBusinessError
        raise MethodBusinessError("SECRET_NOT_FOUND", f"Secret not found (local test): {name}")

    def read_artifact(self, artifact_id: str) -> bytes:
        from app.methods.base import MethodBusinessError
        raise MethodBusinessError("ARTIFACT_NOT_FOUND", f"Artifact not found (local test): {artifact_id}")

    def store_artifact(self, name: str, data: bytes, content_type: str = "application/octet-stream") -> dict:
        from app.methods.base import MethodBusinessError
        raise MethodBusinessError("ARTIFACT_INVALID", "Artifact storage is unavailable in local test")

    async def sleep(self, seconds: float, *, step: float = 0.05) -> None:
        return None


def _sample_from_schema(schema: Any) -> Any:
    if not isinstance(schema, dict):
        return None
    if "default" in schema:
        return schema["default"]
    if "enum" in schema and isinstance(schema["enum"], list) and schema["enum"]:
        return schema["enum"][0]
    kind = schema.get("type")
    if isinstance(kind, list):
        kind = kind[0] if kind else None
    if kind == "string":
        return "example"
    if kind == "integer":
        return 1
    if kind == "number":
        return 1.0
    if kind == "boolean":
        return False
    if kind == "array":
        return []
    if kind == "object":
        props = schema.get("properties") or {}
        required = schema.get("required") or list(props)[:1]
        return {key: _sample_from_schema(props.get(key, {})) for key in required if key in props}
    return None


def _check_json_schema(value: Any, schema: Any, path: str = "$") -> list[str]:
    mismatches: list[str] = []
    if not isinstance(schema, dict):
        return mismatches
    kind = schema.get("type")
    if isinstance(kind, list):
        kinds = kind
    elif kind:
        kinds = [kind]
    else:
        kinds = []
    if kinds:
        type_ok = False
        for k in kinds:
            if k == "object" and isinstance(value, dict):
                type_ok = True
            elif k == "array" and isinstance(value, list):
                type_ok = True
            elif k == "string" and isinstance(value, str):
                type_ok = True
            elif k == "boolean" and isinstance(value, bool):
                type_ok = True
            elif k == "integer" and isinstance(value, int) and not isinstance(value, bool):
                type_ok = True
            elif k == "number" and isinstance(value, (int, float)) and not isinstance(value, bool):
                type_ok = True
            elif k == "null" and value is None:
                type_ok = True
        if not type_ok:
            return [f"{path}: expected type {kind}, got {type(value).__name__}"]
    if "enum" in schema and value not in schema["enum"]:
        mismatches.append(f"{path}: value is not one of the enum values")
    if isinstance(value, dict):
        for key in schema.get("required", []) or []:
            if key not in value:
                mismatches.append(f"{path}.{key}: required field is missing")
        props = schema.get("properties") or {}
        for key, item in value.items():
            if key in props:
                mismatches.extend(_check_json_schema(item, props[key], f"{path}.{key}"))
            elif schema.get("additionalProperties") is False:
                mismatches.append(f"{path}.{key}: unexpected field")
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for i, item in enumerate(value):
            mismatches.extend(_check_json_schema(item, schema["items"], f"{path}[{i}]"))
    return mismatches


def _import_package(package: Package, name: str = "duracron_plugin_under_test") -> types.ModuleType:
    """Load a Package into sys.modules as a synthetic package."""
    if package.root is not None:
        root = package.root
    else:
        tmp = tempfile.mkdtemp(prefix="duracron_plugin_test_")
        root = Path(tmp)
        for rel, data in package.files.items():
            dest = root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
    pkg = types.ModuleType(name)
    pkg.__path__ = [str(root)]
    pkg.__package__ = name
    pkg.__file__ = str(root / "__init__.py")
    sys.modules[name] = pkg
    init = root / "__init__.py"
    if init.is_file():
        exec(compile(init.read_text(encoding="utf-8"), str(init), "exec"), pkg.__dict__)
    return pkg


def cmd_test(args: argparse.Namespace) -> int:
    package = load_package(Path(args.target))
    errors, warnings, _ = check_package(package)
    for warning in warnings:
        print(f"warning: {warning}")
    if errors:
        for error in errors:
            print(f"error: {error}")
        print("Refusing to run: fix validation errors first.", file=sys.stderr)
        return 1
    manifest = package.manifest()
    _install_app_stub()
    pkg_name = "duracron_plugin_under_test"
    for mod in [m for m in list(sys.modules) if m == pkg_name or m.startswith(pkg_name + ".")]:
        sys.modules.pop(mod, None)
    _import_package(package, pkg_name)

    overrides: dict[str, Any] = {}
    if args.inputs:
        try:
            overrides = json.loads(args.inputs)
        except ValueError as exc:
            print(f"--inputs is not valid JSON: {exc}", file=sys.stderr)
            return 2
        if args.file:
            overrides = json.loads(Path(args.file).read_text(encoding="utf-8"))
    elif args.file:
        overrides = json.loads(Path(args.file).read_text(encoding="utf-8"))
    if not isinstance(overrides, dict):
        print("--inputs must be a JSON object (or method_id -> input object map)", file=sys.stderr)
        return 2

    targets = list(manifest.get("methods", []))
    if args.method:
        targets = [m for m in targets if m.get("method_id") == args.method]
        if not targets:
            print(f"No method {args.method!r} in manifest", file=sys.stderr)
            return 2
    if not targets:
        print("No methods declared (function-only packages have nothing to call here; use the console Try it or Engine preview).")
        return 0

    declared = {m.get("method_id") for m in manifest.get("methods", [])}
    mapped = bool(overrides) and set(overrides) <= declared and all(isinstance(v, dict) for v in overrides.values())
    failures = 0
    for method in targets:
        mid = method.get("method_id", "?")
        if mapped:
            inputs = overrides.get(mid, _sample_from_schema(method.get("input_schema") or {}) or {})
        else:
            inputs = overrides or (_sample_from_schema(method.get("input_schema") or {}) or {})
        module_rel, fn_name = method["entrypoint"].split(":", 1)
        print(f"\n== {mid}@{method.get('version')} -> {method['entrypoint']}")
        print(f"   inputs: {json.dumps(inputs, ensure_ascii=False)}")
        try:
            module = importlib.import_module(f"{pkg_name}.{module_rel}")
            fn = getattr(module, fn_name)
        except Exception as exc:  # noqa: BLE001
            print(f"   ERROR loading module: {type(exc).__name__}: {exc}")
            failures += 1
            continue
        context = FakeContext()
        try:
            result = fn(context, inputs)
        except Exception as exc:  # noqa: BLE001
            code = getattr(exc, "code", None)
            if code:
                print(f"   business/execution error [{code}]: {getattr(exc, 'message', str(exc))}")
                print("   (Handled rejection — acceptable behavior for this input.)")
            else:
                print(f"   ERROR {type(exc).__name__}: {exc}")
                failures += 1
            continue
        if not isinstance(result, dict):
            print(f"   WARNING: execute() returned {type(result).__name__}; output should be a JSON object")
            failures += 1
        mismatches = _check_json_schema(result, method.get("output_schema") or {})
        for log_level, message, data in context.logs:
            print(f"   log[{log_level}] {message} {json.dumps(data, ensure_ascii=False) if data else ''}".rstrip())
        if mismatches:
            print("   output schema mismatches:")
            for mm in mismatches:
                print(f"     - {mm}")
            failures += 1
        else:
            print("   OK output matches output_schema")
            print("   output: " + json.dumps(result, ensure_ascii=False)[:400])
    return 1 if failures else 0


def cmd_build(args: argparse.Namespace) -> int:
    target = Path(args.target)
    package = load_package(target)
    errors, warnings, notes = check_package(package, args.api_version)
    for warning in warnings:
        print(f"warning: {warning}")
    for note in notes:
        print(f"note: {note}")
    if errors:
        for error in errors:
            print(f"error: {error}")
        print("\nBuild aborted: fix validation errors first.", file=sys.stderr)
        return 1
    manifest = package.manifest()
    out = Path(args.out) if args.out else Path(f"{manifest['plugin_id']}-{manifest['version']}.zip")
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel in sorted(package.files):
            if _is_excluded(Path(rel)):
                continue
            info = zipfile.ZipInfo(rel, date_time=(2027, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, package.files[rel])
    print(f"Built {out} ({len(package.files)} files, {out.stat().st_size} bytes)")
    print("Next: upload with: plugin_kit.py upload " + str(out) + " --url http://localhost:8000 --token <token>")
    return 0


def _multipart(field_name: str, filename: str, data: bytes) -> tuple[bytes, str]:
    boundary = "----duracronkit" + uuid.uuid4().hex
    head = (f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'
            "Content-Type: application/zip\r\n\r\n").encode("utf-8")
    tail = f"\r\n--{boundary}--\r\n".encode("utf-8")
    return head + data + tail, f"multipart/form-data; boundary={boundary}"


def _api_request(method: str, url: str, token: str, data: bytes | None = None,
                 content_type: str | None = None) -> tuple[int, Any]:
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    if content_type:
        headers["Content-Type"] = content_type
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = resp.read()
            return resp.status, json.loads(body) if body else {}
    except urllib.error.HTTPError as exc:
        body = exc.read()
        try:
            return exc.code, json.loads(body) if body else {}
        except ValueError:
            return exc.code, {"raw": body.decode("utf-8", errors="replace")[:300]}


def cmd_upload(args: argparse.Namespace) -> int:
    zip_path = Path(args.zip)
    if not zip_path.is_file():
        print(f"ZIP not found: {zip_path}", file=sys.stderr)
        return 2
    package = load_package(zip_path)
    errors, _, _ = check_package(package)
    if errors:
        for error in errors:
            print(f"error: {error}")
        print("Refusing to upload a package that fails validation.", file=sys.stderr)
        return 1
    base = args.url.rstrip("/")
    data, ctype = _multipart("file", zip_path.name, zip_path.read_bytes())
    status, payload = _api_request("POST", base + "/api/v1/plugins/upload", args.token, data, ctype)
    if status >= 400 or (isinstance(payload, dict) and payload.get("success") is False):
        print(f"Upload failed (HTTP {status}): {json.dumps(payload, ensure_ascii=False)[:500]}", file=sys.stderr)
        return 1
    result = payload.get("data", payload) if isinstance(payload, dict) else payload
    print("Uploaded: " + json.dumps(result, ensure_ascii=False))
    if not args.enable:
        print("Stored but NOT enabled. Review it under Resources -> Plugins, then enable explicitly.")
        return 0
    if not args.yes:
        print("Refusing to enable without --yes. Enabling imports Python into the engine process; review the source first.", file=sys.stderr)
        return 2
    plugin_id = result.get("plugin_id") if isinstance(result, dict) else None
    version = result.get("version") if isinstance(result, dict) else None
    if not plugin_id or not version:
        print("Upload response did not include plugin_id/version; enable it manually.", file=sys.stderr)
        return 1
    e_status, e_payload = _api_request(
        "POST", f"{base}/api/v1/plugins/{plugin_id}/versions/{version}/enable", args.token, b"{}",
        "application/json")
    if e_status >= 400 or (isinstance(e_payload, dict) and e_payload.get("success") is False):
        print(f"Enable failed (HTTP {e_status}): {json.dumps(e_payload, ensure_ascii=False)[:500]}", file=sys.stderr)
        return 1
    print(f"Enabled {plugin_id}@{version}: " + json.dumps(e_payload.get("data", e_payload), ensure_ascii=False))
    return 0


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="Create a plugin from a template")
    p.add_argument("target")
    p.add_argument("--plugin-id", required=True)
    p.add_argument("--name")
    p.add_argument("--version", default="1.0.0")
    p.add_argument("--description", default="")
    p.add_argument("--template", default="basic", choices=["basic", "multi", "rest", "function"])
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("add-method", help="Add a method module and manifest entry")
    p.add_argument("target")
    p.add_argument("--method-id", required=True)
    p.add_argument("--name")
    p.add_argument("--version", default="1.0.0")
    p.add_argument("--module")
    p.add_argument("--description", default="")
    p.add_argument("--side-effect", action="store_true")
    p.add_argument("--idempotency", choices=["none", "client_key", "execution_id"])
    p.set_defaults(func=cmd_add_method)

    p = sub.add_parser("validate", help="Validate a plugin directory or ZIP")
    p.add_argument("target")
    p.add_argument("--api-version", default="1.0")
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("test", help="Simulate execute() with a fake MethodContext")
    p.add_argument("target")
    p.add_argument("--method", help="Only test this method_id")
    p.add_argument("--inputs", help="JSON object: either an input map or {method_id: input}")
    p.add_argument("--file", help="Path to the JSON inputs file (same shape as --inputs)")
    p.set_defaults(func=cmd_test)

    p = sub.add_parser("build", help="Validate and build the plugin ZIP")
    p.add_argument("target")
    p.add_argument("--out")
    p.add_argument("--api-version", default="1.0")
    p.set_defaults(func=cmd_build)

    p = sub.add_parser("upload", help="Upload a ZIP to a DuraCron instance")
    p.add_argument("zip")
    p.add_argument("--url", default="http://127.0.0.1:8000")
    p.add_argument("--token", default="")
    p.add_argument("--enable", action="store_true", help="Also enable the uploaded version (needs --yes)")
    p.add_argument("--yes", action="store_true", help="Confirm enabling the uploaded version")
    p.set_defaults(func=cmd_upload)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
