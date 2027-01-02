# Use Cases: What DuraCron Is For

DuraCron is a **self-hosted durable workflow engine**. You describe a workflow as a versioned JSON task; DuraCron stores it, validates it, and keeps executing it — triggered by webhooks, HTTP API calls, cron schedules, subflows or an AI agent — even when the client that created it is offline. A single Docker container ships the engine, a built-in queue with workers, SQLite storage, a browser Console, and an MCP server so coding agents can author and operate workflows.

The core promise is **durability**: every node result, checkpoint and follow-up job is committed to SQLite in one transaction. Restart the container and in-flight runs recover from checkpoints; schedules keep firing; webhook callers still get their committed HTTP responses. Execution is at least once, with fencing tokens, idempotency keys and explicit side-effect confirmation.

## Who uses DuraCron, and for what

| Role | What you do with it |
| --- | --- |
| **Backend / platform engineer** | Replace glue scripts with versioned workflows: receive webhooks, fan out HTTP calls, retry with backoff, pause for approvals, and return early HTTP responses while work continues in the background. |
| **SaaS builder** | Use DuraCron as the execution substrate under your product: one task per tenant workflow, plugin methods for tenant-specific logic, business.db for tenant data, schedules for recurring jobs. You ship workflows; DuraCron runs them durably. |
| **AI / agent engineer** | Give your agent a durable hands-and-feet layer. The agent drafts a task over MCP and goes offline; DuraCron validates, publishes and runs it. Long AI jobs survive restarts; human-in-the-loop steps park as signals; every run keeps an auditable history. |
| **Data / integration engineer** | Cron extracts, loops with per-item state, parallel branches, joins, subflow reuse and an idempotent business database for results — a small, inspectable alternative to a full data orchestrator. |
| **Ops / SRE** | One container, SQLite files to back up, health and readiness endpoints, an audit log, run/event history, debug database views and per-route rate limits. No external queue or orchestrator to operate. |
| **Plugin developer** | Extend the method catalog with trusted Python packages: new `method_id@version` entries, expression functions, bundled tasks and routes — with uninstall/delete guards that protect running and published work. |

## Scenario: DuraCron as a SaaS foundation

A multi-tenant SaaS needs recurring, event-driven background work that must never silently die. DuraCron fits as the **execution layer** under your application:

- **Webhook ingestion per tenant**: bind a route per tenant (`/webhooks/<tenant>/<event>`), map the request into task input with `input_mapping`, answer the caller in milliseconds with a Response node, and keep processing (enrichment, persistence, notifications) in the background.
- **Recurring tenant jobs**: billing runs, digest emails, quota checks and report generation run on five-field cron expressions in each tenant's time zone, with catch-up and overlap policies you control.
- **Isolation through versioning**: every tenant workflow is a `task_id@version`. Publishing freezes the version; routes and schedules stay pinned until you move them. A bad deploy never mutates an in-flight run.
- **Where tenant state lives**: engine.db holds workflow metadata and run history; business.db (separate file) holds tenant business tables managed through bundle imports and `core.db_query` / `core.db_execute`. Back them up independently.
- **Custom logic without forking the engine**: tenant-specific steps become plugin methods. Upgrading a plugin publishes new task versions referencing the new `method_id@version`; old versions keep running on the exact provider they were published with (frozen dependency snapshots).
- **Operational ceiling to plan for**: DuraCron is a single instance with SQLite. It is an excellent foundation for hundreds of low/medium-throughput tenant workflows on one host; for heavy horizontal scaling you front it with ordinary load balancing per tenant shard and keep one data directory per instance.

## Scenario: AI task persistence and agent workflows

DuraCron gives AI agents something rare: **their work outlives their session**.

- **Draft offline, execute online**: an agent connects over MCP (port 8090) with the `workflow_author` profile, inspects available methods, drafts and validates a task, and saves it. A human reviews and publishes in the Console. No model is needed to *run* a published task unless a step explicitly calls one.
- **Long-running AI jobs survive restarts**: a pipeline of LLM calls, document conversions or scrapes can take hours. Checkpoints persist after every node, so a crashed container resumes where it stopped instead of restarting from zero.
- **Human-in-the-loop as a first-class state**: `core.wait_for_signal` parks a run without occupying a worker. An approval UI calls `POST /runs/{id}/signals` (with an idempotency key) to resume it — minutes or days later.
- **Agent-driven operations**: with the `read_only` profile, an agent can investigate failures ("find the latest failed run, identify the first failed node, explain which inputs to check") without being able to mutate anything.
- **Deterministic envelopes around non-deterministic models**: retries, timeouts, branching on model output (`condition.if` / `condition.case`), bounded loops and structured outputs (`core.json_schema_validate`) are engine semantics, not prompt instructions.

## Scenario catalogue

| Scenario | Building blocks | Example |
| --- | --- | --- |
| Order webhook with fast response | Route + Response node + background steps | `tools/examples/tasks/plugin/inventory_webhook.json` |
| Recurring report / billing | Schedule trigger, cron + timezone, catch-up policy | `tools/examples/tasks/scheduled_report.json` |
| Approval workflow | `core.wait_for_signal` + signals API + idempotency keys | [API reference](api.md) |
| Batch processing | `loop` with per-iteration state, `max_iterations`, collect | `tools/examples/tasks/loop_items.json` |
| Multi-step transformation | `core.json_transform` + `$ref` data passing | `tools/examples/tasks/step_data_passing.json` |
| Parallel calls with join | `parallel` + `parallel.join`, failure policies | `tools/examples/tasks/parallel_fanout.json` |
| Reusable sub-workflows | `subflow` nodes, versioned child tasks, depth limits | `tools/examples/tasks/subflow_parent.json` |
| Copy-ready task library | Full JSON sources to paste into the Console | [Task examples](task_examples.md) |
| Data shaping in-expressions | dc1 expression language + 80+ functions | [Expressions and functions](functions_expressions.md) |

## When DuraCron is *not* the right tool

- **High-throughput distributed orchestration** across many machines with shared state — DuraCron is deliberately single-instance SQLite.
- **Untrusted user code execution** — plugins are trusted in-process Python with no sandbox.
- **Long-lived stateful services** — DuraCron runs finite workflows; host your API elsewhere and call DuraCron for the durable parts.

For the mechanics behind these guarantees (plugin lifecycle, frozen providers, recovery), see [Mechanics and Q&A](mechanics.md); for storage and recovery internals, see [Architecture](architecture.md).
