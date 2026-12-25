# DuraCron Task Specification

This document describes the JSON structure of Task definitions, constrained workflow nodes and ports, `$ref` and condition expressions, draft/publish validation rules, and runtime semantics. Implementation: `app/task_engine/{parser,validator,expressions,schema,service}.py`, `app/executor/{engine,context}.py`.

## 1. Top-Level Structure

```json
{
  "task_id": "order_flow",
  "name": "Order flow",
  "version": "1.0.0",
  "description": "optional",
  "input_schema": { "type": "object", "required": ["order_id"], "properties": { "order_id": { "type": "string" } } },
  "output_schema": { "type": "object" },
  "entry_node_id": "start",
  "trigger_types": ["api", "webhook", "schedule", "subflow"],
  "settings": { "timeout": 300, "max_execution_depth": 3, "max_nodes_executed": 1000 },
  "metadata": {},
  "nodes": [],
  "edges": []
}
```

| Field | Required | Constraint |
| --- | --- | --- |
| `task_id` | Yes | `^[A-Za-z0-9_.-]{1,128}$` |
| `name` | Yes | Non-empty string |
| `version` | Yes | Semantic version `^\d+\.\d+\.\d+$` |
| `description` | No | String |
| `input_schema` | No | JSON Schema subset object (see §4); input is validated against it when creating runs |
| `output_schema` | No | JSON Schema subset object; declaration and structural validation only (run output is not enforced at runtime) |
| `entry_node_id` | Yes | Must point to the single `start` node (publish validation) |
| `trigger_types` | No | Non-empty, unique subset of `api`, `webhook`, `schedule`, `subflow`; defaults to all four |
| `settings` | No | Only `timeout` (seconds), `max_execution_depth`, `max_nodes_executed`; all positive integers |
| `metadata` | No | Any object; ignored by the engine |
| `nodes` | Yes | Non-empty node array; `node_id` unique |
| `edges` | Yes | Edge array (an empty array `[]` is structurally allowed, but no edges fail publish validation) |

Unknown top-level fields return details with `code=UNKNOWN_FIELD`. Published versions cannot be modified or deleted (409 `TASK_VERSION_IMMUTABLE`); the state flow is `draft -> published -> deprecated`.

## 2. Nodes and Ports

Node object: `{"node_id": "...", "node_type": "...", "name": "optional", "config": {}}`.

- `node_id`: `^[A-Za-z_][A-Za-z0-9_-]{0,127}$`, unique within the Task (`DUPLICATE_NODE_ID`).
- `node_type`: see the table below; unknown types report `UNKNOWN_NODE_TYPE`.
- `config`: required object (may be `{}`); unknown config keys report `UNKNOWN_FIELD`.

### 2.1 Node Types Overview

| `node_type` | Purpose | Outlet ports (`source_port`) |
| --- | --- | --- |
| `start` | Unique entry point; no input/output | `out` |
| `end` | Finish and assemble Run output | None (must not have outgoing edges) |
| `method` | Call a method from the global registry (leaf node, creates a Job) | `out` |
| `condition.if` | Boolean conditional branch | `true`, `false` |
| `condition.case` | Multi-branch value comparison | Each `case_id`, plus `default` |
| `loop` | `for_each` iteration over a collection, executing a subgraph | `body`, `done` |
| `parallel` | Parallel fork | Each `branch_id` |
| `parallel.join` | Join parallel branches | `out` |
| `subflow` | Call another published Task as an independent child Run | `out`; plus `error` when `failure_policy=handle_error` |
| `response` | Commit an HTTP response (leaf node creating a Job; only for api/webhook-triggered Runs) | `out` |

Edge object: `{"source", "source_port" (default out), "target", "target_port" (default in)}`. `source`/`target` must reference existing nodes (`UNKNOWN_NODE_REF`); duplicate `(source, source_port, target, target_port)` reports `DUPLICATE_EDGE`; ports must be non-empty strings.

### 2.2 `method`

```json
{
  "node_id": "call",
  "node_type": "method",
  "config": {
    "method_id": "core.log",
    "method_version": "1.0.0",
    "inputs": { "message": "hi", "data": { "$ref": "input" } },
    "timeout": 10,
    "retry": { "max_attempts": 3, "delay_seconds": 1, "backoff": "fixed", "retry_on": ["execution_error", "timeout"] }
  }
}
```

| Key | Constraint |
| --- | --- |
| `method_id` | Required, `^[A-Za-z0-9_.-]{1,255}$` |
| `method_version` | Required, `x.y.z` |
| `inputs` | Optional object (default `{}`); values support nested `$ref`; resolved value must be an object (otherwise `EXPRESSION_TYPE_ERROR`) |
| `timeout` | Optional positive number of seconds; defaults to method metadata `timeout` |
| `retry` | Optional object: `max_attempts` (integer ≥ 1), `delay_seconds` (≥ 0), `backoff` (`fixed`/`exponential`), `retry_on` (only `execution_error` / `timeout`); overrides method `retry_policy` |

Method nodes **must not** contain implementation-detail fields; any hit reports `FORBIDDEN_FIELD`: `plugin_id`, `plugin`, `plugin_version`, `provider`, `provider_id`, `provider_version`, `python_path`, `module`, `function`, `handler`, `file`, `class`, `entrypoint`, `import`. Tasks reference methods only through `method_id + method_version`.

Runtime:
- Inputs are resolved from `inputs` and passed to the method; if they violate the method `input_schema`, the node fails with `METHOD_INPUT_INVALID` and is **not retried**.
- If the method output is not JSON-serializable or violates `output_schema`, the node fails with `METHOD_OUTPUT_INVALID` and is **not retried**.
- Failure classes: `business_error` never retries; `execution_error` / `timeout` may retry when the retry policy and side-effect constraints allow (see `docs/architecture.md` §5.2–5.3).
- On success, node output is the method return value, referenced as `nodes.<node_id>.output`.

### 2.3 `condition.if`

```json
{ "node_id": "check", "node_type": "condition.if",
  "config": { "expression": { "operator": "gte", "left": { "$ref": "input.amount" }, "right": 100 } } }
```

`expression` is required (condition expression, see §3). Evaluation must yield a boolean; otherwise the node fails with `EXPRESSION_TYPE_ERROR`. Node output is `{"result": true|false, "port": "true"|"false"}`, and the flow continues on the `true` or `false` port (both ports must have outgoing edges).

### 2.4 `condition.case`

```json
{
  "node_id": "bucket",
  "node_type": "condition.case",
  "config": {
    "expression": { "$ref": "input.amount" },
    "cases": [
      { "case_id": "zero", "operator": "eq", "value": 0 },
      { "case_id": "small", "operator": "lt", "value": 50 }
    ],
    "default": true
  }
}
```

- `expression`: required; any value expression (usually `$ref`) used as the left operand.
- `cases`: required non-empty array; each item is `{case_id, operator, value}`. `case_id` matches `^[A-Za-z_][A-Za-z0-9_-]*$`, must not be `default`, and must be unique in the array. `operator` is a binary comparison operator; `value` supports `$ref`.
- `default`: optional; when present must be boolean.
- Cases are evaluated in order; the first matching `case_id` is the outlet port; if none match, the `default` port is taken. All `case_id` ports and the `default` port must have outgoing edges.
- Output: `{"matched": "<case_id>" | "default", "port": "<same as matched>"}`.

### 2.5 `loop`

```json
{
  "node_id": "each_item",
  "node_type": "loop",
  "config": {
    "mode": "for_each",
    "collection": { "$ref": "input.items" },
    "item_variable": "item",
    "index_variable": "index",
    "max_iterations": 50
  }
}
```

| Key | Constraint |
| --- | --- |
| `mode` | Required. Legacy accepts `for_each`. [dc1 loops](architecture.md) also accept `while` and `do_while` |
| `collection` | Required for `for_each`. Must resolve to an array at runtime, otherwise node fails `EXPRESSION_TYPE_ERROR` |
| `item_variable` / `index_variable` | Optional valid identifiers (default `item` / `index`, semantic only; context is read via `loop.item` / `loop.index`) |
| `max_iterations` | Required integer ≥ 1; effective limit = `min(max_iterations, ENGINE_MAX_LOOP_ITERATIONS)` |

Ports: `body` (iteration body entry) and `done` (continue after traversal). In legacy Tasks, nodes inside the body must return to the loop node through an edge with `target_port="body_return"` (otherwise publish validation reports `LOOP_BODY_NO_RETURN`); `body_return` edges may only appear inside that loop's iteration body (otherwise `INVALID_BODY_RETURN`).

Runtime:
- Empty `collection`: the node succeeds immediately with output `{"items": [], "count": 0, "iterations": []}` and continues via `done`.
- More items than the effective limit: node fails `LOOP_LIMIT_EXCEEDED`, and the Run fails.
- Each iteration executes the `body` subgraph in an isolated scope with context `loop = {"item": <current item>, "index": <index>, "nodes": {<iteration node outputs/errors>}}`; each leaf node in each iteration creates its own `node_executions` record (`scope_key` includes loop and iteration).
- A node failure inside an iteration marks the loop node failed and propagates upward; the Run fails.
- After all iterations succeed, output is `{"items": [<last node output of each iteration>...], "count": <iterations>, "iterations": [{"index", "item", "nodes": {"<node_id>": {"status", "output", "error"?}}}, ...]}`; the flow continues via `done`.

### 2.6 `parallel` and `parallel.join`

```json
{
  "node_id": "fork", "node_type": "parallel",
  "config": {
    "branches": [
      { "branch_id": "billing", "entry_node_id": "bill_order" },
      { "branch_id": "notification", "entry_node_id": "notify_user" }
    ],
    "failure_policy": "continue"
  }
},
{ "node_id": "join", "node_type": "parallel.join",
  "config": { "parallel_id": "fork", "wait_policy": "all" } }
```

`parallel` config:
- `branches`: required array with at least 2 items; each `{branch_id, entry_node_id}`. `branch_id` matches `^[A-Za-z0-9_.-]{1,64}$` and is unique; `entry_node_id` must exist (`UNKNOWN_NODE_REF` otherwise).
- `failure_policy`: optional `continue` (default) or `fail_fast`.
- Outlet ports are each `branch_id`; each branch entry node connects with `source_port=<branch_id>`.

`parallel.join` config:
- `parallel_id`: required; must reference a `parallel` node (otherwise `INVALID_PARALLEL_REF`).
- `wait_policy`: optional; DuraCron supports only `"all"` (other values: `UNSUPPORTED_VALUE`).
- Each `parallel` has exactly one matching join (missing: `PARALLEL_JOIN_MISSING`; multiple: `MULTIPLE_PARALLEL_JOINS`).
- Branch nodes terminate the branch through an edge with `target=<join>` and `target_port=<branch_id>` (`BRANCH_NOT_JOINED` if a branch has no path to the join); join incoming `target_port` must be one of its `branch_id`s (`INVALID_TARGET_PORT`); paths from outside the branches into the join report `CROSS_SCOPE_JOIN`.

Runtime:
- All branches start concurrently and execute independently; the join waits until all branches reach a terminal state.
- Branch terminal states: `completed` (reached the join), `failed` (a node in the branch failed), `cancelled`.
- Join output: `{"branches": {"<branch_id>": {"status", "output", "error"}}, "failed_branches": [...], "failure_policy": "continue"|"fail_fast"}`.
- `continue`: a single branch failure does not fail the Run; failure details appear in `branches.<id>.error` / `failed_branches`, and later nodes can branch on the context.
- `fail_fast`: when any branch fails, other running branches become `cancelling`: unclaimed jobs are cancelled, branch leaf nodes become `cancelled` (error `PARALLEL_FAIL_FAST_CANCELLED`), and running cooperative methods exit after observing cancellation. The join still succeeds and outputs complete `branches`/`failed_branches`, but leaves a latent failure `PARALLEL_BRANCH_FAILED`: if the flow reaches `end` without passing through a `condition.if` / `condition.case` (an explicit error-handling decision point), the Run fails with `PARALLEL_BRANCH_FAILED`. Passing any condition node clears the latent failure and follows that condition's branch.

### 2.7 `subflow`

```json
{
  "node_id": "call_child",
  "node_type": "subflow",
  "config": {
    "task_id": "subflow_child",
    "task_version": "1.0.0",
    "input_mapping": { "text": { "$ref": "input.text" } },
    "output_mapping": { "result": "processed_text" },
    "failure_policy": "handle_error"
  }
}
```

| Key | Constraint |
| --- | --- |
| `task_id` | Required Task identifier |
| `task_version` | Required `x.y.z` |
| `input_mapping` | Optional object (default `{}`), supports `$ref`; resolved value must be an object and becomes the child Run input (validated against the child Task `input_schema`) |
| `output_mapping` | Optional object `{parent_output_field: child_output_dot_path}`; values must be non-empty strings |
| `failure_policy` | Optional `fail_parent` (default) or `handle_error` |

Ports: `out`; when `failure_policy=handle_error`, an `error` port is also required.

Runtime:
- Creates an independent child Run: `trigger_source=subflow`, `trigger_ref=<parent run id>`, `parent_run_id=<parent run id>`, `subflow_depth=<parent depth + 1>`; the parent node waits for the child to terminate (parent Run is `waiting`, a non-terminal state).
- Child success: node succeeds. With `output_mapping`, output is `{parent_field: value looked up by path in child output (missing -> null)}`; without `output_mapping`, output is the child output object itself. Flow continues via `out`.
- Child failure/cancellation: node is marked `failed` with error object `{code, message, details, child_run_id}` (`code` is the child error code, otherwise `SUBFLOW_FAILED` / `SUBFLOW_CANCELLED`). With `handle_error`, the flow continues via `error` (parent Run does not fail); with `fail_parent`, the failure propagates upward.
- Cancelling the parent Run recursively cancels active/resumable child Runs; a cancelled child makes the subflow node end as `cancelled`.
- Runtime depth/cycle protections (`SUBFLOW_DEPTH_EXCEEDED` / `SUBFLOW_CYCLE_DETECTED`) follow the same `failure_policy`.

Publish validation: called versions must exist (`TASK_VERSION_NOT_FOUND`) and be `published` (`TASK_VERSION_NOT_PUBLISHED`); call chains must not contain cycles (`SUBFLOW_CYCLE_DETECTED`); nesting depth must not exceed `min(settings.max_execution_depth or engine limit, ENGINE_MAX_SUBFLOW_DEPTH)` (`SUBFLOW_DEPTH_EXCEEDED`).

### 2.8 `response`

```json
{
  "node_id": "respond",
  "node_type": "response",
  "config": {
    "status_code": 200,
    "headers": { "Content-Type": "application/json" },
    "body": { "success": true, "data": { "sku": { "$ref": "nodes.query.output.sku" } }, "error": null }
  }
}
```

| Key | Constraint / default |
| --- | --- |
| `status_code` | Optional integer 100–599 (supports `$ref`), default `200` |
| `headers` | Optional object (supports `$ref`), default `{"Content-Type": "application/json"}`; each resolved value is converted to string |
| `body` | Optional any value (supports `$ref`), default `{}` |

- Leaf node (creates a Job); on success outputs `{"status_code", "headers", "body"}`.
- Publish validation: when a `response` node exists, `trigger_types` must include `api` or `webhook`, otherwise `RESPONSE_NODE_REQUIRES_HTTP_TRIGGER`.
- Runtime (see `docs/api.md` §2.6 response commit rules):
  - No response committed yet and trigger source is `api`/`webhook`: commit the response in the same transaction (`response_source=response_node`), succeed the node, and continue; the webhook returns immediately while the Run continues in the background.
  - A `default_timeout` response was already committed: the node is marked `skipped` (error `HTTP_RESPONSE_ALREADY_SENT`) and the flow continues.
  - Another Response node already committed the response: the node fails with `RESPONSE_ALREADY_COMMITTED` and the Run fails.
  - Trigger source is not `api`/`webhook` (e.g. `schedule`, `subflow`): the node fails with `RESPONSE_NODE_REQUIRES_HTTP_TRIGGER`, the Run fails, and no response is committed.
- Each HTTP request commits at most one response; without a Response node, the Run's terminal transaction commits a default response (`default_success` / `default_error`).

### 2.9 `start` and `end`

- `start`: `config` must be `{}`; exactly one exists (missing -> `ENTRY_NODE_INVALID`, multiple -> `MULTIPLE_START_NODES`); `entry_node_id` must point to it; no incoming edges (`INVALID_TARGET`); must have one `out` edge.
- `end`: `config` allows only `output_mapping` (optional object; values support `$ref`). Without `output_mapping`, output is the previous node's output (or `{}` if none); with `output_mapping`, output is the resolved object. Multiple `end` nodes are allowed (conditional branches end separately); Run output is that of the `end` actually reached. `end` is not allowed inside a loop iteration body or parallel branch (`END_IN_CONTROL_SCOPE`) and must have no outgoing edges.

## 3. Expressions and Context

### 3.1 `$ref` Syntax

Anywhere runtime data is read, use `{"$ref": "<path>"}`; the object must contain only the `$ref` key (otherwise `EXPRESSION_INVALID`).

- Paths are `.`-separated segments matching `^[A-Za-z0-9_-]+$`, with no whitespace or empty segments.
- Array index segments (non-negative integers, e.g. `input.items.0.value`) are supported.
- Roots and allowed forms:

| Root | Description | Examples |
| --- | --- | --- |
| `input` | Run input object | `input.order_id`, `input` |
| `run` | Only `run.id`, `run.parent_id` | `run.id` |
| `nodes` | Visible node results in the current scope: `nodes.<node_id>.output...`, `nodes.<node_id>.error...` | `nodes.query.output.quantity`, `nodes.call_child.error` |
| `loop` | Available only inside a loop iteration body: `loop.item`, `loop.index`, `loop.nodes.<node_id>.output` | `loop.item.value` |
| `subflow` | Available only immediately after the completed/failed subflow node: `subflow.output...`, `subflow.error...` (referring to the latest subflow node) | `subflow.output.result` |
| `parallel` | After a parallel fork, read by branch: `parallel.<branch_id>.output`, `parallel.<branch_id>.error`, `parallel.<branch_id>.nodes.<node_id>.output` | `parallel.billing.output` |

- Missing runtime paths fail the node with `CONTEXT_REF_NOT_FOUND` (HTTP 500-class error object; not retried).
- Structural validation: unknown roots, `nodes`/`loop`/`parallel` with fewer than two segments, `run` other than `id`/`parent_id`, etc. report `EXPRESSION_INVALID`.
- `$ref` may be nested inside object/array literals and is resolved recursively; values without `$ref` are literals.

Context visibility follows the scope stack: nodes that have produced results in the root or iteration/branch scope appear in `nodes`; inside parallel branches, only the current branch and outer committed node results are visible.

### 3.2 Condition Expressions

`condition.if` `expression` and `condition.case` `cases[].value` use an allowlisted operator set; arbitrary code is never executed.

```json
{ "operator": "and", "operands": [
  { "operator": "gte", "left": { "$ref": "input.amount" }, "right": 100 },
  { "operator": "not", "operand": { "operator": "is_null", "left": { "$ref": "input.coupon" } } }
] }
```

| Category | Operators | Shape |
| --- | --- | --- |
| Binary comparison | `eq` `ne` `gt` `gte` `lt` `lte` `in` `not_in` `contains` `starts_with` `ends_with` | `{operator, left, right}` |
| Unary null check | `is_null` `not_null` | `{operator, left}` |
| Logical | `not` | `{operator, operand: <expression>}` |
| Logical | `and` `or` | `{operator, operands: [<expression>, ...]}` (non-empty array) |

Evaluation rules:
- Operands resolve `$ref` first; other values are used as literals.
- `eq` / `ne`: strict type equality; booleans and numbers are not interchanged; numbers compare by value (`1 == 1.0`); arrays/objects compare recursively; mismatched types (unless one side is `null`) report `EXPRESSION_TYPE_ERROR`; `null` equals only `null`.
- `gt/gte/lt/lte`: both operands must be numbers or both strings; otherwise `EXPRESSION_TYPE_ERROR`.
- `in` / `not_in`: right operand must be an array; otherwise `EXPRESSION_TYPE_ERROR`.
- `contains`: left string (right must be a string substring), left array (right is an element, non-strict match), or left object (right is a key name string).
- `starts_with` / `ends_with`: both operands must be strings.
- `is_null` / `not_null`: test whether `left` is `null`.
- `and` short-circuits left to right, `or` short-circuits left to right, `not` negates.
- Expression structure is validated during draft validation (`EXPRESSION_INVALID`); type errors occur at runtime and fail the node with `EXPRESSION_TYPE_ERROR`.
- `condition.if` must evaluate to a boolean (all operators return booleans; otherwise `EXPRESSION_TYPE_ERROR`).

## 4. JSON Schema Subset

Task `input_schema` and Method/plugin manifest `input_schema`/`output_schema` share the same subset implementation (`app/task_engine/schema.py`):

- Supported keywords: `type` (`object`, `array`, `string`, `number`, `integer`, `boolean`, `null`, or an array of these), `properties`, `required`, `items`, `enum`, `additionalProperties` (boolean or schema), `minLength`, `maxLength`, `minimum`, `maximum`, `pattern`, `nullable`.
- Ignored keywords: `$ref`, `oneOf`/`anyOf`/`allOf`, `if`/`then`/`else`, `format`, `default`, `description`, `title`, `examples` (not used in validation; structure validation does not inspect their contents).
- `pattern` uses `re.fullmatch`.
- `integer` rejects booleans and floats; `number` rejects booleans.
- With `nullable: true`, a `null` value passes immediately.
- `additionalProperties: false` rejects keys not declared in `properties`.
- Structural validation (`validate_schema_structure`) checks valid `type` names, shapes of `properties`/`required`/`items`/`enum`/`additionalProperties`, compilable `pattern`, and numeric `minLength`/`maxLength`/`minimum`/`maximum`; violations report `INVALID_SCHEMA` during draft validation.

Run input validation: creating a Run (`POST /tasks/{task_id}/versions/{version}/run`, webhook, schedule) validates input against the Task `input_schema`; failure returns 422 `TASK_VALIDATION_ERROR` (`details[].code = "INPUT_SCHEMA_VIOLATION"`). Schedule create/update validates its `input` the same way. When no `input_schema` is declared (or it is `{}`), no input validation is performed.

## 5. Validation Rules

### 5.1 Draft Validation (`POST /tasks`, `PUT`, `POST /tasks/validate?mode=draft`)

- Top-level fields and types (§1), `settings` keys/values, valid unique `trigger_types`, `metadata` is an object.
- Non-empty `nodes`; each node has a valid unique `node_id`, supported `node_type`, object `config` containing only allowed keys for that type.
- Method nodes reject implementation-detail fields (`FORBIDDEN_FIELD`); `retry_on` allows only `execution_error`/`timeout`.
- Edge source/target exist, fields valid, no duplicate edges.
- Structural checks for all `$ref`, `expression`, `cases`, `output_mapping` (end/subflow), and loop/subflow/parallel configs.
- Errors are returned as details `[{node_id, field, code, message, ...}]` wrapped in 422 `TASK_VALIDATION_ERROR`.

### 5.2 Publish Validation (`publish`, `/tasks/validate?mode=publish`; not repeated before run)

After draft validation passes, constrained graph structure (`validate_graph`) and external references are checked:

| Category | Rule / detail code |
| --- | --- |
| Entry | Exactly one `start`; `entry_node_id` must point to it (`ENTRY_NODE_INVALID`, `MULTIPLE_START_NODES`) |
| Reachability | All nodes must be reachable from `start` (`UNREACHABLE_NODE`) |
| Outlet completeness | Every allowed outlet of every node must have an edge (`MISSING_OUTLET`); each outlet may have only one edge (`DUPLICATE_OUTLET`); `source_port` must belong to the node's allowed ports (`INVALID_PORT`) |
| Target ports | `start` cannot be a target (`INVALID_TARGET`); ordinary nodes accept only `target_port="in"`; loops accept `in`/`body_return` and dc1 adds `continue`/`break`; joins accept only their `branch_id`s (`INVALID_TARGET_PORT`) |
| Controlled loops | For legacy Tasks, only loops may form cycles via `body`/`body_return`; other cycles report `BACK_EDGE_NOT_ALLOWED`; a loop body must have a `body_return` edge (`LOOP_BODY_NO_RETURN`), and `body_return` edges may only originate inside that loop's iteration body (`INVALID_BODY_RETURN`) |
| Scopes | Nodes cannot be shared across or escape scopes (`SCOPE_ESCAPE`); `end` is not allowed inside a loop iteration body or parallel branch (`END_IN_CONTROL_SCOPE`); `parallel.join` must be reachable only from its parallel's branches (`CROSS_SCOPE_JOIN`) |
| Parallel | Each `parallel` needs exactly one join (`PARALLEL_JOIN_MISSING` / `MULTIPLE_PARALLEL_JOINS`); every branch must reach the join (`BRANCH_NOT_JOINED`) |
| Methods | Every method node's `method_id@method_version` must resolve in the registry (`METHOD_NOT_FOUND`, `METHOD_VERSION_NOT_FOUND`, `METHOD_DISABLED`; at publish the method must be `available` and its provider loaded) |
| Response | When a `response` node exists, `trigger_types` must include `api` or `webhook` (`RESPONSE_NODE_REQUIRES_HTTP_TRIGGER`) |
| Subflow | Called Task versions exist and are published; no call cycles; depth within limits (see §2.7) |

On successful publish, each method node's `(method_id, method_version)` is recorded as a version dependency (`task_version_dependencies`) and `definition_hash = sha256:<hex>` is computed. Published versions are immutable; `deprecate` transitions `published -> deprecated` (idempotent). Subflow callees must be `published` during publish validation, so newly published Tasks cannot reference `deprecated` versions (`TASK_VERSION_NOT_PUBLISHED`); deprecated versions remain readable/exportable and remain protected by plugin dependency rules.

## 6. Runtime Output Summary

- **Visible node results**: each successful node writes `nodes.<id>.output`; failed nodes write `nodes.<id>.error` (`{code, message, details, ...}`). Unexecuted nodes (untaken branches, empty loop bodies) have no output and no `node_executions` records.
- **Control node outputs**: `condition.if` -> `{result, port}`; `condition.case` -> `{matched, port}`; `loop` -> `{items, count, iterations}`; `parallel.join` -> `{branches, failed_branches, failure_policy}`; `method` -> method output; `response` -> `{status_code, headers, body}`; `subflow` -> mapped subflow output; `end` -> resolved `output_mapping` or previous node output.
- **Run output**: the output of the reached `end` node (the resolved `output_mapping`; without `output_mapping`, the previous node's output or `{}`). If the output is not an object, it is stored as JSON as-is; core does not enforce Task `output_schema` at runtime.
- **Node execution limit**: if executions in one Run (including control nodes and per-iteration/retry execution records) exceed `settings.max_nodes_executed` (default `default_max_nodes_executed=1000`), the Run fails with `MAX_NODES_EXECUTED`.
- **Run timeout**: `settings.timeout` (default `ENGINE_DEFAULT_TIMEOUT=300` seconds) determines `run_timeout_at`; on expiry Recovery marks the Run `failed` (`RUN_TIMEOUT`).
- **Leaf nodes (`method`/`response`)**: each execution creates one `execution_jobs` record and one `node_executions` record; retries reuse the same `execution_id`, increment `attempts` and Job `lease_version`; completed nodes are never re-executed.

## 7. Examples

`examples/tasks/` contains complete importable examples:

| File | Demonstrates |
| --- | --- |
| `simple_echo.json` | Minimal `start -> method(core.log) -> end` |
| `if_case_routing.json` | `condition.if` + `condition.case` (`eq`/`lt`/`default`) and `end.output_mapping` |
| `loop_items.json` | `for_each` loop: `loop.item`/`loop.index`, `body`/`body_return`/`done`, result aggregation |
| `parallel_fanout.json` | Two parallel branches + `parallel.join` reading `branches.*` |
| `subflow_child.json` / `subflow_parent.json` | Subflow call, `output_mapping`, and the `error` port with `failure_policy=handle_error` |
| `scheduled_report.json` | `trigger_types=["schedule"]`, `run.id` reference |
| `plugin/inventory_webhook.json` | `trigger_types=["webhook"]`, plugin methods `inventory.query`/`inventory.update`, early Response commit with background continuation, node-level `retry` |

Import and publish:

```bash
curl -s -X POST http://127.0.0.1:8000/tasks -H 'Content-Type: application/json' -d @examples/tasks/loop_items.json
curl -s -X POST http://127.0.0.1:8000/tasks/loop_items/versions/1.0.0/publish
curl -s -X POST http://127.0.0.1:8000/tasks/loop_items/versions/1.0.0/run \
  -H 'Content-Type: application/json' -d '{"input":{"items":[{"value":1},{"value":2}]}}'
```

(`examples/tasks/plugin/inventory_webhook.json` requires the `inventory@1.0.0` plugin to be enabled; `scripts/seed_examples.py` uploads and enables it automatically.)

See [Response kit and workflow examples](response_kit_walkthrough.md).
