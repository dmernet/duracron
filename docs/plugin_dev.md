# DuraCron Plugin Developer Guide

## Runtime and trust boundary

Only trusted administrators should install reviewed packages. The sole backend, `inprocess`, imports hooks and runs methods with Engine privileges. Neither a separate security boundary nor resource isolation is provided. Keep existing ZIP manifests and `(context, inputs)` signatures.

The method receives a fresh MethodContext for each attempt. Keep inputs and outputs finite JSON values. Return ordinary objects directly, use MethodResult or the reserved __duracron_result__ marker for an explicit outcome, and handle binary data with artifact references. Never log entire input objects or credentials.

Use context.idempotency_key for deduplication when configured. Check context.is_cancelled() or call context.raise_if_cancelled() during long operations. Give network calls their own deadlines. Timeout abandons the result and revokes host access. A synchronous Python thread can continue executing and external effects cannot be undone. A pinned version stays resident until the call returns. Disabled versions can still serve frozen Runs.



A plugin is a **ZIP package** of trusted Python code uploaded to the engine and loaded in-process to register new execution methods (`method_id@version`) in the global method registry. This guide covers ZIP layout, `manifest.json`, the `MethodContext` host API, errors and retries, lifecycle, dependency protection, and the example plugin.

Implementation: `app/plugins/{manifest,loader,manager}.py`, `app/methods/base.py`, `app/execution/builtin/worker.py`.

> core security boundary: plugins run in-process as trusted code with **no sandbox**. Packages are **never installed at runtime**; packages declared in a plugin's `requirements.txt` must already be present in the Docker image. Upload performs only static checks (path traversal, symlinks, zip bombs, duplicate entries, etc.) and manifest validation; plugin code is not executed until `enable` (or engine startup for already enabled plugins).

## 1. ZIP Package Layout

`manifest.json` must be at the **ZIP root** or inside a **single top-level directory** (for example the whole plugin directory packed as `inventory_plugin/...`). Internal modules use relative imports.

Recommended layout (matching `examples/plugins/inventory_plugin/`):

```
inventory_plugin/               <- upload this directory as a ZIP; either this folder or its contents may be the ZIP top level
├── manifest.json               <- required: plugin and method declarations
├── __init__.py                 <- required: package entrypoint (may define on_load hook)
├── requirements.txt            <- optional: runtime dependency declarations (checked only, never installed)
└── methods/
    ├── __init__.py
    ├── _store.py               <- internal helper module (may exist without being a method entrypoint)
    ├── query_inventory.py      <- method entrypoint module methods.query_inventory:execute
    ├── list_inventory.py       <- method entrypoint module methods.list_inventory:execute
    └── update_inventory.py
```

Upload (`POST /plugins/upload`, `multipart/form-data` field `file`) validates in order:

1. **File level**: non-empty content; size <= `ENGINE_MAX_PLUGIN_ZIP_BYTES` (default 50 MiB); readable by `zipfile`.
2. **Entry level** (any hit -> 422 `PLUGIN_INVALID_ZIP`):
   - entry count > `max_zip_entries` (code default 2000, not an env var);
   - total declared uncompressed size > `max_zip_uncompressed_bytes` (code default 200 MiB);
   - names containing `\x00` or backslash `\`; absolute paths (leading `/` or drive letter `C:`); any path segment `..` or `.`;
   - symlink entries (Unix mode `S_IFLNK`); encrypted entries (general purpose flag bit 0);
   - duplicate file entries after normalization; CRC failure (`testzip`); no files other than directories;
   - pure directory entries are ignored; empty ZIPs or ZIPs without files are rejected.
3. **Manifest location** (failure: 422 `PLUGIN_MANIFEST_INVALID`):
   - if `manifest.json` exists at root, prefix is empty; otherwise all files must share a single top-level directory containing `manifest.json`; multiple top-level directories without a root manifest are rejected;
   - `manifest.json` must be valid UTF-8 JSON.
4. **Manifest field validation** (422 `PLUGIN_MANIFEST_INVALID`, `details` lists per-field errors).
5. **File existence** (422 `PLUGIN_MANIFEST_INVALID`): after stripping the top prefix, `__init__.py` must exist; if `entrypoint` is a file path it must exist; every method entrypoint module must exist (`methods.foo:bar` -> `methods/foo.py` or package `methods/foo/`).
6. **Uniqueness and conflicts** (409): existing `plugin_id@version` -> `PLUGIN_VERSION_EXISTS`; any method `(method_id, version)` conflicting with the global registry (including built-ins such as `core.log@1.0.0`) or another installed plugin version -> `METHOD_CONFLICT` (details include the conflicting object).
7. **Safe installation**: files are extracted to `<ENGINE_PLUGIN_DIR>/.tmp/<uuid>` (each resolved file must remain inside the temp directory), then moved as a whole to `<ENGINE_PLUGIN_DIR>/<plugin_id>/<version>`; database rows are written to `plugins` and `plugin_versions` (status `uploaded`, `install_path` recorded).

## 2. `manifest.json`

```json
{
  "plugin_id": "inventory",
  "name": "Inventory Plugin",
  "version": "1.0.0",
  "description": "Example plugin for inventory operations",
  "engine_api_version": "^1.0",
  "entrypoint": "__init__.py",
  "methods": [
    {
      "method_id": "inventory.query",
      "name": "Query inventory",
      "version": "1.0.0",
      "description": "Query stock by SKU",
      "entrypoint": "methods.query_inventory:execute",
      "input_schema": { "type": "object", "required": ["sku"], "properties": { "sku": { "type": "string" } } },
      "output_schema": { "type": "object", "required": ["sku", "quantity"], "properties": { "sku": { "type": "string" }, "quantity": { "type": "integer" } } },
      "timeout": 10,
      "retry_policy": { "max_attempts": 1, "delay_seconds": 0 },
      "idempotency": "none",
      "side_effect": false
    }
  ]
}
```

### 2.1 Plugin-Level Fields

| Field | Required | Rule |
| --- | --- | --- |
| `plugin_id` | Yes | `^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$` |
| `name` | Yes | Non-empty string |
| `version` | Yes | Semantic version `^\d+\.\d+\.\d+$` (no leading `v`) |
| `description` | No | String |
| `engine_api_version` | Yes | DuraCron API compatibility expression; current API version is `1.0` (`app/core/config.py: ENGINE_API_VERSION`) |
| `entrypoint` | No | Default `"__init__.py"`. May be a `.py` file (existence checked) or a plugin-level registration hook in `"module:attr"` form (see §4.3) |
| `methods` | Yes | Non-empty array; the same `(method_id, version)` must not be declared twice in one manifest |

`engine_api_version` compatibility expressions (`app/plugins/manifest.py: engine_api_compatible`):
- `"*"`: any version;
- `"1.0"`: exact major.minor match (`x == 0` in `1.x`);
- `"1.0.0"`: exact full version;
- `"^1.0"` / `"^1.0.0"`: same major and `current >= base`;
- `"~1.0"` / `"~1.0.0"`: same major.minor and `current >= base`;
- `">=1.0"`, `">1.0"`, `"<=1.0"`, `"<2.0"`, `"=1.0"`: comparisons (two or three version parts; missing patch is 0);
- space-separated combinations mean AND, e.g. `">=1.0 <2.0"`;
- unparseable or incompatible with the current engine API -> `PLUGIN_MANIFEST_INVALID`.

### 2.2 Method-Level Fields

| Field | Required | Rule / default |
| --- | --- | --- |
| `method_id` | Yes | `^[A-Za-z0-9_][A-Za-z0-9_.-]{0,254}$` (namespace as `<prefix>.<name>` to avoid built-in conflicts) |
| `version` | Yes | Semantic version `x.y.z` |
| `name` | No | String; defaults to `method_id` |
| `description` | No | String; default `""` |
| `entrypoint` | Yes | `^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*:[A-Za-z_][A-Za-z0-9_]*$`: package-relative module path + function name, e.g. `methods.query_inventory:execute` |
| `input_schema` | No | JSON Schema subset object (see `docs/task_spec.md` §4); default `{}` (no validation) |
| `output_schema` | No | JSON Schema subset object; default `{}` (only requires JSON serializability) |
| `timeout` | No | Positive seconds, default `30.0`; Task node `config.timeout` overrides |
| `retry_policy` | No | `{max_attempts (integer >= 1, default 1), delay_seconds (>= 0, default 0)}`; Task node `config.retry` overrides (and supports `backoff`, `retry_on`) |
| `idempotency` | No | `"none"` (default) / `"client_key"` / `"execution_id"` |
| `side_effect` | No | Boolean, default `false` |

`input_schema` / `output_schema` structures are shape-checked during manifest validation (type names, `properties`/`required`/`items`/`enum`/`additionalProperties`, compilable `pattern`, numeric bounds, etc.); invalid schemas report `PLUGIN_MANIFEST_INVALID`.

## 3. Method Implementation Contract

Entrypoint signature: `execute(context, inputs)` (the function name is arbitrary; use the name in manifest `entrypoint`).

- May be a normal function (sync functions run in a worker thread via `asyncio.to_thread`, not blocking the event loop) or an `async def` coroutine.
- `inputs`: the input object already validated against the method `input_schema` (the resolved task node `config.inputs`).
- Return values:
  - any JSON-serializable value (`None` is treated as `{}`);
  - `MethodResult` (`success` / `business_error` / `execution_error` / `timeout` / `cancelled`);
  - compatible dict `{"__duracron_result__": True, "status": "...", "output": ..., "error": ...}`.
- Exceptions (classified by the worker):
  - `MethodBusinessError(code, message, details)` -> `business_error`, **never retried**;
  - `MethodExecutionError(code, message, details)` -> `execution_error`, retryable per policy;
  - `MethodTimeoutError` -> `timeout`; `MethodCancelled` -> `cancelled`;
  - `EngineError` -> `execution_error` (with its error code);
  - any other exception -> `execution_error` with code `METHOD_EXECUTION_ERROR`.
- Output is JSON-serialization checked and validated against `output_schema` before commit; failure is `METHOD_OUTPUT_INVALID` and **not retried**.
- Timeouts are enforced by the worker with `asyncio.wait_for` (node `config.timeout` -> method `timeout` -> 30s); on timeout a cancellation signal is sent and the result is `timeout`.
- Cancellation is **cooperative**: the engine does not kill threads/coroutines; methods should periodically check `context.is_cancelled()`, await `context.sleep(...)`, or call `context.raise_if_cancelled()`. Built-in `core.delay` uses `context.sleep` and wakes early on cancellation.

Host modules importable from plugins (engine code is provided in the runtime):

```python
from app.methods.base import (
    MethodBusinessError, MethodExecutionError, MethodResult,
    MethodCancelled, MethodTimeoutError,
)
```

### 3.1 Host API: `MethodContext`

`context` is the controlled host API (`app/methods/base.py: MethodContext`); it exposes no database connections or ORM sessions. Read-only metadata:

| Attribute | Description |
| --- | --- |
| `run_id` | Current Run id |
| `node_id` | Method node id in the Task |
| `execution_id` | Node execution record id (unchanged across retries; usable as a natural idempotency key) |
| `attempt` | Current attempt number (starting at 1) |
| `task_id` / `task_version` | Task id and version of the current Run |
| `trigger_source` | `api` / `webhook` / `schedule` / `subflow` |
| `parent_run_id` | Parent Run id for subflow runs, otherwise `None` |
| `idempotency_key` | Computed from method `idempotency`: `execution_id` -> same as `execution_id`; `client_key` -> Run `idempotency_key` (possibly empty); `none` -> `""` |
| `timeout` | Effective timeout seconds for this execution |
| `cancel_event` | Underlying `threading.Event` (rarely needed directly) |

Methods:

| Method | Description |
| --- | --- |
| `is_cancelled() -> bool` | Whether cancellation has been requested |
| `raise_if_cancelled()` | Raises `MethodCancelled` if cancelled |
| `await sleep(seconds, step=0.05)` | Cancellable sleep (raises `MethodCancelled` when cancelled) |
| `log(message, *, level="info", **data)` | Structured log (includes run_id / node_id / execution_id / attempt); `level` is `debug/info/warning/error` |
| `elapsed() -> float` | Seconds since context creation |
| `host` | Returns `context` itself (compatibility accessor) |

### 3.2 Idempotency and Side-Effect Semantics (Plugin View)

| `side_effect` | `idempotency` | Auto-retry after `execution_error` / `timeout`? | Notes |
| --- | --- | --- | --- |
| `false` | any | Yes (subject to `max_attempts` / `retry_on`) | No side effects |
| `true` | `execution_id` | Yes | Every node execution has a stable `execution_id`; pass `context.idempotency_key` to external systems for deduplication |
| `true` | `client_key` | Only when the Run carries an idempotency key (`context.idempotency_key` non-empty) | Otherwise the node and Run become `interrupted` with `SIDE_EFFECT_UNCONFIRMED`, requiring explicit confirmation then `resume` |
| `true` | `none` | No | Failure also enters `SIDE_EFFECT_UNCONFIRMED` interruption |

`business_error` is never retried under any configuration. Retries reuse the same `execution_id`, increment `attempt`, and increment the job `lease_version` (fencing token); late commits from old leases are rejected (`JOB_LEASE_LOST`). See `docs/architecture.md` §5 for the full matrix.

## 4. Loading and Hooks

### 4.1 Package Import and Unique Synthesized Package Name

When enabled (or loaded at startup), the loader imports the package through the install directory's `__init__.py` under a **unique synthesized package name**:

```
duracron_plg_<safe_plugin_id>_<safe_version>_<sha1(plugin_id + "@" + version)[:8]>
```

where `safe_*` replaces characters outside `[A-Za-z0-9_]` with `_`. Therefore:
- different versions of the same plugin and different plugins never conflict in module names;
- plugins must use **relative imports** (`from ._store import STOCK`, `from .methods import ...`), never hardcode the top-level package name;
- before each load, old modules under that synthesized prefix are removed from `sys.modules`; on failure, partially imported modules are cleaned up.

Load steps: import package `__init__.py` -> run plugin-level registration hook if configured (`module:attr`, see §4.3) -> import each method entrypoint module and resolve the callable -> verify `loaded.methods` keys exactly match the manifest declarations -> run optional `on_load` hook -> return runtime object. Any failure -> `PLUGIN_LOAD_FAILED` (HTTP 422), version status `failed` with `last_error`, registered methods `disabled`.

### 4.2 `on_load(host)` Hook

`__init__.py` may define:

```python
def on_load(host) -> None:
    host.log("inventory plugin loaded")
```

`host` provides `plugin_id`, `version`, and `log(msg, level="info")`. `on_load` runs after package import and all method resolution; an exception counts as load failure (`PLUGIN_LOAD_FAILED`). It must be synchronous.

### 4.3 Plugin-Level Registration Hook (Optional, `entrypoint: "module:attr"`)

If `manifest.entrypoint` uses `"module:attr"` (e.g. `"registration:register"`), the loader imports that module inside the package (`duracron_plg_xxx.registration`) and calls `attr(registrar)` (must be synchronous). `registrar` provides `declare(method_id, version="")` / `register(...)` for declarations; a returned list/tuple/set is merged into the declarations. If the declaration set is non-empty, its method names must **exactly match** the manifest `methods` declarations (counts and names); otherwise `PLUGIN_LOAD_FAILED`. The hook never replaces the manifest: `manifest.json` is always the single source of truth.

## 5. `requirements.txt`

- Each non-empty, non-`#` comment line contributes its leading package name (`^[A-Za-z0-9][A-Za-z0-9_.-]*`); option lines starting with `-` are ignored.
- Before enable/startup load, each package is checked with `importlib.metadata.distribution(name)`; missing packages fail loading with `PLUGIN_LOAD_FAILED`, and `details[0].missing_requirements` lists the missing lines.
- The engine **never** installs packages at runtime. Third-party dependencies must be included when building the Docker image (see `docs/deployment.md`), or rely on the standard library and engine dependencies.

## 6. Lifecycle and State Machine

| Status | Meaning |
| --- | --- |
| `uploaded` | ZIP validated and installed; code not loaded; methods not registered |
| `enabled` | Code loaded; methods registered as `available` |
| `disabled` | Disabled; methods registered as `disabled` (existing runs can still resolve via their frozen snapshot and complete) |
| `failed` | Load/enable failed; `last_error` records the reason; methods are `disabled` |
| `uninstalled` | Uninstalled: install directory moved to cold backup `<ENGINE_PLUGIN_DIR>/.cold/<plugin_id>/<version>`, `install_path=NULL`, `cold_path` set, methods `disabled` |

Allowed transitions:
- `upload` -> `uploaded`
- `enable`: `uploaded` / `disabled` / `failed` -> `enabled` (`enabled` returns idempotently); other states (e.g. `uninstalled`) -> 409 `INVALID_STATE`
- `disable`: `enabled` -> `disabled` (`disabled` returns idempotently); other states -> 409 `INVALID_STATE` (`failed` cannot be disabled directly)
- `uninstall`: `enabled` / `disabled` / `uploaded` / `failed` -> `uninstalled` (`uninstalled` idempotent); protected by active runs
- `delete`: any state (protected by active runs and published/deprecated Task versions); removes the plugin's `method_registry` rows and `plugin_versions` record, removes the `plugins` record when no versions remain, and cleans install and cold directories

Notes:
- On `enable`, if `loaded.methods` differs from the manifest, files are missing, requirements are missing, or import/entrypoint fails -> status `failed`, `last_error` recorded, returns 422 `PLUGIN_LOAD_FAILED`. A `failed` version can be enabled again (e.g. after fixing environment dependencies); the same `plugin_id@version` cannot be uploaded twice—`delete` the version before uploading different contents.
- On `enable`, a method conflict with the registry -> status `failed`, `last_error` records the conflict, returns 409 `METHOD_CONFLICT`.
- At engine startup (`Engine.startup()` -> `load_enabled_plugins()`): loads all `status='enabled'` versions, checking requirements and code; a single plugin failure only marks that version `failed` with `last_error` and **does not block startup**.
- After `disable`: creating new runs for published Tasks fails because methods are unavailable (publish validation reports `TASK_VALIDATION_ERROR` with details `METHOD_DISABLED`; already published tasks return 409 `METHOD_DISABLED` for new runs); however **existing active/resumable runs** still complete via their frozen dependency snapshot.
- Plugin endpoints: `/plugins/upload`, `/plugins`, `/plugins/{plugin_id}`, `/plugins/{plugin_id}/versions/{version}`, and `enable/disable/uninstall/delete` (see `docs/api.md` §2.5; shorthand `/plugins/{id}/enable|disable|uninstall` and `DELETE /plugins/{id}` require `version` via query or JSON body; missing returns 400 `VERSION_REQUIRED`).

## 7. Dependency Protection (Uninstall/Delete)

- **Active/resumable Run protection**: if any run in `pending` / `running` / `waiting` / `cancelling` / `interrupted` references the plugin version in its `dependency_snapshot_json` (`provider_type=plugin`, matching `provider_id` and `provider_version`), both `uninstall` and `delete` return 409 `PLUGIN_DEPENDENCY_ACTIVE_RUN` with `details` `[{"plugin_id", "version", "run_ids": [...]}]`. Finish/fail/cancel those runs first.
- **Task version reference protection (delete only)**: if any `published` or `deprecated` Task version has frozen publish-time dependencies (`task_version_dependencies`) referencing the plugin version, `delete` returns 409 `PLUGIN_DEPENDENCY_TASK_REF` with `details` items `{task_id, task_version, status, method_id, method_version}`. `draft` versions do not protect; `uninstall` is allowed (it does not delete method rows, only changes state and file location).
- Frozen provider resolution (Run execution/recovery):
  - `enabled` / `disabled`: install files exist and load successfully -> usable for execution/recovery even when globally `disabled`;
  - `uninstalled`: unavailable by default -> recovery marks runs `interrupted` (`FROZEN_PROVIDER_UNAVAILABLE`), `resume` returns 409 with the same code; only when `ENGINE_RELOAD_UNINSTALLED_FOR_RECOVERY=true` is the plugin reloaded from `cold_path`;
  - new runs accept only `available` and loaded methods; otherwise `METHOD_NOT_FOUND` / `METHOD_VERSION_NOT_FOUND` / `METHOD_DISABLED`.

## 8. Example Plugin: `examples/plugins/inventory_plugin`

| Method | side_effect | idempotency | retry_policy | Notes |
| --- | --- | --- | --- | --- |
| `inventory.query@1.0.0` | `false` | `none` | `max_attempts=1` | Query stock by SKU; unknown SKU raises `MethodBusinessError("INVENTORY_SKU_NOT_FOUND", ...)` |
| `inventory.list@1.0.0` | `false` | `none` | `max_attempts=1` | Return every SKU with `quantity` and `available`, plus `total`, `available_count`, `out_of_stock_count`, `low_stock_count`, and `threshold`. Optional inputs `low_stock_only` and `threshold` (default 5) narrow the list to items with `quantity <= threshold` |
| `inventory.update@1.0.0` | `true` | `client_key` | `max_attempts=2, delay_seconds=1` | Adjusts stock; caches applied results by `context.idempotency_key` (`APPLIED` cache) so one idempotency key applies only once; insufficient stock raises business error `INVENTORY_INSUFFICIENT_STOCK` |

The example uses an in-process dict to simulate stock (`methods/_store.py`), for demonstration only. For manual testing, download the ready-to-upload ZIP from the debug console **Examples** page, or from the management API:

```bash
curl -s -o inventory_plugin.zip -H "Authorization: Bearer ${ENGINE_ADMIN_TOKEN:-}" \
  http://127.0.0.1:8000/api/v1/examples/plugins/inventory/download
curl -s -X POST http://127.0.0.1:8000/plugins/upload -F 'file=@inventory_plugin.zip'
curl -s -X POST http://127.0.0.1:8000/plugins/inventory/versions/1.0.0/enable
curl -s http://127.0.0.1:8000/plugins/inventory/versions/1.0.0
```

Alternatively package the directory locally:

```bash
cd examples/plugins && zip -r ../../inventory_plugin.zip inventory_plugin
```

The matching example Tasks are `examples/tasks/plugin/inventory_webhook.json` (with route `examples/routes/inventory_orders_webhook.json`), `examples/tasks/plugin/inventory_restock.json`, and `examples/tasks/plugin/inventory_low_stock_report.json` (`scripts/seed_examples.py` uploads, enables, imports, and publishes everything automatically).

## 9. Developer Checklist

1. `manifest.json` is at the ZIP root or in a single top-level directory; `plugin_id`/`method_id`/versions match the regex and semver; `engine_api_version` is compatible with `1.0`.
2. Each method entrypoint module exists and the function is callable; use only relative imports inside the package.
3. `input_schema` uses only supported JSON Schema subset keywords; required fields and default handling match `inputs`.
4. Methods with external side effects set `side_effect=true`, choose `idempotency=execution_id` or `client_key` as appropriate, and deduplicate using `context.idempotency_key`.
5. Use `MethodBusinessError` for business rejections (never retried), `MethodExecutionError` for transient retryable failures, and periodically check `context.is_cancelled()` / use `context.sleep` for long operations.
6. Every package in `requirements.txt` must be preinstalled in the deployment image, or use only the standard library.
7. Output must be `json.dumps`-serializable and conform to `output_schema`.
8. Before deleting/upgrading, resolve runs and published/deprecated Task versions referencing the plugin version.

See [Response kit and workflow examples](response_kit_walkthrough.md).

## Live output and transfer handles

See the [response kit source](examples/response-kit/plugin/demo.py). A live producer must await each context.stream.write or context.stream.emit. Return a small summary. The host assigns event IDs and terminal events. Check cancellation between calls. A node test can receive no stream.

For a current-Run upload use a context manager around context.open_artifact_reader(artifact_id). Read up to 65536 bytes per call until EOF. For downloads obtain context.stage_artifact(name, content_type), write bounded byte chunks, finish once to publish metadata, and call abort in finally to remove any uncommitted file. Handles are attempt-scoped. Use a real isolated Run for transfer tests.

Function-only packages use manifest_version 2. Declare functions with function_id, version, entrypoint, parameters and return_schema. The callable receives positional values. Keep it pure and deterministic. Host operations belong in Methods. Only enable trusted Python packages. The in-process backend provides no code isolation.
