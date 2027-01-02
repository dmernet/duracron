# Quick start

Go from an empty instance to a published, webhook-triggered task in about ten minutes. Everything below uses the bundled `simple_echo` example, which only needs built-in methods.

## 1. Start the container

From the repository root, with Docker and OpenSSL installed:

```bash
export ENGINE_ADMIN_TOKEN="$(openssl rand -hex 32)"
docker build -t duracron .
docker run -d --name duracron \
  -p 127.0.0.1:8000:8000 \
  -p 127.0.0.1:8080:8080 \
  -p 127.0.0.1:8090:8090 \
  -e ENGINE_ADMIN_TOKEN \
  -e DURACRON_MCP_PROFILE=workflow_author \
  -v duracron_data:/app/data \
  -v duracron_plugins:/app/plugins \
  duracron
```

Wait for readiness:

```bash
curl --retry 10 --retry-connrefused --retry-delay 1 -fsS http://127.0.0.1:8000/readyz
```

Three ports are exposed:

| Port | What lives there |
| --- | --- |
| `8000` | Engine: management API, webhooks, `/docs` (interactive API) |
| `8080` | Tools: Console, [Documents](http://127.0.0.1:8080/documents/), [Examples](http://127.0.0.1:8080/examples/) |
| `8090` | MCP endpoint for AI agents |

All management calls below need the token header: `-H "Authorization: Bearer $ENGINE_ADMIN_TOKEN"`.

## 2. Connect the Console (optional but recommended)

Open the [Console](http://127.0.0.1:8080/console/), click the connection button at the bottom left, keep the default URL and paste the token (`printf '%s\n' "$ENGINE_ADMIN_TOKEN"`). Check **Overview** for worker readiness. With the Console connected you can do the whole quick start by clicking instead of curling.

## 3. Create and publish a task

Take the example definition and register it as a draft, then publish it:

```bash
curl -s -X POST http://127.0.0.1:8000/api/v1/tasks \
  -H "Authorization: Bearer $ENGINE_ADMIN_TOKEN" \
  -H 'Content-Type: application/json' \
  -d @tools/examples/tasks/simple_echo.json

curl -s -X POST http://127.0.0.1:8000/api/v1/tasks/simple_echo/versions/1.0.0/publish \
  -H "Authorization: Bearer $ENGINE_ADMIN_TOKEN"
```

What just happened: `POST /api/v1/tasks` stores version `1.0.0` as a **draft**; `publish` runs full publish validation and freezes it — published versions are immutable, so iterating means creating version `1.0.1`.

Prefer the browser? Open [Examples](http://127.0.0.1:8080/examples/), copy the `simple_echo` JSON, then use **Tasks → New task → Validate → Save draft → Publish** in the Console.

## 4. Trigger a run over the API

```bash
curl -s -X POST http://127.0.0.1:8000/api/v1/tasks/simple_echo/versions/1.0.0/run \
  -H "Authorization: Bearer $ENGINE_ADMIN_TOKEN" \
  -H 'Content-Type: application/json' -H 'Idempotency-Key: demo-1' \
  -d '{"input":{"message":"hello"}}'
```

You get back `{"run": {...}, "duplicate": false}` with a `run_id`. Inspect it:

```bash
curl -s http://127.0.0.1:8000/api/v1/runs/<run_id> \
  -H "Authorization: Bearer $ENGINE_ADMIN_TOKEN" | python3 -m json.tool
curl -s "http://127.0.0.1:8000/api/v1/runs/<run_id>/nodes?page_size=100" \
  -H "Authorization: Bearer $ENGINE_ADMIN_TOKEN"
```

The run is `success` and its output contains the reshaped fields from the `shape` node. The `Idempotency-Key` header is optional; replaying the same key returns the existing run instead of starting a second one.

## 5. Put a webhook in front

Create a route that binds `POST /webhooks/echo` to the published task (routes require the task to allow `webhook` triggers — `simple_echo` does):

```bash
curl -s -X POST http://127.0.0.1:8000/api/v1/routes \
  -H "Authorization: Bearer $ENGINE_ADMIN_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{
    "name": "Echo webhook",
    "path": "echo",
    "http_method": "POST",
    "task_id": "simple_echo",
    "task_version": "1.0.0"
  }'
```

Now call it — no token needed for webhooks:

```bash
curl -i -X POST http://127.0.0.1:8000/webhooks/echo \
  -H 'Content-Type: application/json' \
  -d '{"message":"hi","body":{"order_id":"A-1024"}}'
```

The `response` node in the task commits the HTTP reply (`200` with the echo payload) while the final `audit` node keeps running in the background. Open **Runs** in the Console to see both.

## 6. Make it recurring (optional)

Add a schedule so the same task fires on cron:

```bash
curl -s -X POST http://127.0.0.1:8000/api/v1/schedules \
  -H "Authorization: Bearer $ENGINE_ADMIN_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{
    "schedule_id": "echo-every-5m",
    "name": "Echo every 5 minutes",
    "cron": "*/5 * * * *",
    "timezone": "UTC",
    "task_id": "simple_echo",
    "task_version": "1.0.0",
    "input": {"message": "scheduled hello"},
    "enabled": true
  }'
```

Check `GET /api/v1/schedules` and watch runs appear with `trigger_source: "schedule"`.

## Where to go next

- [How-to guides](how_to.md) — branching, loops, parallel fan-out, subflows, approvals, retries.
- [Nodes reference](nodes.md) — every node type and port.
- [Expressions and functions](functions_expressions.md) — dc1 syntax and the 86 built-in functions.
- [Task examples](task_examples.md) — full JSON for eight patterns.
- [Mechanics and Q&A](mechanics.md) — what happens on restart, uninstall, delete.
