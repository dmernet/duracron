# Task Examples: Copy-Ready JSON

Every example below is a complete, valid task definition. Copy the JSON and load it in any of three ways:

1. **Console (recommended)**: open [Tasks](http://127.0.0.1:8080/console/tasks) → **New task**, paste the JSON, then **Validate → Publish → Run**.
2. **Examples page**: the bundled examples (`simple_echo`, `if_case_routing`, `loop_items`, `parallel_fanout`, `step_data_passing`, `subflow_parent`/`subflow_child`, `scheduled_report`) are browsable with copy/download buttons at [Examples](http://127.0.0.1:8080/examples/); the Console's Examples guide can also clone them into drafts in one click when connected.
3. **HTTP API**:

```bash
curl -s http://127.0.0.1:8000/api/v1/tasks/drafts \
  -H 'Authorization: Bearer '"$ENGINE_ADMIN_TOKEN" \
  -H 'Content-Type: application/json' \
  --data-binary @simple_echo.json
```

A draft must pass validation before publishing; publishing freezes the version and makes it immutable. Trigger types decide where a task can run from: `api` (management API or tester), `webhook` (bound routes), `schedule` (cron), `subflow` (parent tasks).

These examples use only built-in methods. Plugin-based examples (inventory webhook, restock, low-stock report) live under `tools/examples/tasks/plugin/` and are covered by the [Response kit walkthrough](response_kit_walkthrough.md) and [Plugin development](plugin_dev.md).

## Simple echo — webhook shape and early response

Accepts API or webhook input, reshapes it with `core.json_transform`, commits an HTTP 200 Response node, and keeps working after the caller left (audit log). The minimal first task — start here.

```json
{
  "task_id": "simple_echo",
  "name": "Simple echo (HTTP / API)",
  "version": "1.0.0",
  "description": "Receives API or Webhook input, reshapes it with core.json_transform and commits an HTTP Response node.",
  "input_schema": {
    "type": "object",
    "properties": {
      "message": { "type": "string" },
      "body": { "type": "object" }
    }
  },
  "output_schema": {},
  "entry_node_id": "start",
  "trigger_types": ["api", "webhook"],
  "settings": { "timeout": 60 },
  "metadata": { "example": true, "category": "webhook-response" },
  "nodes": [
    { "node_id": "start", "node_type": "start", "config": {} },
    {
      "node_id": "shape",
      "node_type": "method",
      "name": "Extract common fields",
      "config": {
        "method_id": "core.json_transform",
        "method_version": "1.0.0",
        "inputs": {
          "data": { "$ref": "input" },
          "mapping": {
            "message": "message",
            "order_id": "body.order_id",
            "client": "headers.X-Client"
          }
        }
      }
    },
    {
      "node_id": "respond",
      "node_type": "response",
      "name": "Return HTTP response",
      "config": {
        "status_code": 200,
        "headers": { "Content-Type": "application/json" },
        "body": {
          "success": true,
          "data": { "echo": { "$ref": "nodes.shape.output" } },
          "error": null
        }
      }
    },
    {
      "node_id": "audit",
      "node_type": "method",
      "name": "Audit log after response",
      "config": {
        "method_id": "core.log",
        "method_version": "1.0.0",
        "inputs": {
          "message": "echo responded",
          "data": { "$ref": "nodes.shape.output" }
        }
      }
    },
    { "node_id": "end", "node_type": "end", "config": {} }
  ],
  "edges": [
    { "source": "start", "source_port": "out", "target": "shape", "target_port": "in" },
    { "source": "shape", "source_port": "out", "target": "respond", "target_port": "in" },
    { "source": "respond", "source_port": "out", "target": "audit", "target_port": "in" },
    { "source": "audit", "source_port": "out", "target": "end", "target_port": "in" }
  ]
}
```

## Passing data between steps

The smallest possible `$ref` chain: one node reshapes the run input, the next consumes `nodes.query.output`. Every node result lands under `nodes.<node_id>.output`, and downstream nodes read any field or the whole object.

```json
{
  "task_id": "step_data_passing",
  "name": "Pass data between steps with $ref",
  "version": "1.0.0",
  "description": "Minimal two-step example of cross-step data passing: the query step reshapes Run input into nodes.query.output, and the use step reads it via {\"$ref\": \"nodes.query.output...\"}.",
  "input_schema": {
    "type": "object",
    "required": ["order_id", "customer", "amount"],
    "properties": {
      "order_id": { "type": "string" },
      "customer": {
        "type": "object",
        "required": ["name"],
        "properties": { "name": { "type": "string" } }
      },
      "amount": { "type": "number" }
    }
  },
  "output_schema": { "type": "object" },
  "entry_node_id": "start",
  "trigger_types": ["api"],
  "settings": { "timeout": 60 },
  "metadata": { "example": true, "category": "data-passing" },
  "nodes": [
    { "node_id": "start", "node_type": "start", "config": {} },
    {
      "node_id": "query",
      "node_type": "method",
      "name": "Reshape Run input",
      "config": {
        "method_id": "core.json_transform",
        "method_version": "1.0.0",
        "inputs": {
          "data": { "$ref": "input" },
          "mapping": {
            "order_id": "order_id",
            "customer": "customer.name",
            "amount": "amount"
          }
        }
      }
    },
    {
      "node_id": "use",
      "node_type": "method",
      "name": "Consume previous step output",
      "config": {
        "method_id": "core.json_transform",
        "method_version": "1.0.0",
        "inputs": {
          "data": {
            "order": { "$ref": "nodes.query.output" },
            "order_id": { "$ref": "nodes.query.output.order_id" },
            "amount": { "$ref": "nodes.query.output.amount" }
          },
          "mapping": {
            "reference": "order_id",
            "total": "amount",
            "customer": "order.customer"
          }
        }
      }
    },
    {
      "node_id": "end",
      "node_type": "end",
      "config": {
        "output_mapping": { "result": { "$ref": "nodes.use.output" } }
      }
    }
  ],
  "edges": [
    { "source": "start", "source_port": "out", "target": "query", "target_port": "in" },
    { "source": "query", "source_port": "out", "target": "use", "target_port": "in" },
    { "source": "use", "source_port": "out", "target": "end", "target_port": "in" }
  ]
}
```

## IF / CASE routing

Two structured-condition nodes in one flow: `condition.if` routes big amounts to manual review, and `condition.case` buckets the rest (`zero` / `small` / `default`). Each branch output merges into the same `end` node.

```json
{
  "task_id": "if_case_routing",
  "name": "IF / CASE routing",
  "version": "1.0.0",
  "description": "Demonstrates condition.if (>= 100 -> manual review) then condition.case on the amount bucket.",
  "input_schema": {
    "type": "object",
    "required": ["amount"],
    "properties": {
      "amount": { "type": "number", "minimum": 0 },
      "currency": { "type": "string", "enum": ["CNY", "USD"] }
    }
  },
  "entry_node_id": "start",
  "trigger_types": ["api"],
  "nodes": [
    { "node_id": "start", "node_type": "start", "config": {} },
    {
      "node_id": "check_amount",
      "node_type": "condition.if",
      "config": {
        "expression": { "operator": "gte", "left": { "$ref": "input.amount" }, "right": 100 }
      }
    },
    {
      "node_id": "review_bucket",
      "node_type": "condition.case",
      "config": {
        "expression": { "$ref": "input.amount" },
        "cases": [
          { "case_id": "zero", "operator": "eq", "value": 0 },
          { "case_id": "small", "operator": "lt", "value": 50 }
        ],
        "default": true
      }
    },
    {
      "node_id": "manual_review",
      "node_type": "method",
      "config": {
        "method_id": "core.log",
        "method_version": "1.0.0",
        "inputs": { "message": "manual review required", "data": { "$ref": "input" } }
      }
    },
    {
      "node_id": "auto_approve",
      "node_type": "method",
      "config": {
        "method_id": "core.log",
        "method_version": "1.0.0",
        "inputs": { "message": "auto approved", "data": { "$ref": "input" } }
      }
    },
    {
      "node_id": "mark_zero",
      "node_type": "method",
      "config": {
        "method_id": "core.log",
        "method_version": "1.0.0",
        "inputs": { "message": "zero amount" }
      }
    },
    {
      "node_id": "mark_small",
      "node_type": "method",
      "config": {
        "method_id": "core.log",
        "method_version": "1.0.0",
        "inputs": { "message": "small amount" }
      }
    },
    {
      "node_id": "mark_regular",
      "node_type": "method",
      "config": {
        "method_id": "core.log",
        "method_version": "1.0.0",
        "inputs": { "message": "regular amount" }
      }
    },
    {
      "node_id": "end",
      "node_type": "end",
      "config": { "output_mapping": { "amount": { "$ref": "input.amount" }, "currency": { "$ref": "input.currency" } } }
    }
  ],
  "edges": [
    { "source": "start", "target": "check_amount" },
    { "source": "check_amount", "source_port": "true", "target": "manual_review" },
    { "source": "check_amount", "source_port": "false", "target": "review_bucket" },
    { "source": "review_bucket", "source_port": "zero", "target": "mark_zero" },
    { "source": "review_bucket", "source_port": "small", "target": "mark_small" },
    { "source": "review_bucket", "source_port": "default", "target": "mark_regular" },
    { "source": "auto_approve", "target": "end" },
    { "source": "manual_review", "target": "auto_approve" },
    { "source": "mark_zero", "target": "end" },
    { "source": "mark_small", "target": "end" },
    { "source": "mark_regular", "target": "end" }
  ]
}
```

## Loop over items

`for_each` loop with per-iteration scope: each iteration sees `loop.item` and `loop.index`, returns one result via `body_return`, and the loop node aggregates everything into `nodes.each_item.output` (`items`, `count`, `iterations`).

```json
{
  "task_id": "loop_items",
  "name": "Loop over items",
  "version": "1.0.0",
  "description": "for_each loop over input.items; each iteration reshapes loop.item / loop.index and the loop output aggregates all iteration results.",
  "input_schema": {
    "type": "object",
    "required": ["items"],
    "properties": {
      "items": {
        "type": "array",
        "items": {
          "type": "object",
          "required": ["value"],
          "properties": { "value": { "type": "number" } }
        }
      }
    }
  },
  "entry_node_id": "start",
  "trigger_types": ["api"],
  "nodes": [
    { "node_id": "start", "node_type": "start", "config": {} },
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
    },
    {
      "node_id": "transform_item",
      "node_type": "method",
      "config": {
        "method_id": "core.json_transform",
        "method_version": "1.0.0",
        "inputs": {
          "data": { "item": { "$ref": "loop.item" }, "index": { "$ref": "loop.index" } },
          "mapping": { "value": "item.value", "position": "index" }
        }
      }
    },
    {
      "node_id": "summarize",
      "node_type": "method",
      "config": {
        "method_id": "core.json_transform",
        "method_version": "1.0.0",
        "inputs": {
          "data": { "$ref": "nodes.each_item.output" },
          "mapping": { "count": "count", "processed": "items" }
        }
      }
    },
    {
      "node_id": "end",
      "node_type": "end",
      "config": { "output_mapping": { "summary": { "$ref": "nodes.summarize.output" } } }
    }
  ],
  "edges": [
    { "source": "start", "target": "each_item" },
    { "source": "each_item", "source_port": "body", "target": "transform_item", "target_port": "in" },
    { "source": "transform_item", "source_port": "out", "target": "each_item", "target_port": "body_return" },
    { "source": "each_item", "source_port": "done", "target": "summarize", "target_port": "in" },
    { "source": "summarize", "source_port": "out", "target": "end", "target_port": "in" }
  ]
}
```

## Parallel fan-out / join

Two independent branches (billing + notification) start from one `parallel` node and meet at `parallel.join`. With `failure_policy: "continue"` a failing branch does not fail the run; the join output exposes per-branch `status`, `output` and `error`.

```json
{
  "task_id": "parallel_fanout",
  "name": "Parallel fan-out / join",
  "version": "1.0.0",
  "description": "Two parallel branches (billing + notification) join at parallel.join; the join output exposes per-branch status/output/error.",
  "input_schema": {
    "type": "object",
    "required": ["order_id"],
    "properties": { "order_id": { "type": "string" } }
  },
  "entry_node_id": "start",
  "trigger_types": ["api"],
  "nodes": [
    { "node_id": "start", "node_type": "start", "config": {} },
    {
      "node_id": "fork",
      "node_type": "parallel",
      "config": {
        "branches": [
          { "branch_id": "billing", "entry_node_id": "bill_order" },
          { "branch_id": "notification", "entry_node_id": "notify_user" }
        ],
        "failure_policy": "continue"
      }
    },
    {
      "node_id": "bill_order",
      "node_type": "method",
      "config": {
        "method_id": "core.json_transform",
        "method_version": "1.0.0",
        "inputs": { "data": { "order_id": { "$ref": "input.order_id" } }, "mapping": { "order_id": "order_id" }, "strict": true }
      }
    },
    {
      "node_id": "notify_user",
      "node_type": "method",
      "config": {
        "method_id": "core.log",
        "method_version": "1.0.0",
        "inputs": { "message": "notify user", "data": { "$ref": "input.order_id" } }
      }
    },
    {
      "node_id": "join",
      "node_type": "parallel.join",
      "config": { "parallel_id": "fork", "wait_policy": "all" }
    },
    {
      "node_id": "collect",
      "node_type": "method",
      "config": {
        "method_id": "core.json_transform",
        "method_version": "1.0.0",
        "inputs": {
          "data": { "$ref": "nodes.join.output" },
          "mapping": { "failed_branches": "failed_branches", "billing": "branches.billing", "notification": "branches.notification" }
        }
      }
    },
    {
      "node_id": "end",
      "node_type": "end",
      "config": { "output_mapping": { "branches": { "$ref": "nodes.collect.output" } } }
    }
  ],
  "edges": [
    { "source": "start", "target": "fork" },
    { "source": "fork", "source_port": "billing", "target": "bill_order", "target_port": "in" },
    { "source": "fork", "source_port": "notification", "target": "notify_user", "target_port": "in" },
    { "source": "bill_order", "source_port": "out", "target": "join", "target_port": "billing" },
    { "source": "notify_user", "source_port": "out", "target": "join", "target_port": "notification" },
    { "source": "join", "source_port": "out", "target": "collect", "target_port": "in" },
    { "source": "collect", "source_port": "out", "target": "end", "target_port": "in" }
  ]
}
```

## Subflow parent and child

The child task is an ordinary task whose `trigger_types` is `["subflow"]`. The parent calls `subflow_child@1.0.0` with `input_mapping`, picks fields back with `output_mapping`, and `failure_policy: "handle_error"` routes child failures to the `error` port instead of failing the parent. Publish the child first.

```json
{
  "task_id": "subflow_child",
  "name": "Subflow child",
  "version": "1.0.0",
  "description": "Child task called by subflow_parent; normalizes input.text and maps its final output.",
  "input_schema": {
    "type": "object",
    "required": ["text"],
    "properties": { "text": { "type": "string", "minLength": 1 } }
  },
  "entry_node_id": "start",
  "trigger_types": ["subflow"],
  "nodes": [
    { "node_id": "start", "node_type": "start", "config": {} },
    {
      "node_id": "normalize",
      "node_type": "method",
      "config": {
        "method_id": "core.json_transform",
        "method_version": "1.0.0",
        "inputs": { "data": { "text": { "$ref": "input.text" } }, "mapping": { "text": "text" }, "strict": true }
      }
    },
    {
      "node_id": "end",
      "node_type": "end",
      "config": {
        "output_mapping": { "processed_text": { "$ref": "nodes.normalize.output.text" } }
      }
    }
  ],
  "edges": [
    { "source": "start", "target": "normalize" },
    { "source": "normalize", "target": "end" }
  ]
}
```

```json
{
  "task_id": "subflow_parent",
  "name": "Subflow parent",
  "version": "1.0.0",
  "description": "Calls subflow_child@1.0.0 as an independent Child Run; failure_policy=handle_error routes child failures to the 'error' outlet.",
  "input_schema": {
    "type": "object",
    "required": ["text"],
    "properties": { "text": { "type": "string", "minLength": 1 } }
  },
  "entry_node_id": "start",
  "trigger_types": ["api"],
  "nodes": [
    { "node_id": "start", "node_type": "start", "config": {} },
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
    },
    {
      "node_id": "on_success",
      "node_type": "method",
      "config": {
        "method_id": "core.log",
        "method_version": "1.0.0",
        "inputs": { "message": "child succeeded", "data": { "$ref": "nodes.call_child.output" } }
      }
    },
    {
      "node_id": "on_error",
      "node_type": "method",
      "config": {
        "method_id": "core.log",
        "method_version": "1.0.0",
        "inputs": { "message": "child failed", "level": "error", "data": { "$ref": "nodes.call_child.error" } }
      }
    },
    {
      "node_id": "end",
      "node_type": "end",
      "config": { "output_mapping": { "result": { "$ref": "nodes.call_child.output.result" } } }
    },
    {
      "node_id": "end_error",
      "node_type": "end",
      "config": {
        "output_mapping": {
          "handled": true,
          "error": { "$ref": "nodes.call_child.error" }
        }
      }
    }
  ],
  "edges": [
    { "source": "start", "target": "call_child" },
    { "source": "call_child", "source_port": "out", "target": "on_success", "target_port": "in" },
    { "source": "call_child", "source_port": "error", "target": "on_error", "target_port": "in" },
    { "source": "on_success", "source_port": "out", "target": "end", "target_port": "in" },
    { "source": "on_error", "source_port": "out", "target": "end_error", "target_port": "in" }
  ]
}
```

## Scheduled report

A schedule-only task: cron binds to `subflow`-free `["schedule"]` triggers, waits briefly, writes a structured log and maps the run id into its output. Bind it through Console → Schedules (cron expression, time zone, catch-up and overlap policies).

```json
{
  "task_id": "scheduled_report",
  "name": "Scheduled report",
  "version": "1.0.0",
  "description": "Schedule-triggered task: waits briefly, writes a structured log and maps the Run id into its output.",
  "entry_node_id": "start",
  "trigger_types": ["schedule"],
  "settings": { "timeout": 30 },
  "nodes": [
    { "node_id": "start", "node_type": "start", "config": {} },
    {
      "node_id": "prepare",
      "node_type": "method",
      "config": {
        "method_id": "core.delay",
        "method_version": "1.0.0",
        "inputs": { "seconds": 0.2 }
      }
    },
    {
      "node_id": "report",
      "node_type": "method",
      "config": {
        "method_id": "core.log",
        "method_version": "1.0.0",
        "inputs": {
          "message": "scheduled report generated",
          "data": { "run_id": { "$ref": "run.id" } }
        }
      }
    },
    {
      "node_id": "end",
      "node_type": "end",
      "config": {
        "output_mapping": {
          "run_id": { "$ref": "run.id" },
          "report": { "$ref": "nodes.report.output" }
        }
      }
    }
  ],
  "edges": [
    { "source": "start", "target": "prepare" },
    { "source": "prepare", "target": "report" },
    { "source": "report", "target": "end" }
  ]
}
```

## Adapting an example: a checklist

1. Change `task_id` (and bump `version` when editing an existing published task — drafts edit freely).
2. Keep `entry_node_id`, node ids and edges consistent; every non-`start`/`end` node needs at least one incoming and one outgoing edge.
3. Replace placeholder methods (`core.log`) with real work: [`core.http_request`](api.md) for calls, `core.db_query`/`core.db_execute` for business.db, or your own plugin method.
4. Add `settings.timeout` and per-node `retry` where external calls happen; use `{"$ref": ...}` or [dc1 expressions](functions_expressions.md) to wire data.
5. **Validate** before publishing — the validator resolves every method version and checks graph, references and literals.
