#!/bin/sh
# DuraCron container entrypoint: apply Alembic migrations, then start the API server
# and the bundled tools server (console/debugger/MCP) and standalone MCP HTTP server
# in the same container.
set -eu

cd /app
python -m app.backends

if [ "${ENGINE_RUN_MIGRATIONS:-true}" = "true" ]; then
    echo "[entrypoint] applying database migrations (alembic upgrade head)"
    python -m alembic -c /app/alembic.ini upgrade head
fi

HOST="${ENGINE_HOST:-0.0.0.0}"
PORT="${ENGINE_PORT:-8000}"
TOOLS_HOST="${ENGINE_DEBUGGER_HOST:-0.0.0.0}"
TOOLS_PORT="${ENGINE_DEBUGGER_PORT:-8080}"
TOOLS_ENABLED="${ENGINE_ENABLE_TOOLS:-true}"
MCP_HOST="${ENGINE_MCP_HOST:-0.0.0.0}"
MCP_PORT="${ENGINE_MCP_PORT:-8090}"
MCP_HTTP_ENABLED="${ENGINE_ENABLE_MCP_HTTP:-true}"

# DuraCron is a single-instance engine: always run exactly one uvicorn worker process.
# Concurrency is handled inside the process by the built-in WorkerPool.
python -m uvicorn app.main:app \
    --host "${HOST}" \
    --port "${PORT}" \
    --workers 1 \
    --proxy-headers &
ENGINE_PID=$!

# Tools server (static pages, API proxy, MCP endpoint) shares the container network
# namespace, so it reaches the engine on loopback.
TOOLS_PID=""
if [ "${TOOLS_ENABLED}" = "true" ]; then
    python3 /app/tools/scripts/tools_server.py \
        --host "${TOOLS_HOST}" \
        --port "${TOOLS_PORT}" \
        --backend "http://127.0.0.1:${PORT}" &
    TOOLS_PID=$!
fi

# Standalone MCP Streamable HTTP server (POST /mcp, GET / for metadata).
MCP_PID=""
if [ "${TOOLS_ENABLED}" = "true" ] && [ "${MCP_HTTP_ENABLED}" = "true" ]; then
    python3 /app/tools/mcp/server.py \
        --transport http \
        --host "${MCP_HOST}" \
        --port "${MCP_PORT}" \
        --base-url "http://127.0.0.1:${PORT}" &
    MCP_PID=$!
fi

shutdown() {
    RC="${1:-0}"
    trap - TERM INT
    if [ -n "${TOOLS_PID}" ]; then
        kill "${TOOLS_PID}" 2>/dev/null || true
    fi
    if [ -n "${MCP_PID}" ]; then
        kill "${MCP_PID}" 2>/dev/null || true
    fi
    kill "${ENGINE_PID}" 2>/dev/null || true
    wait 2>/dev/null || true
    exit "${RC}"
}

trap 'shutdown 0' TERM INT

# Exit as soon as either process stops so the container does not run half-alive.
while kill -0 "${ENGINE_PID}" 2>/dev/null; do
    if [ -n "${TOOLS_PID}" ] && ! kill -0 "${TOOLS_PID}" 2>/dev/null; then
        echo "[entrypoint] tools server exited; shutting down" >&2
        shutdown 1
    fi
    if [ -n "${MCP_PID}" ] && ! kill -0 "${MCP_PID}" 2>/dev/null; then
        echo "[entrypoint] MCP HTTP server exited; shutting down" >&2
        shutdown 1
    fi
    sleep 2
done

echo "[entrypoint] engine exited; shutting down" >&2
shutdown 1
