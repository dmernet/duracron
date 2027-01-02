# MethodContext host API

Every method receives `(context, inputs)`. `context` is a controlled host API —
plugins never receive database connections or ORM sessions.

## Attributes

| Attribute | Meaning |
|---|---|
| `run_id` | Current run identifier |
| `node_id` | Node that invoked the method |
| `execution_id` | Execution attempt identifier |
| `attempt` | 1-based attempt number |
| `task_id`, `task_version` | Task identity |
| `trigger_source` | Which trigger started the run (`api`, `webhook`, `schedule`, `subflow`, …) |
| `parent_run_id` | Parent run for subflows, else `None` |
| `idempotency_key` | Execution-scoped idempotency key (honour it for `client_key` methods) |
| `timeout` | Method timeout in seconds, if configured |

## Methods

| Call | Behavior |
|---|---|
| `context.log(message, *, level="info", **data)` | Emit a run log line; data must be JSON-serializable. Never log secret values |
| `context.get_secret(name) -> str` | Resolve an engine Secret at runtime by name. Raises `MethodBusinessError("SECRET_NOT_FOUND", ...)` if unknown. Used secret references are recorded and values are auto-redacted from logs |
| `context.read_artifact(artifact_id) -> bytes` | Read artifact content; raises `MethodBusinessError("ARTIFACT_NOT_FOUND", ...)` |
| `context.store_artifact(name, data, content_type="application/octet-stream") -> dict` | Store binary output and return metadata |
| `context.is_cancelled() -> bool` | Cooperative cancellation check |
| `context.raise_if_cancelled()` | Raise `MethodCancelled` when cancellation was requested |
| `await context.sleep(seconds, step=0.05)` | Cancellation-aware sleep; `execute()` stays synchronous — use `asyncio.run(context.sleep(...))` only if truly needed, or prefer short blocking work |

## Error classes

Import from the engine contract module (available inside the engine; the local
`plugin_kit.py test` stubs it):

```python
from app.methods.base import MethodBusinessError, MethodExecutionError
```

| Exception | Semantics | Retried? |
|---|---|---|
| `MethodBusinessError(code, message, details=None)` | Business rule rejection — invalid input, missing external record, rejected operation | Never retried automatically |
| `MethodExecutionError(code, message, details=None)` | Execution failure — third-party unavailable, internal error | Retried per `retry_policy` up to `max_attempts` |
| Any other exception | Treated as an execution failure | Per retry policy |

Return values: a JSON-serializable `dict` matching `output_schema`. Do not
return arbitrary Python objects, file handles or non-finite numbers.

## Example

```python
"""my_plugin.lookup — read one record from an external API."""
from __future__ import annotations

import json
import urllib.request
from typing import Any

from app.methods.base import MethodBusinessError, MethodExecutionError


def execute(context: Any, inputs: dict) -> dict:
    record_id = str(inputs["id"])
    token = context.get_secret("crm_token")          # never log the value
    req = urllib.request.Request(
        f"https://crm.example.com/customers/{record_id}",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise MethodBusinessError("CUSTOMER_NOT_FOUND", f"No customer {record_id}") from exc
        raise MethodExecutionError("CRM_UNAVAILABLE", f"CRM returned HTTP {exc.code}") from exc
    except OSError as exc:
        raise MethodExecutionError("CRM_UNREACHABLE", str(exc)) from exc
    context.log("my_plugin.lookup", id=record_id, found=True)
    return {"id": payload["id"], "name": payload["name"], "tier": payload.get("tier", "standard")}
```

## Simulated context in `plugin_kit.py test`

`plugin_kit.py test` installs a stub `app.methods.base` (so the import above
works without the engine) and provides a `FakeContext`:

- `log` prints to stdout; `idempotency_key` is a fresh local key per call.
- `get_secret`, `read_artifact`, `store_artifact` raise `MethodBusinessError`
  (they are unavailable locally) — expect those paths to fail locally.
- The package is imported as a synthetic package so relative imports inside
  `methods/` work.
