"""Python plugin loader: dynamic package loading and method entrypoint resolution.

Plugins are trusted in-process code. Each plugin version is loaded under a
unique synthetic top-level package name derived from plugin_id + version so two
versions of the same plugin never collide in sys.modules.
"""
from __future__ import annotations

import hashlib
import importlib
import importlib.metadata
import importlib.util
import inspect
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Optional

from app.core.errors import PLUGIN_LOAD_FAILED, EngineError
from app.core.logging import get_logger

logger = get_logger("plugin")


class PluginMethod:
    """Callable wrapper around a plugin-provided method entrypoint."""

    def __init__(self, fn: Callable, meta: dict, plugin_id: str, plugin_version: str) -> None:
        self.fn = fn
        self.meta = meta
        self.plugin_id = plugin_id
        self.plugin_version = plugin_version
        self.__duracron_meta__ = {
            "method_id": meta["method_id"],
            "version": meta["version"],
            "name": meta.get("name") or meta["method_id"],
            "description": meta.get("description") or "",
            "input_schema": meta.get("input_schema") or {},
            "output_schema": meta.get("output_schema") or {},
            "timeout": meta.get("timeout", 30.0),
            "retry_policy": meta.get("retry_policy") or {"max_attempts": 1, "delay_seconds": 0},
            "idempotency": meta.get("idempotency") or "none",
            "side_effect": bool(meta.get("side_effect", False)),
            "provider_type": "plugin",
            "provider_id": plugin_id,
            "provider_version": plugin_version,
            "status": "available",
        }

@dataclass
class LoadedPlugin:
    plugin_id: str
    version: str
    module_name: str
    install_dir: str
    methods: dict[tuple[str, str], PluginMethod] = field(default_factory=dict)


class _Registrar:
    """Collector handed to an optional plugin-level register hook."""

    def __init__(self) -> None:
        self.declared: list[str] = []

    def declare(self, method_id: str, version: str = "") -> None:
        self.declared.append(method_id if not version else f"{method_id}@{version}")

    def register(self, method_id: str, version: str = "") -> None:
        self.declare(method_id, version)


def module_name_for(plugin_id: str, version: str) -> str:
    safe_id = re.sub(r"[^A-Za-z0-9_]", "_", plugin_id)
    safe_ver = re.sub(r"[^A-Za-z0-9_]", "_", version)
    digest = hashlib.sha1(f"{plugin_id}@{version}".encode("utf-8")).hexdigest()[:8]
    return f"duracron_plg_{safe_id}_{safe_ver}_{digest}"


def _purge_modules(module_name: str) -> None:
    for name in list(sys.modules.keys()):
        if name == module_name or name.startswith(module_name + "."):
            sys.modules.pop(name, None)


def check_requirements(install_dir: str) -> None:
    """Verify requirements.txt packages are installed in the Engine environment.

    DuraCron never runs pip at runtime; dependencies must be pre-installed in
    the Docker image / controlled deployment environment.
    """
    req_file = Path(install_dir) / "requirements.txt"
    if not req_file.is_file():
        return
    missing: list[str] = []
    text = req_file.read_text(encoding="utf-8", errors="replace")
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        m = re.match(r"^([A-Za-z0-9][A-Za-z0-9_.-]*)", line)
        if not m:
            continue
        name = m.group(1)
        try:
            importlib.metadata.distribution(name)
        except importlib.metadata.PackageNotFoundError:
            missing.append(line)
    if missing:
        raise EngineError(
            PLUGIN_LOAD_FAILED,
            f"plugin requirements are not installed in the Engine environment: {', '.join(missing)}",
            details=[{"missing_requirements": missing}],
        )


def load_plugin(install_dir: str, manifest: dict, *, plugin_id: str, version: str) -> LoadedPlugin:
    """Load a plugin package from *install_dir* and resolve all declared method entrypoints.

    Raises EngineError(PLUGIN_LOAD_FAILED) on any problem; never leaves
    half-loaded modules behind in sys.modules.
    """
    base = Path(install_dir)
    if not base.is_dir():
        raise EngineError(PLUGIN_LOAD_FAILED, f"plugin directory not found: {install_dir}")
    init_file = base / "__init__.py"
    if not init_file.is_file():
        raise EngineError(PLUGIN_LOAD_FAILED, "plugin package is missing __init__.py")

    module_name = module_name_for(plugin_id, version)
    _purge_modules(module_name)
    try:
        spec = importlib.util.spec_from_file_location(
            module_name, str(init_file), submodule_search_locations=[str(base)]
        )
        if spec is None or spec.loader is None:
            raise EngineError(PLUGIN_LOAD_FAILED, "unable to create import spec for plugin package")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)

        loaded = LoadedPlugin(plugin_id=plugin_id, version=version, module_name=module_name, install_dir=str(base))

        # Optional plugin-level register hook: "<module>:<attr>"
        entrypoint = manifest.get("entrypoint") or "__init__.py"
        if ":" in entrypoint:
            reg_mod_path, reg_attr = entrypoint.split(":", 1)
            reg_mod = importlib.import_module(f"{module_name}.{reg_mod_path}")
            reg_fn = getattr(reg_mod, reg_attr, None)
            if not callable(reg_fn):
                raise EngineError(PLUGIN_LOAD_FAILED, f"plugin entrypoint '{entrypoint}' is not callable")
            registrar = _Registrar()
            try:
                result = reg_fn(registrar)
            except Exception as exc:  # noqa: BLE001
                raise EngineError(PLUGIN_LOAD_FAILED, f"plugin register hook failed: {exc}") from exc
            if inspect.isawaitable(result):
                raise EngineError(PLUGIN_LOAD_FAILED, "plugin register hook must be synchronous")
            declared = set(registrar.declared)
            if isinstance(result, (list, tuple, set)):
                declared |= {str(x) for x in result}
            manifest_ids = {f"{m['method_id']}@{m['version']}" for m in manifest.get("methods", [])}
            manifest_plain = {m["method_id"] for m in manifest.get("methods", [])}
            if declared:
                declared_plain = {d.split("@", 1)[0] for d in declared}
                if not declared_plain.issubset(manifest_plain) or len(declared_plain) != len(manifest_plain):
                    raise EngineError(
                        PLUGIN_LOAD_FAILED,
                        "plugin registered methods inconsistent with manifest",
                        details=[{"manifest": sorted(manifest_ids), "registered": sorted(declared)}],
                    )
        else:
            ep_file = base / entrypoint
            if not ep_file.is_file():
                raise EngineError(PLUGIN_LOAD_FAILED, f"plugin entrypoint file '{entrypoint}' not found")

        for meta in manifest.get("methods", []):
            ep = meta["entrypoint"]
            mod_path, attr = ep.split(":", 1)
            full_mod = f"{module_name}.{mod_path}"
            try:
                sub = importlib.import_module(full_mod)
            except Exception as exc:  # noqa: BLE001
                raise EngineError(
                    PLUGIN_LOAD_FAILED,
                    f"failed to import method module '{mod_path}': {exc}",
                    details=[{"entrypoint": ep, "method_id": meta["method_id"]}],
                ) from exc
            fn = getattr(sub, attr, None)
            if fn is None or not callable(fn):
                raise EngineError(
                    PLUGIN_LOAD_FAILED,
                    f"method entrypoint '{ep}' is not callable",
                    details=[{"entrypoint": ep, "method_id": meta["method_id"]}],
                )
            loaded.methods[(meta["method_id"], meta["version"])] = PluginMethod(fn, meta, plugin_id, version)

        # Optional on_load hook in package __init__
        on_load = getattr(module, "on_load", None)
        if callable(on_load):
            host = SimpleNamespace(
                plugin_id=plugin_id, version=version,
                log=lambda msg, level="info": logger.log(getattr(__import__("logging"), level.upper(), 20), "[%s@%s] %s", plugin_id, version, msg),
            )
            try:
                on_load(host)
            except Exception as exc:  # noqa: BLE001
                raise EngineError(PLUGIN_LOAD_FAILED, f"plugin on_load hook failed: {exc}") from exc

        logger.info("loaded plugin %s@%s (%d methods)", plugin_id, version, len(loaded.methods))
        return loaded
    except EngineError:
        _purge_modules(module_name)
        raise
    except Exception as exc:  # noqa: BLE001
        _purge_modules(module_name)
        logger.exception("failed to load plugin %s@%s", plugin_id, version)
        raise EngineError(
            PLUGIN_LOAD_FAILED,
            f"failed to load plugin {plugin_id}@{version}: {type(exc).__name__}: {exc}",
            details=[{"plugin_id": plugin_id, "version": version}],
        ) from exc
