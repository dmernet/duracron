# DuraCron Debug Console

`tools/debugger/` is a **static, login-free, build-free** browser debugging tool for connecting to a DuraCron instance to test APIs, watch the execution queue and logs, download bundled example plugins/Tasks, and operate each module.

The files are bundled into the Docker image and served by the container entrypoint on port **8080** through a same-origin proxy to the engine (`scripts/debugger_server.py`). That mode needs no CORS configuration: open `http://localhost:8080/`, click Test Connection, and the page uses its own origin as the API base URL. The same files can also be opened directly from `file://` (standalone mode), in which case they call the engine API cross-origin and require `ENGINE_CORS_ORIGINS`. All data is fetched directly from DuraCron's public management API and webhook endpoints via browser `fetch`. Local preferences include connection profiles, clean tab descriptors and layout. Plaintext token and Task recovery storage require separate consent.

## Quick Start

### 1. Start DuraCron

DuraCron is delivered and run only as a Docker image. Publish port `8080` **only for local debugging**; in production omit it (or set `ENGINE_DEBUGGER_ENABLED=false`), because port `8080` proxies the same API as port `8000` and the UI itself has no login.

```bash
docker build -t duracron .
docker run -d --name duracron -p 8000:8000 -p 8080:8080 \
  -e ENGINE_ADMIN_TOKEN=change-me \
  -e ENGINE_SEED_EXAMPLES=true \
  -v duracron_data:/app/data -v duracron_plugins:/app/plugins \
  duracron
```

- Open `http://localhost:8080/`. The console automatically uses its page origin as the instance URL; the API proxy forwards `/api/v1`, management routes, `/docs`, and `/webhooks` to the engine on port `8000`.
- Production without port `8080`: the console files remain inside the image but are unreachable from outside the container. Set `ENGINE_DEBUGGER_ENABLED=false` to avoid starting the listener entirely.
- To use the Database page (SQLite inspection), also set `ENGINE_DEBUG_DB_API=true` (disabled by default; restart required). Add `ENGINE_DEBUG_DB_WRITE=true` only on a trusted development instance to edit `business.db` tables.
- Custom console port: set `ENGINE_DEBUGGER_PORT` (default `8080`) and publish the matching port.

### 2. Standalone Mode (file://)

If you prefer opening `tools/debugger/index.html` directly without the container console, start the engine with CORS enabled first:

```bash
docker run -d --name duracron -p 8000:8000 \
  -e ENGINE_ADMIN_TOKEN=change-me \
  -e ENGINE_CORS_ORIGINS='null' \
  -e ENGINE_SEED_EXAMPLES=true \
  -v duracron_data:/app/data -v duracron_plugins:/app/plugins \
  duracron
```

- `null` allows only pages opened from `file://`; `*` allows any web page to read API responses (**local debugging only**; configure `ENGINE_ADMIN_TOKEN`).
- Restart DuraCron after changing environment variables, then refresh this page and click Test Connection again.

### 3. Open the Console and Connect

1. Open `http://localhost:8080/` (bundled console) or double-click `tools/debugger/index.html` (standalone).
2. Confirm or enter the instance URL: `http://localhost:8080` for the bundled console (default) or `http://localhost:8000` for standalone mode (`http://` is added automatically if omitted).
3. If DuraCron uses `ENGINE_ADMIN_TOKEN`, enter the same value in Admin Token; leave blank otherwise.
4. Click Test Connection (or press Enter). A green "Connected" pill appears and the Overview shows `/healthz`, `/readyz`, and version information.

## Database Viewer and Business Editor

The Database page uses optional DuraCron debug endpoints and is **read-only by default**. It supports two databases:

- `engine.db`: DuraCron metadata (`tasks`, `task_versions`, `runs`, `node_executions`, `execution_jobs`, `execution_checkpoints`, `execution_events`, `idempotency_keys`, `plugins`, `plugin_versions`, `method_registry`, `routes`, `schedules`, `task_version_dependencies`, etc.).
- `business.db`: the separate business database used by `core.db_query` / `core.db_execute` (empty table list if no tables were created).

Enable it at DuraCron startup:

```bash
# Append to the normal docker run arguments
-e ENGINE_CORS_ORIGINS='null' -e ENGINE_DEBUG_DB_API=true
```

Security model (matching `docs/api.md` §2.8):

- The debug endpoints are management APIs protected by `Authorization: Bearer <ENGINE_ADMIN_TOKEN>`; when disabled they return 403 `DEBUG_DB_API_DISABLED` and the console shows setup instructions.
- Table browsing matches identifiers against `sqlite_master` and double-quotes them; pagination is at most 200 rows.
- Arbitrary SQL uses SQLite URI `mode=ro` + `PRAGMA query_only=ON` and enables a `set_authorizer` allowlist (SELECT / READ / FUNCTION / RECURSIVE only). Only one `SELECT` / `WITH` / `EXPLAIN` statement is accepted, up to 500 rows; writes (INSERT/UPDATE/DELETE/DDL), PRAGMA, ATTACH, and multiple statements are rejected with 400 `DEBUG_QUERY_REJECTED`.

### Editing business data

For a trusted development instance, configure an admin token and restart with both `ENGINE_DEBUG_DB_API=true` and `ENGINE_DEBUG_DB_WRITE=true`. Refresh the debugger and choose **Database → business.db → Tables**. Use **+ Table** to create a table with an automatic integer primary key and optional columns, **+ Column** for a nullable field, **+ Row** to insert, and **Edit** to change a row. The form distinguishes default, empty string and NULL. Refresh after a conflict to see the latest values.

Only ordinary SQLite tables with an accessible rowid support editing. Views, generated fields, binary fields, existing primary keys, the engine database and the SQL console remain read-only. Disable writes after debugging.

Usage tips:

- The left list shows table names and row counts; select a table to switch between Data and Schema views, page through rows, click any row for a full-value and JSON modal, copy page JSON, or download CSV.
- The SQL Query tab runs arbitrary read-only SQL (`Ctrl/Cmd + Enter`), including low-level tables such as `execution_jobs`, `execution_checkpoints`, and `idempotency_keys` that are not directly exposed by public APIs. Includes a Generate SELECT template helper and EXPLAIN QUERY PLAN button.
- Every table read and SQL query appears in the bottom Request Log.

## Feature Overview

| Module | Capabilities |
| --- | --- |
| **Overview** | Connection guidance and CORS troubleshooting; DuraCron health, version, latency, `/readyz` check items; task / active run / total run / method / plugin / route / schedule stats; active queue snapshot; recent runs; quick actions |
| **Execution Queue** | Live view of `pending`, `running`, `waiting`, and `cancelling` queues with counts; cards show task, trigger, elapsed time, current node, attempt, and node progress bar; auto-refresh (off / 1s / 2s / 5s), direct cancel, and global queue pause / resume (`POST /api/v1/queue/pause` / `resume`) with current queue and scheduler state; recent runs below |
| **Runs** | Filter by status / trigger / Task / Run ID and paginate; cancel, resume (`interrupted`, with `confirm_side_effect` checkbox), rerun (`POST /runs/{run_id}/rerun`), send signal to waiting runs (`POST /runs/{run_id}/signals`), and batch cancel selected active runs (`POST /runs/batch-cancel`); click a row or Details to open the Run drawer |
| **Run tab** | Summary, execution graph, attempts, events, input/output, frozen dependencies, JSON and Run comparisons. Polling follows the global interval and stops after the terminal snapshot. |
| **Tasks** | Task and version list (`draft` / `published` / `deprecated`); local filter; **JSON editor** for drafts and new tasks (templates, format, Validate Draft/Publish, save draft, publish); **Edit on a published or deprecated version** opens an editable copy with the next version number (highest existing semver patch + 1): Save Draft creates the new `draft` via `POST /tasks`, then Publish makes it live (immutable versions stay untouched); **View** opens the read-only inspector (structured fields following the request JSON: name, status, task_id, version, description, entry_node_id, `settings.timeout`, `trigger_types`, `input_schema` properties, nodes table, edges; **View JSON** toggle shows the exact definition; Validate Draft/Publish, Copy/Download JSON, Run and Deprecate stay available); Run dialog (sample input from `input_schema`, optional `Idempotency-Key`, duplicate reporting with Run ID); **Node Test** dialog per version (pick a method node, edit inputs JSON, optional `allow_side_effects`, calls `POST /tasks/{task_id}/versions/{version}/nodes/{node_id}/test` and shows the synchronous result); export JSON download, deprecate; **Delete** on every version and **Delete Task** on every Task: draft versions are really deleted through `DELETE /tasks/{task_id}/versions/{version}` (the Task is removed with its last draft), while published/deprecated versions cannot be deleted by DuraCron (409 `TASK_VERSION_IMMUTABLE`) and are hidden from the Task list in this browser only (localStorage, scoped to the instance URL) with a **Restore hidden** bar to bring them back; no "New Version / Relaunch" button in the version list |
| **Task Builder** | Nested block editor that compiles to nodes and edges: Task info (task_id, name, version, timeout, description, trigger types), input fields (`input_schema`), and a block tree of **Method** / **Response** steps plus **If**, **Case**, **Loop**, **Parallel** and **Subflow** blocks with nested slots (Then / Else / per-case bodies / Default / loop body / branch bodies / On error). Every block is collapsible (chevron in the header, one-line summary while collapsed, plus **Collapse all** / **Expand all**) and the collapsed state survives re-renders. Inputs are edited visually: `$ref` fields use a reference picker (grouped Task input / Loop scope / Run / Step outputs with `$ref` chips and type hints) and a breadcrumb path preview; method object/array/`any` inputs, If conditions (with operator select), Response JSON bodies, Case/Loop JSON expressions and Subflow mappings use a recursive JSON + `$ref` tree editor (add/remove properties and items, inline `$ref` toggle/picker) with an **Edit as JSON** raw fallback for every field. `edges` are generated automatically, including `true`/`false`, case ids + `default`, loop `body`/`body_return`/`done`, parallel branch ids + generated `parallel.join`, and subflow `error`; empty branches fall through to the next block. Live JSON preview and SVG graph; local checks mirror engine publish rules (empty loop body/branch, loop/parallel as last block in a loop body or branch); templates for log, data passing, webhook, HTTP request, If+Case, Loop, Parallel and Subflow; Validate Draft/Publish, Save Draft, Save & Publish, Open in JSON editor, Copy and Download. |
| **Methods** | List with filters (`method_id`, `provider_type`, `status`, `plugin_id`); detail drawer with provider, side effects, idempotency, timeout, input/output schemas, default retry policy, raw JSON |
| **Plugins** | Drag/drop or choose ZIP upload (`multipart/form-data` field `file`); status filter and paging; enable / disable / uninstall / delete; detail drawer with status, last error, install/cold paths, declared methods and schemas; lifecycle errors (e.g. 409 `PLUGIN_DEPENDENCY_ACTIVE_RUN` / `PLUGIN_DEPENDENCY_TASK_REF`, 422) shown with full details |
| **Examples** | Bundled example catalog (`GET /api/v1/examples`): plugin cards with method chips and a **Download ZIP** button (`GET /api/v1/examples/plugins/{plugin_id}/download`) for manual upload on the Plugins page; example Task table with `task_id@version`, triggers, required plugin and description, plus **Create draft**, **Copy JSON**, and **Download JSON** actions (Create draft posts the definition and opens it in the Task editor) |
| **Routes** | List and filter (`task_id`, `enabled`); create/edit (name, path, HTTP method, Task version binding, enabled, `config` JSON with `input_mapping`); the binding dropdown lists only online versions (`published` first, then `draft`) and hides deprecated (offline) versions; when editing a route whose current binding is itself deprecated it stays visible and selected as "Current binding (deprecated)" with a hint; enable/disable/delete/copy full webhook URL; Test jumps to Webhook Debugging with the route preselected; **Simulate** opens a request-mapping/schema simulation dialog (`POST /routes/{route_id}/test`, no Run created) |
| **Schedules** | Live list of cron/timezone/task/status/next and last fire times/policies; create/edit (cron presets, cron next-fire preview via `POST /api/v1/cron/preview`, timezone suggestions, Task version with the same online-only dropdown as Routes, input JSON, policies, enabled); enable/disable/delete; **Run now** (`POST /api/v1/schedules/{schedule_id}/run`), **Events** (`GET /api/v1/schedules/{schedule_id}/events`), **Runs** jump, and global scheduler **Pause All / Resume All** (`POST /api/v1/schedules/pause-all` / `resume-all`) with current scheduler state |
| **Secrets** | List metadata (`name`, `description`, `revision`, timestamps); **New Secret** and **Edit** dialogs (`POST /api/v1/secrets`, `PUT /api/v1/secrets/{name}`; values are write-only password inputs, description optional); Delete with `SECRET_IN_USE` error details |
| **Artifacts** | List artifacts (`id`, `name`, `content_type`, `size`, `expires_at`); **Upload Artifact** dialog (`multipart/form-data` file + optional `name`, `ttl_seconds`, `run_id`); authenticated content download; Delete |
| **Event Subscriptions** | List (`name`, `url`, `event_types`, `secret_name`, `enabled`); **New Subscription** / **Edit** dialogs (name, URL, optional secret name, event-type checkboxes, enabled); Delete; **Deliveries** modal (`GET /api/v1/event-subscriptions/{id}/deliveries`) |
| **Bundles** | Per plugin version dialog: declared resources (`GET .../resources`), preview (`POST .../resources/preview`, `prune` toggle), summary counts + item table (kind, key, action, reason, resource id/revision, details), **Apply Import** (`POST .../resources/apply`, confirmation and conflict guard; shows import conflicts with full details) |
| **Tests** | Discover automated tests (`GET /api/v1/testing/tests`), run one asynchronously (`POST /api/v1/testing/run`), and view run history (`GET /api/v1/testing/runs`) |
| **Database** | Browse `engine.db` and `business.db` tables and row counts; paginated data (truncated cells, click a row for full values), schema (columns / indexes / CREATE SQL), read-only SQL (`SELECT / WITH / EXPLAIN`, max 500 rows, error details, copy JSON, download CSV). Disabled by default; page shows setup instructions and a Retest button when inactive |
| **Webhooks** | Select a configured Route to auto-fill method, path, and sample body, or enter any `/webhooks/...` path manually; custom headers, `Idempotency-Key`, raw body (can deliberately send invalid JSON to verify 400); shows actual HTTP status, duration, response headers and body; attempts to locate the Run created by the request and offers Open Run Monitor; keeps session history for replay/refill |
| **API Console** | Explicit headers, method, path and body. Profile credentials are never attached automatically to custom requests. |
| **Diagnostics** | Console, Network, Execution and Problems. Polling is hidden by default. Previews omit sensitive fields and may be truncated. |

## Interaction Notes

- **Connection test** checks health, readiness and authenticated Task access. Degraded readiness allows reads only.
- **Auto-refresh** defaults to 2 seconds and pauses in hidden documents or while a modal is open.
- All mutating actions (publish, deprecate, delete, cancel, resume, plugin lifecycle) show explicit confirmation and feedback; errors appear as Toast plus a detail modal with error code, HTTP status, and `details`.
- Task deletion is hybrid: `draft` versions are deleted in DuraCron; `published`/`deprecated` versions are immutable in DuraCron and are only hidden in the debugger (`localStorage` key `duracron_debugger_hidden_v1:<instance URL>`), with a **Restore hidden** bar shown above the Task list whenever hidden records exist.
- Network previews omit authorization headers and query values. Redaction cannot identify arbitrary secrets embedded in free text.
- Related lists refresh after mutations; cancelling a Run from the queue updates cards as status changes.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| Test Connection reports a network error or CORS blocked | For the bundled console, open `http://localhost:8080/` with port `8080` published and keep the default instance URL (same-origin proxy, no CORS needed). For standalone `file://` mode, verify the engine URL and enable `ENGINE_CORS_ORIGINS` (`null` or `*`), then restart DuraCron. Allow Local Network Access if the browser prompts |
| 401 `UNAUTHORIZED` | Admin Token at the top does not match `ENGINE_ADMIN_TOKEN` or is empty; Webhook endpoints do not need a token |
| Webhook returns 409 `METHOD_DISABLED` | The plugin used by the bound task is not enabled/loaded. Enable it on the Plugins page; if seeded via an external script after the server started, restart DuraCron or use `ENGINE_SEED_EXAMPLES=true` in the container |
| Plugin upload returns 422 | Expand error details: ZIP validation (`PLUGIN_INVALID_ZIP`), manifest validation (`PLUGIN_MANIFEST_INVALID`), or load/dependency failure when enabling (`PLUGIN_LOAD_FAILED`) |
| A Run is missing from the queue | The queue shows only the four active statuses; finished runs are in Runs |
| Database page says the read-only viewer API is disabled | DuraCron was started without `ENGINE_DEBUG_DB_API=true` or was not restarted; follow the page instructions and click Retest |
| SQL query returns 400 `DEBUG_QUERY_REJECTED` | Only a single `SELECT` / `WITH` / `EXPLAIN` is allowed; no writes, PRAGMA, ATTACH, or multiple statements. Details explain the reason |
| Process stdout logs are not visible | The console uses APIs only; it shows Run execution events and API request logs. Process logs remain in DuraCron terminal / `docker logs` |

## Known Limitations

- Standalone `file://` mode relies on DuraCron CORS support; without CORS the browser cannot read responses (no `no-cors` fallback). The bundled container console on port `8080` avoids this with a same-origin proxy.
- The bundled console port `8080` has no authentication of its own and proxies the management API; publish it only for local debugging, never expose it publicly in production.
- Management APIs do not expose raw job rows or lease internals; the queue view shows active runs, current nodes, progress, and event logs. Enable `ENGINE_DEBUG_DB_API=true` to inspect `execution_jobs` in the Database page.
- Polling is timer-based (1 s minimum), not WebSocket/SSE.
- Some views paginate (methods, plugins, runs); tasks, routes, and schedules are fetched in full for simplicity in local debugging.
- No login or permission system; the token is only a connection parameter. Do not share browser profiles containing saved tokens.
- Database viewing is for local debugging only; keep the debug API disabled in production and always protect management APIs with `ENGINE_ADMIN_TOKEN`.

## File Structure

```
tools/debugger/
├── index.html                 # Page shell (open directly)
├── css/                       # Application and workbench styles
├── js/core.js                 # State, HTTP client, request log, modals/drawers, connection test
├── js/views-overview-runs.js  # Run inspection and polling
├── js/views-tasks.js          # Task list, JSON editor, run dialog
├── js/views-modules.js        # Methods, plugins, routes, schedules
├── js/views-tools.js          # Webhook debugging, API console
├── js/views-database.js       # Table viewer, opt-in business editor and read-only SQL
├── js/views-examples.js       # Bundled example plugin ZIP downloads and example Tasks
├── js/workspace.js            # Profiles, tabs, request policy and navigation
├── js/editor.js               # JSON editing and recovery
├── js/graph.js                # SVG graphs and comparisons
├── tests/                     # Fixture, DOM integration and HTTP smoke tests
├── js/app.js                  # Navigation, view routing, polling
└── README.md
```

No external CDNs, fonts, or build dependencies.


## Lifecycle diagnostics

Run details show wait targets and deadlines. Send Signal reloads the Run and offers only live signal names. Reuse a signal ID and the same payload for an idempotent retry. The server clock decides expiry.
Schedule events show retry timing or a disabled schedule requiring configuration repair. For a database row with execution_state_json, the row dialog displays both the original value and decoded state. Compressed previews require DecompressionStream support. Copies and exports retain the stored value.
## Document 20 workbench

Use Profiles → Add for a new target. The URL includes any deployment prefix. Disconnect before handing the machine to another operator. Production starts locked. Unlock by typing the exact profile name. The lock expires in ten minutes and resets on a connection change. It is a browser safeguard only. Configure authentication and access controls at the Engine and gateway.

- Use Ctrl/Cmd+K for navigation and exact targets such as `task:loop_items@1.0.0`, `method:core.log@1.0.0` and `run:<id>`. Use the plus menu for independent SQL, Webhook or API buffers. Ctrl/Cmd-click a table name to open it separately.
- Open a Task in the editor and use Graph to inspect branches. Ctrl/Cmd+S saves a draft. Recovery is opt-in per profile. Raw local drafts may contain secrets. Compare uses the saved definition. A preflight comparison before PUT cannot guarantee atomicity.
- Open a Run to inspect Graph, Attempts and Events. Select a graph node to inspect its execution scopes and attempts. Missing execution records do not establish that a branch was skipped. Compare Run accepts another Run ID from the same Task.
- In Method details, Test via node asks for a Task ID and version, then offers matching nodes. Side effects require explicit confirmation. The Network panel can prepare a new API request without sending it. Review omitted credentials, redacted fields, paths and idempotency settings before sending.
- In Database, sort and filter the current page. Double-click a writable business cell or press F2. Escape cancels. Use Enter for a single line or Ctrl/Cmd+Enter for multiline edits. Blur does not commit. Reload and compare after a conflict. Duplicate opens an unsent insert form.

### Verification record

Run from tools/debugger with a development checkout. The static application has no runtime package installation.

| Check | Procedure | Recorded result |
| --- | --- | --- |
| A, B, C · simulated DOM | Run `node tests/workbench.cjs` with linkedom 0.18.12 available to Node. Uses index.html, local scripts and a fake transport. | 48 checks passed on Node 22.22.2. Includes all 21 navigation entries (including the Examples view and Task Builder), isolation, delayed reads, writes, recovery, graph examples, partial pagination, row identity and conflicts. |
| Task Builder · Chrome | Headless Chrome opens index.html with a mocked methods list, loads every template, builds If/Case/Loop/Parallel/Subflow blocks and tests nested slot editing, collapsible blocks (per-block toggle, summary, Collapse/Expand all, state across re-renders), the `$ref` picker (grouping, filter, value/chips/definition updates), visual JSON + `$ref` tree editing (condition operator/operand edits, property add/rename/remove, response body, subflow mappings, raw JSON fallback), output mapping chips, local checks, graph view, Validate Draft, Save Draft and Open in JSON editor. All eight generated template definitions also pass the engine `validate_task_draft` and `validate_graph` with zero errors. | Passed (2026-12-25). |
| Isolated fixture | Open tests/fixture.html directly. The page replaces storage and transport within its own document. | 11 checks passed in a simulated DOM. Native browser execution unverified. |
| B, C · Engine HTTP contracts | Run `../../.venv/bin/python -B tests/engine_smoke.py` with project development dependencies. Uses FastAPI TestClient, an isolated temporary directory and a synthetic token. | Passed Task create/update/publish, Run and event reads, business edits, 409 rejection and engine read-only flag. No deployed service contacted. |
| Desktop release checks | Chrome and Edge, file and static hosting, both themes, 960×640 and 1440×900. Check focus return, resizing, keyboard navigation, recovery across reload, artifact downloads, token-free and authenticated servers, prefix routing and production lock without sending writes. | Unverified. Native headless launch was unavailable, and the embedded browser rejected local file navigation. |

The automated checks cover parts of the acceptance scenarios. They are not full desktop release sign-off. No real production endpoint was used.

