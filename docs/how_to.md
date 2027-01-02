# How-to guides

Copy-paste recipes for the patterns you will use most. Each one maps to a full worked example in [Task examples](task_examples.md) — grab complete JSON there, and read [Nodes reference](nodes.md) when a node type is new to you.

## Respond to the caller immediately, keep working in the background

Webhook handlers should return fast. Put a `response` node early in the flow; the webhook replies the moment it commits and the run continues afterwards.

```json
{ "node_id": "respond", "node_type": "response",
  "config": { "status_code": 200, "headers": {"Content-Type": "application/json"},
              "body": {"success": true, "data": {"received": true}, "error": null} } }
```

Rules to remember: a run commits at most one response; if nothing commits within `ENGINE_RESPONSE_TIMEOUT_SECONDS` the webhook returns the default timeout response (504) and later `response` nodes are marked `skipped`. Full rules in [API reference §2.6](api.md).

Example: `simple_echo`, and the inventory webhook in the plugin examples.

## Branch on a condition

Use `condition.if` for a boolean fork (`true` / `false` ports) and `condition.case` to route by value. Conditions take structured operators, or dc1 expressions when enabled:

```json
{ "node_id": "gate", "node_type": "condition.if",
  "config": { "expression": { "operator": "gte", "left": {"$ref": "input.amount"}, "right": 100 } } }
```

Wire `true` to the review path, `false` to the auto path. Multiple buckets (small/medium/large + default) → `condition.case` with `cases: [{case_id, operator, value}, ...]` and `"default": true`. Example: `if_case_routing`.

## Loop over a list with state

`loop` iterates a collection (`for_each`) or a condition (`while` / `do_while` with state), running its `body` once per item and continuing via `done`:

```json
{ "node_id": "walk", "node_type": "loop",
  "config": { "mode": "for_each", "collection": {"$ref": "input.items"},
              "item_variable": "item", "index_variable": "index", "max_iterations": 50 } }
```

Inside the body, reference the current item as `loop.item` / `loop.index`. A `break` edge exits early. Example: `loop_items`.

## Fan out and join parallel branches

`parallel` starts one branch per `branch_id`; each branch ends at the matching `parallel.join` in-port, and the join's `out` continues once all branches finish. Keep branch outputs under distinct `branch_id` keys so the join result is easy to consume. Example: `parallel_fanout`.

## Reuse a workflow via subflow

Pin a second published task with `subflow`:

```json
{ "node_id": "charge", "node_type": "subflow",
  "config": { "task_id": "payment", "task_version": "2.1.0",
              "input_mapping": {"order": {"$ref": "nodes.extract.output"}},
              "output_mapping": {"receipt": "receipt"},
              "failure_policy": "handle_error" } }
```

The parent run waits for the child (triggered as `trigger_source: "subflow"`, depth-limited). The `error` port handles child failures. Examples: `subflow_parent` / `subflow_child`.

## Pause for approval (human in the loop)

Use the built-in `core.wait_for_signal` method — a waiting run holds no worker:

```json
{ "node_id": "approval", "node_type": "method",
  "config": { "method_id": "core.wait_for_signal", "method_version": "1.0.0",
              "inputs": { "signal_name": "approve:A-1024" } } }
```

Resume it when a reviewer decides — `POST /runs/{run_id}/signals` with a signal ID; repeating the same signal ID with the same payload replays idempotently, and rejected signals are not buffered. The run deadline still wins over the wait. For interrupted runs (e.g. after an unconfirmed side effect), use `POST /runs/{run_id}/resume` with `{"confirm_side_effect": true}`.

## Retry, timeout and avoid duplicate side effects

- Per-method retry/timeout/idempotency come from the method metadata — inspect it via `GET /api/v1/methods/{method_id}/versions/{version}` or Console → Methods before relying on it.
- Task-level deadline: `"settings": { "timeout": 60 }` on the task; expired runs fail with `RUN_TIMEOUT` on recovery.
- Execution is **at least once**: any node that writes to the outside world should tolerate repeats. Give API-triggered runs an `Idempotency-Key` header; webhook and schedule scopes have their own key rules ([API §1.4](api.md)).

## Persist results to the business database

Built-in `core.db_query` / `core.db_execute` read and write a separate `business.db`, isolated from engine tables — use it for application data (dedupe tables, aggregates, tenant state). Keep writes idempotent: a committed business operation and the workflow checkpoint are separate transactions.

## Run something on a schedule

Create a schedule bound to a published task: five-field cron, `timezone`, miss policy (catch up or skip) and overlap policy. Schedule ticks are idempotent — replaying a fire does not duplicate runs. See [Quick start §6](quick_start.md) and the scheduled example.

## Call external HTTP APIs

Pin the built-in `core.http_request` method for upstream calls; map request fields from `input`/node outputs with `$ref`. Check the pinned version's retry policy (`GET /api/v1/methods/core.http_request/versions/1.1.0`) — combined with your own idempotency headers this gives safe retries.

## Add a custom method via plugin

When built-ins are not enough: build a Python plugin package (see [Plugin development](plugin_dev.md) or the visual [Plugin Builder](http://127.0.0.1:8080/plugin-builder/)), upload the ZIP, enable the version, then pin its methods in task nodes like any built-in. Uninstall/delete is dependency-checked — tasks referencing its methods keep working until you re-point them.

## Debug a failed run

1. Console → **Runs**, filter `status=failed`, open the run.
2. Read the node records (`GET /api/v1/runs/{run_id}/nodes`) — attempts, error codes, timings — and the event stream.
3. Check the frozen `dependency_snapshot` to see exactly which method versions the run used.
4. Fix the task, publish a new version, re-point the route/schedule if needed, and trigger again.
5. Use the visual [Debugger](http://127.0.0.1:8080/debugger/) for step-through editing, and **Request tester** to replay webhook payloads.

## More

- Full worked JSON for every pattern: [Task examples](task_examples.md)
- Everything a node can reference: [Expressions and functions](functions_expressions.md)
- What happens on restart, uninstall and delete: [Mechanics and Q&A](mechanics.md)
- Endpoint by endpoint: [API reference](api.md)
