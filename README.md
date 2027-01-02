# DuraCron

**A self-hosted workflow engine for webhooks, scheduled jobs and long-running tasks.**

Build a workflow in the browser, send JSON over HTTP, or ask an AI agent to draft it. DuraCron runs the published version in a single Docker container, with a built-in queue, workers and SQLite storage. Once a schedule is enabled, it keeps running even when the browser and agent are offline.

[Quick start](#quick-start) · [Console walkthrough](#run-your-first-workflow) · [AI agents](#ai-agents) · [Python plugins](#python-plugins) · [Documentation](#documentation)

![DuraCron Console overview showing instance health, worker readiness and recent scheduled runs](docs/images/console.jpg)

## What can you build?

| Use case | How it works | Example |
| --- | --- | --- |
| Order webhook | Look up inventory, respond to the caller, then update stock in the background. | [Inventory webhook](tools/examples/tasks/plugin/inventory_webhook.json) |
| Recurring report | Run on a five-field cron schedule in a named time zone. Decide whether to catch up after downtime and whether runs may overlap. | [Scheduled report](tools/examples/tasks/scheduled_report.json) |
| Multi-step processing | Branch by amount, loop over items, join parallel results or call a versioned subflow. | [Parallel branches](tools/examples/tasks/parallel_fanout.json) |
| Approval workflow | Pause without occupying a worker. Resume when a signal arrives, with an idempotency key for repeated deliveries. | [Signals API](docs/api.md) |

A **task** is a versioned JSON definition. A **run** is one execution of that definition. Publishing freezes the version. Existing routes and schedules stay pinned until you change them.

DuraCron persists node results, checkpoints and follow-up jobs together. After a restart, workers recover eligible work from SQLite. Execution is **at least once**. Use idempotency keys for external writes and review uncertain side effects before resuming an interrupted run. See [execution and recovery](docs/architecture.md).

## Quick start

From the repository root, with Docker and OpenSSL installed, run the following in a shell. Keep the shell open for the Console connection step.

```bash
export ENGINE_ADMIN_TOKEN="$(openssl rand -hex 32)"
docker build -t duracron .
docker run -d --name duracron \
  -p 127.0.0.1:8000:8000 \
  -p 127.0.0.1:8080:8080 \
  -p 127.0.0.1:8090:8090 \
  -e ENGINE_ADMIN_TOKEN \
  -e DURACRON_MCP_PROFILE=workflow_author \
  -v duracron_data:/app/data \
  -v duracron_plugins:/app/plugins \
  duracron

curl --retry 10 --retry-connrefused --retry-delay 1 -fsS http://127.0.0.1:8000/readyz
```

Open [Console](http://127.0.0.1:8080/console/). Click the connection button at the bottom left, keep the default URL and enter the token from your shell (`printf '%s\n' "$ENGINE_ADMIN_TOKEN"`). Check **Overview** for worker readiness.

| Local address | Purpose |
| --- | --- |
| [8080 · Tools](http://127.0.0.1:8080/) | Console, visual [Debugger](http://127.0.0.1:8080/debugger/), Plugin Builder, Skills and MCP setup |
| [8000 · Engine](http://127.0.0.1:8000/docs) | Interactive API docs, management endpoints and webhooks |
| [8090 · MCP](http://127.0.0.1:8090/) | Standalone server metadata. Connect clients to `/mcp`. |

> [!IMPORTANT]
> Keep these ports private. The tools server proxies management requests and the MCP servers can use the engine token on behalf of callers. Webhook authentication is configured per route. See [deployment](docs/deployment.md) before exposing an endpoint.

## Run your first workflow

The bundled [Simple echo](tools/console/assets/examples/simple_echo.json) task uses only built-in methods. On a fresh instance, start in [Examples](http://127.0.0.1:8080/examples/).

1. Find **simple_echo@1.0.0** and click **Create draft**. This saves a copy and opens the JSON editor.
2. Click **Validate**, review the nodes, then **Publish**. If this version already exists, open it under **Tasks**.
3. In **Tasks**, select **Run** for the published version. Enter `{"message":"Hello","body":{"order_id":"A-42"}}` as the input.
4. Open [Runs](http://127.0.0.1:8080/console/runs) and inspect the latest `simple_echo` run. Check the output of `shape` for the order ID and verify that `audit` ran after `respond`.

### Try the same task over HTTP

In **Routes**, bind `POST` path `echo` to `simple_echo@1.0.0`. Enter a route name, enable the route locally and paste this into **Config JSON** before saving.

```json
{
  "input_mapping": {
    "message": { "$request": "body.message" },
    "body": { "$request": "body" }
  }
}
```

In [Request tester](http://127.0.0.1:8080/console/tester), select the webhook route and send the JSON body below, or use curl.

```bash
curl -i http://127.0.0.1:8000/webhooks/echo \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: echo-A-42' \
  -d '{"message":"Hello","order_id":"A-42"}'
```

The caller receives HTTP 200 with the transformed fields under `data.echo`. The run continues to the log step. Replay the same request with the same key and check **Runs** for a single execution.

```mermaid
flowchart LR
    A[POST /webhooks/echo] --> B[Transform input] --> C[Commit response]
    C --> D[HTTP 200 to caller]
    C --> E[Write audit log]
```

Use **Cmd+K** or **Ctrl+K** to jump between pages. For a failed run, start with [failed runs](http://127.0.0.1:8080/console/runs?status=failed), inspect the node attempts and events, then check **Queue** for pending work. For visual editing, open **Debugger → Tasks → Task Builder**.

## AI agents

Use your own coding agent to turn a request into a reviewable task, or to investigate a failed run. The agent supplies the model. DuraCron supplies the workflow definitions, validation and execution history. Running a published task requires no model unless a step explicitly calls one.

### Install a skill

Open [Skills](http://127.0.0.1:8080/skills/) to preview the instructions, download a ZIP or copy an installation command for your agent. Keep the supporting files alongside `SKILL.md`.

| Skill | When to use it |
| --- | --- |
| [duracron](tools/skills/duracron/SKILL.md) | Discover methods, author and validate tasks, configure triggers and diagnose runs through the HTTP API. |
| [duracron-plugin](tools/skills/duracron-plugin/SKILL.md) | Build Python method packages, define contracts and check the plugin layout. |

For direct API access, set `DURACRON_API_URL=http://127.0.0.1:8000` and `DURACRON_ADMIN_TOKEN` in the agent's environment. Direct API calls use the supplied credentials and bypass MCP permission profiles.

### Connect via MCP

Open [MCP setup](http://127.0.0.1:8080/mcp/) for client snippets, the tool catalog and a connection test. For a local client, choose **Streamable HTTP** and enter `http://127.0.0.1:8090/mcp`. The tools server also accepts MCP requests at `http://127.0.0.1:8080/mcp`.

The quick start sets `DURACRON_MCP_PROFILE=workflow_author`. For a client restricted to drafting, give it the MCP connection alone and keep the admin token out of its environment.

| Profile | Allowed operations |
| --- | --- |
| `read_only` | Inspect capabilities, tasks, runs and node results. |
| `workflow_author` | Also validate and save drafts, and prepare disabled triggers. |
| `operator` (server default) | Also publish, run tasks and activate triggers. |

**Try this prompt with the author profile**

> Inspect the available methods. Draft a task that accepts an order ID, returns it in an HTTP 200 response, then logs the ID. Validate it and save the draft. Show me the input mapping and a sample request. Leave publishing and activation to me.

Review the draft in **Tasks** before publishing. For a read-only investigation, try asking the agent to “Find the latest failed run, identify the first failed node and explain which inputs or dependencies to check before retrying.” See the [MCP tool definitions and all profiles](tools/mcp/duracron_mcp/tools.py).

## Python plugins

Use [Plugin Builder](http://127.0.0.1:8080/plugin-builder/) when a workflow needs a method that the built-in HTTP, database and transformation methods do not cover.

1. Start with **Load example** or **New from ZIP**. The latter creates a new draft from an existing package and leaves the source ZIP intact.
2. Define the plugin ID, version and methods. Under **Definitions**, optionally add expression functions, tasks, webhooks and schedules.
3. Inspect **Review & ZIP**, then download the package. Upload and enable trusted code under **Console → Plugins**. Confirm the methods appear under **Methods**.
4. For bundled resources, preview and import them under **Bundles**. Publish tasks and enable triggers separately.

Tasks reference plugin methods by ID and version just like built-ins. Each run records its providers so changes to the registry do not silently switch implementations mid-run. See the [plugin development guide](docs/plugin_dev.md).

## Documentation

| Guide | What you’ll find |
| --- | --- |
| [Introduction](docs/introduction.md) | What DuraCron is, the core concepts and the feature list |
| [Quick start](docs/quick_start.md) | First run in ten minutes: container, publish, API trigger, webhook, schedule |
| [How-to guides](docs/how_to.md) | Recipes: respond-first, branching, loops, parallel, subflows, approvals, retries, debugging |
| [Use cases](docs/use_cases.md) | What DuraCron is for, role by role: SaaS foundation, AI task persistence, and worked scenarios |
| [Mechanics and Q&A](docs/mechanics.md) | How plugins, methods, tasks, triggers and runs relate, and what happens to resources on uninstall or delete |
| [Nodes reference](docs/nodes.md) | Task building blocks: `$ref`, node types, ports and edges |
| [Expressions and functions](docs/functions_expressions.md) | `$ref` references, structured conditions and the dc1 expression language with the built-in function catalog |
| [Built-in functions reference](docs/functions_reference.md) | All 86 `core` functions: signatures, parameter types, returns, semantics and limits |
| [Task examples](docs/task_examples.md) | Copy-ready task JSON: webhook, IF/CASE, loop, parallel, subflow and schedule examples |
| [Architecture](docs/architecture.md) | Storage, recovery, retries, cancellation, and backend boundaries with extensibility notes |
| [API reference](docs/api.md) | Authentication, endpoints, pagination and errors |
| [Plugin development](docs/plugin_dev.md) | Manifest, host API, lifecycle and dependencies |
| [Roadmap](docs/roadmap.md) | Extensibility outlook: official plugins, database backends, durable execution alternatives |
| [Tools and Console](docs/tools.md) | Browser tools, agent setup and local plugin utilities |
| [Workflow examples](docs/response_kit_walkthrough.md) | Response handling and worked examples |
| [Deployment](docs/deployment.md) | Migrations, backups, health checks and tuning |
| [Developer tools](docs/developer-tools.md) | Optional authoring and diagnostic endpoints |

All guides are also readable in the browser at [Documents](http://127.0.0.1:8080/documents/).

## Known Limitations

- Single-instance deployment and SQLite storage only; sharing one database file across multiple replicas is unsupported.
- Plugins are trusted in-process Python code with no sandbox; dependencies are never installed at runtime, so packages in a plugin's `requirements.txt` must already be present in the image (missing packages mark the plugin `failed`).
- `core.http_request` has no built-in retry (`retry_policy.max_attempts=1`); configure node-level `retry` when retries are needed.
- Configure webhook authentication, IP allowlists and rate limits per route. Restrict management endpoints to trusted networks.

## Developer reference

<details>
<summary>Local development and deployment</summary>

Use this instead of the quick start container after building the image and exporting the token. Mount the source tree for local development. Restart the container to load changes.

```bash
docker run -d --name duracron \
  -p 127.0.0.1:8000:8000 \
  -p 127.0.0.1:8080:8080 \
  -p 127.0.0.1:8090:8090 \
  -e ENGINE_ADMIN_TOKEN \
  -e DURACRON_MCP_PROFILE=workflow_author \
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

</details>

<details>
<summary>Service discovery and backend configuration</summary>

Start at [GET /](http://localhost:8000/) for the software version and links. Read [instance metadata](http://localhost:8000/api/v1/meta) for enabled features, trigger types, node types and resource URLs. Use [Swagger UI](http://localhost:8000/docs) to try requests, [ReDoc](http://localhost:8000/redoc) to browse operations, or [OpenAPI](http://localhost:8000/openapi.json) to generate a client.

The software version comes from `app.__version__`. Development builds use `0.0.0.dev0` until a release version is assigned. The HTTP API major version and plugin compatibility version are independent.


Existing deployments with separate database files can keep their current configuration. The container validates settings with `python -m app.backends` before migrating. Each backend currently has one supported implementation. See [deployment checks](docs/deployment.md#backend-preflight) and [internal contracts](docs/architecture.md#backend-boundaries).

</details>

<details>
<summary>Environment variables</summary>

Full list and defaults: `docs/deployment.md`. Core variables:

| Variable | Default | Description |
| --- | --- | --- |
| `ENGINE_HOST` / `ENGINE_PORT` | `0.0.0.0` / `8000` | Listen address and port (used by the container entrypoint) |
| `DURACRON_MCP_PROFILE` | `operator` | MCP permission profile for both HTTP servers |
| `ENGINE_ENABLE_TOOLS` | `true` | Start the bundled tools server (console/debugger/MCP) alongside the engine |
| `ENGINE_DEBUGGER_HOST` / `ENGINE_DEBUGGER_PORT` | `0.0.0.0` / `8080` | Tools server listen address and port |
| `ENGINE_DEBUGGER_BACKEND` | `http://127.0.0.1:8000` | Engine URL the tools server proxies to |
| `ENGINE_MCP_HOST` / `ENGINE_MCP_PORT` | `0.0.0.0` / `8090` | Standalone MCP Streamable HTTP server listen address and port |
| `ENGINE_ENABLE_MCP_HTTP` | `true` | Start the standalone MCP HTTP server on 8090 (requires `ENGINE_ENABLE_TOOLS`) |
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

</details>

<details>
<summary>Project layout</summary>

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
scripts/                 Container entrypoint (engine + bundled tools) and maintenance utilities
tools/                   Bundled tools server on 8080 (console, debugger, plugin builder, skills, MCP) + standalone MCP HTTP on 8090
tests/                   pytest suite
docs/                    Architecture, API, plugin development, deployment
Dockerfile / .dockerignore / requirements*.txt / pytest.ini / alembic.ini
```

</details>

<details>
<summary>Running tests</summary>

```bash
python -m pytest -q
```

Coverage includes API contracts and authentication, Task draft/publish validation, workflow control flow (IF/CASE/Loop/Parallel/Join/Subflow), webhook and response commit semantics, plugin ZIP/manifest/lifecycle/dependency protection/frozen providers, schedule CRUD/tick/misfire/overlap/concurrency deferral, execution backend leases/fencing/retries/side-effect matrix/recovery/timeout/cancellation, optional CORS and debug DB API, and Alembic migrations.

</details>

## Contact

Questions, feedback or contributions: [info@dmer.net](mailto:info@dmer.net) · [GitHub](https://github.com/dmernet/duracron)

## License

Licensed under the Apache License, Version 2.0. See [LICENSE](LICENSE) for the full license text.
