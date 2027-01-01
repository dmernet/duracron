#!/bin/sh
# DuraCron container entrypoint: apply Alembic migrations, then start the API server.
set -eu

cd /app
python -m app.backends

if [ "${ENGINE_RUN_MIGRATIONS:-true}" = "true" ]; then
    echo "[entrypoint] applying database migrations (alembic upgrade head)"
    python -m alembic -c /app/alembic.ini upgrade head
fi

HOST="${ENGINE_HOST:-0.0.0.0}"
PORT="${ENGINE_PORT:-8000}"

# DuraCron is a single-instance engine: always run exactly one uvicorn worker process.
# Concurrency is handled inside the process by the built-in WorkerPool.
exec python -m uvicorn app.main:app \
    --host "${HOST}" \
    --port "${PORT}" \
    --workers 1 \
    --proxy-headers
