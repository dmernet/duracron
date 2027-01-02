# Plugin manifest reference

`manifest.json` sits at the package root (or inside one enclosing folder in the
ZIP). The engine validates it at upload and enable time; `plugin_kit.py validate`
mirrors those rules.

## Top-level fields

| Field | Required | Rule |
|---|---|---|
| `plugin_id` | yes | `[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}` |
| `name` | yes | Non-empty string |
| `version` | yes | Semantic `x.y.z` |
| `description` | no | String |
| `engine_api_version` | yes | Compatibility expression against the engine API (e.g. `^1.0`) |
| `entrypoint` | no | Default `__init__.py`. Must be a `.py` file in the package or `<module>:<attr>` |
| `manifest_version` | no | `1` (default) or `2` (required when `functions` is present) |
| `methods` | yes* | Non-empty array unless `functions` is present |
| `functions` | rev 2 only | Array of expression-function descriptors |

Compatibility expressions: `*`, `1.0`, `1.0.0`, `^1.0`, `~1.0`, `>=1.0`,
`<2.0.0`, and space-separated conjunctions like `>=1.0 <2.0`.

## Method descriptor

| Field | Required | Rule |
|---|---|---|
| `method_id` | yes | `[A-Za-z0-9_][A-Za-z0-9_.-]{0,254}`; unique per `(method_id, version)` in the manifest |
| `version` | yes | Semantic `x.y.z` |
| `name` | no | String |
| `description` | recommended | Agents use it to choose methods |
| `entrypoint` | yes | `<module.path>:<function>` e.g. `methods.query:execute` |
| `input_schema` | recommended | JSON Schema object |
| `output_schema` | recommended | JSON Schema object |
| `timeout` | no | Positive number (seconds) |
| `retry_policy` | no | `{"max_attempts": int >= 1, "delay_seconds": number >= 0}` |
| `idempotency` | no | `none` \| `client_key` \| `execution_id` |
| `side_effect` | no | Boolean; `true` for external calls or state changes |

Notes:
- `execute(context, inputs)` is called synchronously with the parsed inputs.
- `client_key` idempotency means the method honours `context.idempotency_key`
  (same key ⇒ same result, no duplicate effect).
- `execution_id` is for deterministic/read-only work scoped to one execution.
- Keep `description`, `name` and schemas accurate — they are the public contract.

## Function descriptor (`manifest_version: 2`)

Functions are pure expression helpers callable from `dc1` expressions. They run
synchronously in the engine process and must not perform I/O.

| Field | Required | Rule |
|---|---|---|
| `function_id` | yes | `namespace.name` with ASCII identifiers; namespace not reserved (`core`, `system`, `engine`) |
| `version` | yes | Semantic; unique per `(function_id, version)` |
| `description` | recommended | String |
| `entrypoint` | yes | `<module.path>:<function>` e.g. `functions.text:slugify` |
| `parameters` | yes | Array `{ "name", "schema", "default"? }`; unique names; required parameters before defaulted ones |
| `return_schema` | yes | JSON Schema of the return value |
| `errors` | yes | Non-empty array of unique error-code strings |
| `examples` | yes | Non-empty array of `{"args": [...], "result": ...}` |

The function must accept exactly `len(parameters)` positional arguments. The
engine binds arguments and checks the signature at enable time.

## Package layout

```
my_plugin/
  manifest.json
  __init__.py            # package marker (entrypoint default)
  methods/
    __init__.py
    query.py             # def execute(context, inputs) -> dict
  functions/             # manifest revision 2 only
    __init__.py
    text.py              # def slugify(value: str) -> str
  requirements.txt       # optional; deps must already exist in the engine image
```

- `manifest.json` at the ZIP root or under one enclosing folder.
- `methods/__init__.py` is expected when method modules exist.
- Keep the tree minimal: no `__pycache__`, `*.pyc`, `.git`, `.venv`, `.env`,
  private keys, or unrelated files.

## Engine validation beyond the manifest

Upload performs static checks and stores the version. Enabling imports the
Python package and registers methods/functions. Task graphs, method bindings and
dependency availability are validated by the engine at publish/run time: a
valid manifest is necessary but not sufficient — verify by running a task on a
disposable instance.
