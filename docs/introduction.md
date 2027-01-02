# What is DuraCron?

DuraCron is a **self-hosted, durable workflow engine** in a single Docker container. You describe a workflow as a versioned JSON **task**, publish it, and trigger it by webhook, HTTP API, cron schedule, subflow or an AI agent. DuraCron runs it on a built-in queue and workers, and persists every node result, checkpoint and follow-up job in SQLite — so runs survive restarts, and schedules keep firing even when the browser, the caller and the agent that created them are all offline.

## The 60-second mental model

| Concept | What it is |
| --- | --- |
| **Task** | A versioned JSON workflow definition: nodes, edges, input schema, settings. Publishing freezes the version — published versions are immutable. |
| **Run** | One execution of a published task version. Has a status (`pending/running/waiting/...`), input, output, per-node records and events. |
| **Method** | The unit of work a node calls: `core.http_request`, `core.json_transform`, `core.db_query`, `core.log`, or methods provided by plugins. |
| **Route** | Binds a webhook path + HTTP method to a published task. Callers get a fast HTTP response while the run continues in the background. |
| **Schedule** | Fires a task on a five-field cron expression in a named time zone, with catch-up and overlap policies. |
| **Signal** | Pauses a run (`waiting`) without occupying a worker until an external event resumes it — the primitive behind approval flows. |

Nodes are wired by edges over typed ports: `condition.if` branches on `true/false`, `condition.case` routes by value, `loop` iterates with a body, `parallel` fans out and `parallel.join` joins, `subflow` calls another versioned task, `response` commits the webhook's HTTP reply and lets the run continue.

## Core features

- **Durable execution** — node results, checkpoints and queued follow-up jobs commit in the same transaction. After a restart, the recovery loop resumes eligible work from SQLite. Execution is *at least once*; idempotency keys cover repeated deliveries.
- **Webhooks with instant responses** — commit a `response` node early, keep processing afterwards. Timeout and default-success/default-error commit rules are built in.
- **Cron schedules** — time-zone aware, with miss policy (catch up or skip) and overlap policy; schedule ticks are idempotent.
- **Versioned tasks** — drafts validate separately, publish freezes, routes and schedules stay pinned until you re-point them. Export/import gives you portable JSON.
- **Expression language (dc1)** — `${...}` interpolation, `$ref` references to `input`, `nodes.<id>.output`, loop items and more, plus a catalog of 86 built-in functions (`array.*`, `date.*`, `math.*`, `string.*`...) evaluated inline.
- **Plugin methods** — trusted Python packages add methods to the catalog; upload as a ZIP, enable/disable/uninstall with dependency checks. No sandbox: install only code you trust.
- **Business data** — a separate `business.db` for `core.db_query` / `core.db_execute`, isolated from the engine database.
- **Auditability** — every run keeps input, output, per-node attempts, events and a frozen dependency snapshot of the methods it used.
- **AI-agent friendly** — MCP server plus a documented management API, so an agent can draft, validate, publish and trigger tasks and then go offline while DuraCron keeps running the work.
- **Ops-light** — one process, SQLite (WAL), health probes, cooperative cancellation, run-timeout and recovery — no external queue or database to install.

## What is in the box

- **8000 · Engine** — FastAPI service: management API (`/api/v1/...`), webhook entrypoints (`/webhooks/...`), interactive docs at `/docs`.
- **8080 · Tools** — Console (tasks, runs, routes, schedules, plugins, database, tester), [Documents](/documents/), [Examples](/examples/), Debugger, Plugin Builder, Skills and MCP setup pages.
- **8090 · MCP** — Model Context Protocol endpoint for AI agents (workflow author profile).

## Where to go next

- [Quick start](quick_start.md) — first run in ten minutes.
- [How-to guides](how_to.md) — task recipes for the common patterns.
- [Use cases](use_cases.md) — what different roles build with it.
- [Mechanics and Q&A](mechanics.md) — how the pieces relate.
- [Full document map](../README.md#documentation) — all guides.
