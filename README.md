# DuraCron

DuraCron is a **single-instance, durable, continuously executing** task/workflow engine. It is built with FastAPI, SQLite (WAL mode), and a built-in execution backend (job queue, worker pool, leases + fencing tokens, recovery). A single Docker container provides constrained workflow orchestration, a global method registry with Python plugins, webhook routes, cron schedules, and idempotency controls.

See [Architecture](docs/architecture.md) for runtime behavior and [API Reference](docs/api.md) for error codes and conventions.

## Backend configuration

Existing deployments with separate database files can keep their current configuration. The container validates settings with `python -m app.backends` before migrating. Each backend currently has one supported implementation. See [deployment checks](docs/deployment.md#backend-preflight) and [internal contracts](docs/architecture.md#backend-boundaries).

## Features

- **Durable waits**: delayed work and approval signals release worker slots. Signal delivery supports idempotent replay via `POST /api/v1/runs/{run_id}/signals`.
- **Operations and integrations**: queue control, reruns, secrets, artifacts, notifications, metrics, audit records, capability bundles and method packs.

- **Task definitions and versions**: constrained JSON workflow graphs (`start`, `method`, `condition.if`, `condition.case`, `loop`, `parallel`, `parallel.join`, `subflow`, `response`, `end`), draft and publish validation, `draft -> published -> deprecated` state machine, immutable versions, export/import.
- **Global method registry**: built-in methods `core.http_request`, `core.log`, `core.delay`, `core.json_transform`, `core.db_query`, `core.db_execute` (provider `core@1.0.0`), plus unified metadata for version, timeout, retry policy, idempotency, and side effects.
- **Python plugins**: ZIP upload safety checks (path traversal, symlinks, duplicate entries, archive bombs), manifest validation and `engine_api_version` compatibility, dynamic package loading, `uploaded -> enabled <-> disabled`, `failed`, `uninstalled` (cold backup, restorable by enable), deletion, dependency protection for referenced tasks and active/resumable runs, and provider snapshot freezing when a run is created.
- **Durable execution**: persisted `runs`, `node_executions`, `execution_jobs`, `execution_checkpoints`, and `execution_events`. Node results, checkpoints, follow-up jobs, run status, response commits, events, and idempotency keys commit atomically in one SQLite transaction; `lease_version` acts as a fencing token that rejects late submissions from stale workers.
- **Recovery and fault tolerance**: at-least-once execution; lease expiry recovery; startup and periodic recovery; explicit-confirmation `resume` for `SIDE_EFFECT_UNCONFIRMED`; `RUN_TIMEOUT`; cooperative cancellation with recursive subflow cancellation; failure matrix and retry policies (`execution_error` / `timeout` are retryable, `business_error` is never retried).
- **Webhook routes decoupled from responses**: route `input_mapping` (`$request.*`), Response nodes that commit an HTTP response early while the run continues in the background, at most one response per HTTP request, default success/error/timeout responses, `Idempotency-Key` replay and conflict detection.
- **Cron schedules**: 5-field cron expressions with IANA timezones (bundled `tzdata`), `misfire_policy: skip | run_once`, `overlap_policy: skip | allow`, and idempotency key `<schedule_id>:<int(fire_ts)>`.
- **Engineering**: Alembic migrations, unified API envelope and error codes, admin bearer token authentication, optional CORS (`ENGINE_CORS_ORIGINS`), OpenAPI documentation (`/docs`, `/openapi.json`), non-root Dockerfile with health check and startup migrations, and an automated test suite.

## Project Layout

```
app/
  main.py                FastAPI entry point (lifespan startup/shutdown, /healthz, /readyz)
  engine.py              DuraCron composition root (DB / registry / plugins / backend / services / workers / recovery)
  core/                  Settings, error codes, logging, utilities
  storage/               SQLite engine DB (WAL), business DB adapter, SQLAlchemy Core tables
  task_engine/           Task parser, structural/expression/publish validators, schema subset, TaskService
  executor/              Constrained workflow interpreter (FlowEngine, state/tokens/branches/loops/subflows)
  methods/               Method contract, global registry, built-in methods
  plugins/               Manifest validation, dynamic loader, PluginManager (upload/lifecycle/dependency protection)
  execution/             ExecutionBackend interface and built-in implementation (backend/worker/hooks/recovery)
  runs/                  RunService (creation, dependency snapshots, queries, cancel, resume)
  routes/                RouteService (CRUD, webhook matching, input mapping)
  scheduler/             ScheduleService (CRUD, tick, misfire/overlap policies)
  api/                   Management, debug DB and webhook endpoints
alembic/                 Alembic environment and migrations through 0008_package_moves
scripts/                 Container entrypoint and maintenance utilities
tests/                   pytest suite
docs/                    Architecture, API, plugin development, deployment
Dockerfile / .dockerignore / requirements*.txt / pytest.ini / alembic.ini
```

## Quick Start (Docker)

DuraCron is delivered and run only as a Docker image.

```bash
docker build -t duracron .

docker run -d --name duracron \
  -p 8000:8000 \
  -e ENGINE_ADMIN_TOKEN=change-me \
  -v duracron_data:/app/data \
  -v duracron_plugins:/app/plugins \
  duracron
```

Open `http://127.0.0.1:8000/docs` for the interactive OpenAPI documentation.

### Local development (live code mount)

Mount the source tree for local development. Restart the container to load changes.

```bash
docker run -d --name duracron \
  -p 8000:8000 \
  -v "$PWD":/app \
  -v duracron_data:/app/data \
  -v duracron_plugins:/app/plugins \
  duracron
```

Rebuild only when `requirements.txt`, `Dockerfile`, or `alembic/` dependencies change. In this mode also enable the debug DB pages with `-e ENGINE_DEBUG_DB_API=true` (optionally `ENGINE_DEBUG_DB_WRITE=true`).

Check the running instance with `curl -fsS http://127.0.0.1:8000/healthz`.

If `ENGINE_ADMIN_TOKEN` is configured, management APIs require `Authorization: Bearer <token>`; webhook endpoints do not.

- The entrypoint applies migrations unless `ENGINE_RUN_MIGRATIONS=false`, then starts one uvicorn worker.

- The container runs as the non-root user `duracron`; `/app/data` (`engine.db`, `business.db`, `secret.key`, `artifacts/`, `work/`) and `/app/plugins` (plugin installs and cold backups) are declared volumes. Use named volumes (recommended, Docker initializes ownership) or host bind mounts owned by the container user (`uid`/`gid` from `docker run --rm --entrypoint id duracron`). Never mount the same SQLite data directory into multiple containers.
- `HEALTHCHECK` calls `/healthz`; `/readyz` checks the database, plugin directory, and worker pool.
- When Docker Hub or PyPI is unreachable, pre-pull and tag `python:3.13-slim`, then build with `--pull=false --build-arg PIP_INDEX_URL=<mirror>`; see `docs/deployment.md`.

See `docs/deployment.md` for configuration, migrations, backups, tuning, and limitations.

## Service discovery

Start at [GET /](http://localhost:8000/) for the software version and links. Read [instance metadata](http://localhost:8000/api/v1/meta) for enabled features, trigger types, node types and resource URLs. Use [Swagger UI](http://localhost:8000/docs) to try requests, [ReDoc](http://localhost:8000/redoc) to browse operations, or [OpenAPI](http://localhost:8000/openapi.json) to generate a client.

The software version comes from `app.__version__`. Development builds use `0.0.0.dev0` until a release version is assigned. The HTTP API major version and plugin compatibility version are independent.

## Environment Variables

Full list and defaults: `docs/deployment.md`. Core variables:

| Variable | Default | Description |
| --- | --- | --- |
| `ENGINE_HOST` / `ENGINE_PORT` | `0.0.0.0` / `8000` | Listen address and port (used by the container entrypoint) |
| `ENGINE_DATA_DIR` | `/app/data` in container, otherwise `./data` | Data directory (default database locations) |
| `ENGINE_PLUGIN_EXECUTION_BACKEND` | `inprocess` | Trusted Python plugins in the Engine process. No sandbox. |
| `ENGINE_RATE_LIMIT_BACKEND` | `inmemory` | Per-Engine fixed UTC minute windows. Counters reset on restart. |
| `ENGINE_DATABASE_URL` | `sqlite:///<data_dir>/engine.db` | DuraCron SQLite URL (SQLite files only) |
| `ENGINE_BUSINESS_DATABASE_URL` | `business.db` in the engine DB directory | Separate business DB used by `core.db_*` methods |
| `ENGINE_PLUGIN_DIR` | `/app/plugins` in container, otherwise `./plugins` | Plugin installation directory |
| `ENGINE_ADMIN_TOKEN` | Empty | Admin API bearer token; empty disables auth and logs a warning |
| `ENGINE_MAX_CONCURRENT_RUNS` | `10` | Maximum active runs (excess API/webhook runs return 429 `CONCURRENCY_LIMIT_EXCEEDED`) |
| `ENGINE_DEFAULT_TIMEOUT` | `300` | Default run timeout in seconds (overridden by task `settings.timeout`) |
| `ENGINE_RESPONSE_TIMEOUT_SECONDS` | `10` | Max time a webhook waits for a Response node; on timeout `default_timeout` is committed |
| `ENGINE_WORKER_COUNT` | `2` | Number of built-in worker coroutines |
| `ENGINE_LEASE_SECONDS` / `ENGINE_HEARTBEAT_SECONDS` | `30` / `10` | Job lease duration and lease renewal interval |
| `ENGINE_CHECKPOINT_KEEP` | `2` | Newest distinct snapshots retained per Run on write. Set 0 to keep all. |
| `ENGINE_CHECKPOINT_COMPRESS_BYTES` | `16384` | Compress large snapshots when beneficial. Set 0 for plain JSON writes. |
| `ENGINE_RECOVERY_INTERVAL_SECONDS` | `15` | Periodic recovery scan interval |
| `ENGINE_MAX_LOOP_ITERATIONS` | `1000` | DuraCron-level loop iteration limit |
| `ENGINE_MAX_SUBFLOW_DEPTH` | `10` | Maximum subflow nesting depth |
| `ENGINE_RELOAD_UNINSTALLED_FOR_RECOVERY` | `false` | Allow loading uninstalled plugins from cold backups to recover frozen runs |
| `ENGINE_CORS_ORIGINS` | Empty (disabled) | Comma-separated allowed origins or `*` (e.g. `null,http://localhost:5173`); enables CORS on the API |
| `ENGINE_DEBUG_DB_API` | `false` | Enable database viewer endpoints `/debug/db/*`; still protected by the admin token, read-only SQL only |
| `ENGINE_DEBUG_DB_WRITE` | `false` | With `ENGINE_DEBUG_DB_API=true`, also allow creating tables/columns and inserting/editing rows in `business.db` (never `engine.db`) |
| `ENGINE_RUN_MIGRATIONS` | `true` | Run migrations before startup |
| `ENGINE_LOG_LEVEL` | `INFO` | Log level |

## Tests

```bash
python -m pytest -q
```

Coverage includes API contracts and authentication, Task draft/publish validation, workflow control flow (IF/CASE/Loop/Parallel/Join/Subflow), webhook and response commit semantics, plugin ZIP/manifest/lifecycle/dependency protection/frozen providers, schedule CRUD/tick/misfire/overlap/concurrency deferral, execution backend leases/fencing/retries/side-effect matrix/recovery/timeout/cancellation, optional CORS and debug DB API, and Alembic migrations.

## Documentation

- `docs/architecture.md`: module boundaries, data model, execution and commit semantics, recovery/cancellation/retry matrices, frozen providers.
- `docs/api.md`: unified envelope, authentication, pagination, endpoint reference, error codes (including core extensions), webhook/response/idempotency rules, optional debug DB API.
- `docs/developer-tools.md`: Optional authoring and diagnostic endpoints.
- `docs/deployment.md`: environment variables, Docker, volumes, migrations, health checks, backups, tuning, limitations.
- `docs/response_kit_walkthrough.md`: response kit examples and workflow walkthrough.
- `docs/plugin_dev.md`: plugin ZIP layout, manifest, host API, lifecycle, and dependency rules.

## Known Limitations

- Single-instance deployment and SQLite storage only; sharing one database file across multiple replicas is unsupported.
- Plugins are trusted in-process Python code with no sandbox; dependencies are never installed at runtime, so packages in a plugin's `requirements.txt` must already be present in the image (missing packages mark the plugin `failed`).
- `core.http_request` has no built-in retry (`retry_policy.max_attempts=1`); configure node-level `retry` when retries are needed.
- Configure webhook authentication, IP allowlists and rate limits per route. Restrict management endpoints to trusted networks.

## License

Licensed under the Apache License, Version 2.0. See [LICENSE](LICENSE) for the full license text.

See [Response kit and workflow examples](docs/response_kit_walkthrough.md).
