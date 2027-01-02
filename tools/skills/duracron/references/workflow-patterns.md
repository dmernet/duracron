# DuraCron workflow patterns (task definitions)

A task definition is a graph of nodes and edges. Keep definitions small and
explicit; every node that can fail needs a clear error path or a retry policy
on the method.

```json
{
  "task_id": "daily_orders",
  "name": "Daily order threshold alert",
  "version": "1.0.0",
  "description": "Scheduled query, branch when count exceeds threshold, notify.",
  "entry_node_id": "start",
  "trigger_types": ["schedule"],
  "input_schema": { "type": "object", "properties": {} },
  "settings": { "timeout": 60 },
  "nodes": [ ... ],
  "edges": [ ... ]
}
```

Always check `GET /api/v1/meta` for the current `node_types` and
`trigger_types` before authoring, and `GET /api/v1/methods` for the exact
`method_id` + `method_version` you bind. Never invent a method id.

## Node types

| `node_type` | Config essentials | Notes |
|---|---|---|
| `start` | `{}` | Entry point; `entry_node_id` usually `"start"` |
| `end` | `{"output_mapping": {...}}` | Task output. Can be several end nodes |
| `method` | `{"method_id","method_version","inputs":{...}}` optional `"retry"` config | The only node that calls methods. Inputs must satisfy the method `input_schema` |
| `condition.if` | `{"expression":{"operator":"gte","left":{"$ref":"input.amount"},"right":100}}` | Outgoing edges use `source_port`: `"true"` / `"false"` |
| `condition.case` | `{"expression":{...},"cases":[{"case_id":"small","operator":"lt","value":50}],"default":true}` | Outgoing edges use `source_port`: each `case_id` or `"default"` |
| `loop` | `{"mode":"for_each","collection":{"$ref":"input.items"},"item_variable":"item","index_variable":"index","max_iterations":50}` | Loop-scoped refs: `loop.item`, `loop.index`. Edges: `body` → loop body, body edge returns with `target_port:"body_return"`, `done` → continuation |
| `parallel` | `{"branches":[{"branch_id":"a","entry_node_id":"node_a"}],"failure_policy":"continue"}` | One outgoing edge per branch (`source_port: branch_id`); branch tails end `target_port: branch_id` on the join |
| `parallel.join` | `{"parallel_id":"<parallel node_id>","wait_policy":"all"}` | Output: `branches.<branch_id>`, `failed_branches` |
| `subflow` | `{"task_id","task_version","input_mapping":{...},"output_mapping":{...},"failure_policy":"handle_error"}` | Runs the child as its own run. Outlets: `out` and (with `handle_error`) `error` |
| `response` | `{"status_code":200,"headers":{...},"body":{...}}` | HTTP response for webhook/API runs. **Can be followed by background steps** — the HTTP response does not imply the later steps succeeded |

Common config keys seen on nodes: `name` (label), `config.retry` for method
retries (method manifest `retry_policy` still applies), `config.timeout`.

## Edges and ports

```json
{"source": "check_amount", "source_port": "true", "target": "manual_review", "target_port": "in"}
```

- Simple linear edges can omit ports: `{"source":"start","target":"prepare"}`.
- Conditions: `source_port` = `true`/`false` or case id/`default`.
- `method`/`subflow`/`parallel.join`/`condition` fan-out nodes use `out` (or branch ids) as `source_port`
  and `in` as `target_port` when the target is a regular node.
- Loops: `body` / `done` from the loop node; the body tail returns with `target_port: "body_return"`.

## Values and references

- Literal: plain JSON values.
- Reference object: `{"$ref": "input.amount"}`, `{"$ref": "nodes.shape.output"}`, `{"$ref": "nodes.shape.output.id"}`, `{"$ref": "run.id"}`, `{"$ref": "loop.item"}`, `{"$ref": "loop.index"}`, `{"$ref": "input"}` (whole object).
- Condition expression objects: `{"operator":"gte","left":{...},"right":100}`; operators seen: `eq`, `ne`, `gt`, `gte`, `lt`, `lte`; compose with nested expressions where supported.
- `dc1` expression strings (e.g. `${...}`) are supported in inputs and mappings; function catalog is `GET /api/v1/functions` (`JSON.parse`, `JSON.stringify`, …). When `developer_tools` is enabled, preview expressions with `POST /api/v1/functions/preview` — preview never calls methods.
- Never embed secrets. Methods that need credentials resolve them via `context.get_secret(name)`; pass the secret's logical reference through config, not its value.

## Input and output schemas

Define `input_schema` for anything triggered by API/webhook/schedule: users and
agents rely on it to supply valid input. `end.config.output_mapping` shapes the
task output; keep it stable across versions when downstream consumers depend on it.

## Trigger bindings

- `trigger_types` must include the trigger the task will use: `api`, `webhook`,
  `schedule`, `subflow`. Add only what the task really needs.
- A `webhook` route binds `task_id` + `task_version` to `POST /webhooks/{path}`.
  Use `response` nodes for immediate replies; the run continues afterwards.
- `schedule` triggers use five-field cron + IANA timezone. Create schedules with
  `enabled:false`; a scheduler must explicitly enable them. Preview with
  `POST /api/v1/cron/preview` before creating.
- `api` runs use `POST /api/v1/tasks/{task_id}/versions/{version}/run`. For
  `published` mode the version must be published; use `mode=draft` only for tests.

## Recipes

### 1. Schedule → query → branch → notify

Nodes: `start` → `fetch` (`method`, query method) → `check` (`condition.if`,
e.g. `{"operator":"gt","left":{"$ref":"nodes.fetch.output.count"},"right":100}`)
→ `true` → `notify` (`method`, notification method) → `end`; `false` → `end`.
Edges: `start→fetch`, `fetch→check`, `check(true)→notify`, `notify→end`,
`check(false)→end`. Set `trigger_types:["schedule"]`.

### 2. Webhook with immediate response and background work

Nodes: `start` → `respond` (`response`, status 200 with echoed input) → `audit`
(`method`) → `end`. Edges: `start→respond→audit→end`. The caller receives 200
while `audit`/`end` still run; diagnose by inspecting the run, not the HTTP reply.
Bind with a route created `enabled:false`; test with `POST /api/v1/routes/{id}/test`
before activation.

### 3. Loop over items

Use the `loop` node pattern from `examples/tasks/loop_items.json`:
`start → each_item(loop) --body--> transform_item --body_return--> each_item`,
`each_item --done--> summarize --in--> end`.

### 4. Parallel branches with join

`start → fork(parallel)`, one edge per branch id to its entry node, each branch
tail → `join(parallel.join)` with `target_port` = branch id, then `join → end`.
`failure_policy:"continue"` lets the join collect `failed_branches`.

### 5. Subflow with handled errors

`subflow` node with `failure_policy:"handle_error"` exposes `out` and `error`
outlets so a failed child run can be routed to a fallback end node.

### 6. Idempotent side-effecting step

For methods with `side_effect:true` and `idempotency:"client_key"`, supply a
stable client key as input (derived from `input.id` or `run.id` via `$ref`)
so retries do not repeat external writes. Set retry attempts on the node only
when the method is idempotent.

## Validation checklist (before persisting)

- [ ] `entry_node_id` matches a node; all edges reference existing nodes/ports.
- [ ] Every method node uses an existing `method_id@method_version`; inputs satisfy `input_schema`.
- [ ] Every condition branch has a target or documented termination.
- [ ] `trigger_types` contains every trigger you plan to bind.
- [ ] Secrets referenced by name only; no literal credentials in configs or inputs.
- [ ] `POST /api/v1/tasks/validate?mode=publish` returns no errors.
