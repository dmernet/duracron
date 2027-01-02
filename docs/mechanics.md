# DuraCron Mechanics: Explanations and Q&A

This guide explains how DuraCron objects relate to each other, what changes when a plugin, task or trigger changes, and why the engine behaves that way. For storage details and state machines see [Architecture](architecture.md); for endpoints see [API reference](api.md); for plugin packaging see [Plugin development](plugin_dev.md).

## 1. The core model in one table

| Object | What it is | Identity | Who owns it |
| --- | --- | --- | --- |
| Plugin version | A ZIP of trusted Python code loaded in-process | `plugin_id@version` | Uploaded by an operator; lives under `plugins/<plugin_id>/<version>/` |
| Method | A callable contract and its implementation, built-in or plugin-provided | `method_id@version` | Registered in `method_registry` by its provider (`core` or one plugin version) |
| Task version | A JSON workflow definition | `task_id@version` | Stored in `task_versions`; once published it is immutable |
| Route / Schedule | A trigger bound to one task version | `route_id` / `schedule_id` | Stored in `routes` / `schedules`; they reference tasks, never plugins |
| Run | One execution of a published task version | `run_id` | Stored in `runs`; freezes provider pins at creation |
| Bundle import | A one-time copy of resources declared by a plugin package | `bundle_imports` history | Creates ordinary task/route/schedule rows; not a live binding |

The key separation is that **plugins provide implementations, not ownership**. A task version references `method_id@version`; it never stores plugin file paths or a pointer that is deleted when the plugin goes away.

## 2. Plugin lifecycle

A plugin version moves through these states (see `app/plugins/manager.py`):

| State | Files | Method rows | New runs using its methods | In-flight runs pinned to it |
| --- | --- | --- | --- | --- |
| `uploaded` | Installed, not loaded | Created on enable | Not yet available | None yet |
| `enabled` | Installed and loaded | `available` | Allowed | Allowed |
| `disabled` | Installed, still resident in memory | `disabled` | Rejected with `METHOD_DISABLED` (409) | Allowed: frozen runs may still finish or resume |
| `failed` | Installed, load failed | `disabled` | Rejected | Not resolvable (`FROZEN_PROVIDER_UNAVAILABLE`); affected runs are interrupted by recovery |
| `uninstalled` | Moved to `.cold/<plugin_id>/<version>/` | `disabled` (rows kept) | Rejected with `METHOD_DISABLED` | Allowed only with `ENGINE_RELOAD_UNINSTALLED_FOR_RECOVERY=true`; blocked by uninstall guard in normal operation |
| deleted | Package removed through `.trash/`, row removed | Rows deleted | Rejected (`METHOD_NOT_FOUND` / `METHOD_VERSION_NOT_FOUND`) | Delete is refused while active runs pin the version |

Directory layout under `ENGINE_PLUGIN_DIR`:

- `<plugin_id>/<version>/` — installed package.
- `.cold/<plugin_id>/<version>/` — uninstall backup used to restore the same version.
- `.tmp/` — upload staging and package-move recovery.
- `.trash/` — delete destination; cleaned up by package-move reconciliation.

### 2.1 What uninstall does, step by step

`POST /plugins/{plugin_id}/versions/{version}/uninstall` (or the shorthand without `/versions/{version}`) performs one guarded transaction:

1. Refuses if a bundle operation is still pending for this package (`INVALID_STATE`).
2. Refuses if any run in `pending`, `running`, `waiting`, `cancelling` or `interrupted` has a frozen dependency snapshot pinning this exact plugin version. Error: `PLUGIN_DEPENDENCY_ACTIVE_RUN` (409), with `run_ids` in details.
3. Moves the package directory to `.cold/<plugin_id>/<version>/` inside the same recovery-safe move protocol.
4. Updates `plugin_versions` to `status='uninstalled'`, clears `install_path`, records `cold_path`.
5. Marks all `method_registry` rows for this provider `status='disabled'`. **It does not delete them.**
6. Unloads the runtime package from memory and records a `PLUGIN_UNINSTALL` audit event.

Uninstall is reversible: `enable` on an `uninstalled` version restores the files from `.cold/` to the install directory, sets the status back through `uploaded`, loads the package and marks its method rows `available` again. If the cold backup is missing, enable fails with `PLUGIN_LOAD_FAILED`.

### 2.2 What delete does, and when it is refused

`DELETE /plugins/{plugin_id}/versions/{version}` is the destructive operation:

1. Refuses if any active/recoverable run pins this plugin version (`PLUGIN_DEPENDENCY_ACTIVE_RUN`).
2. Refuses if any `published` or `deprecated` task version records a dependency on this provider (`PLUGIN_DEPENDENCY_TASK_REF`, 409), listing task/version/method details.
3. Moves the package to `.trash/`, deletes its `method_registry` rows, deletes the `plugin_versions` row (and the parent `plugins` row when no versions remain), unloads the runtime package and records `PLUGIN_DELETE`.

Draft task versions are **not** checked by the delete guard. A draft that references a deleted plugin method remains in the database, but it cannot be published (publish validation resolves every method and reports `METHOD_NOT_FOUND` / `METHOD_VERSION_NOT_FOUND`) and cannot create runs.

Because only draft task versions can be deleted (`TASK_VERSION_NOT_DRAFT` otherwise), a published or deprecated version that references a plugin version keeps that plugin version non-deletable by design. The remaining options are to keep it `uninstalled` or `disabled`, or to stop referencing it in future task versions.

## 3. Q&A: Plugin uninstall and resources

### Q: After a plugin is uninstalled, what happens to the methods it provided?

The `method_registry` rows stay in place with `status='disabled'`; they are not removed. The provider is unloaded, and the engine no longer offers those methods as available: the registry still lists them (for inspection and history), resolve calls for new runs fail with `METHOD_DISABLED`, and publish validation of tasks that use them fails with the same code. Re-enabling the uninstalled version flips the same rows back to `available` without re-uploading the ZIP.

### Q: What happens to tasks that were created from the plugin's bundle or examples?

Nothing is deleted or modified. Bundle import copies the declared task, route and schedule definitions into the ordinary tables (`tasks`, `task_versions`, `routes`, `schedules`). The `bundle_plugin_id`, `bundle_plugin_version`, `bundle_resource_key` and `bundle_source_hash` columns are bookkeeping for later bundle re-imports (conflict detection, update-or-skip decisions, optional orphan pruning). They are not foreign keys with cascade behavior, and plugin uninstall/delete never scans or mutates those resources.

- Published and deprecated task versions remain stored and immutable. Their definitions still reference the exact `method_id@version` they were published with.
- Draft versions remain editable; publishing one that still references the uninstalled methods fails publish validation with `METHOD_DISABLED` until the plugin is restored or the task is edited to use another method/version.
- Existing completed or failed runs keep their history, logs, events and frozen dependency snapshots.

### Q: Why does a task still exist after uninstall, and why can it no longer run?

Task definitions are user-owned business configuration, while the plugin is a replaceable implementation provider. Deleting tasks on uninstall would silently destroy authored workflows and immutable versions. Instead, run creation checks availability: every method in the task must resolve through `resolve_for_new_run`, which requires `method_registry.status='available'` and the provider runtime to be loaded. With the plugin uninstalled the method rows are `disabled`, so `POST /runs` (and any trigger that submits a run) is rejected with `METHOD_DISABLED` **before** a run row is created.

### Q: What happens to routes and schedules bound to that task?

Routes and schedules only store `task_id` and `task_version`; they have no direct plugin dependency and are left untouched by plugin lifecycle changes. At runtime they submit through the same run-creation path, so they fail the same way:

- A webhook request is rejected with `METHOD_DISABLED` (409); no run is created.
- An enabled schedule that fires while the method is unavailable records `SCHEDULE_DISABLED_ERROR` and is automatically disabled (409 is treated as a permanent configuration error, not a transient one). After restoring the plugin and method, review the schedule and re-enable it, then run a missed occurrence manually if needed.
- Existing active runs are protected: uninstall refuses with `PLUGIN_DEPENDENCY_ACTIVE_RUN` while any run in an active/recoverable state pins the plugin version.

### Q: Why does uninstall protect in-flight runs but still allow the plugin to be removed while published tasks reference it?

In-flight runs already executed some nodes with a specific provider version, and their checkpoints plus frozen dependency snapshots assume that exact implementation. Allowing removal would leave them unable to resolve the provider (`FROZEN_PROVIDER_UNAVAILABLE`). Uninstall is designed as a reversible "take offline" operation, so it only blocks on active/recoverable runs; published task versions are static definitions that can safely stay stored while unavailable. True deletion additionally blocks published/deprecated task references and removes the registry rows permanently.

### Q: What happens to runs created *before* the plugin was disabled or uninstalled?

Each run freezes a dependency snapshot at creation with `(method_id, method_version, provider_type, provider_id, provider_version)`. Resuming or executing that run resolves through `resolve_for_frozen_run` using the frozen provider, not the current registry status.

- A `disabled` plugin version (files still installed) resolves normally and can finish the run.
- An `uninstalled` version resolves only when `ENGINE_RELOAD_UNINSTALLED_FOR_RECOVERY=true`; it is loaded from `cold_path` during recovery. Otherwise the run is interrupted with `FROZEN_PROVIDER_UNAVAILABLE`.
- A `failed` version without loadable files cannot resolve. Recovery marks affected runs `interrupted` with `FROZEN_PROVIDER_UNAVAILABLE`.
- A deleted version cannot exist alongside active runs because delete is blocked first; interrupted runs count as active for this guard.

### Q: Why doesn't the engine automatically switch to a newer plugin version?

Because a task version pins `method_id@version`, and publishing freezes the provider identity for each reference. Silent auto-upgrading could change validation schemas, retry behavior or external side effects mid-workflow. To use another implementation, publish a new task version referencing the new method version (or update the draft before publishing). Multiple plugin versions are isolated: each load uses a unique synthesized package name derived from plugin ID, version and hash, so old and new versions can stay enabled side by side.

### Q: Can I upload the same plugin version again to replace an uninstalled one?

No while its row exists: upload returns `PLUGIN_VERSION_EXISTS`. Use `enable` on the uninstalled version to restore it from the cold backup. If you deliberately want a fresh package for the same version, delete the version first (subject to the guards above), then upload again. Method identity is also unique: `(method_id, version)` can have only one provider while its `method_registry` row exists, regardless of whether the row is `available` or `disabled`. Uploading another plugin that declares the same method ID and version fails with `METHOD_CONFLICT`, even if the original plugin is only disabled or uninstalled; deleting the original version removes its rows and releases the identifier.

### Q: What happens to plugin-provided dc1 functions and resources after uninstall?

Expression functions are pinned by `function_id` and `version` in task dependency snapshots and publish validation; the same lifecycle applies: disabling or uninstalling marks the provider unavailable for new task validation and new runs, while already frozen runs depend on the recovery rules above. Bundle resources (tasks, routes, schedules, and business data schemas/seeds/migrations) are copied into ordinary engine/business tables when imported. They stay after uninstall; a later bundle re-import needs the package files to be back in place (re-enable the plugin first), otherwise the resource files cannot be read.

### Q: What about pending bundle operations?

If a bundle plan is in `PREPARED` or `RECOVERY_REQUIRED`, uninstall and delete are refused with `INVALID_STATE` until the operation is resolved, because the package files may still be needed to finish or reconcile the import.

## 4. Q&A: Tasks, versions and runs

### Q: What is the difference between a draft, a published version and a deprecated version?

A draft can be edited and deleted. Publishing runs full validation (graph, method availability, subflow references, dc1 bindings, literals), records dependency pins in `task_version_dependencies` and makes the version immutable: its definition and dependencies cannot be edited, and only draft versions can be deleted. Deprecating a published version stops it from accepting new runs (`TASK_VERSION_NOT_PUBLISHED`) while keeping the record for history and references; existing runs continue. Routes and schedules stay pinned to their configured version until an operator explicitly changes them.

### Q: Why is execution "at least once", and how do I avoid duplicate side effects?

A worker claims a job with a lease and fencing token. If the worker crashes or its lease expires before committing, recovery requeues the job with a higher `lease_version`; any stale commit from the old worker is rejected with `JOB_LEASE_LOST`. That guarantees progress after failures but means a node can run more than once. For methods with external side effects, set the method's idempotency policy and provide an idempotency key where appropriate: `execution_id` makes automatic retries safe per execution, while `client_key` requires a run idempotency key. If a side-effecting node fails with an unconfirmed outcome (`side_effect=true`, `idempotency=none` or `client_key` without a run key), the run becomes `interrupted` with `SIDE_EFFECT_UNCONFIRMED` instead of retrying silently; resuming requires an explicit `{"confirm_side_effect": true}`.

### Q: What happens to runs during an engine restart?

Startup runs recovery before workers start: due run timeouts fail with `RUN_TIMEOUT`, expired job leases are requeued, waiting subflows whose child finished are advanced, and runs with corrupt checkpoints or unresolvable frozen providers become `interrupted` (`RECOVERY_FAILED` / `FROZEN_PROVIDER_UNAVAILABLE`). Checkpoints are saved in the same transaction as each atomic state change. `ENGINE_CHECKPOINT_KEEP` controls retained checkpoint versions per run; large snapshots may be zlib-compressed above `ENGINE_CHECKPOINT_COMPRESS_BYTES`.

### Q: How do idempotency keys behave?

For route/schedule runs, the key scope and request fingerprint are stored. The same scope and key with the same fingerprint returns the existing run and its recorded response instead of creating a new run; a different fingerprint returns `IDEMPOTENCY_CONFLICT`. This is also how schedule occurrences avoid double-firing after retries or restarts: each occurrence uses the schedule ID and scheduled timestamp as its key.

### Q: How do signals work for waiting runs?

A run waiting on a signal does not occupy a worker. `POST /runs/{run_id}/signals` requires a waiting run and an unexpired matching wait node. Repeating the same signal ID with the same payload replays the original result idempotently; rejected signals are not buffered. The run deadline still takes precedence over the wait.

## 5. Q&A: Storage, secrets and cleanup

### Q: What is stored in `engine.db` versus `business.db`?

`engine.db` stores the engine metadata: tasks, versions, dependency pins, runs, node executions, jobs, checkpoints, events, triggers, plugin metadata and the method registry. `business.db` is the separate business database opened only through the business adapter for bundle-managed tables and queries. Business import plans record receipts in the business store; engine metadata and business data are committed through explicit recovery phases rather than one cross-database transaction.

### Q: How do I completely remove an unused plugin?

1. Deprecate or migrate any published task versions and delete draft versions that reference it. Remember that published/deprecated versions cannot be deleted and keep the plugin version from being deleted.
2. Remove and disable routes/schedules that point at affected task versions.
3. Ensure no run in `pending`, `running`, `waiting`, `cancelling` or `interrupted` pins the version.
4. Uninstall first (reversible, moves files to `.cold/`) or delete directly if the guards pass.

If published task versions reference the plugin, deletion will keep returning `PLUGIN_DEPENDENCY_TASK_REF`; keeping the package `uninstalled` is the intended safe state. The cold backup under `.cold/` is not garbage-collected automatically; back it up or remove the directory only after you accept that the version can no longer be restored.
