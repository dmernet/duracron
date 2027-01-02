# Nodes: How Tasks Are Built

A task is a compiled graph of **nodes** and **edges**. Blocks run top to bottom from `start` to `end`; every block has a `node_id`, and ports and edges are generated from the block structure. The engine executes the compiled definition — the JSON you author under Tasks → New task / Edit, with Validate checking it against the engine before publishing.

- **Task info** — identity, allowed triggers (`api` / `webhook` / `schedule` / `subflow`) and the run timeout (`settings.timeout`).
- **Input fields** — compiled into `input_schema`; read values as `input.<name>`.
- **Blocks** — Method, Response, If, Case, Loop, Parallel and Subflow; control blocks contain nested slots.
- **Output** — last step output (default) or a custom mapping assembled by the `end` node.

## Values, `$ref` and expressions

| Source | Syntax | Behavior |
| --- | --- | --- |
| Value | literal JSON | Sent as a constant. |
| Reference | `{"$ref": "path.to.value"}` | Resolved at runtime against the run context. |
| dc1 expression | `"${ … }"` string | Computed at runtime when the task enables `settings.expression_language: "dc1"`. |

`$ref` roots: `input`, `nodes.<id>.output` / `.error`, `loop.item` / `loop.index`, `parallel`, `subflow`, `run.id` / `run.parent_id`. Conditions use structured operators (`left`/`right` for binary, `operand` for `not`, `operands` for `and`/`or`) — or dc1 expressions when dc1 is enabled. Missing references fail at runtime with `CONTEXT_REF_NOT_FOUND`.

See [Expressions and functions](functions_expressions.md) for the full expression language and function catalog, and [Task examples](task_examples.md) for copy-ready definitions.

## Node types

| Node type | Purpose |
| --- | --- |
| `start` | Entry node. Every task starts here; triggers hand control to it. |
| `end` | Collects the task output via `output_mapping` (`$ref` expressions) and finishes the run. |
| `method` | Calls a registered method (core or plugin) with declared inputs. The workhorse node. |
| `response` | Returns an HTTP response body for webhook/API-triggered runs; the run continues afterwards. |
| `condition.if` | Branches on a structured condition (`left`/`right` + operator) or a dc1 expression when dc1 is enabled; emits `true`/`false` ports. |
| `condition.case` | Routes execution by matching a subject expression against ordered case values; unmatched input takes the `default` port. |
| `loop` | Iterates a collection (`for_each`) or a condition (`while` / `do_while` with state); the body runs once per item with `loop.item` / `loop.index` in scope. |
| `parallel` | Runs named branches concurrently; each branch starts at its `entry_node_id`. |
| `parallel.join` | Waits for the parallel branches (`wait_policy=all`) and merges their outputs with per-branch status. |
| `subflow` | Invokes another published task version as an independent child run, with input/output mapping and a failure policy. |

The live node types on your instance are listed by `GET /api/v1/meta` (`node_types`).

## Instance methods

Every `method` node pins a `method_id@version`. The methods available on your instance are listed under `GET /api/v1/methods` and browsable in the Console → Methods page (schemas, retry policies, side-effect and idempotency classes). Built-ins cover HTTP, JSON transformation, business-database access, files, hashing, delays and signals; plugins add more — see [Mechanics and Q&A](mechanics.md) for how provider pinning behaves across plugin lifecycle changes.

## Port and edge reference

Each node type exposes specific ports that edges connect (unspecified ports default to `out` → `in`):

| Node | Ports |
| --- | --- |
| `start` | out: `out` |
| `method`, `response`, `end` | out: `out` (failures propagate and fail the run) |
| `condition.if` | out: `true`, `false` |
| `condition.case` | out: one port per `case_id`, plus `default` |
| `loop` | out: `body` (into the body), `done` (after the loop); in: body nodes return via `body_return`, and may target `break` or `continue` |
| `parallel` | out: one port per `branch_id` |
| `parallel.join` | in: one port per `branch_id`; out: `out` |
| `subflow` | out: `out`; with `failure_policy: "handle_error"` also `error` |

Loop bodies connect the loop's `body` port to the first body node and route the last body node back to the loop's `body_return`; `done` continues the main flow.
