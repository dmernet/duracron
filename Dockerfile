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
    ENGINE_DEBUGGER_HOST=0.0.0.0 \
    ENGINE_DEBUGGER_PORT=8080 \
    ENGINE_LOG_LEVEL=INFO

WORKDIR /app

# Install runtime dependencies first for better layer caching.
ARG PIP_INDEX_URL=https://pypi.org/simple
COPY requirements.txt ./
RUN pip install --no-cache-dir --index-url "${PIP_INDEX_URL}" -r requirements.txt

# Application code, migrations, scripts, examples and docs.
COPY app ./app
COPY alembic ./alembic
COPY alembic.ini ./
COPY scripts ./scripts
COPY examples ./examples
COPY docs ./docs
COPY tools/debugger ./tools/debugger
COPY README.md ./

# Non-root runtime user; /app/data (SQLite DBs) and /app/plugins (plugin ZIP installs) are volumes.
RUN groupadd --system duracron \
    && useradd --system --gid duracron --home-dir /app --shell /usr/sbin/nologin duracron \
    && chmod +x /app/scripts/entrypoint.sh \
    && mkdir -p /app/data /app/plugins \
    && chown -R duracron:duracron /app

USER duracron

EXPOSE 8000 8080
VOLUME ["/app/data", "/app/plugins"]

HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD sh -c 'python -c "import os,sys,urllib.request; p=os.environ.get(\"ENGINE_PORT\",\"8000\"); sys.exit(0 if urllib.request.urlopen(\"http://127.0.0.1:\"+p+\"/healthz\", timeout=3).status==200 else 1)"'

ENTRYPOINT ["/app/scripts/entrypoint.sh"]
