# Roadmap and Extensibility Outlook

DuraCron today is a deliberately small, hard-edged core: one instance, SQLite, trusted in-process plugins, and a built-in durable execution backend. The extension points around that core are real contracts, not slogans — `ExecutionBackend`, `DatabaseBackend`, `BusinessDataAccess`, `PluginExecutionBackend`, `RateLimitBackend` and the method/function registries. This page records the direction the architecture already points in. Items are **outlook, not commitments**; the "extension path" column shows how each could land without breaking published tasks.

## 1. Official plugin ecosystem

The plugin SDK already covers methods, expression functions, bundled tasks, routes, schedules and business schemas/seeds. The natural next step is a set of **first-party, officially maintained plugins** that turn common integrations into installable packages:

| Plugin direction | What it would provide | Extension path today |
| --- | --- | --- |
| Relational databases — **MySQL / PostgreSQL** | `sql.query`, `sql.execute`, `sql.upsert` methods with pooled connections, transaction blocks and schema migration bundles for business tables. Connection secrets via the secret store. | Ship today as a plugin method package: a `mysql` or `postgres` plugin registering `mysql.query@1.0.0` etc. Tasks reference `method_id@version`, so adopting it is a publish-time decision per task. |
| Message queues — Kafka / RabbitMQ / NATS | `mq.publish`, `mq.consume`-as-signal bridging queue deliveries into runs. | Plugin methods now; consume-loops fit the wait/signal model (`core.wait_for_signal`). |
| LLM providers | `llm.chat`, `llm.embed` with per-provider retries, token accounting and artifact capture of raw responses. | Plugin methods today; pairs with checkpoints so long AI chains survive restarts. |
| Object storage — S3-compatible | `s3.put/get/presign`, artifact-backed large payloads. | Plugin methods; artifacts API already exists. |
| Notification channels — Email / webhook signers / IM bots | `notify.email`, `notify.webhook_signed` (HMAC via `core.hmac_sign` semantics). | Plugin methods today. |
| Scaffolding & distribution | A plugin registry/index format, semantic-version ranges in `function_versions` / dependency pins, signed ZIPs. | Plugin Builder and bundle imports are the base; version pinning already isolates providers. |

Design rule carried over from the current engine: **plugins provide implementations, tasks pin exact versions**. An official database plugin can ship weekly; a published task keeps running against the exact `mysql.query@1.2.0` it was validated with.

## 2. Durable execution backends

The single most requested evolution: running DuraCron's task model on top of an **external durable execution system**, e.g. Temporal, so the workflow history, timers and queue live in a battle-tested cluster while DuraCron keeps the authoring experience (Console, validation, MCP, plugins).

- **Contract today**: everything the durable path calls is declared in `app/execution/interface.py` (`submit_run`, `claim_job`, `commit_leaf_*`, `recover_*`, `cancel_run`, `resume_run`, streams capability, ...). The built-in backend is one implementation of that interface; a `TemporalExecutionBackend` would be another.
- **What maps cleanly**: task versions → workflow definitions; node jobs → activities; `core.delay`/schedule timers → durable timers; run state machine → workflow state; signals → Temporal signals; checkpoints → workflow history.
- **What needs design**: frozen dependency snapshots and side-effect confirmation are DuraCron semantics that must be preserved (deterministic provider pins per run); plugin invocation stays in-process, so workers would need plugin packages co-located — or plugin execution moves to its own out-of-process backend first (see below).
- **Interim out-of-process execution**: `ENGINE_PLUGIN_EXECUTION_BACKEND` is already a named contract. A `subprocess` or `container` backend — running plugin code outside the engine process — improves fault isolation without changing any task JSON, and is the natural stepping stone toward worker fleets.

## 3. Storage growth

| Direction | Why | Notes |
| --- | --- | --- |
| Pluggable engine storage (PostgreSQL for `engine.db`) | Multi-tenant SaaS at higher volume, managed backups, operational familiarity. | `DatabaseBackend` + `JobLeaseStore` already abstract transactions and guarded job mutations; the lease/fencing protocol (`lease_version`, `BEGIN IMMEDIATE`-equivalent) is the part any new backend must reproduce. |
| Business store expansion | `SqliteBusinessAdapter` is one `BusinessDataAccess`; the bundle plan capability (`plan_changes`, `transaction`, receipts) is the higher tier used by imports. | A Postgres business adapter would first implement `query`/`execute`, then the plan capability. |
| Checkpoint and event retention policies | Long-running SaaS workloads need retention windows, archiving to object storage and derived metrics. | Compression and `ENGINE_CHECKPOINT_KEEP` are the current levers. |

The compatibility rule stays: one data directory per instance; no shared SQLite across replicas. Any network database backend is what makes multi-replica *plausible*, and it arrives through the same factories — not a fork.

## 4. Scaling and topology

- **Per-tenant sharding**: today's honest answer is one instance per shard (host/tenant group) behind ordinary routing. Roadmap: first-class instance metadata and cross-instance run search so the Console can query a fleet read-only.
- **Worker separation**: splitting `WorkerPool` from the API process lets heavy runs scale independently of webhook latency. The backend interface already separates submission from claiming, which is the seam this grows along.
- **Rate limiting**: `InMemoryRateLimitBackend` resets on restart; a shared backend (Redis or the engine DB) is a drop-in `RateLimitBackend` for multi-process deployments.

## 5. Developer and agent experience

- ** richer task language surface**: more dc1 functions and loop shapes evolve the [expression layer](functions_expressions.md) without new node types; the parser's limits and strict typing stay.
- **Developer tools**: expression preview, field inspection and version-impact reports (see [Developer tools API](developer-tools.md)) are the base for task diffing, migration assistants and "publish what changed" flows.
- **Agent skills**: the bundled skills and MCP profiles (`read_only` / `workflow_author` / `operator`) point toward finer-grained scopes — per-task author grants, audit-first agent operations and richer failure-diagnosis tools.
- **Testing**: node tests already bypass the durable queue; a recorded-replay mode over `developer-tools` samples would let agents regression-test a draft against production-shaped inputs before publishing.

## Non-goals (kept by design)

- **Not a general compute platform**: no untrusted-code sandbox; plugins stay trusted Python.
- **Not a distributed database**: cross-instance strong consistency is out of scope; scaling comes from sharding and pluggable backends.
- **Not a message broker**: queues exist to serve runs; event subscriptions and signals cover integration, while high-throughput streaming belongs to dedicated systems upstream.

For the contracts behind each outlook item, see [Architecture — backend extensibility](architecture.md); for what ships today, see [Use cases](use_cases.md) and [Deployment](deployment.md).
