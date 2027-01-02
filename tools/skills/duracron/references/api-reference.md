# DuraCron management API reference (condensed)

Base URL: `DURACRON_API_URL` (default `http://127.0.0.1:8000`).
Auth (when configured): `Authorization: Bearer <ENGINE_ADMIN_TOKEN>` for
`/api/v1/*` and `/debug/*`; `/webhooks/*` needs no admin token.

Envelope: `{"success": true, "data": ..., "error": null}` or
`{"success": false, "data": null, "error": {"code","message","details"}}`.
Paged lists accept `page` (1-based) and `page_size` (1..500) and return
`{"items": [...], "total": n, "page": p, "page_size": s}`.

## Discovery

| Method & path | Purpose |
|---|---|
| `GET /` , `GET /api/v1` | Service identity, version, links (`openapi`, `docs`, `health`) |
| `GET /openapi.json` | Versioned operations, schemas, parameter docs |
| `GET /api/v1/meta` | `api_version`, `engine_api_version`, feature flags, node types, trigger types, discovery map |
| `GET /api/v1/methods` | Registered method versions (`method_id`, `version`, `provider_type`, `status`, `side_effect`, `idempotency`, schemas) |
| `GET /api/v1/methods/{method_id}` / `/versions/{version}` | Method descriptor (exact version when given) |
| `GET /api/v1/functions` | Expression functions: `signature`, `parameters`, `return_schema`, `errors`, `examples`, `descriptor_complete` |
| `GET /api/v1/plugins` | Installed plugin versions and states |
| `GET /healthz` , `GET /readyz` | Liveness / readiness |

`descriptor_complete: false` with `missing_fields` means the descriptor is
incomplete — report the gap, do not guess inputs.

## Tasks

| Method & path | Body / notes |
|---|---|
| `GET /api/v1/tasks` | Task summary + `versions[]` (`version`, `status`, `revision`, timestamps) |
| `GET /api/v1/tasks/{task_id}` | Summary with versions |
| `GET /api/v1/tasks/{task_id}/versions/{version}` | Full definition of one version |
| `POST /api/v1/tasks/validate?mode=draft\|publish` | Body = task definition. No state change |
| `POST /api/v1/tasks` | Create draft. Body = task definition (`TaskDefinition`) |
| `PUT /api/v1/tasks/{task_id}/versions/{version}` | Update a **draft**. Optional `If-Match: "<revision>"` |
| `DELETE /api/v1/tasks/{task_id}/versions/{version}` | Delete a draft (optional `If-Match`) |
| `POST /api/v1/tasks/{task_id}/versions/{version}/publish` | Publish the version (optional `If-Match`) |
| `POST /api/v1/tasks/{task_id}/versions/{version}/deprecate` | Deprecate a published version |
| `POST /api/v1/tasks/{task_id}/versions/{version}/run?mode=published\|draft` | Body `{"input": {...}}`; header `Idempotency-Key` |
| `GET .../export` , `GET .../diff` , `GET .../dependencies` | Export definition, compare versions, dependents |
| `POST /api/v1/tasks/import` | Import a definition |

`TaskDefinition` required fields: `task_id` (`[A-Za-z0-9_.-]{1,128}`), `name`,
`version` (semver), `entry_node_id`, `nodes`, `edges`. Optional:
`description`, `input_schema`, `output_schema`, `settings`, `metadata`,
`trigger_types` (`api`, `schedule`, `subflow`, `webhook`).

`TaskNode`: `{"node_id", "node_type", "config": {...}, "name"?: "..."}`
`TaskEdge`: `{"source", "target", "source_port"?, "target_port"?}`

## Triggers

| Method & path | Body / notes |
|---|---|
| `GET /api/v1/routes` | Filters `task_id`, `enabled` |
| `POST /api/v1/routes` | `{"name","path","http_method","task_id","task_version","enabled"?,"config"?}` — **`enabled` defaults to true when omitted; always send `false`** |
| `PUT /api/v1/routes/{route_id}` , `DELETE` | Update / delete route |
| `POST /api/v1/routes/{route_id}/enable` / `disable` | Toggle |
| `POST /api/v1/routes/{route_id}/test` | Body `{"body":{},"query":{},"headers":{}}` — simulated webhook call |
| `GET /api/v1/schedules` | Filters `task_id`, `enabled` |
| `POST /api/v1/schedules` | `{"name","cron_expression","timezone","task_id","task_version","enabled"?,"input"?,"misfire_policy"?,"overlap_policy"?}` — **send `enabled:false`** |
| `PUT /api/v1/schedules/{schedule_id}` , `DELETE` | Update / delete |
| `POST /api/v1/schedules/{schedule_id}/enable` / `disable` / `run` | Toggle / run now |
| `GET /api/v1/schedules/{schedule_id}/events` | Firing history |
| `POST /api/v1/cron/preview` | Body `{"cron_expression","timezone","count"?,"from"?}` — next fire times |

`misfire_policy`: `run_once` | `skip`. `overlap_policy`: `allow` | `skip`.
Cron: five fields (`minute hour day month weekday`). Timezone: IANA name.
Route path is relative to `/webhooks/`; HTTP methods: `DELETE GET HEAD OPTIONS PATCH POST PUT`.

## Runs

| Method & path | Notes |
|---|---|
| `GET /api/v1/runs` | Filters `status`, `task_id`, `task_version`, `parent_run_id`, `trigger_source`, `run_id`, `run_kind` |
| `GET /api/v1/runs/{run_id}` | Run record: status, input/output/error, trigger metadata, timestamps |
| `GET /api/v1/runs/{run_id}/nodes` | Node executions (status, attempts, inputs/outputs, errors) |
| `GET /api/v1/runs/{run_id}/events` , `/logs` | Events and logs |
| `POST /api/v1/runs/{run_id}/cancel` | Cancel active work (no rollback) |
| `POST /api/v1/runs/{run_id}/resume` | Resume eligible interruption |
| `POST /api/v1/runs/{run_id}/rerun` | Start again from the beginning (body `{"input":{...}}`; can repeat side effects) |
| `POST /api/v1/runs/{run_id}/signals` | Send a signal |
| `POST /api/v1/runs/batch-cancel` | Body `{"run_ids":[...]}` |
| `GET /api/v1/queue` , `POST .../pause` , `/resume` | Worker queue state and controls |

## Resources

| Area | Endpoints |
|---|---|
| Secrets (write-only) | `GET/POST /api/v1/secrets`, `PUT/DELETE /api/v1/secrets/{name}` (PUT rotates by revision) |
| Artifacts | `GET/POST /api/v1/artifacts`, `GET/DELETE /api/v1/artifacts/{artifact_id}`, `GET .../content` |
| Plugins | `GET /api/v1/plugins`, `POST /api/v1/plugins/upload` (multipart field `file`), `POST .../{plugin_id}/versions/{version}/enable` / `disable` / `uninstall`, `DELETE ...` |
| Event subscriptions | `GET/POST /api/v1/event-subscriptions`, `GET/PUT/DELETE /{subscription_id}`, `GET .../deliveries` |
| Bundles | `GET /api/v1/bundle-operations/{op}`, `POST .../retry` |
| Testing | `GET /api/v1/testing/tests`, `POST /api/v1/testing/run`, `GET /api/v1/testing/runs[/{run_id}]` |
| Stats / audit | `GET /api/v1/stats`, `GET /metrics`, `GET /api/v1/audit`, `GET /api/v1/events` |

## Developer tools (when `meta.features.developer_tools` is true)

`POST /api/v1/developer-tools/validate`, `/inspect`, `/preview` (expressions;
never calls methods), `/node-test`, `/functions`; `GET /api/v1/developer-tools/runs/{run_id}/context`
and `/diagnostics`; `GET .../tasks/{task_id}/versions/{version}/impact`.
Expression preview: `POST /api/v1/functions/preview`.

## Databases (debug API; often disabled)

`GET /debug/db/tables`, `GET /debug/db/tables/{table_name}`, `POST /debug/db/query`
(read-only SQL). Business-table editing endpoints exist; prefer management APIs.

## Common error codes

`UNAUTHORIZED` (401), `FORBIDDEN` / `DEBUG_DB_API_DISABLED` (403), `*_NOT_FOUND` (404),
`*_CONFLICT` / stale `If-Match` (409), validation errors (422 with `details[]`),
`PLUGIN_MANIFEST_INVALID` / `PLUGIN_LOAD_FAILED` for plugin operations.
