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
- **Python plugins**: ZIP upload safety checks (path traversal, symlinks, duplicate entries, archive bombs), manifest validation and `engine_api_version` compatibility, dynamic package loading, `uploaded -> enabled <-> disabled`, `failed`, `uninstalled`, deletion, dependency protection for referenced tasks and active/resumable runs, and provider snapshot freezing when a run is created.
- **Durable execution**: persisted `runs`, `node_executions`, `execution_jobs`, `execution_checkpoints`, and `execution_events`. Node results, checkpoints, follow-up jobs, run status, response commits, events, and idempotency keys commit atomically in one SQLite transaction; `lease_version` acts as a fencing token that rejects late submissions from stale workers.
- **Recovery and fault tolerance**: at-least-once execution; lease expiry recovery; startup and periodic recovery; explicit-confirmation `resume` for `SIDE_EFFECT_UNCONFIRMED`; `RUN_TIMEOUT`; cooperative cancellation with recursive subflow cancellation; failure matrix and retry policies (`execution_error` / `timeout` are retryable, `business_error` is never retried).
- **Webhook routes decoupled from responses**: route `input_mapping` (`$request.*`), Response nodes that commit an HTTP response early while the run continues in the background, at most one response per HTTP request, default success/error/timeout responses, `Idempotency-Key` replay and conflict detection.
- **Cron schedules**: 5-field cron expressions with IANA timezones (bundled `tzdata`), `misfire_policy: skip | run_once`, `overlap_policy: skip | allow`, and idempotency key `<schedule_id>:<int(fire_ts)>`.
- **Engineering**: Alembic migrations, unified API envelope and error codes, admin bearer token authentication, optional CORS (`ENGINE_CORS_ORIGINS`), OpenAPI documentation (`/docs`, `/openapi.json`), non-root Dockerfile with health check and startup migrations, example plugin/tasks/route/schedule, and an automated test suite.
- **Debug console**: `tools/debugger/` is a static browser console bundled into the Docker image and served by the container on port `8080` through a same-origin API proxy (no CORS setup needed). Connect to the engine to watch the live execution queue and event logs, run/edit tasks, download bundled example plugin ZIPs and example Tasks from the **Examples** page, manage plugins, test webhooks, call arbitrary APIs, and inspect SQLite databases (read-only by default; `ENGINE_DEBUG_DB_API=true`). Do not publish port `8080` in production, or disable it with `ENGINE_DEBUGGER_ENABLED=false`. See `tools/debugger/README.md`.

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
  api/                   Management API, debug DB API, examples catalog API, webhook endpoints, envelope and error handlers
alembic/                 Alembic environment and migrations through 0008_package_moves
examples/                Example plugins (inventory, data, comms), Tasks, route, and schedule
scripts/                 entrypoint.sh (migrations + uvicorn + debug console), debugger_server.py, seed_examples.py
tools/debugger/          Static debug console (bundled into the image; served on container port 8080)
tests/                   pytest suite
docs/                    Architecture, API, task specification, plugin development, deployment
Dockerfile / .dockerignore / requirements*.txt / pytest.ini / alembic.ini
```

## Quick Start (Docker)

DuraCron is delivered and run only as a Docker image.

```bash
docker build -t duracron .

docker run -d --name duracron \
  -p 8000:8000 \
  -e ENGINE_ADMIN_TOKEN=change-me \
  -e ENGINE_SEED_EXAMPLES=true \
  -v duracron_data:/app/data \
  -v duracron_plugins:/app/plugins \
  duracron
```

Open `http://127.0.0.1:8000/docs` for the interactive OpenAPI documentation.

Smoke test:

```bash
# Run the built-in example task
curl -s -X POST http://127.0.0.1:8000/tasks/simple_echo/versions/1.0.0/run \
  -H 'Content-Type: application/json' -d '{"input":{"message":"hi"}}'

# Trigger the example webhook (inventory plugin: Response node returns early; inventory update continues in the background)
curl -s -X POST http://127.0.0.1:8000/webhooks/inventory/orders \
  -H 'Content-Type: application/json' -d '{"sku":"SKU-001","delta":-1}'
```

If `ENGINE_ADMIN_TOKEN` is configured, management APIs require `Authorization: Bearer <token>`; webhook endpoints do not.

- `scripts/entrypoint.sh` runs `alembic upgrade head`, idempotently seeds example data before starting when `ENGINE_SEED_EXAMPLES=true`, then starts a single uvicorn worker for `app.main:app` (`ENGINE_RUN_MIGRATIONS=false` disables auto-migration).
- If `scripts/seed_examples.py` is run with `docker exec` after the server has started, restart the container so enabled plugins are loaded; using `-e ENGINE_SEED_EXAMPLES=true` avoids this.
- The container runs as the non-root user `duracron`; `/app/data` (`engine.db`, `business.db`, `secret.key`, `artifacts/`, `work/`) and `/app/plugins` (plugin installs and cold backups) are declared volumes. Use named volumes (recommended, Docker initializes ownership) or host bind mounts owned by the container user (`uid`/`gid` from `docker run --rm --entrypoint id duracron`). Never mount the same SQLite data directory into multiple containers.
- `HEALTHCHECK` calls `/healthz`; `/readyz` checks the database, plugin directory, and worker pool.
- When Docker Hub or PyPI is unreachable, pre-pull and tag `python:3.13-slim`, then build with `--pull=false --build-arg PIP_INDEX_URL=<mirror>`; see `docs/deployment.md`.
- Verified on Docker 29.9.2: image build, automatic migrations, `HEALTHCHECK` becoming `healthy`, example seeding, runs/webhooks/idempotency, plugin reload after restart, and data persistence.

See `docs/deployment.md` for configuration, migrations, backups, tuning, and limitations.

## Debug Console (Port 8080)

The debug console is bundled into the image and started by the container entrypoint on port `8080` (`ENGINE_DEBUGGER_ENABLED=true` by default). Publish that port only for local debugging:

```bash
docker run -d --name duracron \
  -p 8000:8000 \
  -p 8080:8080 \
  -e ENGINE_ADMIN_TOKEN=change-me \
  -e ENGINE_SEED_EXAMPLES=true \
  -v duracron_data:/app/data \
  -v duracron_plugins:/app/plugins \
  duracron
```

Open `http://localhost:8080/` and click Test Connection; the default instance URL is the page origin because port `8080` serves the static files and proxies API requests to the engine on port `8000` (same-origin, no CORS configuration required).

- **Production**: do not publish port `8080` (or set `ENGINE_DEBUGGER_ENABLED=false`). Port `8080` proxies the same API as port `8000` (still protected by `ENGINE_ADMIN_TOKEN` for management routes), so treat it as equally sensitive. Publishing only `-p 8000:8000` leaves the console unreachable from outside the container.
- Standalone mode still works by opening `tools/debugger/index.html` from `file://`; that origin is `null` and requires `ENGINE_CORS_ORIGINS='null'` or `*` on the engine (local debugging only).
- The console provides connection testing and health status, a **live execution queue** (pending/running/waiting/cancelling with current node and progress), **Run details** (node executions, event log filter, input/output, dependency snapshot, raw JSON, cancel/resume), a task JSON editor and block Task Builder, an **Examples** page for downloading example plugin ZIPs and example Tasks, method/plugin/route/schedule management, webhook debugging (early response and linked run), a generic API console, and a bottom **request log** with request/response details.

To inspect SQLite databases (`engine.db` / `business.db` tables, schema, and read-only SQL), start the engine with `ENGINE_DEBUG_DB_API=true` (disabled by default; still protected by the admin token; read-only SQL only, optional business-table editing with `ENGINE_DEBUG_DB_WRITE=true`).

See `tools/debugger/README.md` for full usage, feature list, and troubleshooting.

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
| `ENGINE_CORS_ORIGINS` | Empty (disabled) | Comma-separated allowed origins or `*` (e.g. `null,http://localhost:5173`); enables CORS on the API for the static debug console |
| `ENGINE_DEBUG_DB_API` | `false` | Enable database viewer endpoints `/debug/db/*` for the debug console Database page; still protected by the admin token, read-only SQL only |
| `ENGINE_DEBUG_DB_WRITE` | `false` | With `ENGINE_DEBUG_DB_API=true`, also allow creating tables/columns and inserting/editing rows in `business.db` (never `engine.db`) |
| `ENGINE_DEBUGGER_ENABLED` | `true` | Container entrypoint only: start the bundled debug console static server and API proxy |
| `ENGINE_DEBUGGER_HOST` / `ENGINE_DEBUGGER_PORT` | `0.0.0.0` / `8080` | Debug console listen address and port inside the container (publish with `-p 8080:8080` only for debugging) |
| `ENGINE_RUN_MIGRATIONS` / `ENGINE_SEED_EXAMPLES` | `true` / `false` | Container entrypoint only: run migrations / idempotently seed examples before startup |
| `ENGINE_LOG_LEVEL` | `INFO` | Log level |

## Examples

- `examples/plugins/inventory_plugin/`: complete uploadable plugin (`inventory.query`, `inventory.list`, `inventory.update`) demonstrating `side_effect`, `client_key` idempotency, retry policy, low-stock filtering, and business errors. Download the ready-to-upload ZIP from the debug console **Examples** page or `GET /api/v1/examples/plugins/inventory/download`.
- `examples/tasks/*.json`: `simple_echo`, `if_case_routing`, `loop_items`, `parallel_fanout`, `subflow_child`/`subflow_parent`, `scheduled_report`, `step_data_passing`, and `plugin/inventory_webhook`, `plugin/inventory_restock`, `plugin/inventory_low_stock_report`.
- `examples/routes/inventory_orders_webhook.json`: `POST /webhooks/inventory/orders`.
- `examples/schedules/scheduled_report_every_5m.json`: report task scheduled every 5 minutes.

## Tests

```bash
python -m pytest -q
```

Coverage includes API contracts and authentication, Task draft/publish validation, workflow control flow (IF/CASE/Loop/Parallel/Join/Subflow), webhook and response commit semantics, plugin ZIP/manifest/lifecycle/dependency protection/frozen providers, schedule CRUD/tick/misfire/overlap/concurrency deferral, execution backend leases/fencing/retries/side-effect matrix/recovery/timeout/cancellation, optional CORS and debug DB API, and Alembic migrations.

## Documentation

- `docs/architecture.md`: module boundaries, data model, execution and commit semantics, recovery/cancellation/retry matrices, frozen providers.
- `docs/api.md`: unified envelope, authentication, pagination, endpoint reference, error codes (including core extensions), webhook/response/idempotency rules, optional debug DB API.
- `docs/task_spec.md`: Task definition structure, node types and ports, expressions, validation rules, examples.
- `docs/plugin_dev.md`: plugin ZIP layout, manifest, host API, lifecycle, and dependency rules.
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
