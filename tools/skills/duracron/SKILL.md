---
name: duracron
description: Author, validate, publish and operate DuraCron workflows through the public management API. Use when a user asks to build or change a task, wire a webhook or cron schedule, run a workflow, or diagnose a failed run on a DuraCron instance.
---

# DuraCron workflow skill

DuraCron is a headless workflow engine: tasks are versioned JSON definitions
(nodes + edges) executed by the engine, triggered by API calls, webhooks,
schedules or subflows. This skill drives the public HTTP API directly, so it
works with any coding agent that can make HTTP requests.

Helpers in this skill directory:
- `scripts/dc_api.py` — stdlib API helper (`capabilities`, `call`, `validate`, `run`, `diagnose`).
- `references/api-reference.md` — endpoints, payload shapes, error envelope.
- `references/workflow-patterns.md` — task definition structure, node types, expressions, trigger bindings.

## Connection

```sh
export DURACRON_API_URL=http://127.0.0.1:8000      # engine base URL
export DURACRON_ADMIN_TOKEN=...                    # only if the engine requires it
python3 scripts/dc_api.py capabilities
```

Every management response uses one envelope:
`{"success": true|false, "data": ..., "error": {"code","message","details"}}`.
Treat a non-2xx or `success: false` as failure; never assume a write succeeded
without checking the response. Read `GET /api/v1` and `GET /api/v1/meta` first:
they report the software version, `api_version`, feature flags, node types,
trigger types and discovery links.

If the user prefers MCP, the same operations exist as MCP tools
(`get_capabilities`, `get_task`, `validate_task`, `create_task`, `publish_task`,
`create_schedule`, `list_runs`, `get_run_nodes`, …); see `docs/tools.md` in the repository.

## Non-negotiable rules

1. **Read catalogs before authoring.** Call `GET /api/v1/methods` and inspect the
   exact method version you plan to use (`GET /api/v1/methods/{method_id}/versions/{version}`).
   Confirm `input_schema`, `side_effect`, `idempotency`, `retry_policy`. If a
   method descriptor is incomplete (`descriptor_complete: false` /
   `missing_fields`), report what is missing — do not guess inputs. Refresh the
   catalog after installing a plugin.
2. **Resolve exact versions.** Tasks bind `method_id` + `method_version`; save
   only versions that exist on the target instance right now.
3. **Validate before persisting.** `POST /api/v1/tasks/validate?mode=publish`
   catches field and node errors before a draft exists. Fix and repeat until valid.
4. **Never copy secret values into task definitions.** Reference secrets by
   name only (methods resolve them via `context.get_secret(...)`; expressions and
   task configs must not embed literal secrets). Never print secret values.
5. **Publish is an activation step.** Create the draft, show the user the target
   instance, task ID, exact method versions and external side effects, and obtain
   explicit approval before `POST .../publish`.
6. **Triggers are created disabled.** Always send `"enabled": false` on
   `POST /api/v1/routes` and `POST /api/v1/schedules` unless the user explicitly
   asks to activate one; activation is a separate confirmed step.
7. **Verify with a run.** A trigger/webhook HTTP 2xx only proves acceptance.
   Inspect the resulting run (`GET /api/v1/runs/{run_id}`) and its node executions
   (`GET /api/v1/runs/{run_id}/nodes`) before claiming success.

## Reliable authoring sequence

Given a request such as "every day at 09:00 New York time, alert if yesterday's
order count exceeds 100":

1. **Discover.** `GET /api/v1/meta` for feature flags (`developer_tools`,
   `schedules`, `webhooks`, `secrets`, …). List/search methods for data query and
   notification capabilities. Read each method version's input/output schema.
   Confirm how the business day/timezone is defined.
2. **Design the definition.** Use the node types from `meta.node_types` and the
   required trigger type in `trigger_types` (e.g. `["schedule"]`). Sketch the
   graph: start → query method → conditional branch → notify method → end.
   Describe external effects (side-effecting methods, outbound calls) to the user.
3. **Validate.** Write the definition to a file and run
   `python3 scripts/dc_api.py validate task.json --mode publish`.
   Fix every error reported in `details`. Do not create the task while errors remain.
4. **Create draft.** `POST /api/v1/tasks` with the full definition
   (`create_task`). Record `task_id` and `version`. Drafts are editable and not
   yet runnable through published triggers.
5. **Publish (with approval).** `POST /api/v1/tasks/{task_id}/versions/{version}/publish`
   with `If-Match` when you have a revision. Only a published version can back an
   active route or schedule.
6. **Create trigger disabled.** Schedule example:
   ```json
   {"name": "Daily orders", "cron_expression": "0 9 * * *", "timezone": "America/New_York",
    "task_id": "daily_orders", "task_version": "1.0.0", "enabled": false}
   ```
   Route example: `{"name": "Inbound orders", "path": "inbound/orders",
   "http_method": "POST", "task_id": "daily_orders", "task_version": "1.0.0", "enabled": false}`.
   The task must accept the matching trigger type (`schedule` / `webhook`).
   Routes are served at `/webhooks/{path}`; webhooks do not need the admin token.
7. **Report and verify.** Return task ID, version, trigger ID and activation
   state. After approval and activation (or an API run), inspect the first run
   and its node results; report the run ID with its status.

## Updating an existing task

- `GET /api/v1/tasks/{task_id}` shows versions and their `status`, `revision`
  and timestamps. Published versions are immutable; drafts (and new patch
  versions of a published task) are mutable.
- New version: create the next semantic version via `POST /api/v1/tasks` with an
  updated `version`. Edit a draft in place with
  `PUT /api/v1/tasks/{task_id}/versions/{version}` and send `If-Match` with the
  revision you read, so a concurrent change returns 409 instead of overwriting.
- Never delete a published version to compensate for another failed step.

## Starting and diagnosing runs

- Run a published version: `python3 scripts/dc_api.py run <task_id> <version> --input '{"key":"value"}' --idempotency-key <key>`.
  Input must match the task `input_schema`. Reuse the same `Idempotency-Key`
  when retrying the same logical run; use `mode=draft` only for explicit testing.
- List runs: `GET /api/v1/runs?status=...&task_id=...&task_version=...&page_size=...`.
- One run: `GET /api/v1/runs/{run_id}`; steps: `GET /api/v1/runs/{run_id}/nodes`
  (inputs, outputs, attempts, errors per node). Events: `GET /api/v1/runs/{run_id}/events`.
- Quick summary: `python3 scripts/dc_api.py diagnose <run_id>`.
- Find the *first* failed node execution, check later attempts and distinguish
  business rejections from execution errors. An HTTP response node early in the
  graph does not prove later background steps succeeded — check the final run status.
- Do not cancel/resume/rerun blindly: reruns can repeat side effects and
  notifications; cancellation does not roll back completed steps.

## When a write outcome is uncertain

Timeouts or network errors after a create/publish call do not mean the write
failed. Before retrying: query the matching resource list (`list_tasks`,
`list_routes`, `list_schedules`, `list_runs` with `run_id`) and compare. Stop if
the match is ambiguous and report it. Use `Idempotency-Key` on supported run and
schedule-run operations where available; do not assume other endpoints are idempotent.

## Handling errors

| HTTP / code | Meaning | Action |
|---|---|---|
| 401 `UNAUTHORIZED` | Missing/wrong admin token | Ask for `DURACRON_ADMIN_TOKEN`; do not retry blindly |
| 403 | Feature disabled or forbidden | Check `meta.features`; explain what must be enabled |
| 404 | Unknown task/run/route id | Refresh IDs with list endpoints |
| 409 | Conflict / stale `If-Match` / duplicate version | Re-read the resource, reconcile, then retry deliberately |
| 422 / validation `details[]` | Definition rejected | Fix the reported fields and validate again |
| 5xx / timeout | Uncertain outcome | Query state before retrying; see "uncertain write outcome" |

If `developer_tools` is enabled, optional inspection helps:
`POST /api/v1/developer-tools/validate`, `/inspect`, `/preview` (expressions,
never calls methods), `/node-test`, and `/runs/{run_id}/diagnostics`. If the flag
is off, skip these and rely on the management API.

## Additional references

- Endpoint inventory and payload shapes: `references/api-reference.md`
- Task JSON, node types, expressions, trigger patterns: `references/workflow-patterns.md`
- Building or installing a Python plugin for a missing method:
  use the `duracron-plugin` skill and `plugin-kit/plugin_kit.py`.
- Shared example task definitions: `examples/tasks/` at the repository root.
