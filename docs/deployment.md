# DuraCron Deployment and Operations

This document covers environment variables, Docker build/run, Alembic migrations, health checks, data backup, tuning, and known limitations. Configuration lives in `app/core/config.py` (`Settings.from_env`); container startup lives in `scripts/entrypoint.sh` and `Dockerfile`.

## 1. Deployment Model

- **Single instance, single process**: one container runs one uvicorn process (`--workers 1`). Concurrency runs inside the process via `WorkerPool` (`ENGINE_WORKER_COUNT` coroutines), plus background Recovery and Scheduler coroutines. **Do not** run multiple replicas against the same SQLite data directory.
- **Storage**: SQLite (WAL mode + `busy_timeout` + `BEGIN IMMEDIATE` writes). DuraCron DB defaults to `<data_dir>/engine.db`; the business DB (used by `core.db_query` / `core.db_execute`) defaults to `business.db` in the same directory and is isolated.
- **Directories**:
  - Data dir `ENGINE_DATA_DIR` (default `/app/data` in containers, `./data` locally): `engine.db`, `business.db` (plus `-wal`/`-shm`).
  - Plugin dir `ENGINE_PLUGIN_DIR` (default `/app/plugins` in containers, `./plugins` locally): `<plugin_id>/<version>/` installs, `.cold/<plugin_id>/<version>/` uninstall backups, `.tmp/` upload staging.

## 2. Environment Variables

`Settings.from_env()` reads the variables below. Unparseable integer/float/boolean/JSON values **silently fall back to defaults**. Boolean truthy values are `1/true/yes/on` (case-insensitive); other non-empty values are false; empty strings are treated as unset.

### 2.1 Service and Storage

| Variable | Default | Description |
| --- | --- | --- |
| `ENGINE_HOST` | `0.0.0.0` | Listen address (container entrypoint only) |
| `ENGINE_PORT` | `8000` | Listen port (entrypoint and HEALTHCHECK) |
| `ENGINE_DATA_DIR` | `/app/data` in container (when `/app` exists), else `./data` | Data directory; determines default DB and business DB locations |
| `ENGINE_DEBUGGER_ENABLED` | `true` | Container entrypoint only: start the bundled debug console static server and API proxy. Set `false` to disable it entirely |
| `ENGINE_DEBUGGER_HOST` | `0.0.0.0` | Debug console listen address inside the container |
| `ENGINE_DEBUGGER_PORT` | `8080` | Debug console listen port inside the container; publish with `-p 8080:8080` only for local debugging |
| `ENGINE_PLUGIN_EXECUTION_BACKEND` | `inprocess` | Trusted Python plugins in the Engine process. No sandbox. |
| `ENGINE_RATE_LIMIT_BACKEND` | `inmemory` | Per-Engine fixed UTC minute windows. Counters reset on restart. |
| `ENGINE_DATABASE_URL` | `sqlite:///<data_dir>/engine.db` | DuraCron DB URL; SQLite files only (`sqlite:///...` or `sqlite+pysqlite:///...`); `:memory:` rejected |
| `ENGINE_BUSINESS_DATABASE_URL` | `business.db` next to engine DB | Business DB used by `core.db_query` / `core.db_execute` |
| `ENGINE_PLUGIN_DIR` | `/app/plugins` in container (when `/app` exists), else `./plugins` | Plugin install/backup/staging directory |
| `ENGINE_RUN_MIGRATIONS` | `true` | Entrypoint only: runs `python -m alembic -c /app/alembic.ini upgrade head` before startup when `true`; skips otherwise |
| `ENGINE_SEED_EXAMPLES` | `false` | Entrypoint only: runs `python scripts/seed_examples.py` (idempotent) after migrations and before the server starts. If seeded later via `docker exec`, restart the container to load plugin methods |
| `ENGINE_CORS_ORIGINS` | Empty (disabled) | Comma-separated origins or `*`, e.g. `null` (file:// pages) or `null,http://localhost:5173`. Enables CORS headers on the API with all methods/headers allowed, no credentials (`allow_credentials=false`), and preflight support. Debugging only; restrict origins in production |
| `ENGINE_DEBUG_DB_API` | `false` | Enables read-only DB inspection endpoints `/debug/db/tables`, `/debug/db/tables/{table}`, `/debug/db/query` for the debug console Database page. Disabled by default; admin-token protected; SQLite `mode=ro` + `query_only` + authorizer allowlist; single `SELECT / WITH / EXPLAIN` only (max 500 rows) |
| `ENGINE_LOG_LEVEL` | `INFO` | Log level (`DEBUG` / `INFO` / `WARNING` / `ERROR`) |

### Backend preflight

Run `python -m app.backends` with the same environment and working directory as the service. This validates configuration without creating databases, importing user plugins or running migrations. The container runs this check before both migration and seeding, even with migrations disabled.

- Omit the two selectors to use defaults. Values are trimmed and case-insensitive. Explicitly blank and unsupported selectors fail startup. Redis, server databases, remote runners and multi-replica operation are unsupported.
- Use separate local SQLite files. Relative paths resolve from the service working directory. Absolute POSIX paths require four slashes, for example `sqlite:////app/data/engine.db`. Do not use query parameters, credentials, network authorities, in-memory databases or aliases to the same file. If both URLs previously addressed one file, stop the service, back up and separate business tables before upgrading. No automatic data movement occurs.
- The business store defaults to business.db beside the Engine file. A committed business operation and a workflow checkpoint are separate transactions. Use idempotent operations where retries can repeat an external effect.
- A route limit of zero overrides the global limit. Failed authentication consumes no quota. A replay does consume quota. HTTP 429 includes Retry-After in seconds. Each restart clears all counters.
- This change introduces no schema revision. Before rollback, stop the writer and preserve a consistent backup including WAL, plugin files and artifacts. Remove the two new selector variables, start the previous version alone, and check health, frozen providers and pending Runs. Reconcile external effects before restoring older data.

### 2.2 Security

| Variable | Default | Description |
| --- | --- | --- |
| `ENGINE_ADMIN_TOKEN` | Empty | When set, `/tasks*`, `/runs*`, `/methods*`, `/plugins*`, `/routes*`, `/schedules*`, and `/debug/db*` require `Authorization: Bearer <token>`; missing/wrong returns 401 `UNAUTHORIZED`. When empty, no auth is enforced (startup logs a warning; local/internal only). `/webhooks/*`, `/healthz`, `/readyz` do not require a token |

### 2.3 Execution and Concurrency

| Variable | Default | Description |
| --- | --- | --- |
| `ENGINE_MAX_CONCURRENT_RUNS` | `10` | Maximum active runs (`pending/running/waiting/cancelling`). Excess API/webhook runs return 429 `CONCURRENCY_LIMIT_EXCEEDED`; schedule firings defer to the next tick |
| `ENGINE_DEFAULT_TIMEOUT` | `300` | Default run timeout seconds (overridden by task `settings.timeout`); recovery fails expired runs with `RUN_TIMEOUT` |
| `ENGINE_WORKER_COUNT` | `2` | Built-in worker coroutines (max concurrently executing leaf jobs) |
| `ENGINE_LEASE_SECONDS` | `30.0` | Job lease duration; expired leases are recovered/requeued |
| `ENGINE_HEARTBEAT_SECONDS` | `10.0` | Worker lease renewal interval (must be well below `LEASE_SECONDS`) |
| `ENGINE_CHECKPOINT_KEEP` | `2` | Retain this many distinct snapshots per Run on change. Set 0 before upgrade for unlimited history. |
| `ENGINE_CHECKPOINT_COMPRESS_BYTES` | `16384` | Compress beneficial snapshots at this byte threshold. 0 disables compression for new writes. Back up before upgrade, as older releases cannot decode compressed snapshots. |
| `ENGINE_RECOVERY_INTERVAL_SECONDS` | `15.0` | Periodic recovery scan interval (startup also scans once) |
| `ENGINE_MAX_LOOP_ITERATIONS` | `1000` | DuraCron-level loop iteration limit (minimum with node `max_iterations` applies) |
| `ENGINE_MAX_SUBFLOW_DEPTH` | `10` | Maximum subflow nesting depth |

### 2.4 Methods and Plugins

| Variable | Default | Description |
| --- | --- | --- |
| `ENGINE_HTTP_TIMEOUT_SECONDS` | `30.0` | Default timeout for built-in `core.http_request`; overridden by input `timeout_seconds` |
| `ENGINE_MAX_PLUGIN_ZIP_BYTES` | `52428800` (50 MiB) | Maximum plugin ZIP upload size |
| `ENGINE_RELOAD_UNINSTALLED_FOR_RECOVERY` | `false` | When `true`, frozen runs referencing an uninstalled plugin can reload code from the cold directory; otherwise recovery marks them `interrupted` with `FROZEN_PROVIDER_UNAVAILABLE` |

### 2.5 Webhook Response

| Variable | Default | Description |
| --- | --- | --- |
| `ENGINE_RESPONSE_TIMEOUT_SECONDS` | `10.0` | Max seconds a webhook waits for a Response commit; on timeout commits the default timeout response |
| `ENGINE_DEFAULT_RESPONSE_STATUS` | `200` | Default status when a run succeeds without a Response node (`response_source=default_success`) |
| `ENGINE_DEFAULT_RESPONSE_BODY` | JSON `{"success":true,"data":{},"error":null}` | Default success response body |
| `ENGINE_DEFAULT_ERROR_STATUS` | `500` | Default status when the run fails (`default_error`) |
| `ENGINE_DEFAULT_ERROR_BODY` | JSON `{"success":false,"data":null,"error":{"code":"RUN_FAILED","message":"Task execution failed","details":[]}}` | Default error response body |
| `ENGINE_DEFAULT_TIMEOUT_STATUS` | `504` | Default timeout status (`default_timeout`) |
| `ENGINE_DEFAULT_TIMEOUT_BODY` | JSON `{"success":false,"data":null,"error":{"code":"RESPONSE_TIMEOUT","message":"Task did not reach response node in time","details":[]}}` | Default timeout response body |

### 2.6 Code-Level Tuning Constants (Not Environment Variables)

| Field | Default | Description |
| --- | --- | --- |
| `default_max_nodes_executed` | `1000` | Per-run node execution limit when the task omits `settings.max_nodes_executed` |
| `worker_poll_interval` | `0.05` | Worker job polling interval (seconds) |
| `scheduler_interval` | `0.2` | Scheduler tick interval (seconds) |
| `schedule_misfire_grace_seconds` | `2.0` | Schedule misfire grace period (seconds), see `docs/api.md` §2.7 |
| `max_zip_uncompressed_bytes` | `209715200` (200 MiB) | Max total uncompressed plugin ZIP size |
| `max_zip_entries` | `2000` | Max plugin ZIP entry count |

## 3. Docker Deployment

### 3.1 Build

```bash
# When Docker Hub is reachable directly
docker build -t duracron .

# When Docker Hub / PyPI are restricted: override base image and PyPI index (two build args supported)
docker pull docker.m.daocloud.io/library/python:3.13-slim
docker tag docker.m.daocloud.io/library/python:3.13-slim python:3.13-slim
docker build --pull=false \
  --build-arg BASE_IMAGE=python:3.13-slim \
  --build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple \
  -t duracron .
```

`Dockerfile` uses `python:3.13-slim` (overridable via `BASE_IMAGE`):
- Installs the pinned runtime dependencies from `requirements.txt` as a cacheable dependency layer (`PIP_INDEX_URL` defaults to `https://pypi.org/simple`);
- Copies `app/ alembic/ alembic.ini scripts/ examples/ docs/ tools/debugger/ README.md`;
- Creates system group/user `duracron`, owns `/app`, creates `/app/data` and `/app/plugins`;
- `USER duracron` (non-root), `EXPOSE 8000 8080`, volumes `/app/data` and `/app/plugins`;
- `HEALTHCHECK` calls `http://127.0.0.1:${ENGINE_PORT:-8000}/healthz` every 15 seconds;
- `ENTRYPOINT ["/app/scripts/entrypoint.sh"]`: runs `alembic upgrade head` according to `ENGINE_RUN_MIGRATIONS`, optionally `scripts/seed_examples.py` according to `ENGINE_SEED_EXAMPLES`, starts `scripts/debugger_server.py` on port `8080` when `ENGINE_DEBUGGER_ENABLED=true`, then `exec python -m uvicorn app.main:app --host ${ENGINE_HOST} --port ${ENGINE_PORT} --workers 1 --proxy-headers`.

> **Verification record (2026-12-19, Docker 29.9.2 / linux)**: image built in about 1 minute (mostly dependency installation); startup ran migrations automatically; `HEALTHCHECK` became `healthy`; `/healthz` and `/readyz` passed; running `scripts/seed_examples.py` twice (second run skipped all) then restarting reloaded the plugin and preserved runs/idempotency keys; webhook returned 200 early in about 0.06 s and background nodes finished `success`; management API run creation, idempotency replay (201/200 + `duplicate=true`), `/methods`, `/plugins`, `/openapi.json`, and the debug DB API with `ENGINE_DEBUG_DB_API=true` were verified.

### 3.2 Run

```bash
docker run -d --name duracron \
  -p 8000:8000 \
  -e ENGINE_ADMIN_TOKEN='change-me-to-a-long-random-token' \
  -e ENGINE_LOG_LEVEL=INFO \
  -e ENGINE_SEED_EXAMPLES=true \
  -v duracron_data:/app/data \
  -v duracron_plugins:/app/plugins \
  duracron
```

- Named volumes initialize `/app/data` and `/app/plugins` with `duracron` ownership and correct permissions. The image declares both as `VOLUME`s; using named volumes is the recommended way to persist data (`engine.db`, `business.db`, `secret.key`, `artifacts/`, `work/`, installed plugins).
- With host bind mounts (`-v /srv/duracron/data:/app/data -v /srv/duracron/plugins:/app/plugins`), ensure the host directories are writable by the container `duracron` user (inspect uid/gid with `docker run --rm --entrypoint id duracron` and `chown -R` on the host). Restrict the bind-mounted data directory to the service account and keep it exclusive to a single container: SQLite WAL does not support multiple writers or shared network filesystems.
- Optional `--env-file duracron.env` passes environment variables (never commit tokens).
- If a custom data location is required, set `ENGINE_DATA_DIR` (and mount the volume at that path); default database URLs are derived from it.
- **Example data**: `-e ENGINE_SEED_EXAMPLES=true` idempotently imports the example plugin/tasks/route/schedule on every startup before the server starts, so the plugin is loaded in the same startup. If you instead run `docker exec duracron python scripts/seed_examples.py` after startup, the record is written but the running process does not hot-load it; `docker restart duracron` before calling `inventory.*` (otherwise 409 `METHOD_DISABLED`).
- Checks: `docker inspect --format '{{.State.Health.Status}}' duracron` should be `healthy`; `curl http://127.0.0.1:8000/readyz` returns `{"success":true,"data":{"status":"ready","checks":{...}}}`.
- Orchestrators: use `/healthz` for liveness and `/readyz` for readiness (returns 503 `UNAVAILABLE` with details for database, plugin directory, workers, etc.).

### 3.3 Plugin Dependencies in the Image

Packages are never installed at runtime. Every package in a plugin's `requirements.txt` must already be present in the Docker image: add it to `requirements.txt` and rebuild the image. Otherwise enabling returns 422 `PLUGIN_LOAD_FAILED` (`details[].missing_requirements`) and status `failed`.

### 3.4 Built-in Debug Console (Port 8080)

The image bundles `tools/debugger/` and the container entrypoint starts `scripts/debugger_server.py` on port `8080` by default (`ENGINE_DEBUGGER_ENABLED=true`). The server returns the static console assets and proxies every non-static request (API, webhooks, OpenAPI docs) to the engine on `127.0.0.1:${ENGINE_PORT}`. Because the console and API share one origin, **no `ENGINE_CORS_ORIGINS` configuration is needed** in this mode.

```bash
# Local debugging only: publish the console port in addition to the API port
docker run -d --name duracron \
  -p 8000:8000 -p 8080:8080 \
  -e ENGINE_ADMIN_TOKEN='change-me-to-a-long-random-token' \
  -v duracron_data:/app/data -v duracron_plugins:/app/plugins \
  duracron
# Open http://localhost:8080/ and click Test Connection
```

- **Production**: omit `-p 8080:8080` (or set `-e ENGINE_DEBUGGER_ENABLED=false`). Publishing port `8080` exposes the same API surface as port `8000` through the proxy, so treat it as equally sensitive; management routes still require `ENGINE_ADMIN_TOKEN`. The static UI itself has no login. On user-defined Docker networks other containers can reach port `8080`, so disable it or isolate the network when that matters.
- Standalone mode: opening `tools/debugger/index.html` from `file://` still works with `ENGINE_CORS_ORIGINS='null'` (or an explicit list such as `null,http://localhost:5173`). `*` allows any page to call the API and is for local debugging only. CORS does not change authentication; keep it disabled in production unless needed.
- Database pages need `ENGINE_DEBUG_DB_API=true` (default off; admin token required; read-only SQL and table browsing, with read-only guarantees in `docs/api.md` §2.8). `ENGINE_DEBUG_DB_WRITE=true` additionally enables editing `business.db` tables for trusted development instances; `engine.db` always stays read-only.
- The **Examples** page lists bundled example plugins and Tasks. It downloads plugin ZIPs from `GET /api/v1/examples/plugins/{plugin_id}/download` for manual upload via `POST /plugins/upload`, and can create draft Tasks from bundled examples.
- Full console details: `tools/debugger/README.md`.

### 3.5 Post-Build Verification Checklist

```bash
docker run --rm duracron python -c "import app.main; print('import ok')"
docker run --rm --entrypoint sh duracron -c 'python -m alembic -c /app/alembic.ini current'
docker run -d --name duracron-smoke -p 18000:8000 -e ENGINE_ADMIN_TOKEN=smoke duracron
curl -sf http://127.0.0.1:18000/healthz
curl -sf -H 'Authorization: Bearer smoke' http://127.0.0.1:18000/readyz
docker exec duracron-smoke python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8080/').status)"
docker rm -f duracron-smoke
```

## 4. Database Migrations (Alembic)

- Migrations: `0001_initial_schema` (initial schema), `0002_supplements_05_18`, `0003_response_modes`, `0004_streams`, `0005_business_plans`, `0006_run_definitions`, `0007_accounting`, `0008_package_moves` (current head); `alembic/env.py` enables `render_as_batch=True` for SQLite compatibility.
- Common commands:

```bash
docker exec duracron python -m alembic -c /app/alembic.ini upgrade head     # Upgrade to latest
docker exec duracron python -m alembic -c /app/alembic.ini current          # Current revision
docker exec duracron python -m alembic -c /app/alembic.ini history          # History
docker exec duracron python -m alembic -c /app/alembic.ini downgrade base   # Downgrade (drops all tables; tests/rebuild only)
```

- Containers run `upgrade head` automatically at startup; set `ENGINE_RUN_MIGRATIONS=false` if an external migration job manages migrations.
- `create_all` never adds or changes columns on existing tables; back up first and run new migrations against old databases before upgrading images.
- Migrations apply to the engine database only; `business.db` tables are managed by tasks/methods (`core.db_execute` supports single DDL/DML such as `CREATE TABLE` / `CREATE INDEX`).

## 5. Health Checks and Logging

- `GET /healthz`: liveness; returns `{"status":"ok","service":"duracron"}` without touching the database.
- `GET /readyz`: checks database availability, plugin directory writability, started worker pool, and started engine state; returns `{"status":"ready","checks":{...}}` when all pass, otherwise 503 `UNAVAILABLE`.
- Logging uses standard `logging` with format `time level [logger] message key=value` (structured via `kv()`). Startup logs a non-sensitive config summary (`plugin_execution_backend`, `rate_limit_backend`, `plugin_dir`, `worker_count`, `lease_seconds`, `admin_token_configured`, etc.) and a security warning when `ENGINE_ADMIN_TOKEN` is unset.
- Common loggers: `app`, `api`, `run`, `recovery`, `scheduler`, `plugin`, `worker`, `debug`.

## 6. Backup and Restore

Back up:

1. DuraCron DB: `<ENGINE_DATA_DIR>/engine.db` (plus `-wal`, `-shm`);
2. Business DB: `<ENGINE_DATA_DIR>/business.db` (if used);
3. Plugin directory: `<ENGINE_PLUGIN_DIR>` (installs and `.cold` backups);
4. External config/env vars (token, default response bodies, etc.).

Consistent backup options:

```bash
# Option A: offline copy (safest; checkpoints WAL)
docker stop duracron
docker cp duracron:/app/data ./backup-data
docker cp duracron:/app/plugins ./backup-plugins
docker start duracron

# Option B: online SQLite backup API (no downtime, recommended)
docker exec duracron python -c "import sqlite3; s=sqlite3.connect('/app/data/engine.db'); d=sqlite3.connect('/app/data/engine.db.bak'); s.backup(d); d.close(); s.close()"
# Same for business.db; then copy engine.db.bak out of the container
```

Restore: stop the container, replace `engine.db` (remove leftover `-wal`/`-shm` first), `business.db`, and the plugin directory with the backup, then start the container (entrypoint runs `alembic upgrade head` to align the schema). Never `cp` a single live `engine.db` while ignoring `-wal`, or recent committed transactions may be lost.

## 7. Upgrade and Rollback

1. Back up data (see §6).
2. Build/pull the new image and replace the container (keep data volumes).
3. Entrypoint runs `alembic upgrade head` at startup; wait for `/readyz` and the `DuraCron started` log line.
4. Rollback: use the old image with the pre-upgrade backup (if the new migration is irreversible, the old DB backup is required).

## 8. Known Limitations and Notes

- Single instance, single uvicorn worker; multiple replicas or shared SQLite files are unsupported. For more throughput tune `ENGINE_WORKER_COUNT`, `ENGINE_MAX_CONCURRENT_RUNS`, and prefer async/cooperative methods.
- SQLite only; PostgreSQL and other databases are unsupported (`ENGINE_DATABASE_URL` rejects non-SQLite URLs).
- Plugins are trusted in-process code without a sandbox; dependencies are not installed at runtime; `ENGINE_RELOAD_UNINSTALLED_FOR_RECOVERY=true` reloads code from cold backups, so keep cold backups trusted.
- `core.http_request` defaults to `retry_policy.max_attempts=1` (no built-in retry); configure `config.retry` on task method nodes when needed. Non-2xx status codes are normal output, not failures (transport errors/timeouts excepted).
- Configure per-route webhook authentication and rate limits; deploy behind a gateway/internal network. Always set `ENGINE_ADMIN_TOKEN` for management APIs and terminate HTTPS at a proxy (`--proxy-headers` is enabled in the entrypoint).
- `/runs/{id}/resume` requires explicit `{"confirm_side_effect": true}` for `SIDE_EFFECT_UNCONFIRMED`; late commits from stale workers are rejected by fencing tokens after resume.
- legacy loops support `for_each`. dc1 adds `while` and `do_while`. `parallel.join` supports `wait_policy="all"` only; Task `output_schema` is declarative only and not enforced.
- Automated tests: `python -m pytest -q` (see the repository README for the current suite and coverage). Docker image build, container startup, health checks, example seeding, webhook behavior, restart persistence, the built-in debug console on port `8080`, the examples download endpoints, and the optional debug DB API are verified on Docker 29.9.x (see §3.1). The debug console is also verified with headless Chrome against a local engine (connection, queue, run details, task validation/run, examples page, plugin/method/route/schedule views, webhook/API debugging, database browsing, SQL queries, and write-SQL rejection).

## 9. Troubleshooting

| Symptom | Likely cause and fix |
| --- | --- |
| Management API returns 401 `UNAUTHORIZED` | Missing or mismatched `Authorization: Bearer <ENGINE_ADMIN_TOKEN>`; verify env var and request header |
| `/readyz` returns 503 `UNAVAILABLE` | Inspect `details`: database path not writable, plugin directory not creatable, worker pool not started; check volume permissions for non-root `duracron` and `ENGINE_DATA_DIR`/`ENGINE_PLUGIN_DIR` |
| Startup reports port in use or permission denied | `ENGINE_PORT` conflict, or non-root user binding a privileged port inside the container (use port >= 1024 and map it) |
| Plugin enable returns 422 `PLUGIN_LOAD_FAILED` | Check version `last_error`: missing `requirements.txt` packages (`missing_requirements`), import error, non-callable entrypoint, `on_load` exception, missing files |
| Plugin upload returns 422 `PLUGIN_INVALID_ZIP` / `PLUGIN_MANIFEST_INVALID` | ZIP has `..`/absolute paths/backslashes/symlinks/duplicate/encrypted entries or exceeds limits; or manifest misses fields, incompatible API version, missing `__init__.py`/entrypoint/method modules (`details` identifies the field) |
| Uninstall/delete plugin returns 409 `PLUGIN_DEPENDENCY_ACTIVE_RUN` | Active or `interrupted` runs still reference the plugin version; finish/cancel them first |
| Delete plugin returns 409 `PLUGIN_DEPENDENCY_TASK_REF` | `details` lists referencing task versions (`published`/`deprecated`); publish a new task version, deprecate old ones, or delete when unreferenced. `draft` versions do not block deletion |
| Run stuck in `interrupted` | Inspect Run `error.code`: `SIDE_EFFECT_UNCONFIRMED` -> confirm external effect and `POST /runs/{id}/resume` with `confirm_side_effect: true`; `FROZEN_PROVIDER_UNAVAILABLE` -> re-enable plugin or set `ENGINE_RELOAD_UNINSTALLED_FOR_RECOVERY=true`; `RECOVERY_FAILED` -> inspect checkpoint corruption |
| Webhook returns 504 `RESPONSE_TIMEOUT` | Task did not reach a Response node within `ENGINE_RESPONSE_TIMEOUT_SECONDS`; increase it or move the Response node earlier; later Response nodes are skipped (`HTTP_RESPONSE_ALREADY_SENT`) |
| Schedules do not fire as expected | Check `enabled`, `next_fire_at`, system clock/timezone; `misfire_policy=skip` skips firings earlier than `now - 2s`; `overlap_policy=skip` skips when an active run exists for the same schedule; full concurrency defers to the next tick |
| New run returns 409 `METHOD_DISABLED` | The method's plugin is disabled/uninstalled/not loaded; re-enable the plugin or use an available method |
| 429 `CONCURRENCY_LIMIT_EXCEEDED` | Active runs reached `ENGINE_MAX_CONCURRENT_RUNS`; wait for existing runs or raise the limit |
| Debug console cannot connect / CORS errors | When using the bundled console (`-p 8080:8080`), open `http://localhost:8080/` and leave the default instance URL (same-origin proxy, no CORS needed). A page opened from `file://` needs `ENGINE_CORS_ORIGINS='null'` or the exact page origin; allow Local Network Access if the browser prompts. If port `8080` is not published, either publish it for debugging or disable it with `ENGINE_DEBUGGER_ENABLED=false` in production |
| Database page reports viewer API disabled | Start with `ENGINE_DEBUG_DB_API=true` and restart; endpoints stay read-only and admin-token protected |
| Log output shows `Logging error` | Legacy placeholder bug fixed in this version; when adding logs always use `logger.info("msg %s", kv({...}))` |

See [Response kit and workflow examples](response_kit_walkthrough.md).

## Work volume and upgrade preflight

Stop the previous instance and its workers and children. Verify no other container mounts its dedicated volume and no host process uses it. For native service restarts verify the entire old process group has exited. Refuse an overlapping start or uncertain ownership. The startup sweep assumes exclusive use. No process lock is acquired.

Inspect ENGINE_SCRIPT_WORKDIR (default data_dir/work) while stopped. On POSIX only the dedicated root should be owned by the effective service UID with mode 0700. Correct that directory alone if necessary. Do not recursively change permissions. Keep it separate from plugins, artifacts and both database files. The final component cannot be a link. Even with scripts disabled startup probes exclusive creation, writing and removal. Terminal Run files are removed after commit and last release. Interrupted Runs retain files. Startup retries terminal and missing Runs and removes recognized node-test leftovers older than 24 hours.

After a populated upgrade or bulk load, before resuming traffic, run `python -m scripts.review23_optimize PATH --cut UNIX_SECONDS` offline with the retention cutoff. On an empty install schedule this after reaching 50000 Runs. Inspect ordered IDs and plans before and after reopening. The command records the plan after bounded optimization and, when necessary, a full analysis of ix_runs_retention. If SQLite still sorts, it also refreshes ix_runs_status statistics offline and records both outcomes. Startup and scheduled engine maintenance never do so.

## Stream limits

Settings reads the following positive ASCII decimal integers once per instance. Only unset values use defaults. Leading zeros are accepted. The raw queue must hold one maximum chunk. Heartbeat must be shorter than idle time, which cannot exceed maximum duration.

| Variable | Default |
| --- | ---: |
| ENGINE_STREAM_MAX_ACTIVE | 32 |
| ENGINE_STREAM_MAX_SUBSCRIBERS | 64 |
| ENGINE_STREAM_MAX_CHUNK_BYTES | 65536 |
| ENGINE_STREAM_RAW_QUEUE_BYTES | 262144 |
| ENGINE_STREAM_SEND_TIMEOUT_SECONDS | 10 |
| ENGINE_STREAM_IDLE_SECONDS | 60 |
| ENGINE_STREAM_MAX_SECONDS | 600 |
| ENGINE_STREAM_MAX_BYTES | 16777216 |
| ENGINE_SSE_HEARTBEAT_SECONDS | 15 |
| ENGINE_SSE_MAX_EVENTS | 10000 |
| ENGINE_SSE_RETENTION_SECONDS | 900 |
| ENGINE_SSE_STORE_MAX_BYTES | 268435456 |
