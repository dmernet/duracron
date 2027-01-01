# DuraCron API Reference

## Service discovery

| Endpoint | Purpose |
| --- | --- |
| `GET /` and `GET /api/v1` | Public identity, version and links |
| `GET /api/v1/meta` | Instance features, resource URLs, node types and triggers |
| `GET /openapi.json` | OpenAPI 3.1 operations, request examples and reusable schemas |
| `GET /docs` and `GET /redoc` | Interactive documentation and reference |

Use `/api/v1` for management requests. Unprefixed management aliases remain callable for compatibility and are omitted from OpenAPI. The legacy run events alias uses page numbers, while v1 uses a cursor. Optional database operations and metrics appear according to instance settings. Use the live method and function catalogs to discover installed providers.

For a first workflow, send the TaskDefinition example to `POST /api/v1/tasks/validate?mode=publish`. Create a draft, publish the returned task ID and version, then submit a run. The route and schedule examples start disabled. Set `enabled` explicitly when creating triggers because the server default is true.

JSON management responses use the envelope below. Binary downloads, event streams, metrics and webhook responses have their own media types.

## 1. Conventions

### 1.1 Response Envelope

Success:

```json
{"success": true, "data": "<object|array|null>", "error": null}
```

Failure:

```json
{"success": false, "data": null, "error": {"code": "ERROR_CODE", "message": "human readable", "details": []}}
```

- Business/validation errors use the HTTP status listed in the error code tables. Malformed JSON request bodies on management APIs return 400 `INVALID_REQUEST`. JSON/structure validation errors on `/api/v1/tasks*` return 422 `TASK_VALIDATION_ERROR` with field-level `details` (`node_id`, `field`, `code`, `message`).
- Unknown routes return 404 `NOT_FOUND`; disallowed methods return 405 `METHOD_NOT_ALLOWED`; uncaught exceptions return 500 `INTERNAL_ERROR`.

### 1.2 Authentication

- `/api/v1/tasks*`, `/api/v1/runs*`, `/api/v1/methods*`, `/api/v1/plugins*`, `/api/v1/routes*`, `/api/v1/schedules*`, and `/debug/db*` are management APIs. When `ENGINE_ADMIN_TOKEN` is configured, they require `Authorization: Bearer <token>`; otherwise they return 401 `UNAUTHORIZED`. Without a configured token, requests are allowed and a warning is logged at startup.
- Health probes and service identity are public. Webhooks use the authentication policy of the matched route.
- CORS is disabled by default. Setting `ENGINE_CORS_ORIGINS` (comma-separated origins or `*`, e.g. `null,http://localhost:5173`) enables CORS for the API: all methods and request headers are allowed, credentials are not allowed (`allow_credentials=false`), and preflight requests return 200. Static pages opened from `file://` use the `null` origin and need `null` or `*` in the allowlist.
- The database debug API `/debug/db/*` is disabled by default. Setting `ENGINE_DEBUG_DB_API=true` enables it; it remains protected by the admin token (see §2.8).

### 1.3 Pagination

List endpoints accept `page` (default 1, minimum 1) and `page_size` (default 20, range 1–500). Out-of-range or non-integer values return 400 `INVALID_REQUEST`. Response shape:

```json
{"total": 12, "page": 1, "page_size": 20, "items": []}
```

### 1.4 Idempotency Keys

- API trigger `POST /api/v1/tasks/{task_id}/versions/{version}/run` accepts an `Idempotency-Key` header (at most 255 characters, scope `api`). The same key with the same fingerprint (`task_id + version + input`) returns 200 with `{"run": <existing run>, "duplicate": true, "idempotency": {"scope","key","run_id"}}`; the same key with a different fingerprint returns 409 `IDEMPOTENCY_CONFLICT`; the first call without a key returns 201.
- Webhook trigger (scope `webhook`): the same key and request fingerprint (`route_id + method + path + route_path + query + body`) replays the committed HTTP response (if a response was committed); a different fingerprint returns 409 `IDEMPOTENCY_CONFLICT`.
- Schedule trigger (scope `schedule`): the key is fixed to `<schedule_id>:<int(fire_ts)>`; replaying a tick does not create duplicate runs.

## 2. Endpoint Reference

### 2.1 Health

| Method | Path | Description |
| --- | --- | --- |
| GET | `/healthz` | Process liveness: `{"status":"ok","service":"duracron"}` |
| GET | `/readyz` | Readiness checks (database, plugin directory, worker pool, started); also returns `maintenance` per-task state (`running`, `failures`, `last_success_at`, `last_failure_at`, `last_duration_ms`, `last_error_type`) plus `oldest_due_age_seconds` and `active_claims` without payloads; when not ready returns 503 `UNAVAILABLE` with per-check details |

### 2.2 Tasks

| Method | Path | Description |
| --- | --- | --- |
| POST | `/api/v1/tasks` | Create a Task version (initial status `draft`); duplicate version returns 409 `TASK_VERSION_EXISTS` |
| GET | `/api/v1/tasks` | Paginated Task list aggregated by `task_id` with version summaries |
| POST | `/api/v1/tasks/validate` | Validate a definition without persisting it. `mode` is `draft` (default) or `publish`, supplied as query `?mode=` or body field. The body is the Task definition or wrapped in `{"definition": {...}}` / `{"task": {...}}` (optionally with `mode`). Success returns `{"valid": true, "mode": "<mode>", "errors": []}`; failure returns 422 `TASK_VALIDATION_ERROR` with itemized `details`; an invalid mode also returns 422 `TASK_VALIDATION_ERROR` (`details[].code="INVALID_MODE"`) |
| POST | `/api/v1/tasks/import` | Import a Task definition from JSON (same semantics as creation, returns 201) |
| GET | `/api/v1/tasks/{task_id}` | Task details and version summaries |
| GET | `/api/v1/tasks/{task_id}/versions/{version}` | Full version definition, status, and `definition_hash` |
| PUT | `/api/v1/tasks/{task_id}/versions/{version}` | Update a `draft` version only; published/deprecated versions return 409 `TASK_VERSION_IMMUTABLE` |
| DELETE | `/api/v1/tasks/{task_id}/versions/{version}` | Delete a `draft` version only; returns `{"task_id","version","deleted":true}` |
| POST | `/api/v1/tasks/{task_id}/versions/{version}/publish` | Publish the version after full publish validation (`draft -> published`) |
| POST | `/api/v1/tasks/{task_id}/versions/{version}/deprecate` | Deprecate a published version (`published -> deprecated`, idempotent) |
| GET | `/api/v1/tasks/{task_id}/versions/{version}/export` | Export a portable JSON definition |
| POST | `/api/v1/tasks/{task_id}/versions/{version}/run` | Trigger a Run. Body is `{"input": {...}}` (a bare object is also treated as input; empty is allowed). Returns 201 `{"run": <run>, "duplicate": false}` or 200 on an idempotent replay |

### 2.3 Runs

| Method | Path | Description |
| --- | --- | --- |
| GET | `/api/v1/runs` | Filters: `status`, `task_id`, `task_version`, `parent_run_id`, `trigger_source`, `run_id`; paginated |
| GET | `/api/v1/runs/{run_id}` | Run details including `input`, `output`, `error`, `dependency_snapshot`, `response_*` |
| GET | `/api/v1/runs/{run_id}/nodes` | Node execution records (only records actually created; untaken branches and empty loop bodies create none); paginated |
| GET | `/api/v1/runs/{run_id}/events` | Run events ordered by ID with after_id and limit |
| POST | `/api/v1/runs/{run_id}/cancel` | Cooperative cancellation (see architecture §5.5); terminal runs return 409 `RUN_ALREADY_TERMINAL` |
| POST | `/api/v1/runs/{run_id}/resume` | Resume an `interrupted` Run; body `{"confirm_side_effect": true}` (or `allow_side_effect_retry`) confirms `SIDE_EFFECT_UNCONFIRMED`; non-interrupted runs or unconfirmed side effects return 409 `RUN_NOT_RESUMABLE` |

Run fields: `run_id`, `task_id`, `task_version`, `definition_hash`, `trigger_source` (`api|webhook|schedule|subflow`), `trigger_ref`, `status`, `parent_run_id`, `subflow_depth`, `input`, `output`, `error`, `dependency_snapshot`, `response_committed`, `response_source` (`response_node|default_success|default_error|default_timeout`), `response_status_code`, `response_headers`, `response_body`, `response_committed_at`, `idempotency_scope`, `idempotency_key`, `cancel_requested`, `run_timeout_at`, timestamps, and `version`.

Run statuses: `pending`, `running`, `waiting`, `cancelling`, `success`, `failed`, `cancelled`, `interrupted`.
Node execution statuses: `pending`, `running`, `success`, `failed`, `timeout`, `cancelled`, `interrupted`, `skipped`.

### 2.4 Methods

| Method | Path | Description |
| --- | --- | --- |
| GET | `/api/v1/methods` | Filters: `method_id`, `plugin_id`, `provider_type` (`builtin|plugin`), `status` (`available|disabled`), `version`; paginated |
| GET | `/api/v1/methods/{method_id}` | All versions of the method (404 `METHOD_NOT_FOUND` if absent) |
| GET | `/api/v1/methods/{method_id}/versions` | Same version list |
| GET | `/api/v1/methods/{method_id}/versions/{version}` | Method version metadata (schemas, timeout, retry policy, idempotency, side effects, provider info, status) |

Method metadata fields: `method_id`, `version`, `name`, `description`, `input_schema`, `output_schema`, `timeout`, `retry_policy`, `idempotency` (`none|client_key|execution_id`), `side_effect`, `provider_type`, `provider_id`, `provider_version`, `status`, `created_at`, `updated_at`.

### 2.5 Plugins

| Method | Path | Description |
| --- | --- | --- |
| POST | `/api/v1/plugins/upload` | `multipart/form-data` with field `file` containing the plugin ZIP; 201 returns version details with status `uploaded` |
| GET | `/api/v1/plugins` | Filters `status`, `plugin_id`; paginated plugin version summaries |
| GET | `/api/v1/plugins/{plugin_id}` | Plugin and all version summaries (404 `PLUGIN_NOT_FOUND` if absent) |
| GET | `/api/v1/plugins/{plugin_id}/versions/{version}` | Version details (including `install_path`, `cold_path`, `last_error`, methods, and `registry_status`) |
| POST | `/api/v1/plugins/{plugin_id}/versions/{version}/enable` | Enable: load code and register methods as `available`; an `uninstalled` version is restored from `cold_path` first; load failure returns 422 `PLUGIN_LOAD_FAILED` and marks the version `failed` |
| POST | `/api/v1/plugins/{plugin_id}/versions/{version}/disable` | Disable (only `enabled` versions can be disabled; otherwise 409 `INVALID_STATE`) |
| POST | `/api/v1/plugins/{plugin_id}/versions/{version}/uninstall` | Uninstall: move files to cold backup and disable methods; referenced by active/resumable runs returns 409 `PLUGIN_DEPENDENCY_ACTIVE_RUN` |
| DELETE | `/api/v1/plugins/{plugin_id}/versions/{version}` | Delete version: clean database records and install/cold files; active run reference returns 409 `PLUGIN_DEPENDENCY_ACTIVE_RUN`; published/deprecated Task reference returns 409 `PLUGIN_DEPENDENCY_TASK_REF` |

Shorthand endpoints require `version` via query `?version=1.0.0` or JSON body `{"version":"1.0.0"}`; missing version returns 400 `VERSION_REQUIRED`:

| Method | Path |
| --- | --- |
| POST | `/api/v1/plugins/{plugin_id}/enable` |
| POST | `/api/v1/plugins/{plugin_id}/disable` |
| POST | `/api/v1/plugins/{plugin_id}/uninstall` |
| DELETE | `/api/v1/plugins/{plugin_id}` |

Plugin version statuses: `uploaded`, `enabled`, `disabled`, `failed`, `uninstalled`.

### 2.6 Routes and Webhooks

| Method | Path | Description |
| --- | --- | --- |
| POST | `/api/v1/routes` | Create a Route: `name`, `path`, `http_method` (`GET/POST/PUT/PATCH/DELETE/HEAD/OPTIONS`), `task_id`, `task_version`, `enabled` (default true), `config.input_mapping`. `path` is normalized (leading/trailing `/` trimmed; `..`, empty segments, query/fragment, backslashes, invalid characters rejected). `(path, http_method)` conflicts return 409 `ROUTE_CONFLICT`; the Task must be published and allow `webhook` triggers |
| GET | `/api/v1/routes` | Filters `task_id`, `enabled`; paginated |
| GET | `/api/v1/routes/{route_id}` | Route details (including `webhook_path: "/webhooks/<path>"`) |
| PUT | `/api/v1/routes/{route_id}` | Update (partial field merge and validation; task binding changes are revalidated; conflicts return 409) |
| POST | `/api/v1/routes/{route_id}/enable` / `disable` | Enable or disable |
| DELETE | `/api/v1/routes/{route_id}` | Delete |
| * | `/webhooks/{route_path:path}` | Match an enabled Route by method (`GET/POST/PUT/PATCH/DELETE/HEAD/OPTIONS`) and normalized path; unmatched or disabled routes return 404 `ROUTE_NOT_FOUND`; a non-empty body must be valid JSON, otherwise 400 `INVALID_REQUEST`. Does not require the admin token |

**Webhook Input Construction**

- Without `config.input_mapping`, the Run input defaults to:

```json
{
  "body": {},
  "query": {},
  "headers": {},
  "path_params": {"route_path": "<path>"},
  "method": "POST",
  "path": "/webhooks/<path>",
  "route": {"route_id": "rte_..."}
}
```

`headers` keys are lowercased.
- With `config.input_mapping`, values are resolved recursively: strings `"$request"`, `"$request.body.x"`, `"$request.query.q"`, `"$request.headers.x-token"`, `"$request.method"`, `"$request.path"`, `"$request.route.route_id"`, `"$request.path_params.route_path"`, etc.; `{"$request": "body.sku"}` and `{"$ref": "$request.body.sku"}` forms are also supported. Literals are preserved. The resolved result must be an object (otherwise 400 `ROUTE_INVALID`-family error). Missing paths resolve to `null`.

**Response Commit Rules**

1. Each HTTP-triggered Run commits at most one Response; the commit happens in one transaction and records `response_source`.
2. Once a Response node commits, the webhook returns that response immediately and the Run continues executing subsequent nodes in the background.
3. If the Run does not commit a Response within `ENGINE_RESPONSE_TIMEOUT_SECONDS`, the webhook commits the default timeout response (default 504, `response_source=default_timeout`, body error code `RESPONSE_TIMEOUT`) and returns. A Response node reached later is marked `skipped` (error code `HTTP_RESPONSE_ALREADY_SENT`) and the flow continues.
4. If a Run succeeds/fails/cancels without committing a Response, its terminal transaction commits a default response: `default_success` (default 200, default body `{"success":true,"data":{},"error":null}`) or `default_error` (default 500, default body error code `RUN_FAILED`). Override with `ENGINE_DEFAULT_*` variables.
5. Executing another Response node after a Response has already been committed fails the node with `RESPONSE_ALREADY_COMMITTED`.
6. A Response node in a Run not triggered by HTTP (e.g. `schedule`) fails the node with `RESPONSE_NODE_REQUIRES_HTTP_TRIGGER`.

### 2.7 Schedules

| Method | Path | Description |
| --- | --- | --- |
| POST | `/api/v1/schedules` | Create: `name`, `cron_expression` (5-field cron; invalid returns 422 `SCHEDULE_INVALID_CRON`), `timezone` (IANA, default `UTC`; unknown timezone returns 422 `SCHEDULE_INVALID`), `task_id`, `task_version`, `input` (validated against the Task `input_schema`; violations return 422 `TASK_VALIDATION_ERROR`), `enabled` (default true), `misfire_policy` (`skip|run_once`), `overlap_policy` (`skip|allow`). The Task must be published and allow `schedule` triggers; unknown fields return 422 `SCHEDULE_INVALID` |
| GET | `/api/v1/schedules` | Filters `task_id`, `enabled`; paginated |
| GET | `/api/v1/schedules/{schedule_id}` | Details (including `last_fire_at`, `next_fire_at`) |
| PUT | `/api/v1/schedules/{schedule_id}` | Update (partial fields; recomputes `next_fire_at` when cron/timezone/enabled changes; `next_fire_at=null` when disabled) |
| POST | `/api/v1/schedules/{schedule_id}/enable` / `disable` | Enable/disable; disabling clears `next_fire_at`, enabling recomputes the next future firing |
| DELETE | `/api/v1/schedules/{schedule_id}` | Delete |

**Schedule Policies**

- `misfire_policy=skip`: if the first firing time is earlier than `now - schedule_misfire_grace_seconds` (default 2 seconds) or multiple firing times were missed, skip this firing and advance `next_fire_at` (tick result `skipped_reason="misfire_skip"`).
- `misfire_policy=run_once`: when multiple firings were missed, catch up only the latest due firing once.
- `overlap_policy=skip`: skip when the same schedule has an active Run (`trigger_source=schedule`, `trigger_ref=schedule_id`, status `pending/running/waiting/cancelling`) (`overlap_skip`); `allow` permits overlap.
- When `ENGINE_MAX_CONCURRENT_RUNS` is reached, the firing is deferred: `next_fire_at` is not advanced, and a later tick retries once capacity is available.

### 2.8 Database Debug API (Optional)

These endpoints are **disabled by default** and available only when the engine is started with `ENGINE_DEBUG_DB_API=true`; otherwise they return 403 `DEBUG_DB_API_DISABLED` with details naming the required environment variable. They belong to the management API and are protected by `Authorization: Bearer <ENGINE_ADMIN_TOKEN>` (missing/wrong token returns 401 even when disabled). They are not a production runtime feature; they support local debugging.

| Method | Path | Description |
| --- | --- | --- |
| GET | `/debug/db/tables?db=engine|business` | List tables/views with row counts: `{db, path, exists, tables:[{name, type, rows}]}`. `db` defaults to `engine`; a missing `business.db` returns `exists=false, tables=[]`; an invalid `db` returns 400 `INVALID_REQUEST` |
| GET | `/debug/db/tables/{table}?db=engine|business&page=&page_size=` | Browse a table: `columns` (`cid/name/type/notnull/default/pk`), `column_names`, `indexes`, `total`, `page`, `page_size` (max 200), `rows` (array of arrays in column order; BLOBs as `0x` hex strings), `sql` (CREATE statement), `schema_revision` (SHA-256 of the CREATE statement). Missing table returns 404 `DEBUG_TABLE_NOT_FOUND`; missing database file returns 404 `DEBUG_DB_NOT_FOUND` |
| POST | `/debug/db/query` | Read-only SQL. Body `{db?, sql, params?, limit?}`. `sql` must be a single `SELECT` / `WITH` / `EXPLAIN` statement (leading comments allowed). `params` is a positional array or named object; `limit` is 1–500 (default 100). Returns `{db, columns, rows, row_count, limit, truncated, duration_ms}`. Writes, multiple statements, PRAGMA, ATTACH, and other disallowed actions return 400 `DEBUG_QUERY_REJECTED` |
| POST | `/debug/db/business/edit` | Legacy action endpoint kept for compatibility. Requires both debug flags and a separate business file. Body includes `db: "business"`, `table` and legacy `action` (`create` / `add_column` / `insert` / `update`). |
| POST | `/debug/db/business/tables` | Create a business table. Body `{name, columns:[{name, type, notnull?, default?}]}`; an automatic `id INTEGER PRIMARY KEY` column is included. |
| PATCH | `/debug/db/business/tables/{table}` | Rename a table. Body `{name, schema_revision}`. |
| DELETE | `/debug/db/business/tables/{table}?schema_revision=` | Drop a table and its rows, indexes and triggers. |
| POST | `/debug/db/business/tables/{table}/columns` | Add a column. Body `{column:{name, type, notnull?, default?}, schema_revision}`. |
| PATCH | `/debug/db/business/tables/{table}/columns/{column}` | Rename and/or alter a column. Body `{schema_revision, name?, type?, notnull?, default?}`. Changing type, NOT NULL or default rebuilds the table in one transaction. |
| DELETE | `/debug/db/business/tables/{table}/columns/{column}?schema_revision=` | Drop a column. |
| POST | `/debug/db/business/tables/{table}/rows` | Insert a row. Body `{values}`. Returns `{table, row_id, revision, schema_revision}`. |
| PATCH | `/debug/db/business/tables/{table}/rows/{row_id}` | Update a row. Body `{values, revision}`; a stale revision returns 409 `REVISION_CONFLICT`. |
| POST | `/debug/db/business/tables/{table}/rows/delete` | Batch delete rows. Body `{rows:[{row_id, revision}]}` (up to 500); all revisions must match or nothing is deleted. |
| DELETE | `/debug/db/business/tables/{table}/rows/{row_id}?revision=` | Delete one row; the revision is required and mismatches return 409. |

Set `ENGINE_DEBUG_DB_WRITE=true` in addition to `ENGINE_DEBUG_DB_API=true` for local editing. The table list and table details expose `editable`. Column definitions contain `name` and `type` (TEXT, INTEGER, NUMERIC or REAL), optional `notnull` (boolean) and `default` (number, string or null). Updates require the matching `row_id` and `revision` from the table response's parallel `edits` array; a stale row returns 409. All schema-changing endpoints require `schema_revision` from the latest table response; a stale value returns 409 `REVISION_CONFLICT`.

Changing a column type, NOT NULL or default rebuilds the table inside one transaction: rowids, user indexes and triggers are preserved. It is rejected with 400 when the table has foreign keys (own or incoming), generated/hidden columns, `WITHOUT ROWID` / `STRICT`, or CHECK / UNIQUE / COLLATE / REFERENCES / AUTOINCREMENT constraints, and when setting NOT NULL on a column that still contains NULLs. Internal tables (`stream_sessions`, `stream_events`, `dc_bundle_*`, `bundle_plans`, `bundle_operations`) and non-rowid tables/views cannot be edited. Editing requires SQLite 3.35 or later (DROP COLUMN).

For browsing and queries, connections use SQLite URI `mode=ro` plus `PRAGMA query_only=ON`; arbitrary SQL additionally runs under `sqlite3.set_authorizer` allowing only SELECT / READ / FUNCTION / RECURSIVE. Table identifiers are matched exactly against `sqlite_master` and then double-quoted. Both the engine database (`engine.db`) and the business database (`business.db`) can be inspected.

## 3. Error Codes

### 3.1 Specification-Defined Error Codes

| Code | HTTP | Description |
| --- | --- | --- |
| `TASK_VALIDATION_ERROR` | 422 | Task definition/publish validation failed, or run input violates the schema |
| `TASK_NOT_FOUND` | 404 | Task does not exist |
| `TASK_VERSION_NOT_FOUND` | 404 | Task version does not exist |
| `TASK_VERSION_NOT_PUBLISHED` | 409 | Version is not published |
| `TASK_VERSION_IMMUTABLE` | 409 | Published/deprecated version cannot be modified or deleted |
| `TASK_VERSION_EXISTS` | 409 | Version already exists |
| `METHOD_NOT_FOUND` | 404 | Method does not exist |
| `METHOD_VERSION_NOT_FOUND` | 404 | Method version does not exist |
| `METHOD_DISABLED` | 409 | Method/provider unavailable (disabled or not loaded) |
| `METHOD_CONFLICT` | 409 | `method_id + version` registration conflict |
| `PLUGIN_INVALID_ZIP` | 422 | Corrupt/empty/oversized ZIP, path traversal, symlink, duplicate entry, file outside directory, etc. |
| `PLUGIN_MANIFEST_INVALID` | 422 | Invalid manifest fields, incompatible API version, missing `__init__.py`/entrypoint/method module, etc. |
| `PLUGIN_VERSION_EXISTS` | 409 | Plugin version already installed |
| `PLUGIN_LOAD_FAILED` | 422 | Load/registration failure (import error, missing requirement, invalid entrypoint, etc.) |
| `PLUGIN_NOT_FOUND` | 404 | Plugin or version does not exist |
| `PLUGIN_DEPENDENCY_ACTIVE_RUN` | 409 | Still referenced by an active/resumable Run dependency snapshot |
| `PLUGIN_DEPENDENCY_TASK_REF` | 409 | Still referenced by a `published`/`deprecated` Task version |
| `RUN_NOT_FOUND` | 404 | Run does not exist |
| `RUN_NOT_CANCELLABLE` | 409 | Status does not allow cancellation (reserved) |
| `RUN_ALREADY_TERMINAL` | 409 | Run is already terminal |
| `JOB_LEASE_LOST` | 409 | Lease/fencing token lost (error code in late submissions) |
| `NODE_EXECUTION_CONFLICT` | 409 | Conflicting result submitted for an already committed execution record |
| `CONTEXT_REF_NOT_FOUND` | 500 | Expression `$ref` path does not exist |
| `EXPRESSION_INVALID` | 422 | Invalid expression structure |
| `EXPRESSION_TYPE_ERROR` | 500 | Expression evaluation type error |
| `LOOP_LIMIT_EXCEEDED` | 500 | Loop iteration limit exceeded |
| `RESPONSE_NODE_REQUIRES_HTTP_TRIGGER` | 409 | Response node executed in a non-api/webhook Run |
| `RESPONSE_ALREADY_COMMITTED` | 409 | Another Response node executed after the response was committed |
| `RESPONSE_TIMEOUT` | 504 | Error code in the default timeout response body |
| `ROUTE_CONFLICT` | 409 | Route `(path, http_method)` conflict |
| `SCHEDULE_INVALID_CRON` | 422 | Invalid cron expression |
| `IDEMPOTENCY_CONFLICT` | 409 | Same idempotency key with a different fingerprint |
| `CONCURRENCY_LIMIT_EXCEEDED` | 429 | Active runs reached `ENGINE_MAX_CONCURRENT_RUNS` |
| `FROZEN_PROVIDER_UNAVAILABLE` | 409 | Frozen provider cannot be resolved during recovery/resume |
| `PARALLEL_BRANCH_FAILED` | 422 | Parallel branch failed under fail-fast |
| `SUBFLOW_DEPTH_EXCEEDED` | 422 | Subflow nesting depth exceeded |
| `SUBFLOW_CYCLE_DETECTED` | 422 | Subflow call cycle detected |
| `INTERNAL_ERROR` | 500 | Unhandled server error |

### 3.2 core Extension Error Codes

| Code | HTTP | Description |
| --- | --- | --- |
| `INVALID_REQUEST` | 400 | Invalid body/query parameters (non-JSON, missing required fields, pagination out of range, idempotency key too long, etc.) |
| `UNAUTHORIZED` | 401 | Missing or incorrect bearer token |
| `NOT_FOUND` | 404 | Unknown route |
| `METHOD_NOT_ALLOWED` | 405 | HTTP method not allowed |
| `ROUTE_NOT_FOUND` | 404 | Webhook did not match an enabled Route |
| `ROUTE_INVALID` | 422 | Invalid Route definition or input mapping |
| `SCHEDULE_NOT_FOUND` | 404 | Schedule does not exist |
| `SCHEDULE_INVALID` | 422 | Invalid Schedule field/timezone/policy |
| `TRIGGER_TYPE_NOT_ALLOWED` | 422 | Task `trigger_types` do not allow this trigger source |
| `SUBFLOW_FAILED` | 500 | Subflow failure propagation (reserved) |
| `SIDE_EFFECT_UNCONFIRMED` | 500 | Side effect cannot be confirmed; node and Run become `interrupted` |
| `RUN_TIMEOUT` | 500 | Run timed out (`run_timeout_at`) |
| `MAX_NODES_EXECUTED` | 500 | Per-run node execution limit exceeded |
| `RUN_NOT_RESUMABLE` | 409 | Run is not `interrupted`, lacks resumable records, or side effect not confirmed |
| `VERSION_REQUIRED` | 400 | Plugin shorthand endpoint missing `version` |
| `INVALID_STATE` | 409 | Entity/plugin state does not allow the operation |
| `METHOD_INPUT_INVALID` | 422 | Method input schema validation failed (node `failed`, not retried) |
| `METHOD_OUTPUT_INVALID` | 500 | Method output is not JSON-serializable or violates output schema |
| `METHOD_EXECUTION_ERROR` | 500 | Unclassified method execution exception |
| `METHOD_BUSINESS_ERROR` | 422 | Default error code for business errors raised by built-in methods (plugins may use custom codes) |
| `HTTP_REQUEST_FAILED` | 502 | `core.http_request` transport failure |
| `LOOP_COLLECTION_INVALID` | 500 | Invalid loop collection type (reserved; type errors currently surface as `EXPRESSION_TYPE_ERROR`) |
| `RUN_CANCELLED` | 409 | Error code related to cancellation |
| `PARALLEL_FAIL_FAST_CANCELLED` | — | Node error code when fail-fast cancels sibling branches |
| `HTTP_RESPONSE_ALREADY_SENT` | — | Node error code when a Response node is skipped because a response was already sent |
| `UNAVAILABLE` | 503 | Readiness check failed |
| `RECOVERY_FAILED` | 500 | Checkpoint/definition missing or corrupt during recovery |
| `DEBUG_DB_API_DISABLED` | 403 | Read-only debug database API is not enabled (requires `ENGINE_DEBUG_DB_API=true`) |
| `DEBUG_QUERY_REJECTED` | 400 | Read-only SQL rejected (non SELECT/WITH/EXPLAIN, write, multiple statements, syntax error, invalid limit/params) |
| `DEBUG_TABLE_NOT_FOUND` | 404 | Table not found via debug API |
| `DEBUG_DB_NOT_FOUND` | 404 | Database file not found via debug API |
| `DEBUG_DB_ERROR` | 500 | Debug API failed to read the database |

## 4. Examples

```bash
# Create a draft from the repository test fixture.
curl -s -X POST http://127.0.0.1:8000/api/v1/tasks -H 'Content-Type: application/json' -d @tests/fixtures/tasks/simple_echo.json
curl -s -X POST http://127.0.0.1:8000/api/v1/tasks/simple_echo/versions/1.0.0/publish

# Trigger a Run and poll
curl -s -X POST http://127.0.0.1:8000/api/v1/tasks/simple_echo/versions/1.0.0/run \
  -H 'Content-Type: application/json' -H 'Idempotency-Key: demo-1' \
  -d '{"input":{"message":"hello"}}'
curl -s http://127.0.0.1:8000/api/v1/runs/<run_id>
curl -s "http://127.0.0.1:8000/api/v1/runs/<run_id>/nodes?page_size=100"

# Webhook (after configuring the inventory route)
curl -s -X POST http://127.0.0.1:8000/webhooks/inventory/orders \
  -H 'Content-Type: application/json' -d '{"sku":"SKU-001","delta":-1}'

# Upload and enable a plugin
curl -s -X POST http://127.0.0.1:8000/api/v1/plugins/upload -F 'file=@inventory_plugin.zip'
curl -s -X POST 'http://127.0.0.1:8000/api/v1/plugins/inventory/versions/1.0.0/enable'

# Inspect schedules (firing is handled by the background scheduler loop)
curl -s http://127.0.0.1:8000/api/v1/schedules
```

See [Response kit and workflow examples](response_kit_walkthrough.md).

## Document 21 additions

Management endpoints require the configured admin bearer token. GET /api/v1/functions accepts page and page_size. GET /api/v1/functions/{function_id}/versions/{version} returns a public descriptor. POST /api/v1/functions/preview evaluates a built-in expression with supplied sample input. It has no Run context or plugin execution. Provide an ISO instant with an offset and an IANA zone. The example returns data.value equal to 2024-02-01. The synchronous node test endpoint resolves `${...}` expressions in the tested method node's inputs against the Task's expression settings (`settings.expression_language = "dc1"`, `expression_timezone`, `expression_clock`) and available built-in and enabled plugin function bindings; unresolved expressions fail with `EXPRESSION_*` codes or `CONTEXT_REF_NOT_FOUND`.

```json
{"expression":"${now().startOf('month').add(-1,'month').format('YYYY-MM-DD')}","input":{},"instant":"2024-03-01T00:00:00+08:00","timezone":"Asia/Shanghai"}
```

| Failure | Handling |
| --- | --- |
| FUNCTION_NOT_FOUND, FUNCTION_AMBIGUOUS | Use a qualified call and pin an available version. |
| FUNCTION_ARGUMENT_INVALID | Check the argument count against the descriptor. |
| EXPRESSION_LIMIT_EXCEEDED | Reduce input or split processing across bounded iterations. |
| LOOP_LIMIT_EXCEEDED | Check the continuation predicate and progress before retrying. |
| BUNDLE_PLAN_STALE | Preview the current package and target again. |
| RECOVERY_REQUIRED | Inspect the recorded operation and retry finalization using its ID. |
| STREAM_CURSOR_AHEAD | Resume from the last processed event on this stream. |
| STREAM_EXPIRED | Replay data is no longer available. |

GET /api/v1/functions/{function_id}/versions/{version}/usages lists published dependency records, including deprecated Task versions. GET /api/v1/tasks/{task_id}/versions/{version}/export?include_functions=true returns the original definition, definition_hash and a functions map keyed by qualified ID. The default export remains the original Task JSON. When importing a portable copy, set settings.function_versions from each map entry's version and verify provider identities before publication. Keep the original hash for provenance.

### Function discovery and upgrades

GET /api/v1/functions returns ordered parameters with schemas and optional defaults, return_schema, declared errors and examples. A variadic tail accepts zero or more values of its items schema. Date-time and decimal examples serialize intermediate values as ISO strings and decimal strings. Date examples assume epoch zero in UTC. New revision 2 function exports must supply all four descriptors, including an explicit errors array and at least one args/result example. Validation does not invoke providers.

The list computes descriptor_complete and missing_fields without rewriting installed versions. Run `python -m scripts.review23_catalog` against the configured database before installing new packages. Exit 0 means complete, 1 lists partial pins including disabled providers, and 2 indicates scan failure. Keep partial versions for pinned replay and report them individually until replaced and rescanned.
