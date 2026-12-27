# Response kit and workflow examples

Use a disposable instance bound to 127.0.0.1 with one worker and separate Engine and Business SQLite files. The example Routes are anonymous. Keep them off public networks. Run commands from the repository root with Bash, curl and jq. For database paths and startup options see [deployment](deployment.md).

## Build and start

Stop the old container and back up both databases, plugin files and artifacts together before upgrading. Revisions 0003 through 0005 add response metadata, stream storage and import plans. Existing response rows default to JSON. Restore the coordinated backup for rollback after writing new data. Downgrade can refuse non-JSON rows.

```bash
docker build -t duracron .
docker run -d --name duracron-response-kit \
  -p 127.0.0.1:8000:8000 \
  -e ENGINE_PUBLIC_BASE_URL=http://127.0.0.1:8000 \
  duracron
```

The container entrypoint applies migrations before starting the single worker. Remove it with `docker rm -f duracron-response-kit` when finished.

In a second shell set ENGINE_ADMIN_TOKEN to the same value if configured. Use the management token only for management requests.

```bash
base=http://127.0.0.1:8000
kit=docs/examples/response-kit
admin() { curl -fsS -H "Authorization: Bearer ${ENGINE_ADMIN_TOKEN:-}" "$@"; }
publish() {
  admin --json "@$1" "$base/tasks" &&
  admin -X POST "$base/tasks/$(jq -r .task_id "$1")/versions/$(jq -r .version "$1")/publish"
}
install_route() {
  publish "$kit/$1.json" && admin --json "@$kit/$1.route.json" "$base/routes"
}
admin -F "file=@$kit/response_kit.zip" "$base/plugins/upload"
plugin=/plugins/response_kit/versions/1.1.0
admin -X POST "$base$plugin/enable"
for mode in text binary empty redirect page stream sse; do install_route "$mode" || break; done
```

## Check HTTP delivery

```bash
curl -i "$base/webhooks/demo/text"
curl -sS "$base/webhooks/demo/binary" | od -An -tx1
curl -i "$base/webhooks/demo/empty"
curl -i "$base/webhooks/demo/redirect"
curl -i "$base/webhooks/demo/page"
curl -I "$base/assets/response_kit/1.1.0/mark.png"
curl -N -X POST "$base/webhooks/demo/stream"
curl -N -X POST "$base/webhooks/demo/sse"
```

Expect Hello world in three writes for raw streaming, and three delta events followed by done for SSE. Network reads can combine writes. In Debugger inspect the first data time, last ID and terminal event. Stop closes the reader. A disconnected SSE producer can continue. Use Runs to cancel the Run. Raw output cannot be resumed.

[Resume client](examples/resume.mjs) starts once and reconnects with GET and the last processed ID. In Node with fetch support run the following command.

```bash
node --input-type=module -e 'import {readReport} from "./docs/examples/resume.mjs"; await readReport("http://127.0.0.1:8000", console.log)'
```

For a header-authenticated Route set config.auth to
`{"type":"header","header":"X-Demo-Key","secret_name":"demo_key"}` after provisioning that Secret. Pass the same header as the third argument to readReport. Keep resume tokens out of URLs, logs and persistent storage. A 204 ends replay, 409 indicates a conflicting subscriber or invalid cursor position, and 410 indicates expired data. Never automatically repeat the initiating POST.

The host can proxy webhooks, webhook-streams and assets independently. Configure ENGINE_PUBLIC_BASE_URL with the external prefix, or set ENGINE_ASSET_BASE_URL for a separate asset prefix. Strip the relevant prefix at the proxy, preserve authentication and resume headers, disable stream buffering and set the read timeout above the heartbeat interval. Forward only declared assets. The [template](examples/response-kit/plugin/templates/result.html) stays private. The [renderer](examples/response-kit/plugin/demo.py) escapes text and resolves versioned URLs through context.assets.url.

## Install a Business report

Inspect the [schema](examples/response-kit/plugin/resources/schemas/pages.json) and [seed](examples/response-kit/plugin/resources/seeds/home.json). Uploading the package does not install either. Preview with the same actor and selection that will apply the plan.

```bash
resources="$base/api/v1$plugin/resources"
preview=$(admin --json '{}' "$resources/preview")
echo "$preview" | jq .data
```

On a fresh database expect creation of demo_pages and its home record. After reviewing the target, changes and conflicts, apply the approved ID.

```bash
plan=$(echo "$preview" | jq -er '.data.plan_id') &&
admin --json "$(jq -n --arg id "$plan" '{plan_id:$id}')" "$resources/apply"
install_route report
curl -fsS "$base/webhooks/demo/report"
```

Expect Orders &amp;amp; returns in HTML source. [Report Task](examples/response-kit/report.json) uses core.db_query with a bound ID. Repeat preview to check for unchanged resources. Samples default to off. Changing include or prune requires another preview. On BUNDLE_PLAN_STALE review a new preview. On RECOVERY_REQUIRED retain the operation ID, check GET /api/v1/bundle-operations/{id} and use POST /api/v1/bundle-operations/{id}/retry. Recovery consults the Business receipt. Do not manually reinsert rows.

## Dates, mapping and bounded iteration

```bash
publish docs/examples/dc1-loop.json
run=$(admin --json '{"input":{"count":3}}' "$base/tasks/dc1_loop/versions/1.0.0/run" | jq -er .data.run.run_id)
admin "$base/runs/$run" | jq .data
```

Poll the last command until terminal. The [counter](examples/dc1-loop.json) returns count 3, total 6 and empty collected arrays. Try count 0 for zero iterations and 11 for LOOP_LIMIT_EXCEEDED. The final iteration takes continue and updates state once. Both updates read the previous state.

Opt in with settings.expression_language set to dc1 and expression_timezone set to Asia/Shanghai. Copy these fields into a request body for an inclusive reporting interval. Starting at the month boundary avoids short-month overflow. For 2024-03-01 expect 2024-02-01 through 2024-02-29.

```json
{
  "from": "${now().startOf('month').add(-1,'month').format('YYYY-MM-DD')}",
  "through": "${now().add(-1,'day').format('YYYY-MM-DD')}",
  "account": "${object.mapFields(input,{code:{paths:['account_id','id']}})}"
}
```

Use core.http_request version 1.1.0 for ordered form fields, multipart or artifact transfer. For repeated form keys set body_mode to form and body to [["tag","one"],["tag","two"]]. For a file set body_mode to multipart and body to [{"name":"file","artifact_id":"${input.artifact_id}"}] with an authorized artifact in the current Run. Select response_mode artifact for a large download. Set status_policy to require_2xx to reject other status codes. Enable retries only when the remote operation is safe to repeat.

## Verification

Run python -m pytest -q with loopback binding enabled. For the browser smoke test install Playwright and Chrome locally and run node tools/debugger/tests/live.cjs. Repeat the stream tests through your own ingress before deployment. Local transport tests cannot establish proxy buffering or production recovery behavior.

For a local Debugger opened from file://, set ENGINE_CORS_ORIGINS to the literal string null on the isolated test instance before startup. A wildcard configuration does not expose resume credentials to browser JavaScript. For hosted use, configure the exact trusted origin. In Methods open Functions and expand Preview built-in expressions. Submit the default sample to verify the result 2024-02-01. Use disposable inputs.

Version 1.1.0 keeps the original Task IDs. Keep existing 1.0.0 pins installed during upgrades. The report reads the public fixture title and a trusted demo_templates row with id 1. Only an empty lookup falls back to the private page template. A query failure, null body or invalid placeholder fails rendering. Never populate these anonymous pages with account data. Set the demo_pages title to Ready to compare the two UTF-8 responses byte for byte.
