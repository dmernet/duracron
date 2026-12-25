"""Command-line entry point for an installed DuraCron distribution.

Mirrors scripts/entrypoint.sh so that ``pip install .`` followed by ``duracron``
provides the same migration, optional example seeding, and single-worker uvicorn
startup flow. Runtime assets (alembic, scripts, examples, docs) are resolved from
<sys.prefix>/share/duracron when installed, or from the source tree otherwise.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path
from typing import Optional, Sequence

from app.core.config import Settings


def share_dir() -> Path:
    """Locate installed runtime assets (falls back to the source tree)."""
    override = os.environ.get("ENGINE_SHARE_DIR")
    if override:
        return Path(override).expanduser().resolve()
    installed = Path(sys.prefix) / "share" / "duracron"
    if (installed / "alembic.ini").is_file():
        return installed
    return Path(__file__).resolve().parent.parent


def _run(cmd: Sequence[str | Path]) -> None:
    proc = subprocess.run([str(part) for part in cmd])
    if proc.returncode != 0:
        raise SystemExit(proc.returncode)


def check() -> None:
    """Validate backend settings without touching the database."""
    Settings.from_env().validate_backends()
    print("[duracron] backend settings OK")


def migrate() -> None:
    """Apply Alembic migrations using the installed alembic.ini and scripts."""
    root = share_dir()
    ini = root / "alembic.ini"
    if not ini.is_file():
        raise SystemExit(f"[duracron] alembic.ini not found under {root}")
    Path(Settings.from_env().engine_db_path).parent.mkdir(parents=True, exist_ok=True)
    print("[duracron] applying database migrations (alembic upgrade head)")
    _run([sys.executable, "-m", "alembic", "-c", ini, "upgrade", "head"])


def seed_examples() -> None:
    """Idempotently seed the example plugin, tasks, route and schedule."""
    root = share_dir()
    script = root / "scripts" / "seed_examples.py"
    if not script.is_file():
        raise SystemExit(f"[duracron] seed_examples.py not found under {root}")
    print("[duracron] seeding example plugin, tasks, routes and schedules")
    _run([sys.executable, script])


def serve(args: argparse.Namespace) -> None:
    """Run preflight, optional migrations/seeding, then start uvicorn."""
    check()
    if not args.no_migrate and (os.environ.get("ENGINE_RUN_MIGRATIONS") or "true") == "true":
        migrate()
    if args.seed_examples or os.environ.get("ENGINE_SEED_EXAMPLES") == "true":
        seed_examples()
    settings = Settings.from_env()
    host = args.host or settings.host
    port = args.port or settings.port
    import uvicorn

    uvicorn.run("app.main:app", host=host, port=port, workers=args.workers, proxy_headers=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="duracron",
        description="DuraCron single-instance durable execution engine.",
    )
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("check", help="Validate backend settings")
    sub.add_parser("migrate", help="Apply Alembic migrations (alembic upgrade head)")
    sub.add_parser("seed-examples", help="Seed example plugin, tasks, route and schedule")
    serve_parser = sub.add_parser("serve", help="Run checks, migrations and start the API server")
    serve_parser.add_argument("--host", default=None, help="Listen address (default: ENGINE_HOST or 0.0.0.0)")
    serve_parser.add_argument("--port", type=int, default=None, help="Listen port (default: ENGINE_PORT or 8000)")
    serve_parser.add_argument("--workers", type=int, choices=[1], default=1, help="Uvicorn workers (default: 1, single-instance)")
    serve_parser.add_argument("--no-migrate", action="store_true", help="Skip Alembic migrations before startup")
    serve_parser.add_argument("--seed-examples", action="store_true", help="Seed examples before startup")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        args = parser.parse_args(["serve", *(argv or [])])
    command = args.command
    if command == "check":
        check()
    elif command == "migrate":
        migrate()
    elif command == "seed-examples":
        seed_examples()
    elif command == "serve":
        serve(args)
    else:
        parser.error(f"unknown command: {command}")


if __name__ == "__main__":
    main()
