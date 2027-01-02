# DuraCron — single-instance durable execution engine
# Base image and PyPI index are overridable for mirrored/offline environments.
ARG BASE_IMAGE=python:3.13-slim
FROM ${BASE_IMAGE} AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    ENGINE_HOST=0.0.0.0 \
    ENGINE_PORT=8000 \
    ENGINE_DATA_DIR=/app/data \
    ENGINE_PLUGIN_DIR=/app/plugins \
    ENGINE_LOG_LEVEL=INFO \
    ENGINE_DEBUGGER_HOST=0.0.0.0 \
    ENGINE_DEBUGGER_PORT=8080 \
    ENGINE_DEBUGGER_BACKEND=http://127.0.0.1:8000 \
    ENGINE_MCP_HOST=0.0.0.0 \
    ENGINE_MCP_PORT=8090

WORKDIR /app

# Install runtime dependencies first for better layer caching.
ARG PIP_INDEX_URL=https://pypi.org/simple
COPY requirements.txt ./
RUN pip install --no-cache-dir --index-url "${PIP_INDEX_URL}" -r requirements.txt

# Application code, migrations, scripts and docs.
COPY app ./app
COPY alembic ./alembic
COPY alembic.ini ./
COPY scripts ./scripts
COPY docs ./docs
COPY tools ./tools
COPY README.md ./

# Non-root runtime user; /app/data (SQLite DBs) and /app/plugins (plugin ZIP installs) are volumes.
RUN groupadd --system duracron \
    && useradd --system --gid duracron --home-dir /app --shell /usr/sbin/nologin duracron \
    && chmod +x /app/scripts/entrypoint.sh \
    && mkdir -p /app/data /app/plugins \
    && chown -R duracron:duracron /app

USER duracron

EXPOSE 8000 8080 8090
VOLUME ["/app/data", "/app/plugins"]

# Healthy when the engine (/healthz), the tools server (/ on 8080, unless disabled)
# and the standalone MCP HTTP server (/ on 8090, unless disabled) respond.
HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import os,sys,urllib.request as u; e=os.environ; t=(e.get('ENGINE_ENABLE_TOOLS') or 'true')=='true'; urls=['http://127.0.0.1:%s/healthz' % (e.get('ENGINE_PORT') or '8000')]; urls+=(['http://127.0.0.1:%s/' % (e.get('ENGINE_DEBUGGER_PORT') or '8080')] if t else []); urls+=(['http://127.0.0.1:%s/' % (e.get('ENGINE_MCP_PORT') or '8090')] if t and (e.get('ENGINE_ENABLE_MCP_HTTP') or 'true')=='true' else []); sys.exit(0 if all(u.urlopen(x, timeout=3).status == 200 for x in urls) else 1)"

ENTRYPOINT ["/app/scripts/entrypoint.sh"]
