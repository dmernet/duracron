# Tools, Console, Debugger, MCP and Plugin Kit

`tools/` contains dependency-free browser apps, an MCP server, agent skills and
local plugin tooling for a DuraCron instance (Python 3.10+ standard library and
static HTML/JS/CSS). The whole directory is bundled into the Docker image and
started by the container entrypoint on port **8080**.

## Run the tools server

Inside the Docker image the tools server starts alongside the engine on `8080`
and proxies to `http://127.0.0.1:8000` (set `ENGINE_ENABLE_TOOLS=false` to skip
it). To run it directly from a checkout:

```sh
python3 tools/scripts/tools_server.py --host 127.0.0.1 --port 8080 --backend http://127.0.0.1:8000
```

| Path | Content |
|---|---|
| `/` | Landing page with links and a short overview |
| `/console/` | Console — all tools are native pages (tasks, runs, triggers, resources, MCP, request tester, database, guides) |
| `/debugger/` | Classic debugger workbench (visual Task Builder, live queue, node reference) |
| `/plugin-builder/` | Plugin Builder — standalone browser-side plugin authoring: methods, expression functions, bundle resources and ZIP download/upload |
| `/skills/` | Agent skills page — browse bundled skills, preview `SKILL.md`, download ZIPs, install snippets |
| `GET /skills/index.json` | Skill index (names, descriptions, files, download URLs) for programmatic discovery |
| `/documents/` | Standalone Documents page rendering the repository `docs/` directory; it is linked as a card on the landing page. `GET /documents/index.json` lists Markdown files, `GET /documents/<file>` serves the source text and referenced images |
| `/mcp/` | MCP setup page: connection snippets, tool catalog, permission profiles, live connection test |
| `POST /mcp` | MCP Streamable HTTP endpoint (JSON-RPC 2.0) |
| `GET /mcp/info` | MCP server metadata (tools, profiles, protocol versions) |

Every other request (management API, `/api/v1`, `/docs`, `/webhooks`) is proxied
to the engine. Keep the proxy private: it forwards management requests and port
`8080` has no authentication of its own.

```sh
# from the repository root
docker build -t duracron .
docker run -d --name duracron -p 8000:8000 -p 8080:8080 -p 8090:8090 \
  -v "$PWD":/app -v duracron_data:/app/data -v duracron_plugins:/app/plugins \
  duracron
```

The container also starts a standalone MCP Streamable HTTP server on port `8090`
(`POST /mcp`, metadata at `GET /`); disable it with `ENGINE_ENABLE_MCP_HTTP=false`.
Enable the Database page (SQLite inspection, read-only by default) with
`ENGINE_DEBUG_DB_API=true`; add `ENGINE_DEBUG_DB_WRITE=true` only on a trusted
development instance to edit `business.db` tables. Custom ports: set
`ENGINE_DEBUGGER_PORT` (default `8080`) / `ENGINE_MCP_PORT` (default `8090`) and publish the matching ports.

## Plugin Builder

Open `/plugin-builder/` and set the plugin ID before adding definitions. The builder
keeps one or more methods. The optional Definitions step adds tasks, webhooks,
schedules and pure Python functions. New tasks copy the selected method ID and
version and use example inputs. Edit the task JSON to map actual inputs. Recheck
references after renaming a method or task. Use the task selector to relink a trigger.

Functions use manifest version 2. Webhooks map to route resources. The Data menu
also supports table schemas, seed rows, sample rows and migrations. Review the
generated files before downloading. Uploading does not apply resources. Preview
the bundle in Console before import. Publish draft tasks and enable triggers
separately. Review data changes using the engine's business resource plan.

## Console (`tools/console/`)

`console/` is the flat, quiet UI for DuraCron. It is a standalone static,
login-free, build-free browser app: `index.html` loads `css/console.css` and
`js/console-*.js` directly, with no build step, no external assets and no
dependency on the debugger. It embeds nothing and links to no debugger pages.

Console pages have direct URLs such as `/console/tasks`, `/console/runs?status=failed`,
`/console/tester` and `/console/database`. The tools server serves the Console
entry point on refresh. Older hash bookmarks are converted in the browser.
The unprefixed paths `/tasks` and `/runs` remain engine API endpoints.

Destinations:

- Workspace opens Overview.
- Workflows includes Tasks, Routes, Schedules and Subscriptions. Select New task or Edit to open the JSON editor. Use Validate, Save draft and Publish directly from the editor.
- Operations includes Runs with Advanced search, Queue, Events, Metrics and Audit.
- Resources includes Methods, Functions, Plugins, Bundles, Secrets and Artifacts.
- Development includes Tests, Request tester (merged HTTP tester for the management API and webhook endpoints, Postman style) and Database (browse, schema, read-only SQL and the business.db editor in write mode).
- Task-construction and expression documentation lives under [Documents](http://127.0.0.1:8080/documents/) (Nodes, Expressions and functions); bundled downloads moved to [Examples](http://127.0.0.1:8080/examples/).

Inline help lives behind small `?` markers. Connection settings are in the
bottom-left chip; light/dark theme is toggled beside it. Long pages show a
floating back-to-top button once scrolled past 320px.

Usage:

- Served mode: open `http://localhost:8080/console/`; the default instance URL is the page origin, so no CORS setup is needed.
- Standalone mode: open `console/index.html` from `file://` and point it at `http://localhost:8000`; requires `ENGINE_CORS_ORIGINS='null'` or `*` on the engine.

Local preferences (base URL, remember-token flag, theme) are stored in
`localStorage` under `duracron_console_v1`.

Keyboard navigation and dates: select **Find a page** or press **Cmd+K** on
macOS or **Ctrl+K** on Windows and Linux. Search by page name, group, or
description, use the arrow keys to move, Enter to open, Escape to dismiss.
Native Runs and Tasks timestamps use English month names and regional date and
clock formats based on the browser language; full timestamps include the local
UTC offset. Schedule definitions are unchanged.

## Debugger (`tools/debugger/`)

`debugger/` is a static, login-free, build-free browser debugging tool for
connecting to a DuraCron instance to test APIs, watch the execution queue and
logs, download bundled example plugins/Tasks, and operate each module. In served
mode no CORS configuration is needed: open `http://localhost:8080/debugger/`,
click Test Connection, and the page uses its own origin as the API base URL. The
same files can also be opened from `file://` (standalone mode), which calls the
engine API cross-origin and requires `ENGINE_CORS_ORIGINS` (`null` for
`file://` only, `*` for any page — local debugging only). All data comes from
the public management API and webhook endpoints via browser `fetch`. Local
preferences include connection profiles, clean tab descriptors and layout;
plaintext token and Task recovery storage require separate consent.

### Modules

- **Overview**: connection guidance and CORS troubleshooting; health, version, latency, `/readyz` items; task / run / method / plugin / route / schedule stats; active queue snapshot; recent runs; quick actions.
- **Execution Queue**: live `pending`, `running`, `waiting`, `cancelling` queues; auto-refresh (off / 1s / 2s / 5s), cancel, global queue pause / resume.
- **Runs**: filters and pagination; cancel, resume (`interrupted`, with `confirm_side_effect`), rerun, send signal, batch cancel; Run drawer with summary, execution graph, attempts, events, input/output, frozen dependencies, JSON and Run comparison.
- **Tasks**: versions and JSON editor; Task Builder (nested blocks compiling to nodes and edges, `$ref` picker, dc1 expressions, Node help); node test and loop test; view/export/deprecate/delete. Published and deprecated versions are immutable: deleting them only hides them in this browser (`localStorage` key `duracron_debugger_hidden_v1:<instance URL>`) with a **Restore hidden** bar.
- **Nodes / Functions**: offline documentation for node types, built-in methods and all 86 built-in dc1 functions with TOC, search, anchors and **Try it** (`POST /api/v1/functions/preview`); instance methods and plugin functions load from `/api/v1/methods` and `/api/v1/functions`.
- **Resources**: Methods, Functions, Plugins (ZIP upload, enable/disable/uninstall/delete), Bundles, Secrets, Artifacts, Examples (bundled task definitions and plugin ZIPs).
- **Triggers**: Routes (webhook binding, simulate, test), Schedules (cron preview, run now, events, pause/resume), Event Subscriptions and deliveries.
- **Tests**: discover automated tests, run asynchronously, view run history.
- **Database**: browse `engine.db` and `business.db`, schema, read-only SQL (`SELECT` / `WITH` / `EXPLAIN`, at most 500 rows) and, with `ENGINE_DEBUG_DB_WRITE=true`, a visual CRUD editor for `business.db`.
- **Webhook tester / API tester**: webhook debugging with route presets, custom headers, `Idempotency-Key`, raw body and Run lookup; API tester for arbitrary management requests.

### Database viewer and business editor

The Database page uses the optional debug endpoints and is **read-only by
default**. Enable it at engine startup with `ENGINE_DEBUG_DB_API=true`; the
endpoints stay protected by `Authorization: Bearer <ENGINE_ADMIN_TOKEN>` (when
disabled they return 403 `DEBUG_DB_API_DISABLED` and the page shows setup
instructions). Table browsing matches identifiers against `sqlite_master` and
quotes them; pagination is at most 200 rows. Arbitrary SQL uses a SQLite
`mode=ro` URI, `PRAGMA query_only=ON` and a `set_authorizer` allowlist (SELECT /
READ / FUNCTION / RECURSIVE only); only one `SELECT` / `WITH` / `EXPLAIN`
statement is accepted, up to 500 rows, and writes, PRAGMA, ATTACH or multiple
statements are rejected with 400 `DEBUG_QUERY_REJECTED`.

With both `ENGINE_DEBUG_DB_API=true` and `ENGINE_DEBUG_DB_WRITE=true` on a
trusted development instance, `business.db` gets full visual CRUD: table
create/rename/drop, column add/edit/drop, row insert/edit/copy/delete and inline
cell editing. Schema changes send `schema_revision` and row changes the per-row
`revision`; conflicts refresh the page. Changing a column type or constraint
rebuilds the table in one transaction. Tables with foreign keys, generated
columns, `WITHOUT ROWID` / `STRICT` or CHECK / UNIQUE / COLLATE constraints
are rejected with the reason. The SQL console and `engine.db` stay read-only.
Only ordinary SQLite tables with an accessible rowid support editing; views,
generated fields, binary fields and primary keys remain read-only. Disable
writes after debugging.

### Interaction notes

- Connection test checks health, readiness and authenticated Task access; degraded readiness allows reads only.
- Auto-refresh defaults to 2 seconds and pauses in hidden documents or while a modal is open.
- Mutating actions show explicit confirmation and feedback; errors appear as a Toast plus a detail modal with code, HTTP status and `details`.
- Network previews omit authorization headers and query values; redaction cannot identify arbitrary secrets embedded in free text.
- Node help, Nodes and Functions share the offline docs (`js/node-docs.js`, `js/function-docs.js`) plus live method/function lists.
- Test node saves the builder definition as draft first, creates no Run and writes a `TASK_NODE_TEST` audit record. Test loop simulates `for_each` loops with method-only bodies from captured outputs and sample input; it does not simulate `while`, break/continue, loop `state` or nested control blocks.

### Lifecycle diagnostics and workbench

Run details show wait targets and deadlines. Send Signal reloads the Run and
offers only live signal names; reuse a signal ID and the same payload for an
idempotent retry (the server clock decides expiry). Schedule events show retry
timing or a disabled schedule requiring configuration repair. Database rows with
`execution_state_json` display both the original and decoded value; compressed
previews require `DecompressionStream`.

Use Profiles → Add for a new target (the URL includes any deployment prefix).
Disconnect before handing the machine to another operator. Production starts
locked; unlock by typing the exact profile name; the lock expires in ten minutes
and resets on connection change (a browser safeguard only). Use Ctrl/Cmd+K for
navigation and exact targets such as `task:loop_items@1.0.0`,
`method:core.log@1.0.0` and `run:<id>`; the plus menu opens independent SQL,
Webhook or API buffers. Ctrl/Cmd-click a table name to open it separately.
Ctrl/Cmd+S saves a draft; recovery is opt-in per profile; raw local drafts may
contain secrets. In Database, double-click a writable business cell or press F2,
Escape cancels, Enter commits single-line (Ctrl/Cmd+Enter multiline), blur does
not commit.

### Troubleshooting

| Symptom | Fix |
| --- | --- |
| Test Connection reports a network error or CORS blocked | Open `http://localhost:8080/` with port `8080` published and keep the default same-origin instance URL. For standalone `file://` mode, verify the engine URL and set `ENGINE_CORS_ORIGINS` (`null` or `*`), then restart DuraCron |
| 401 `UNAUTHORIZED` | Admin Token does not match `ENGINE_ADMIN_TOKEN` or is empty; webhook endpoints do not need a token |
| Webhook returns 409 `METHOD_DISABLED` | The plugin used by the bound task is not enabled; enable it on the Plugins page |
| Plugin upload returns 422 | Expand details: `PLUGIN_INVALID_ZIP`, `PLUGIN_MANIFEST_INVALID`, or `PLUGIN_LOAD_FAILED` when enabling |
| A Run is missing from the queue | The queue shows only active statuses; finished runs are in Runs |
| Database page says the read-only viewer API is disabled | Start DuraCron with `ENGINE_DEBUG_DB_API=true` and restart; then Retest |
| SQL query returns 400 `DEBUG_QUERY_REJECTED` | Only a single `SELECT` / `WITH` / `EXPLAIN` without writes, PRAGMA, ATTACH or multiple statements is allowed |
| Process stdout logs are not visible | Console uses APIs only; process logs remain in the engine terminal / `docker logs` |

### Known limitations

- Standalone `file://` mode relies on CORS; the bundled `8080` server avoids this through its same-origin proxy.
- Port `8080` has no authentication of its own. Publish it only for local debugging, never expose it publicly in production.
- Management APIs do not expose raw job rows or lease internals; enable `ENGINE_DEBUG_DB_API=true` and inspect `execution_jobs` in Database.
- Polling is timer-based (1 s minimum), not WebSocket/SSE.
- Some views paginate (methods, plugins, runs); tasks, routes, schedules are fetched in full.
- No login or permission system; the token is only a connection parameter. Do not share browser profiles containing saved tokens.
- Database viewing is for local debugging only; keep the debug API disabled in production and protect management APIs with `ENGINE_ADMIN_TOKEN`.

## MCP server (`tools/mcp/`)

`server.py` is a standalone MCP server (18 tools) over the DuraCron management
API. Standard library only, independent of the browser apps. Streamable HTTP is
already served by the tools server (`POST /mcp`); stdio runs as a local process:

```sh
python3 tools/mcp/server.py --transport stdio --base-url http://127.0.0.1:8000 --profile operator
python3 tools/mcp/server.py --transport http --host 127.0.0.1 --port 8090   # standalone HTTP
```

### Connect

Streamable HTTP (via the tools server on `:8080`):

```json
{
  "mcpServers": {
    "duracron": {
      "type": "http",
      "url": "http://localhost:8080/mcp",
      "headers": { "Authorization": "Bearer <ENGINE_ADMIN_TOKEN>" }
    }
  }
}
```

`POST /mcp` speaks JSON-RPC 2.0 (protocol versions `2025-06-18`, `2025-03-26`,
`2024-11-05`); `GET /mcp/info` returns metadata; `/mcp/` is the setup page. The
tools server forwards the caller's bearer token to the engine; if started with
`ENGINE_ADMIN_TOKEN` / `DURACRON_ADMIN_TOKEN`, that server-side token is used
instead. `DURACRON_MCP_PROFILE` sets the permission profile.

In Docker the standalone MCP server also listens directly on `:8090`
(`POST http://localhost:8090/mcp`, metadata at `GET http://localhost:8090/`),
so MCP clients can connect without going through the tools server on `8080`.

stdio (local client launches the process):

```json
{
  "mcpServers": {
    "duracron": {
      "command": "python3",
      "args": ["/path/to/duracron/tools/mcp/server.py", "--transport", "stdio"],
      "env": {
        "DURACRON_API_URL": "http://127.0.0.1:8000",
        "DURACRON_ADMIN_TOKEN": "<ENGINE_ADMIN_TOKEN>",
        "DURACRON_MCP_PROFILE": "operator"
      }
    }
  }
}
```

CLI flags override environment variables: `--base-url` (`DURACRON_API_URL`),
`--token` (`DURACRON_ADMIN_TOKEN` / `ENGINE_ADMIN_TOKEN`), `--profile`
(`DURACRON_MCP_PROFILE`). `--info` prints the tool/profile catalog as JSON;
`--version` prints the version.

### Tools (18)

| Group | Tools | Scopes |
|---|---|---|
| Discovery | `get_capabilities`, `list_methods`, `get_method`, `list_functions` | read |
| Tasks | `list_tasks`, `get_task`, `validate_task` (read); `create_task`, `update_task` (author); `publish_task`, `run_task` (operate) | read / author / operate |
| Triggers | `list_routes`, `list_schedules` (read); `create_route`, `create_schedule` (author; `enabled:true` needs operate) | read / author / operate |
| Diagnostics | `list_runs`, `get_run`, `get_run_nodes` | read |

Installed plugin methods are data returned by the discovery tools, not separate
MCP tools, so the tool list does not change per installation.

### Permission profiles

| Profile | Scopes | Can do |
|---|---|---|
| `read_only` | read | Discover capabilities, inspect tasks/runs/triggers; cannot create, publish or run |
| `workflow_author` | read, author | Create/edit drafts, validate, prepare disabled triggers |
| `operator` (default) | read, author, operate | Also publish, run and create enabled triggers |
| `plugin_developer` | read, author | Reserved for future plugin tools; currently drafting only |
| `administrator` | read, author, operate | Full access to all tools |

`tools/list` only returns tools allowed by the active profile. A disallowed call
returns `isError` with `PERMISSION_DENIED`. Restrictions are MCP policy only: a
caller holding the admin token can still call the HTTP API directly.

### Results and errors

Successful calls return:

```json
{
  "content": [{"type": "text", "text": "{\"ok\": true, \"tool\": \"…\", \"data\": …}"}],
  "structuredContent": {"ok": true, "tool": "…", "data": …},
  "isError": false
}
```

Failures set `isError: true` with a normalized error object (no raw tracebacks):

```json
{"ok": false, "error": {"code": "VALIDATION_FAILED", "message": "…", "details": [...], "http_status": 422, "hint": "…"}}
```

- Engine errors pass through code/message/details with an added hint by status.
- Connection failures become `ENGINE_UNREACHABLE`; bad arguments `INVALID_INPUT`.
- Responses are scrubbed for token/secret-like keys before reaching the client.
- Text exceeding 120,000 characters is truncated with a `truncated: true` note.

### Safety

- Triggers are created disabled by default; enabling requires `enabled:true` and the `operate` scope.
- Publish/run are gated behind `operator`; obtain explicit approval first.
- No unrestricted HTTP proxy tool and no direct database writes.
- Secrets remain write-only; sensitive keys are scrubbed from results.
- Plugin management tools are out of scope; upload/enable stays with a reviewed package (plugin-kit or Console).

## Agent skills (`tools/skills/`)

| Skill | Purpose |
|---|---|
| [tools/skills/duracron/SKILL.md](../tools/skills/duracron/SKILL.md) | Workflow authoring and operations through the REST API: discovery, task definitions, validation, publish/trigger sequencing, run diagnosis. Includes `scripts/dc_api.py`, API reference and node/expression patterns. |
| [tools/skills/duracron-plugin/SKILL.md](../tools/skills/duracron-plugin/SKILL.md) | Python plugin authoring: manifest rules, method context API, function exports (manifest revision 2), packaging, upload/enable/review flow. |

Both skills share `tools/plugin-kit/` and the example packages under
`tools/examples/`.

## Plugin kit (`tools/plugin-kit/`)

Local tooling for authoring Python plugins without opening the browser. Standard
library only.

```sh
K="python3 tools/plugin-kit/plugin_kit.py"
$K init my_plugin --plugin-id my_plugin --name "My Plugin" --template basic
$K add-method my_plugin --method-id my_plugin.lookup --name "Lookup"
$K validate my_plugin          # manifest rules, entrypoints, syntax, package hygiene
$K test my_plugin              # import + call execute() with a fake MethodContext
$K build my_plugin             # -> my_plugin-1.0.0.zip (manifest.json at archive root)
$K upload my_plugin-1.0.0.zip --url http://localhost:8000 --token "$ENGINE_ADMIN_TOKEN"
```

| Command | Purpose |
|---|---|
| `init` | Create a plugin from a template: `basic`, `multi`, `rest`, `function` |
| `add-method` | Add `methods/<module>.py` and a manifest entry (schema skeletons included) |
| `validate` | Check a directory or ZIP: manifest rules, version compatibility, entrypoints, Python syntax, forbidden credential files, cache files |
| `test` | Load the package locally, call each method's `execute(context, inputs)` with a simulated `MethodContext` and check against `output_schema` |
| `build` | Validate and produce a ZIP; excludes caches, VCS metadata and credential files |
| `upload` | POST the ZIP to `/api/v1/plugins/upload` (form field `file`); the version is **stored, not enabled** |

| Template | Shows |
|---|---|
| `basic` | One read-only method (`methods.query:execute`) |
| `multi` | Two methods sharing a helper: read-only plus a side-effecting one using `context.idempotency_key` |
| `rest` | A reusable HTTP(S) connector using only the standard library |
| `function` | Manifest revision 2 expression-function export (`functions.text:slugify`) |

`validate` and `test` catch manifest mistakes, syntax errors, import problems
and common contract violations locally; they cannot prove the engine will
register or run the plugin (only a disposable engine can verify dependency
availability, registration and execution). `test` stubs `app.methods.base` and
provides a fake context — secrets and artifact storage are unavailable.

Safety: uploading stores the package for review; enabling imports Python with
engine privileges. `upload --enable` requires `--yes` and is intended for
disposable test instances only. Do not ship `.env`, keys or credentials;
`validate` and `build` reject or exclude them. Keep secrets in engine Secrets
and read them with `context.get_secret(name)`.

## Examples (`tools/examples/`)

Edit sources under `tools/examples/` and run `python3 tools/scripts/build_examples.py`
to rebuild the catalog, task files, download page and plugin ZIPs in
`tools/console/assets/examples/`. Ship the generated files with Console. No
Examples API is required.

## Development

```sh
python3 -m pytest tools/tests
node --test tools/console/tests/test_studio.mjs tools/debugger/tests/studio.mjs tools/plugin-builder/tests/test_plugin_builder.mjs
```

The proxy integration test needs local loopback sockets. Browser tests require a
separate browser debugging session. The optional legacy seed script and debugger
Engine smoke test require an Engine checkout and its Python dependencies; they
look for a sibling `duracron` directory or use `DURACRON_ROOT`. The seed script
modifies the configured databases — run it only against a stopped development
instance with explicit data and plugin paths. Neither script runs at startup.
