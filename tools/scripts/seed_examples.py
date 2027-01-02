#!/usr/bin/env python
"""Seed example Tasks, the inventory example plugin, a webhook Route and a Cron Schedule.

Usage (reads the same ENGINE_* environment variables as the Engine itself):
    python scripts/seed_examples.py

The script is safe to re-run: existing Task versions / plugins / routes are skipped.
"""
from __future__ import annotations

import io
import json
import os
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.environ.get("DURACRON_ROOT", os.path.join(ROOT, "..", "duracron")))

from app.core.errors import EngineError  # noqa: E402
from app.engine import Engine  # noqa: E402


def _zip_dir(path: str, top: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for base, _dirs, names in os.walk(path):
            if "__pycache__" in base:
                continue
            for name in names:
                if name.endswith(".pyc"):
                    continue
                full = os.path.join(base, name)
                rel = os.path.relpath(full, path).replace("\\", "/")
                with open(full, "rb") as fh:
                    zf.writestr(f"{top}/{rel}", fh.read())
    return buf.getvalue()


def main() -> int:
    engine = Engine()
    print(f"[seed] database: {engine.settings.database_url}")
    print(f"[seed] plugin dir: {engine.settings.plugin_dir}")

    # 1) example plugin: examples/plugins/inventory_plugin
    plugin_src = os.path.join(ROOT, "examples", "plugins", "inventory_plugin")
    try:
        data = engine.plugin_manager.upload_plugin(_zip_dir(plugin_src, "inventory_plugin"), "inventory_plugin.zip")
        print(f"[seed] uploaded plugin inventory@{data['version']}")
    except EngineError as exc:
        if exc.code != "PLUGIN_VERSION_EXISTS":
            raise
        print("[seed] plugin inventory@1.0.0 already uploaded")
    try:
        engine.plugin_manager.enable_plugin("inventory", "1.0.0")
        print("[seed] enabled plugin inventory@1.0.0")
    except EngineError as exc:
        if exc.code != "INVALID_STATE":
            raise

    # 2) example tasks
    task_files: list[str] = []
    for sub in ("tasks", os.path.join("tasks", "plugin")):
        d = os.path.join(ROOT, "examples", sub)
        for name in sorted(os.listdir(d)):
            if name.endswith(".json"):
                task_files.append(os.path.join(d, name))
    for path in task_files:
        with open(path, "r", encoding="utf-8") as fh:
            task = json.load(fh)
        tid, ver = task["task_id"], task["version"]
        try:
            engine.task_service.create_task(task)
            print(f"[seed] created task {tid}@{ver}")
        except EngineError as exc:
            if exc.code != "TASK_VERSION_EXISTS":
                raise
            print(f"[seed] task {tid}@{ver} already exists")
        try:
            engine.task_service.publish(tid, ver)
            print(f"[seed] published task {tid}@{ver}")
        except EngineError as exc:
            if exc.code != "TASK_VERSION_IMMUTABLE":
                raise

    # 3) example route
    route_file = os.path.join(ROOT, "examples", "routes", "inventory_orders_webhook.json")
    with open(route_file, "r", encoding="utf-8") as fh:
        route = json.load(fh)
    try:
        created = engine.route_service.create_route(route)
        print(f"[seed] created route {created['http_method']} {created['webhook_path']} ({created['route_id']})")
    except EngineError as exc:
        if exc.code != "ROUTE_CONFLICT":
            raise
        print("[seed] route already exists")

    # 4) example schedule
    sched_file = os.path.join(ROOT, "examples", "schedules", "scheduled_report_every_5m.json")
    with open(sched_file, "r", encoding="utf-8") as fh:
        sched = json.load(fh)
    existing = engine.schedule_service.list_schedules(page_size=100)["items"]
    if any(s["name"] == sched["name"] and s["task_id"] == sched["task_id"] for s in existing):
        print("[seed] schedule already exists")
    else:
        created = engine.schedule_service.create_schedule(sched)
        print(f"[seed] created schedule {created['schedule_id']} next_fire_at={created['next_fire_at']}")

    engine.db.dispose()
    print("[seed] done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
