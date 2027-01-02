---
name: duracron-plugin
description: Author, validate, package and upload Python plugins for DuraCron (methods and expression functions). Use when a required method or expression function is missing from a DuraCron instance, or a user asks to build, review, test or install a DuraCron plugin.
---

# DuraCron plugin authoring skill

DuraCron plugins are Python ZIP packages described by `manifest.json`. An
enabled plugin registers **methods** (side-effecting or read-only steps that task
nodes call) and optionally **expression functions** (pure functions usable in
`dc1` expressions, manifest revision 2). Plugin code runs inside the Engine
process with Engine privileges, so authoring is review-gated.

Helpers:
- `plugin-kit/plugin_kit.py` — `init`, `add-method`, `validate`, `test`, `build`, `upload`. Stdlib only.
- `plugin-kit/templates/` — `basic`, `multi`, `rest`, `function` starters.
- `examples/plugins/` — full reference packages (`inventory_plugin`, `duracron_data`, `duracron_comms`).
- `references/manifest-reference.md` — every manifest field and validation rule.
- `references/context-api.md` — the `MethodContext` host API and error classes.
- `references/examples.md` — worked examples of methods, idempotency, REST connectors and functions.

## When to use

- A workflow needs a capability no installed method provides: check
  `GET /api/v1/methods` and `GET /api/v1/functions` first. Use the built-in
  `core.http` method for a one-off request; generate a plugin when reusable
  authentication, normalized responses or a stable domain method is needed.
- The user asks to create, review, package or install a plugin.

If the missing method is simpler to supply with an existing method plus
expressions, prefer that over writing a plugin.

## Workflow

1. **Inspect what exists.** `GET /api/v1/meta` (features, `engine_api_version`),
   `GET /api/v1/methods`, `GET /api/v1/functions`. Confirm `plugins` feature is
   enabled and the target instance's `engine_api_version` (e.g. `1.0`).
2. **Scaffold.**
   ```sh
   K="python3 plugin-kit/plugin_kit.py"
   $K init my_plugin --plugin-id my_plugin --name "My Plugin" --description "..." --template basic
   # or: add a method to an existing package
   $K add-method my_plugin --method-id my_plugin.lookup --name "Lookup" --description "..."
   ```
   Choose the template closest to the job: `basic` (one method), `multi` (read +
   write with `client_key` idempotency), `rest` (reusable HTTP connector),
   `function` (manifest revision 2 expression function).
3. **Write the manifest.** For each method: unique `method_id@version`, concise
   `description` (agents use it to pick methods), `entrypoint`
   `methods.<module>:execute`, JSON-Schema `input_schema` / `output_schema`,
   `timeout`, `retry_policy`, `idempotency` (`none` | `client_key` |
   `execution_id`), `side_effect` boolean. Set `side_effect: true` for anything
   touching external systems or state, and never claim idempotency you do not
   implement.
4. **Implement.** `execute(context, inputs) -> dict` (synchronous). Validate
   inputs defensively, use `context.log(...)` for progress, resolve credentials
   only through `context.get_secret(name)`, raise `MethodBusinessError` for
   business rejections (never retried) and `MethodExecutionError` for transient
   failures. Return a JSON-serializable dict that satisfies `output_schema`.
   Keep supporting files beside the method modules; relative imports are fine.
5. **Declare dependencies.** Third-party packages go in `requirements.txt`.
   They are **not installed** by the engine: they must already exist in the
   target image. If a dependency is absent, report it and arrange installation
   before continuing instead of vendoring or guessing.
6. **Check locally.**
   ```sh
   $K validate my_plugin     # manifest rules, entrypoints, syntax, hygiene
   $K test my_plugin         # imports the package, calls execute() with a fake context
   $K build my_plugin        # -> my_plugin-<version>.zip (validated, clean)
   ```
   Local checks catch schema, syntax, import and contract mistakes. They cannot
   prove the Engine will register or run the plugin.
7. **Upload only.** ```$K upload my_plugin-1.0.0.zip --url http://localhost:8000 --token "$ENGINE_ADMIN_TOKEN"```
   Upload runs static checks and stores the version — it is **not enabled**.
8. **Verify on a disposable instance.** Enable the reviewed version
   (`POST /api/v1/plugins/{plugin_id}/versions/{version}/enable` or Console →
   Plugins), refresh the catalog, confirm methods appear
   (`GET /api/v1/methods?plugin_id=...`), create a test task that calls the
   method, run it, and inspect `GET /api/v1/runs/{run_id}/nodes`. Only after
   that recommend enabling on a shared instance.
9. **Report.** Plugin ID, version, method IDs + schemas, declared dependencies,
   side effects, idempotency, upload state and verification result.

## Hard rules

- **Never enable generated code automatically**, especially not on production.
  Enabling imports Python into the engine process and may execute hooks.
- **Secrets:** never put literal secrets in code, manifest or test inputs. Use
  Secret names resolved at runtime with `context.get_secret(name)`; plugin code
  must not write resolved values to logs (the engine redacts, but do not rely on it).
- **Packaging:** `manifest.json` at the ZIP root (or one enclosing folder).
  Exclude `__pycache__`, `*.pyc`, `.git`, virtualenvs, `.env`, private keys and
  unrelated files. `validate` / `build` already flag or exclude them.
- **Do not guess missing descriptor fields.** If documented inputs for a
  third-party API are unknown, report what is missing.
- **Side effects and retries:** `retry_policy.max_attempts > 1` only with real
  idempotency (`client_key` honouring `context.idempotency_key`, or
  `execution_id` for pure/deterministic work). Business errors are never retried.
- **Functions stay pure:** manifest revision 2 only; synchronous; no I/O, no
  side effects, no host operations (use methods for those); every function needs
  complete `parameters` (required parameters first, defaults last),
  `return_schema`, `errors` and `examples`.
- **Package hygiene:** one ZIP per plugin version; bump `version` for every
  change (published plugin versions are immutable).

## Handling common situations

| Situation | Approach |
|---|---|
| No target instance / offline | Scaffold, implement, validate and build locally; hand over the ZIP plus test instructions |
| `engine_api_version` mismatch | Adjust `engine_api_version` expression (`^1.0`, `>=1.0 <2.0`, …) to the instance's API |
| Missing Python dependency | List it in `requirements.txt`, report the exact package, continue only after it is installed in the target image |
| Upload rejects manifest (`PLUGIN_MANIFEST_INVALID`) | Compare with `references/manifest-reference.md`; run `plugin_kit.py validate` locally first |
| Plugin enabled but method missing | Check version state (`GET /api/v1/plugins`), refresh catalog, inspect `status` / last error |
| Task failed calling the plugin method | Inspect run nodes; `business_error` means inputs rejected — fix inputs; `execution_error` — check plugin logs and dependencies |
| Existing plugin must change | Create a new version (do not mutate an enabled version); test in isolation before switching tasks |

See `references/manifest-reference.md`, `references/context-api.md` and
`references/examples.md` for details.
