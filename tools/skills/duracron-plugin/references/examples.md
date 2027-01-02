# Worked plugin examples

Shared reference definitions live in `examples/tasks/` and complete packages in
`examples/plugins/` at the repository root:
- `inventory_plugin` — three methods: read-only query/list, side-effecting update
  with `client_key` idempotency and `_store.py` shared helper.
- `duracron_data` — multi-method data-format pack (CSV/XML/YAML).
- `duracron_comms` — notification-style methods.

## 1. Minimal read-only method

`manifest.json` method entry:

```json
{
  "method_id": "acme.lookup",
  "name": "Lookup",
  "version": "1.0.0",
  "description": "Look up one record by id.",
  "entrypoint": "methods.lookup:execute",
  "input_schema": {
    "type": "object",
    "properties": { "id": { "type": "string", "minLength": 1 } },
    "required": ["id"],
    "additionalProperties": false
  },
  "output_schema": {
    "type": "object",
    "properties": { "found": { "type": "boolean" }, "value": { "type": ["string", "null"] } },
    "required": ["found", "value"]
  },
  "timeout": 10,
  "retry_policy": { "max_attempts": 2, "delay_seconds": 1 },
  "idempotency": "execution_id",
  "side_effect": false
}
```

`methods/lookup.py`:

```python
from __future__ import annotations
from typing import Any

def execute(context: Any, inputs: dict) -> dict:
    key = str(inputs["id"])
    value = {"A-1": "alpha"}.get(key)
    context.log("acme.lookup", key=key, found=value is not None)
    return {"found": value is not None, "value": value}
```

## 2. Side-effecting method with client-key idempotency

```python
_APPLIED: dict[str, dict] = {}

def execute(context: Any, inputs: dict) -> dict:
    key = str(inputs["id"])
    idem = getattr(context, "idempotency_key", "") or ""
    if idem and idem in _APPLIED:
        return _APPLIED[idem]
    result = _apply_external_change(key, inputs["value"])   # your write
    if idem:
        _APPLIED[idem] = result
    return result
```

Manifest: `"side_effect": true, "idempotency": "client_key"`,
`"retry_policy": {"max_attempts": 2, "delay_seconds": 1}`. The engine passes the
same key for retries of the same step and for `Idempotency-Key`-keyed reruns.

## 3. Business rejection vs execution failure

```python
from app.methods.base import MethodBusinessError, MethodExecutionError

def execute(context, inputs):
    if inputs["sku"] not in CATALOG:
        raise MethodBusinessError("SKU_NOT_FOUND", f"Unknown SKU {inputs['sku']}")
    try:
        return call_partner(inputs["sku"])
    except TimeoutError as exc:
        raise MethodExecutionError("PARTNER_TIMEOUT", "Partner did not answer") from exc
```

Business errors stop the step immediately; execution errors retry per policy.
Do not raise generic exceptions for invalid business input.

## 4. REST connector method

Use the `rest` template (`plugin-kit/templates/rest/`) for a reusable connector
with stable headers and normalized responses. Keep the built-in `core.http`
method for one-off requests. Read credentials with `context.get_secret(...)` and
never accept raw secrets as method inputs. Mark `side_effect` according to the
HTTP methods the connector allows (POST/PUT/PATCH/DELETE can mutate state).

## 5. Expression function (manifest revision 2)

```json
{
  "manifest_version": 2,
  "plugin_id": "acme.fn",
  "name": "ACME Functions",
  "version": "1.0.0",
  "engine_api_version": "^1.0",
  "entrypoint": "__init__.py",
  "methods": [],
  "functions": [
    {
      "function_id": "acme.slugify",
      "version": "1.0.0",
      "description": "Slugify text.",
      "entrypoint": "functions.text:slugify",
      "parameters": [{ "name": "value", "schema": { "type": "string", "minLength": 1 } }],
      "return_schema": { "type": "string" },
      "errors": ["FUNCTION_ARGUMENT_INVALID"],
      "examples": [{ "args": ["Hello World"], "result": "hello-world" }]
    }
  ]
}
```

`functions/text.py`:

```python
import re

def slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(value).strip().lower()).strip("-")
```

The function must be synchronous, accept exactly the declared argument count and
have no side effects.

## 6. Verify after upload

```sh
K="python3 plugin-kit/plugin_kit.py"
$K validate my_plugin && $K test my_plugin && $K build my_plugin
$K upload my_plugin-1.0.0.zip --url http://localhost:8000 --token "$ENGINE_ADMIN_TOKEN"

# 1. review state (uploaded != enabled)
curl -s -H "Authorization: Bearer $ENGINE_ADMIN_TOKEN" \
  "http://localhost:8000/api/v1/plugins?plugin_id=my_plugin"
# 2. enable on a disposable instance only
curl -s -X POST -H "Authorization: Bearer $ENGINE_ADMIN_TOKEN" -H 'Content-Type: application/json' \
  -d '{}' "http://localhost:8000/api/v1/plugins/my_plugin/versions/1.0.0/enable"
# 3. confirm the method registered and test it with a task via the duracron skill
curl -s -H "Authorization: Bearer $ENGINE_ADMIN_TOKEN" \
  "http://localhost:8000/api/v1/methods?plugin_id=my_plugin"
```
