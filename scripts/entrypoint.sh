#!/bin/sh
# DuraCron container entrypoint: apply Alembic migrations, then start the API server.
set -eu

cd /app
python -m app.backends

if [ "${ENGINE_RUN_MIGRATIONS:-true}" = "true" ]; then
    echo "[entrypoint] applying database migrations (alembic upgrade head)"
    python -m alembic -c /app/alembic.ini upgrade head
fi

# Optional idempotent seeding BEFORE the server starts, so enabled plugins are loaded
# into the server process at startup (plugins enabled by an external process while the
# server is already running are only picked up on the next engine restart).
if [ "${ENGINE_SEED_EXAMPLES:-false}" = "true" ]; then
    echo "[entrypoint] seeding example plugin, tasks, routes and schedules"
    python scripts/seed_examples.py
fi

HOST="${ENGINE_HOST:-0.0.0.0}"
PORT="${ENGINE_PORT:-8000}"

# Built-in debug console: static UI plus same-origin API proxy on port 8080.
# Do not publish this port in production (or set ENGINE_DEBUGGER_ENABLED=false).
if [ "${ENGINE_DEBUGGER_ENABLED:-true}" = "true" ]; then
    echo "[entrypoint] starting debug console on ${ENGINE_DEBUGGER_HOST:-0.0.0.0}:${ENGINE_DEBUGGER_PORT:-8080}"
    python /app/scripts/debugger_server.py &
fi

# DuraCron is a single-instance engine: always run exactly one uvicorn worker process.
# Concurrency is handled inside the process by the built-in WorkerPool.
exec python -m uvicorn app.main:app \
    --host "${HOST}" \
    --port "${PORT}" \
    --workers 1 \
    --proxy-headers
