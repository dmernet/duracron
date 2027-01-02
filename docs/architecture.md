# DuraCron Architecture

This document describes the module boundaries, data model, execution and commit semantics, and recovery behavior of the single-instance core engine.

![DuraCron architecture: triggers feed RunService, which submits runs to the durable queue; workers run the FlowEngine against built-in and plugin methods; recovery and streams guard execution; engine.db and business.db persist all state](images/architecture.svg)

## 1. Modules and Dependencies

| Module | Responsibility | Dependency rules |
| --- | --- | --- |
| `app/core` | `Settings` (environment config), unified error codes and `EngineError`, logging, JSON/time/ID utilities | No dependency on business modules |
| `app/storage` | SQLite `Database` (WAL, `busy_timeout`, `BEGIN IMMEDIATE` transactions), SQLAlchemy Core table definitions, separate business DB `SqliteBusinessAdapter` | Depends only on `core` |
| `app/task_engine` | Task definition parsing (`TaskDefinition`), JSON Schema subset validation, two-stage draft/publish validation, TaskService (version state machine, export/import) | Validates methods via callbacks into the registry |
| `app/executor` | Constrained flow interpreter: tokens, edges, IF/CASE branches, loop scopes, parallel/join, subflow, response, checkpoint state `ExecutionState` | No direct DB access (pure functions plus hooks) |
| `app/methods` | Method contract (`BaseMethod` / `MethodContext` / error types), global `MethodRegistry`, built-in methods | Registry depends on DB; plugin references contain exact method and provider versions |
| `app/plugins` | Manifest validation, safe ZIP extraction, dynamic package loading and entrypoint resolution, PluginManager lifecycle and dependency protection | Depends on DB, registry, settings |
| `app/execution` | `ExecutionBackend` abstract interface (`interface.py`) and built-in implementation: `BuiltinExecutionBackend`, `WorkerPool`, `FlowHooks`, `RecoveryService` | Interacts with services only through the interface |
| `app/runs` | `RunService`: creates runs (input validation, frozen dependency snapshot), submits to backend, queries, cancels, resumes | Depends on the backend interface |
| `app/routes` / `app/scheduler` | Webhook route CRUD and request mapping; cron schedule CRUD and tick loop | Create runs through RunService |
| `app/api` | Management API (`/tasks`, `/runs`, `/methods`, `/plugins`, `/routes`, `/schedules`), debug DB API, webhook endpoints, unified envelope and error handlers | Calls only service-layer functions |
| `app/api/debug.py` | Optional SQLite inspection endpoints for local debugging (`ENGINE_DEBUG_DB_API`) | Read-only SQLite connections; admin-protected |
| `app/engine.py` | Composition root: wires dependencies in order; `startup()` loads plugins, runs recovery scan, starts workers/periodic recovery/scheduler | — |

Key principle: task definitions and flow execution are unaware of the execution backend. The execution backend receives plain data objects (`RunSubmission`, `ClaimedJob`, `FailureInfo`, `CommitOutcome`); database connections never leak upward.

### Backend boundaries and extensibility

`Engine(settings, factories=BackendFactories(...))` composes a single Engine. Override individual factory callables in tests. Runtime configuration cannot specify arbitrary import paths.

| Contract | Current implementation | Owner of decisions |
| --- | --- | --- |
| ExecutionBackend | BuiltinExecutionBackend | Run advancement, recovery, retries, side effects and checkpoints |
| DatabaseBackend and JobLeaseStore | SQLiteDatabaseBackend and SQLiteJobLeaseStore | Connection scopes, transaction primitives and guarded job mutations |
| BusinessDataAccess | SqliteBusinessAdapter | Business query and write permissions on a separate file |
| PluginExecutionBackend | InProcessBackend | Load exact packages, describe methods, invoke a single attempt, cancel and retire |
| RateLimitBackend | InMemoryRateLimitBackend | Atomic route admission, with policy and HTTP handling at ingress |

How extensible each contract is today, and what a second implementation must honor:

| Contract | Extensibility status | What a replacement must reproduce |
| --- | --- | --- |
| ExecutionBackend | Declared contract (`app/execution/interface.py`) covers the whole durable path; a new backend is a first-class extension point. | Lease/fencing discipline (`lease_version` strictly-future expiry, stale commits rejected), retry classification, side-effect confirmation, checkpoint-per-commit, frozen-provider resolution, and the streams capability for live HTTP. See the interface's negative-test table above. Roadmap: an external durable-execution backend such as Temporal — [outlook](roadmap.md). |
| DatabaseBackend / JobLeaseStore | Factory-injectable in tests; runtime config supports SQLite only. | The guarded job mutation protocol: `BEGIN IMMEDIATE`-equivalent serialization, claim/lease renewal/terminal writes in one transaction, strictly-future expiry checks. A PostgreSQL engine store is the natural future implementation ([outlook](roadmap.md)). |
| BusinessDataAccess | Two tiers: `query`/`execute` always required; the bundle-plan capability (`plan_changes`, `apply_changes`, `transaction`, `lookup_receipt`, `identity`) is optional and checked at selection. | Query/execute-only adapters work for `core.db_*` methods but return `BUSINESS_BUNDLE_UNSUPPORTED` for imports. A new store should implement both tiers to keep bundle imports working. |
| PluginExecutionBackend | `ENGINE_PLUGIN_EXECUTION_BACKEND` names the implementation; `inprocess` ships today. | Load the exact pinned package version, describe method contracts, invoke one attempt with logging/cancellation/secrets/artifacts hosts, and support cancel + retire. A subprocess or container backend is the stepping stone to isolated execution ([outlook](roadmap.md)). |
| RateLimitBackend | `ENGINE_RATE_LIMIT_BACKEND=inmemory`; fixed UTC minute windows, counters reset on restart. | Atomic admission per (route, window). A shared-store implementation is drop-in for multi-process deployments. |

Extending without replacing (the supported everyday paths):

- **New methods**: plugin packages register `method_id@version` entries next to built-ins; tasks pin exact versions at publish. No engine changes.
- **New expression functions**: plugins contribute dc1 functions (`function_id` + version), pinned via `function_versions`. See [Expressions and functions](functions_expressions.md).
- **New node types**: not currently pluggable — the flow interpreter ships with `start`, `end`, `method`, `response`, `condition.if`, `condition.case`, `loop`, `parallel`, `parallel.join`, `subflow` (see `GET /api/v1/meta`). Compose complex behavior from methods plus these nodes.

A job claim, node attempt, Run transition and claim event share one write transaction. SQLite takes BEGIN IMMEDIATE before selection. A live owner must match the worker and fencing token with a strictly future expiry. Equality permits recovery. The caller determines retry or interruption and checks terminal duplicates. The inspector uses separate read-only connections.

Workers and node tests share invoke_plugin. An immutable four-part reference identifies the provider and method. The invocation carries JSON data, a fresh ID per attempt and the existing logical idempotency key. A separate host binds logging, cancellation, secrets and artifacts. The registry stores no plugin code. Recovery resolves frozen providers before entering a write transaction. Node tests bypass the durable queue.

### Supported adapters and compatibility matrix

The engine composes one `ExecutionBackend` (`BuiltinExecutionBackend`) in `Engine`. The declared contract in `app/execution/interface.py` covers everything the durable execution path calls; anything outside it is built-in only.

| Caller | Minimum responsibility | Negative test |
| --- | --- | --- |
| Worker and Run operations | `submit_run`, `claim_job`, `renew_lease`, `commit_leaf_success`, `commit_leaf_failure`, `commit_leaf_wait`, `interrupt_execution`, `is_execution_cancelled`, `deliver_signal`, `save_checkpoint`, `recover_run`, `recover_due`, `recover_all`, `timeout_due_runs`, `cancel_run`, `resume_run`, `get_run_status`, `get_execution_state`, `get_response`, `commit_default_timeout_response`, `commit_custom_default_response`, `node_test_slot` | A stale completion after lease replacement cannot mutate state. A substitute implementing only the declared methods works with `RunService` and a spy fails on undeclared access. |
| Live HTTP | One optional `StreamCapability` adapter (`attach`, `release`, `replay`, `expiry` via `open`/`finish`/`metadata`/`attach`/`sweep`/`drain`). Admission checks the capability before creating a Run when a response node uses `stream` or `sse`. | Reject incompatible configuration with `STREAMING_UNSUPPORTED` (409) before admitting a live Run. Ordinary execution never dereferences `backend.streams`. |
| Business imports | `BusinessDataAccess` keeps `query` and `execute` for ordinary callers. `PlanCoordinator` requires the optional business-plan capability (`plan_changes`, `apply_changes`, `transaction`, `lookup_receipt`, `identity`) and checks it at selection. | A query/execute-only adapter returns `BUSINESS_BUNDLE_UNSUPPORTED` (409) before creating an operation or touching either database. |

Provider factories are limited to `DatabaseBackend`, `BusinessDataAccess`, `PluginExecutionBackend` and `RateLimitBackend`; runtime configuration cannot inject arbitrary implementations. External orchestration, public routes, authentication and application-specific transformations stay in the host or a plugin.

### Stream lifecycle and ownership

`StreamService` owns live HTTP sessions and is reachable only through the built-in backend. `open` records the session, byte/event counters and budget in the same transaction that commits the response node. Writers reserve raw queue capacity before persistence; bytes become readable only after the SQL commit, and a rollback releases the reservation. SSE and raw streams use `expires_at` plus a bounded purge that sets `payload_purged_at`; expired OPEN sessions are finalized through the backend terminal path (`StreamService.sweep` calls `_expire_stream_tx`) so Run, job, node, checkpoint, events, deliveries and stream finish share one transaction. `drain` stops accepting new subscribers at shutdown and lets in-flight attachments finish. The raw queue lifetime is process-local; durable replay comes from the stored chunks.

### Business plan recovery

`PlanCoordinator` freezes options, actor, package and plan digests before applying. Preview and apply share `BusinessPlans` validation; apply recomputes the decision under the metadata writer and records a `bundle_operations` phase (`PREPARED`, `RECOVERY_REQUIRED`, `COMPLETED`). Business changes and the `dc_bundle_receipts` row commit together in the business store, never while holding the metadata writer. On startup `recover()` resolves pending operations: a committed receipt finalizes metadata only with the existing operation identity, a missing receipt leaves the operation recoverable, and a mismatched digest retains a diagnostic state for reconciliation.

### Startup order

`Engine.startup()` verifies the secret store, reconciles unfinished package moves, loads enabled plugins, recovers pending business imports, sweeps expired streams, runs startup recovery, then starts workers, periodic recovery, the scheduler and the maintenance task group. Shutdown stops maintenance and new claims first, drains streams, stops workers with a bounded grace period, unloads plugins and only then closes storage adapters.

### Terminal write ownership

Run completion, cancellation, timeout and stream expiry all write terminal state through the built-in backend's guarded transaction helpers. Services pass the owning connection into helpers and never nest `db.transaction()`; only the outer owner commits. The same transaction writes Run, job, node, checkpoint, events, notification deliveries and stream finish state.

## 2. Core Data Model

| Group | Tables | Description |
| --- | --- | --- |
| Tasks | `tasks`, `task_versions`, `task_version_dependencies` | Task metadata; immutable versions (`draft`/`published`/`deprecated`, `definition_hash` prefixed with `sha256:`); method dependency references frozen at publish time |
| Execution | `runs` | Run status, input/output/error, trigger source and reference, parent/child runs, subflow depth, frozen dependency snapshot, response commit fields (`response_committed`, `response_source`, `response_status_code`, `response_headers`, `response_body`, `response_committed_at`), idempotency scope/key, `run_timeout_at` |
| | `node_executions` | Node execution records (including each loop iteration, retry attempt, cancel/skip/timeout status, `token_id`, `scope_key`) |
| | `execution_jobs` | Pending leaf work: `status`, `attempts`/`max_attempts`, `available_at`, `locked_by`/`locked_until`, `lease_version` (fencing token), `requeued_reason` |
| | `execution_checkpoints` | Snapshot of `ExecutionState` (JSON) saved on each atomic commit |
| | `execution_events` | Append-only run events (`RUN_CREATED`, `JOB_CLAIMED`, `NODE_EXECUTION_SUCCEEDED`, `NODE_RETRY_SCHEDULED`, `JOB_LEASE_EXPIRED`, `RUN_RECOVERED`, `RESPONSE_COMMITTED`, etc.) |
| Plugins / methods | `plugins`, `plugin_versions` | Plugin metadata and version status (`uploaded`/`enabled`/`disabled`/`failed`/`uninstalled`), `install_path`, `cold_path`, `last_error`, `manifest_json` |
| | `method_registry` | Unique key `(method_id, version)`: schemas, timeout, retry policy, idempotency, side effects, `provider_type` (`builtin`/`plugin`), `provider_id`, `provider_version`, `status` (`available`/`disabled`) |
| Triggers / idempotency | `routes` | Unique `(path, http_method)`; binds a published task and optional `input_mapping` |
| | `schedules` | Cron expression, timezone, policies, `last_fire_at`, `next_fire_at` |
| | `idempotency_keys` | Unique `(scope, key)`: request fingerprint `request_hash`, associated `run_id`, first committed HTTP response (status/headers/body) |

Table definitions live in `app/storage/models/__init__.py`; Alembic revisions `0001_initial` through `0008_package_moves` define the migration sequence. `Database.create_all()` idempotently ensures tables exist when constructing `Engine`, while the container entrypoint runs `alembic upgrade head` first.

## 3. Execution and Atomic Commits

1. **Submit run** (`submit_run`): verifies the task is published and allows the trigger type, input matches `input_schema`, concurrency limit (active runs >= `max_concurrent_runs` returns `CONCURRENCY_LIMIT_EXCEEDED`), and idempotency key (same scope+key and fingerprint returns the existing run and recorded response; different fingerprint returns `IDEMPOTENCY_CONFLICT`). Creating the run row, freezing the dependency snapshot, initializing the `ExecutionState` checkpoint, advancing the start node, and enqueuing leaf jobs all happen in one `BEGIN IMMEDIATE` transaction.
2. **Claim job** (`claim_job`): claims only `pending && available_at <= now` jobs of runnable runs. Sets the job to `running`, increments `lease_version` (fencing token) and `attempts`, sets `locked_by`/`locked_until`, and marks the corresponding `node_executions` row `running` with the new attempt.
3. **Worker execution**: `WorkerPool` starts `worker_count` coroutines. Each job has heartbeat lease renewal and cancellation watching; methods may be async or sync (executed in a worker thread). Method timeouts use `asyncio.wait_for` and fail as `timeout`. Cancellation is cooperative (`MethodContext.is_cancelled()`, `sleep`, `raise_if_cancelled`; built-in `core.delay` wakes early).
4. **Commit outcome** (`commit_leaf_success` / `commit_leaf_failure` / `interrupt_execution`): in one transaction, verifies the job is still `running` with matching `locked_by`, `lease_version` and unexpired `locked_until` (otherwise returns `lease_lost` / `JOB_LEASE_LOST`). Updates node execution, writes follow-up jobs (or retry scheduling/interruption), writes events, advances flow state, saves checkpoint, commits default response if necessary, and finalizes the run. If the run is terminal or the job already committed, an identical result is an idempotent duplicate (`detail="duplicate"`); a different result raises `NODE_EXECUTION_CONFLICT`.
5. **Response node**: if no HTTP response has been committed for the run, commits response fields in the same transaction, marks the node successful, and continues. If a response already exists (for example `default_timeout` was sent), the node is marked `skipped` with error `HTTP_RESPONSE_ALREADY_SENT` and the flow continues. If another Response node already committed the response, the node fails with `RESPONSE_ALREADY_COMMITTED`. A Response node in a run not triggered by api/webhook fails with `RESPONSE_NODE_REQUIRES_HTTP_TRIGGER`.

## 4. Workflow Semantics

- `ExecutionState` holds `scopes` (root/loop/iteration/parallel/branch/subflow), node results, `tokens` (execution cursors with `scope_path`, `join_scope_id`, etc.), and `terminal`. Each node result is stored under the shared prefix `nodes.<node_id>` (including loop iteration subtrees).
- **IF**: `condition.if` outputs `result` and `port` (`true`/`false`); expression evaluation must yield a boolean, otherwise `EXPRESSION_TYPE_ERROR`.
- **CASE**: evaluates `cases` in order; the first match outputs `matched=<case_id>` and follows the same-named port; otherwise the `default` port is taken (the default port always exists; `config.default`, if supplied, must be boolean).
- **Loop**. Legacy Tasks support only `for_each`. Each iteration has its own body scope and execution records. With `settings.expression_language=dc1`, `while` checks the condition before entry and after each update. `do_while` always enters once and checks after each update. Initialize `loop.state` with `initial_state`. Both `body_return` and `continue` evaluate all `update_state` fields against the same prior state and apply them together. A `break` counts the current iteration and skips the update. Set `collect=false` to omit per-iteration history. Extended loops return `state` and `exit_reason` (`condition_false`, `exhausted` or `break`) alongside `items`, `count` and `iterations`. The smaller of `max_iterations` and engine `max_loop_iterations` limits execution. An oversized collection or a still-true condition at the cap fails with `LOOP_LIMIT_EXCEEDED`. See [Task specification details for dc1 loops](functions_expressions.md) and [Response kit and workflow examples](response_kit_walkthrough.md) for streaming examples.
- **Parallel/Join**: `parallel` creates tokens for branch entry nodes via branch ports; `parallel.join` waits (`wait_policy=all`) and outputs `{branches: {branch_id: {status, output, error}}, failed_branches, failure_policy}`. With `failure_policy=fail_fast`, the first branch failure cancels other branches and fails the run with `PARALLEL_BRANCH_FAILED` (explicit error handling can recover); with `continue`, the run does not fail from a single branch failure.
- **Subflow**: creates a child run (`trigger_source=subflow`, `trigger_ref=<parent_run_id>`, `parent_run_id`, `subflow_depth+1`); `input_mapping` resolves to an object used as child input; `output_mapping` maps `{parent_output_field: child_output_path}`; `failure_policy=fail_parent|handle_error`. Publish validation checks referenced tasks exist and are published, call cycles, and depth. Child run completion wakes or propagates through `_drain_subflows_tx` / `propagate_child_terminal`.
- **End**: `output_mapping` assembles run output with `$ref` expressions (or object literals); successful output is an object.
- Default protection: `settings.max_nodes_executed` (default `default_max_nodes_executed=1000`); exceeding it returns `MAX_NODES_EXECUTED`.

## 5. Recovery, Retries, and Interruption

### 5.1 State Machines

- Run: `pending -> running <-> waiting -> (success | failed | cancelled | interrupted)`; cancellation in progress is `cancelling`. `interrupted` can return to active through explicit `resume`.
- Node execution: `pending -> running -> success | failed | timeout | cancelled | interrupted | skipped` (returns to `pending` on retry).
- Job: `pending -> running -> completed | failed | cancelled` (returns to `pending` on retry while preserving attempts).
- Plugin version: `uploaded -> enabled <-> disabled`; `uploaded/enabled/disabled/failed` can become `uninstalled`; `uninstalled` can be enabled again (files are atomically restored from `cold_path` back to the install directory) or deleted; load failures become `failed` with `last_error`.
- Task version: `draft -> published -> deprecated` (published versions cannot be edited or deleted).

### 5.2 Retries

- Failure classes: `business_error` is never retried; `execution_error` and `timeout` are retryable by default (`retry_on` defaults to `["execution_error","timeout"]`).
- Node-level `config.retry` (`max_attempts`, `delay_seconds`, `backoff`, `retry_on`) overrides method `retry_policy`. When `attempts < max_attempts`, the job is requeued with `available_at = now + delay_seconds`, the node execution returns to `pending`, and `NODE_RETRY_SCHEDULED` is recorded.
- Side-effecting methods have additional idempotency constraints: `side_effect=true` with `idempotency=client_key` cannot auto-retry if the run has no idempotency key; `idempotency=execution_id` is retryable.

### 5.3 Interruption and Resume Confirmation

- When a node fails with `execution_error`/`timeout`, its method has `side_effect=true`, and either `idempotency=none` or (`idempotency=client_key` and the run has no idempotency key), the external side effect cannot be confirmed: the node and run become `interrupted` with error `SIDE_EFFECT_UNCONFIRMED` (events `NODE_EXECUTION_INTERRUPTED`, `RUN_INTERRUPTED`).
- `POST /runs/{id}/resume` accepts only `interrupted` runs. For `SIDE_EFFECT_UNCONFIRMED`, `{"confirm_side_effect": true}` is required; otherwise 409 `RUN_NOT_RESUMABLE` is returned. Resuming requeues unfinished/interrupted node executions (existing jobs reset to `pending`; missing jobs created), bumps lease versions so stale worker commits are rejected, and records `RUN_RESUMED`. Completed nodes are not re-executed.
- Terminal runs or runs without resumable execution records return `RUN_NOT_RESUMABLE`.

### 5.4 Recovery Scan and Lease Expiry

`RecoveryService.run_once()` runs at engine startup (before workers) and periodically:

1. `timeout_due_runs()`: active runs with `run_timeout_at < now` fail with `RUN_TIMEOUT`; their pending/running jobs are cancelled, nodes marked `timeout`, and active child runs cancelled.
2. `recover_run()`:
   - If the run is past `run_timeout_at`, time it out immediately.
   - Unresolvable frozen dependency: run becomes `interrupted` with `FROZEN_PROVIDER_UNAVAILABLE`.
   - Missing/corrupt checkpoint: `interrupted` (`RECOVERY_FAILED`).
   - For `running` jobs whose lease expired: if the run is being cancelled, the job and node become `cancelled` (`JOB_CANCELLED`); if the side effect is unconfirmed (same test as 5.3), the job becomes `failed(requeued_reason=interrupted)` and the node and run become `interrupted` (`SIDE_EFFECT_UNCONFIRMED`); otherwise the job returns to `pending` with `lease_version += 1`, the node returns to `pending`, and `JOB_LEASE_EXPIRED` / `JOB_REQUEUED` are recorded.
   - If a waiting subflow has a terminal child run, wake and advance; when anything changed, write `RUN_RECOVERED` and save the checkpoint.
3. New workers claim jobs only with the new `lease_version`; any commit from an old worker using an old token is rejected (`lease_lost` / `JOB_LEASE_LOST`) and cannot overwrite committed results.

### 5.5 Cancellation

`POST /runs/{id}/cancel` sets `cancel_requested` and `cancelling`, cancels unclaimed jobs (`cancelled`), and recursively cancels active/interrupted child runs without notifying the parent again. If no job is currently running, the run finalizes to `cancelled` immediately; otherwise running workers observe cancellation cooperatively, and after they commit their cancelled result the node and run become `cancelled` with event `RUN_CANCELLED`. Cancelling a terminal run again returns 409 `RUN_ALREADY_TERMINAL`.

## 6. Frozen Providers and Plugin Version Rules

- At run creation, `build_dependency_snapshot` resolves each method through `resolve_for_new_run`, accepting only `available` methods whose provider is loaded (built-in executor exists or plugin runtime is loaded); otherwise `METHOD_NOT_FOUND` / `METHOD_VERSION_NOT_FOUND` / `METHOD_DISABLED` is returned. The snapshot stores `(method_id, method_version, provider_type, provider_id, provider_version)`.
- Resuming or executing a frozen run uses `resolve_for_frozen_run(dep)`: the provider recorded in the snapshot is used, without switching to other versions if the global registry changes later.
  - Built-in provider: the executor must exist.
  - Plugin provider: `enabled`/`disabled` versions with loadable installation files resolve normally (runs created before a plugin was disabled can still complete/resume). `uninstalled` providers are unavailable by default (`FROZEN_PROVIDER_UNAVAILABLE`), and are reloaded from `cold_path` only when `ENGINE_RELOAD_UNINSTALLED_FOR_RECOVERY=true`.
- Plugin uninstall/delete protection: if any run in `pending/running/waiting/cancelling/interrupted` has a frozen snapshot referencing the plugin version, uninstall/delete returns `PLUGIN_DEPENDENCY_ACTIVE_RUN`; on delete, if any `published`/`deprecated` task version references the plugin version, it returns `PLUGIN_DEPENDENCY_TASK_REF`.
- Multiple plugin versions are isolated with a unique synthesized package name (`duracron_plg_<id>_<version>_<hash>`) to avoid `sys.modules` conflicts.

## Runtime lifecycle and checkpoints

Worker success, failure, suspension and interruption share a transactional commit gate. A live lease requires matching job identity, owner and version, with locked_until strictly later than the check. Renewal cannot revive an expired lease. An identical completed result can still be replayed. Expiry does not stop external side effects.

Run completion, cancellation and timeout close remaining jobs and waiting executions, clear wait metadata and persist terminal state in the same write transaction. Timer scans recheck eligibility under BEGIN IMMEDIATE. A new signal requires a waiting Run and an unexpired matching node. The Run deadline takes precedence. Identical signal IDs and payloads replay the original node ID even after completion. Rejected signals are not buffered.

The checkpoint store compares the latest snapshot before inserting. Each retained version is independently readable. ENGINE_CHECKPOINT_KEEP defaults to 2. A changed write prunes earlier versions for that Run; set 0 before upgrading to retain full history. Events and node records have separate Run retention. ENGINE_CHECKPOINT_COMPRESS_BYTES defaults to 16384. Snapshots above that size are stored as a JSON object with a single "$duracron.zlib.v1" field (base64 of zlib-compressed UTF-8 JSON) only when smaller. Set 0 for plain JSON writes. Existing uncompressed snapshots are readable. Back up the database before upgrade. Older binaries cannot read compressed snapshots; changing the setting does not convert existing records. Restore a compatible backup before downgrade.

On a transient Run creation failure (HTTP 5xx, 408, 429 or database operational error), the scheduler records SCHEDULE_RETRY and reuses the selected occurrence and idempotency key. Backoff doubles from 1 to 60 seconds. Concurrency deferrals retry on the next tick. Retry metadata lives in scheduler_events, keyed by schedule revision and due timestamp. A permanent configuration error disables the schedule with SCHEDULE_DISABLED_ERROR. Correct and re-enable it, then manually run a missed occurrence if needed. Queue pause and overlap rules still apply.
