/* Node documentation: shared by the full Node Docs page and the Task Builder help panel.
 * Content is intentionally static: it works without a running instance and never
 * fetches anything. Plugin / unknown methods are documented from /methods metadata. */
'use strict';

const NODE_DOC_ANCHOR = (prefix, name) => 'doc-' + prefix + '-' + String(name || '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '');

const NODE_DOC_BLOCKS = {
  method: {
    anchor: 'doc-block-method',
    title: 'Method node',
    subtitle: 'Call one available method and keep its output for later steps',
    tags: ['block', 'method'],
    summary: 'A Method node runs a built-in or plugin method once. Choose the method and version, fill the inputs declared by its schema, and optionally override timeout and retry attempts.',
    usage: `<p>The builder loads the method's <code>input_schema</code> when you pick a method or version. Each input row has a required marker <code>*</code>, a type badge, and a <strong>Value</strong> / <strong>$ref</strong> selector:</p>
      <ul>
        <li><strong>Value</strong> sends a literal. Objects, arrays and <code>any</code> inputs use the JSON tree editor; strings, numbers and booleans use a plain control.</li>
        <li><strong>$ref</strong> reads a value at runtime from the Run context. Common references are <code>input.&lt;field&gt;</code>, <code>nodes.&lt;node_id&gt;.output</code> (and any nested field), <code>loop.item</code>, <code>loop.index</code> and <code>loop.nodes.&lt;node_id&gt;.output</code>.</li>
        <li>Required inputs left empty are reported by local checks and by the engine's input validation.</li>
      </ul>
      <p>Use <strong>Test node</strong> on the block to run just this node synchronously. Builder changes are saved as a draft first so the engine has a version to execute; no Run is created.</p>`,
    fields: [
      ['node_id', 'string', 'yes', 'Unique identifier used by <code>$ref</code> paths: <code>nodes.&lt;node_id&gt;.output</code>. Must match <code>[A-Za-z_][A-Za-z0-9_-]*</code>.'],
      ['name', 'string', 'no', 'Human label shown in the builder and run views.'],
      ['method_id / method_version', 'string', 'yes', 'Method and version to execute. Only <code>available</code> methods can be selected in new Tasks.'],
      ['inputs', 'object', 'per schema', 'One row per declared input (plus any custom inputs). Required keys are marked with <code>*</code>.'],
      ['timeout', 'number', 'no', 'Per-node timeout override in seconds. Defaults to the method timeout.'],
      ['max_attempts', 'integer', 'no', 'Retry attempts on retryable failures (execution errors and timeouts). Defaults to the method retry policy.']
    ],
    outputs: `<p>The method output is stored at <code>nodes.&lt;node_id&gt;.output</code> and can be referenced by later blocks and by the final Output mapping. A failed node exposes its error at <code>nodes.&lt;node_id&gt;.error</code>. The last method node's output becomes the default Run output when Output uses <em>Last step output</em>.</p>`,
    examples: [
      {
        title: 'Write a log line from a Run input',
        code: `{
  "node_id": "log",
  "node_type": "method",
  "name": "Write log",
  "config": {
    "method_id": "core.log",
    "method_version": "1.0.0",
    "inputs": {
      "message": { "$ref": "input.message" },
      "level": "info",
      "data": { "$ref": "input" }
    }
  }
}`,
        note: 'In the builder, add a Method block, keep core.log, set message to $ref input.message and data to $ref input.'
      },
      {
        title: 'Chain two steps through nodes.<id>.output',
        code: `{
  "node_id": "shape",
  "node_type": "method",
  "config": {
    "method_id": "core.json_transform",
    "method_version": "1.0.0",
    "inputs": {
      "data": { "$ref": "nodes.fetch.output.body" },
      "mapping": { "orderId": "order.id", "total": "order.total" }
    }
  }
}`,
        note: 'Reference an earlier step with its node_id. Renaming a node breaks references that still use the old id; local checks and publish validation catch missing references.'
      }
    ],
    tips: [
      'Side-effecting methods need <code>allow_side_effects</code> in Node Test; the checkbox and a confirmation are required.',
      'Disabled methods stay visible when editing an old definition but cannot be selected for new blocks.',
      'Use <strong>View schema</strong> for the full JSON schema, timeout, retry policy and provider details.'
    ]
  },
  response: {
    anchor: 'doc-block-response',
    title: 'Response block',
    subtitle: 'Send the HTTP response for an API or webhook triggered Task',
    tags: ['block', 'http'],
    summary: 'A Response node commits the HTTP response for the current Run. It requires an <code>api</code> or <code>webhook</code> trigger and only the first response is sent.',
    usage: `<p>Choose the response body mode and status code:</p>
      <ul>
        <li><strong>JSON</strong> — sends a JSON body. Build the body as a tree; nested <code>{"$ref": "..."}</code> values resolve at runtime. <code>Content-Type: application/json</code> is set automatically.</li>
        <li><strong>Text</strong> — sends raw text with <code>text/plain; charset=utf-8</code>.</li>
        <li><strong>Empty</strong> — sends no body; use status <code>204</code> (the builder switches 200 to 204 when you choose this mode).</li>
      </ul>
      <p>Status codes <code>204</code>, <code>205</code> and <code>304</code> cannot carry a body. Later blocks still run after a Response node; only the first response is committed.</p>`,
    fields: [
      ['node_id', 'string', 'yes', 'Unique node id.'],
      ['body_mode', 'json | text | empty', 'yes', 'Response representation.'],
      ['status_code', 'integer', 'yes', 'HTTP status from 100 to 599 (default 200, or 204 for empty).'],
      ['body', 'json / text', 'json/text', 'JSON tree or raw text. Supports nested <code>$ref</code> values in JSON mode.']
    ],
    outputs: `<p>The response node has no useful downstream output; subsequent nodes can still run. If a default timeout response was already sent, the Response node is skipped with <code>HTTP_RESPONSE_ALREADY_SENT</code>. In Tasks without an HTTP trigger it fails with <code>RESPONSE_NODE_REQUIRES_HTTP_TRIGGER</code>.</p>`,
    examples: [
      {
        title: 'Return a reshaped JSON result',
        code: `{
  "node_id": "respond",
  "node_type": "response",
  "config": {
    "body_mode": "json",
    "status_code": 200,
    "headers": { "Content-Type": "application/json" },
    "body": {
      "ok": true,
      "order": { "$ref": "nodes.shape.output" }
    }
  }
}`,
        note: 'The example definition includes a Response block and trigger type api; the builder generates the Response node from the block.'
      }
    ],
    tips: [
      'Set trigger types to include <code>api</code> or <code>webhook</code>; the builder warns when a Response block is used without either.',
      'Do not use a Response block for background Tasks; use the Output section instead.'
    ]
  },
  if: {
    anchor: 'doc-block-if',
    title: 'If block',
    subtitle: 'Branch on one condition: true and false slots',
    tags: ['block', 'condition'],
    summary: 'An If block evaluates a structured condition expression and routes the Run to its <strong>Then</strong> slot when true or its <strong>Else</strong> slot when false.',
    usage: `<p>Conditions are JSON expression objects. Binary operators need <code>left</code> and <code>right</code>; each side can be a literal or a <code>$ref</code>. The builder exposes these operators:</p>
      <ul>
        <li>Comparison: <code>eq</code>, <code>ne</code>, <code>gt</code>, <code>gte</code>, <code>lt</code>, <code>lte</code></li>
        <li>Membership / text: <code>in</code>, <code>not_in</code>, <code>contains</code>, <code>starts_with</code>, <code>ends_with</code></li>
        <li>Null checks: <code>is_null</code>, <code>not_null</code> (use <code>left</code>)</li>
      </ul>
      <p>Composite expressions in the JSON schema use <code>{"operator":"and","operands":[...]}</code>, <code>{"operator":"or","operands":[...]}</code> and <code>{"operator":"not","operand":{...}}</code>. The result must be a boolean; a type mismatch fails with <code>EXPRESSION_TYPE_ERROR</code>.</p>
      <p>The Then and Else slots are generated as <code>true</code> and <code>false</code> ports. An empty slot connects straight to the next block.</p>`,
    fields: [
      ['condition', 'expression object', 'yes', 'Structured condition built in the JSON tree; supports <code>$ref</code> operands.'],
      ['then', 'slot', 'no', 'Blocks executed on <code>true</code>.'],
      ['else', 'slot', 'no', 'Blocks executed on <code>false</code>.']
    ],
    outputs: `<p>The node outputs <code>result</code> (boolean) and <code>port</code> (<code>true</code> / <code>false</code>). Downstream nodes are wired through the selected slot.</p>`,
    examples: [
      {
        title: 'Route amounts >= 100 to manual review',
        code: `{
  "node_id": "check_amount",
  "node_type": "condition.if",
  "config": {
    "expression": {
      "operator": "gte",
      "left": { "$ref": "input.amount" },
      "right": 100
    }
  }
}`,
        note: 'Put the manual-review blocks in Then and the automatic path in Else.'
      }
    ],
    tips: [
      'Both operands must have compatible types: compare number with number, string with string.',
      'For many discrete branches use a Case block instead of nested If blocks.'
    ]
  },
  case: {
    anchor: 'doc-block-case',
    title: 'Case block',
    subtitle: 'Multi-way branch: first matching case wins',
    tags: ['block', 'condition'],
    summary: 'A Case block evaluates one expression and compares it against an ordered list of cases. The first matching case routes to its slot; otherwise the Default slot runs.',
    usage: `<p>Set the <strong>expression</strong> (left operand) to a Value or <code>$ref</code>. Each case has:</p>
      <ul>
        <li><code>case_id</code> — unique port name, used as the generated edge port. <code>default</code> is reserved.</li>
        <li><code>operator</code> — the same comparison operators as If, e.g. <code>eq</code>, <code>lt</code>, <code>in</code>, <code>contains</code>.</li>
        <li><code>value</code> — literal (JSON) or <code>$ref</code> reference.</li>
      </ul>
      <p>Cases are evaluated top to bottom. The generator creates one edge port per case id plus a <code>default</code> port. Empty case slots fall through to the next block after the Case.</p>`,
    fields: [
      ['expression', 'value or $ref', 'yes', 'Value compared against each case.'],
      ['case_id', 'string', 'per case', 'Unique port name; cannot be <code>default</code>.'],
      ['operator', 'enum', 'per case', 'Comparison operator such as <code>eq</code>, <code>lt</code>, <code>contains</code>.'],
      ['cases[].body', 'slot', 'no', 'Blocks for that case.'],
      ['defaultBody', 'slot', 'no', 'Blocks when no case matches. Always available.']
    ],
    outputs: `<p>The node outputs <code>matched</code> set to the matched case id (or <code>default</code>) and follows that port. The generated <code>default</code> port always exists.</p>`,
    examples: [
      {
        title: 'Three buckets by amount',
        code: `{
  "node_id": "review_bucket",
  "node_type": "condition.case",
  "config": {
    "expression": { "$ref": "input.amount" },
    "cases": [
      { "case_id": "zero", "operator": "eq", "value": 0 },
      { "case_id": "small", "operator": "lt", "value": 50 }
    ],
    "default": true
  }
}`,
        note: 'Case zero routes amount == 0, small routes amounts below 50, and everything else takes default.'
      }
    ],
    tips: [
      'Case ids become edge port names: keep them short, unique and descriptive.',
      'The builder warns when there are no cases or when two cases share an id.'
    ]
  },
  loop: {
    anchor: 'doc-block-loop',
    title: 'Loop block',
    subtitle: 'Run the body once per collection item',
    tags: ['block', 'loop'],
    summary: 'A Loop block iterates over an array expression. The body runs for each item; results are collected into the loop output.',
    usage: `<p>Provide the <strong>collection</strong> as a <code>$ref</code> or JSON value that resolves to an array. The builder generates <code>for_each</code> mode with:</p>
      <ul>
        <li><code>max_iterations</code> — iteration cap (default 50, minimum 1).</li>
        <li><code>item_variable</code> / <code>index_variable</code> — optional names; the standard scope references are <code>loop.item</code> and <code>loop.index</code>.</li>
      </ul>
      <p>Inside the loop body, reference iteration values with <code>loop.item</code>, <code>loop.index</code>, and inner node results with <code>loop.nodes.&lt;node_id&gt;.output</code>. The body must contain at least one block, and a Loop cannot be the last block inside a loop body or parallel branch.</p>`,
    fields: [
      ['collection', 'array or $ref', 'yes', 'Array to iterate over.'],
      ['max_iterations', 'integer', 'yes', 'Upper bound; the engine also enforces its own global limit.'],
      ['item_variable', 'string', 'no', 'Optional name for the current item.'],
      ['index_variable', 'string', 'no', 'Optional name for the 0-based index.'],
      ['body', 'slot', 'yes', 'Blocks executed per iteration.']
    ],
    outputs: `<p>The loop output contains <code>items</code> (collected iteration results), <code>count</code> and <code>iterations</code>; each iteration carries its <code>item</code>, <code>index</code> and inner <code>nodes</code> results. Reference the loop node with <code>nodes.&lt;node_id&gt;.output</code>.</p>`,
    examples: [
      {
        title: 'Transform every item in input.items',
        code: `{
  "node_id": "each_item",
  "node_type": "loop",
  "config": {
    "mode": "for_each",
    "collection": { "$ref": "input.items" },
    "item_variable": "item",
    "index_variable": "index",
    "max_iterations": 50
  }
}`,
        note: 'Inside the body, use data {"value": {"$ref": "loop.item"}} or reference inner step outputs through loop.nodes.<id>.output.'
      }
    ],
    tips: [
      'An oversized collection or hitting the cap fails with <code>LOOP_LIMIT_EXCEEDED</code>.',
      'Use <code>core.json_transform</code> or a plugin method in the body to reshape each item.'
    ]
  },
  parallel: {
    anchor: 'doc-block-parallel',
    title: 'Parallel block',
    subtitle: 'Fan out branches and join at parallel.join',
    tags: ['block', 'parallel'],
    summary: 'A Parallel block starts two or more branches concurrently and meets at an automatically generated <code>parallel.join</code> node.',
    usage: `<p>Each branch has a unique <code>branch_id</code> and its own block slot. Choose the failure policy:</p>
      <ul>
        <li><strong>continue</strong> — a branch failure is recorded in the join output and the Run continues.</li>
        <li><strong>fail_fast</strong> — the first branch failure cancels the other branches and fails the Run with <code>PARALLEL_BRANCH_FAILED</code>.</li>
      </ul>
      <p>The builder generates the <code>parallel</code> node, the matching <code>parallel.join</code> node (<code>wait_policy=all</code>), and all branch edges. Each branch needs at least one block; a Parallel cannot be the last block inside a loop body or parallel branch.</p>`,
    fields: [
      ['failure_policy', 'continue | fail_fast', 'yes', 'How branch failures affect the Run.'],
      ['branches', 'slot list', 'yes', 'At least two branches, each with a unique <code>branch_id</code> and non-empty body.'],
      ['branch.branch_id', 'string', 'per branch', 'Port name from parallel to branch and back to the join.']
    ],
    outputs: `<p>The generated join output has <code>branches</code> (per branch id: <code>status</code>, <code>output</code>, <code>error</code>), <code>failed_branches</code> and <code>failure_policy</code>. Reference it with <code>nodes.&lt;join_id&gt;.output</code>; the builder names the join <code>&lt;node_id&gt;_join</code>.</p>`,
    examples: [
      {
        title: 'Two branches, collect both results',
        code: `{
  "node_id": "fork",
  "node_type": "parallel",
  "config": {
    "branches": [
      { "branch_id": "billing", "entry_node_id": "bill_order" },
      { "branch_id": "notification", "entry_node_id": "notify_user" }
    ],
    "failure_policy": "continue"
  }
}`,
        note: 'Reference branch outputs from a later node with nodes.join.output, e.g. mapping billing to branches.billing.'
      }
    ],
    tips: [
      'Use failure_policy continue when one branch failing should not lose the other branch results.',
      'Branches do not see each other\'s outputs directly; read them all after the join.'
    ]
  },
  subflow: {
    anchor: 'doc-block-subflow',
    title: 'Subflow block',
    subtitle: 'Call another published Task version as a Child Run',
    tags: ['block', 'subflow'],
    summary: 'A Subflow block starts a published Task version as a child Run, maps inputs and outputs, and optionally handles child failures on a separate error slot.',
    usage: `<p>Set <code>task_id</code> and <code>task_version</code> to an already published Task. Then configure:</p>
      <ul>
        <li><strong>input_mapping</strong> — object sent as the child input; values can be literals or <code>$ref</code> expressions.</li>
        <li><strong>output_mapping</strong> — maps parent output fields to dot paths inside the child output, e.g. <code>{"result": "processed_text"}</code>.</li>
        <li><strong>failure_policy</strong> — <code>fail_parent</code> fails this Task on child failure; <code>handle_error</code> continues through the <strong>On error</strong> slot and exposes <code>nodes.&lt;id&gt;.error</code>.</li>
      </ul>
      <p>Publish validation checks that the referenced Task exists and is published, has no call cycles, and stays within the subflow depth limit.</p>`,
    fields: [
      ['task_id / task_version', 'string', 'yes', 'Published child Task identity.'],
      ['input_mapping', 'object', 'no', 'Child input object; supports <code>$ref</code> values.'],
      ['output_mapping', 'object', 'no', 'Child output path per parent field.'],
      ['failure_policy', 'fail_parent | handle_error', 'yes', 'Whether a child failure fails the parent or routes to the error slot.'],
      ['error', 'slot', 'no', 'Blocks run after a child failure when policy is <code>handle_error</code>.']
    ],
    outputs: `<p>On success the mapped child output is available at <code>nodes.&lt;node_id&gt;.output</code>. On failure with <code>handle_error</code>, the error is at <code>nodes.&lt;node_id&gt;.error</code>. The child Run is visible in Runs with trigger <code>subflow</code>.</p>`,
    examples: [
      {
        title: 'Call a child Task and map its output',
        code: `{
  "node_id": "call_child",
  "node_type": "subflow",
  "config": {
    "task_id": "subflow_child",
    "task_version": "1.0.0",
    "input_mapping": { "text": { "$ref": "input.text" } },
    "output_mapping": { "result": "processed_text" },
    "failure_policy": "handle_error"
  }
}`,
        note: 'With handle_error, add blocks to the On error slot and read nodes.call_child.error.'
      }
    ],
    tips: [
      'The child version must already be published before you validate or publish the parent.',
      'To call a draft while developing, publish the child first or test with a regular Run of the child.'
    ]
  }
};

const NODE_DOC_METHODS = {
  'core.log': {
    anchor: 'doc-method-core-log',
    title: 'core.log',
    name: 'Log',
    versions: '1.0.0',
    tags: ['builtin', 'no side effect', 'timeout 5s'],
    summary: 'Write a structured log line associated with the current Run / Node execution.',
    fields: [
      ['message', 'string', 'yes', 'Log message text.'],
      ['level', 'debug | info | warning | error', 'no', 'Log level; defaults to <code>info</code>.'],
      ['data', 'any', 'no', 'Structured payload attached to the log entry.']
    ],
    outputs: `<p><code>{ logged, message, level }</code>. The log is visible in Run events / logs and not counted as a side effect.</p>`,
    examples: [
      {
        title: 'Log a Run input with structured data',
        code: `{
  "method_id": "core.log",
  "method_version": "1.0.0",
  "inputs": {
    "message": { "$ref": "input.message" },
    "level": "info",
    "data": { "$ref": "input" }
  }
}`,
        note: 'Set message with $ref input.message, then click Test node to send a sample input context.'
      }
    ]
  },
  'core.json_transform': {
    anchor: 'doc-method-core-json-transform',
    title: 'core.json_transform',
    name: 'JSON Transform / Map fields',
    versions: '1.0.0, 1.1.0',
    tags: ['builtin', 'no side effect', 'timeout 10s'],
    summary: 'Deterministic JSON extraction and remapping. Version 1.0.0 supports mapping / extract / pass-through; version 1.1.0 maps one object or a batch using ordered path candidates.',
    fields: [
      ['data', 'any', 'yes', 'Input object, array or JSON value (often <code>nodes.&lt;id&gt;.output</code>).'],
      ['mapping', 'object', '1.0 only', 'Output field to dot path, e.g. <code>{"orderId": "order.id"}</code>.'],
      ['extract', 'string', '1.0 only', 'Single dot path; returns <code>{"value": ...}</code>.'],
      ['strict', 'boolean', '1.0 only', 'When true a missing path fails instead of returning <code>null</code>. Default false.'],
      ['field_mapping', 'object', '1.1 only', 'Map each destination to one path, a list of candidate paths, or <code>{"paths": [...], "default": ..., "required": true, "convert": ...}</code>.']
    ],
    outputs: `<p>1.0.0: <code>{"value": ...}</code> for extract, the remapped object for mapping, or <code>{"data": data}</code> for pass-through. 1.1.0: <code>{"value": ...}</code> where value is an array when data is an array.</p>`,
    examples: [
      {
        title: 'Extract order fields from an HTTP response',
        code: `{
  "method_id": "core.json_transform",
  "method_version": "1.0.0",
  "inputs": {
    "data": { "$ref": "nodes.fetch.output.body" },
    "mapping": { "orderId": "order.id", "total": "order.total" },
    "strict": false
  }
}`,
        note: 'Use strict true when a missing field should fail the step instead of producing null.'
      }
    ]
  },
  'core.http_request': {
    anchor: 'doc-method-core-http-request',
    title: 'core.http_request',
    name: 'HTTP Request',
    versions: '1.0.0, 1.1.0',
    tags: ['builtin', 'side effect', 'timeout 30s'],
    summary: 'Perform an outbound HTTP request via HTTPX. Non-2xx status codes are returned as output; transport failures raise an execution error.',
    fields: [
      ['url', 'string', 'yes', 'Absolute <code>http://</code> or <code>https://</code> URL.'],
      ['method', 'GET | POST | PUT | PATCH | DELETE | HEAD | OPTIONS', 'no', 'Defaults to GET.'],
      ['headers', 'object', 'no', 'Request headers.'],
      ['params', 'object', 'no', 'Query parameters.'],
      ['body', 'any', 'no', 'JSON object/array, text, or the v1.1 body representation selected by <code>body_mode</code>.'],
      ['timeout_seconds', 'number', 'no', '0.1–3600 seconds; overrides the method timeout.'],
      ['idempotency_key', 'string', 'no', 'Sent as <code>Idempotency-Key</code> unless the header is already set.'],
      ['body_mode', 'none | json | text | form | multipart | artifact', '1.1 only', 'Body representation. Defaults to json when body is present.'],
      ['response_mode', 'auto | json | text | base64 | artifact', '1.1 only', 'How to parse the response body; auto parses JSON by content type.'],
      ['status_policy', 'return | require_2xx', '1.1 only', 'require_2xx returns <code>HTTP_STATUS_REJECTED</code> for non-2xx responses.'],
      ['retry_statuses', 'array', '1.1 only', 'Non-retryable statuses to raise as execution errors when policy is require_2xx.'],
      ['redirects', 'none | same_origin', '1.1 only', 'Redirect handling; same_origin follows GET/HEAD redirects on the same origin.']
    ],
    outputs: `<p><code>{ status_code, headers, body, elapsed_ms, url }</code>. The body is parsed as JSON when the response content type contains <code>json</code>; otherwise text (or the selected response mode in 1.1.0).</p>`,
    examples: [
      {
        title: 'POST JSON with a Run input',
        code: `{
  "method_id": "core.http_request",
  "method_version": "1.1.0",
  "inputs": {
    "url": "https://api.example.com/orders",
    "method": "POST",
    "headers": { "Authorization": "Bearer token" },
    "body_mode": "json",
    "body": { "orderId": { "$ref": "input.order_id" } },
    "timeout_seconds": 10,
    "response_mode": "json",
    "status_policy": "require_2xx"
  }
}`,
        note: 'This method has side effects: Node Test requires allow_side_effects and shows a confirmation.'
      }
    ]
  },
  'core.db_query': {
    anchor: 'doc-method-core-db-query',
    title: 'core.db_query',
    name: 'DB Query',
    versions: '1.0.0',
    tags: ['builtin', 'no side effect', 'timeout 30s'],
    summary: 'Run a read-only SELECT against the isolated business database through the controlled data access gateway.',
    fields: [
      ['sql', 'string', 'yes', 'One read-only query (SELECT / WITH / EXPLAIN) against <code>business.db</code>.'],
      ['params', 'array', 'no', 'Positional parameters bound to <code>?</code> placeholders.']
    ],
    outputs: `<p><code>{ rows, row_count, columns }</code>. Output is bounded by the engine inline output limit.</p>`,
    examples: [
      {
        title: 'Query stock by SKU with a bound parameter',
        code: `{
  "method_id": "core.db_query",
  "method_version": "1.0.0",
  "inputs": {
    "sql": "SELECT sku, name, qty FROM stock WHERE sku = ?",
    "params": [ { "$ref": "input.sku" } ]
  }
}`,
        note: 'Always bind user input through params instead of string concatenation.'
      }
    ]
  },
  'core.db_execute': {
    anchor: 'doc-method-core-db-execute',
    title: 'core.db_execute',
    name: 'DB Execute',
    versions: '1.0.0',
    tags: ['builtin', 'side effect', 'timeout 30s'],
    summary: 'Run a single INSERT / UPDATE / DELETE / REPLACE / CREATE TABLE / CREATE INDEX statement against the isolated business database.',
    fields: [
      ['sql', 'string', 'yes', 'Exactly one write statement.'],
      ['params', 'array', 'no', 'Positional parameters bound to <code>?</code> placeholders.']
    ],
    outputs: `<p><code>{ row_count, last_insert_id }</code>.</p>`,
    examples: [
      {
        title: 'Decrement stock by a bound delta',
        code: `{
  "method_id": "core.db_execute",
  "method_version": "1.0.0",
  "inputs": {
    "sql": "UPDATE stock SET qty = qty - ? WHERE sku = ?",
    "params": [ { "$ref": "input.qty" }, { "$ref": "input.sku" } ]
  }
}`,
        note: 'Side-effecting method: enable allow_side_effects in Node Test. Use the Database page to inspect business.db.'
      }
    ]
  },
  'core.template_render': {
    anchor: 'doc-method-core-template-render',
    title: 'core.template_render',
    name: 'Template Render',
    versions: '1.0.0',
    tags: ['builtin', 'no side effect', 'timeout 30s'],
    summary: 'Render a Jinja2 template in a sandboxed environment.',
    fields: [
      ['template', 'string', 'yes', 'Jinja2 template text (1 byte to 64 KB).'],
      ['data', 'object', 'no', 'Template variables exposed to the template.'],
      ['strict', 'boolean', 'no', 'Strict undefined-variable handling; defaults to true.']
    ],
    outputs: `<p><code>{ text }</code>. Output is limited by the engine inline output budget.</p>`,
    examples: [
      {
        title: 'Render a message with variables',
        code: `{
  "method_id": "core.template_render",
  "method_version": "1.0.0",
  "inputs": {
    "template": "Order {{ order_id }} total: {{ total }}",
    "data": {
      "order_id": { "$ref": "input.order_id" },
      "total": { "$ref": "input.total" }
    }
  }
}`,
        note: 'To use a nested field as a variable, pass {"order_id": {"$ref": "input.order.id"}}.'
      }
    ]
  },
  'core.base64': {
    anchor: 'doc-method-core-base64',
    title: 'core.base64',
    name: 'Base64',
    versions: '1.0.0',
    tags: ['builtin', 'no side effect', 'timeout 30s'],
    summary: 'Encode or decode Base64 text.',
    fields: [
      ['operation', 'encode | decode', 'yes', 'Direction.'],
      ['value', 'string', 'yes', 'Text to encode (UTF-8) or Base64 text to decode.'],
      ['url_safe', 'boolean', 'no', 'Use URL-safe Base64 alphabet. Default false.']
    ],
    outputs: `<p><code>{ value }</code>. Decoding validates UTF-8 and fails with <code>BASE64_INVALID</code> otherwise.</p>`,
    examples: [
      {
        title: 'Encode a Run input',
        code: `{
  "method_id": "core.base64",
  "method_version": "1.0.0",
  "inputs": { "operation": "encode", "value": { "$ref": "input.text" }, "url_safe": true }
}`,
        note: 'Decode fails with BASE64_INVALID for malformed input or non-UTF-8 bytes.'
      }
    ]
  },
  'core.hash': {
    anchor: 'doc-method-core-hash',
    title: 'core.hash',
    name: 'Hash',
    versions: '1.0.0',
    tags: ['builtin', 'no side effect', 'timeout 30s'],
    summary: 'Compute a digest over encoded input.',
    fields: [
      ['algorithm', 'string', 'yes', '<code>sha256</code>, <code>sha1</code>, <code>sha512</code> or <code>md5</code>.'],
      ['value', 'string', 'yes', 'Input bytes represented per <code>input_encoding</code>.'],
      ['input_encoding', 'utf-8 | base64 | hex', 'no', 'Defaults to utf-8.'],
      ['output_encoding', 'hex | base64', 'no', 'Defaults to hex.']
    ],
    outputs: `<p><code>{ algorithm, digest }</code>.</p>`,
    examples: [
      {
        title: 'SHA-256 hex digest',
        code: `{
  "method_id": "core.hash",
  "method_version": "1.0.0",
  "inputs": { "algorithm": "sha256", "value": { "$ref": "input.text" } }
}`,
        note: 'Use output_encoding "base64" when an API expects Base64.'
      }
    ]
  },
  'core.hmac_sign': {
    anchor: 'doc-method-core-hmac-sign',
    title: 'core.hmac_sign',
    name: 'HMAC Sign',
    versions: '1.0.0',
    tags: ['builtin', 'no side effect', 'timeout 30s'],
    summary: 'Compute an HMAC signature using a Secrets entry or a provided key.',
    fields: [
      ['algorithm', 'string', 'yes', '<code>hmac-sha256</code>, <code>hmac-sha1</code> or <code>hmac-sha512</code>.'],
      ['value', 'string', 'yes', 'Message bytes represented per <code>value_encoding</code>.'],
      ['secret_name', 'string', 'one of', 'Secret name resolved by the engine; preferred over secret_key.'],
      ['secret_key', 'string', 'one of', 'Raw key; exactly one of secret_name / secret_key is required.'],
      ['secret_encoding', 'utf-8 | base64 | hex', 'no', 'Defaults to utf-8.'],
      ['value_encoding', 'utf-8 | base64 | hex', 'no', 'Defaults to utf-8.'],
      ['output_encoding', 'hex | base64', 'no', 'Defaults to hex.']
    ],
    outputs: `<p><code>{ algorithm, signature }</code>.</p>`,
    examples: [
      {
        title: 'Sign a payload with a Secret',
        code: `{
  "method_id": "core.hmac_sign",
  "method_version": "1.0.0",
  "inputs": {
    "algorithm": "hmac-sha256",
    "value": { "$ref": "input.text" },
    "secret_name": "webhook_signing_key"
  }
}`,
        note: 'Store the key in the Secrets page and reference it by name; never hard-code keys in inputs.'
      }
    ]
  },
  'core.json_schema_validate': {
    anchor: 'doc-method-core-json-schema-validate',
    title: 'core.json_schema_validate',
    name: 'JSON Schema Validate',
    versions: '1.0.0',
    tags: ['builtin', 'no side effect', 'timeout 30s'],
    summary: "Validate a value against the engine's JSON Schema subset.",
    fields: [
      ['schema', 'object', 'yes', 'JSON Schema object to validate against.'],
      ['value', 'any', 'yes', 'Value to validate.']
    ],
    outputs: `<p><code>{ valid, errors }</code>; each error has <code>path</code>, <code>keyword</code> and <code>message</code>. Invalid schema structure raises <code>INVALID_SCHEMA</code>.</p>`,
    examples: [
      {
        title: 'Validate an API payload shape',
        code: `{
  "method_id": "core.json_schema_validate",
  "method_version": "1.0.0",
  "inputs": {
    "schema": {
      "type": "object",
      "required": ["orderId"],
      "properties": { "orderId": { "type": "string" } }
    },
    "value": { "$ref": "input" }
  }
}`,
        note: 'The method returns a result object instead of failing the Run on validation errors; branch on valid with an If or Case block.'
      }
    ]
  },
  'core.delay': {
    anchor: 'doc-method-core-delay',
    title: 'core.delay',
    name: 'Delay / Durable Delay',
    versions: '1.0.0, 1.1.0',
    tags: ['builtin', 'no side effect'],
    summary: 'Wait for a number of seconds. Version 1.0.0 sleeps in the worker (0–3600 s, timeout 3600 s); version 1.1.0 is a durable delay that releases the worker while waiting.',
    fields: [
      ['seconds', 'number', 'yes', 'Delay length. 1.0.0 allows 0–3600; 1.1.0 is bounded by the engine max delay.'],
      ['max delay', '—', '—', 'For long waits prefer 1.1.0; the Run enters <code>waiting</code> without holding a job/lease.']
    ],
    outputs: `<p>1.0.0: <code>{ slept_seconds }</code>. 1.1.0: <code>{ waited_seconds, deadline_at }</code> after the wait resumes.</p>`,
    examples: [
      {
        title: 'Durable 30-second delay (v1.1.0)',
        code: `{
  "method_id": "core.delay",
  "method_version": "1.1.0",
  "inputs": { "seconds": 30 }
}`,
        note: 'Version 1.1.0 is idempotent per execution and does not occupy a worker slot during the wait.'
      }
    ]
  },
  'core.wait_for_signal': {
    anchor: 'doc-method-core-wait-for-signal',
    title: 'core.wait_for_signal',
    name: 'Wait for Signal',
    versions: '1.0.0',
    tags: ['builtin', 'no side effect', 'durable wait'],
    summary: 'Durably wait for a named signal to be sent to the Run.',
    fields: [
      ['signal_name', 'string', 'yes', 'Signal name to wait for.'],
      ['timeout_seconds', 'integer', 'no', 'Required wait timeout in seconds, bounded by the engine signal limits.']
    ],
    outputs: `<p>On resume, the signal payload is available to the node output; check Run details for the wait deadline and signal data.</p>`,
    examples: [
      {
        title: 'Wait for approval',
        code: `{
  "method_id": "core.wait_for_signal",
  "method_version": "1.0.0",
  "inputs": { "signal_name": "approval", "timeout_seconds": 3600 }
}`,
        note: 'Send the signal with POST /api/v1/runs/{run_id}/signals from the Runs page or API Console.'
      }
    ]
  },
  'core.file_read': {
    anchor: 'doc-method-core-file-read',
    title: 'core.file_read',
    name: 'File Read',
    versions: '1.0.0',
    tags: ['builtin', 'no side effect', 'timeout 60s'],
    summary: 'Read a file from the Run work directory or an artifact.',
    fields: [
      ['path', 'string', 'path or artifact_id', 'Relative path inside the Run work directory.'],
      ['artifact_id', 'string', 'path or artifact_id', 'Read from an artifact instead of the work directory.'],
      ['encoding', 'utf-8 | base64', 'no', 'Output encoding; defaults to utf-8.'],
      ['max_bytes', 'integer', 'no', 'Maximum bytes to read.']
    ],
    outputs: `<p><code>{ content, encoding, size_bytes, read_bytes, sha256, truncated }</code>. Rejects absolute paths and traversal.</p>`,
    examples: [
      {
        title: 'Read a JSON file written by an earlier step',
        code: `{
  "method_id": "core.file_read",
  "method_version": "1.0.0",
  "inputs": { "path": "reports/summary.json", "encoding": "utf-8" }
}`,
        note: 'Check truncated before treating content as the complete file.'
      }
    ]
  },
  'core.file_write': {
    anchor: 'doc-method-core-file-write',
    title: 'core.file_write',
    name: 'File Write',
    versions: '1.0.0',
    tags: ['builtin', 'no side effect', 'timeout 60s'],
    summary: 'Write a file into the Run work directory, optionally storing it as an Artifact.',
    fields: [
      ['path', 'string', 'yes', 'Relative destination path inside the Run work directory.'],
      ['content', 'string', 'yes', 'File content encoded per <code>encoding</code>.'],
      ['encoding', 'utf-8 | base64', 'no', 'Defaults to utf-8.'],
      ['create_dirs', 'boolean', 'no', 'Create parent directories; defaults to true.'],
      ['store_artifact', 'boolean', 'no', 'Also store the bytes as an Artifact.'],
      ['artifact_name / artifact_content_type', 'string', 'no', 'Artifact metadata when <code>store_artifact</code> is true.']
    ],
    outputs: `<p><code>{ path, size_bytes, sha256, artifact }</code>. Writing is atomic via a temporary file and rename.</p>`,
    examples: [
      {
        title: 'Write a JSON report and store it as an artifact',
        code: `{
  "method_id": "core.file_write",
  "method_version": "1.0.0",
  "inputs": {
    "path": "reports/summary.json",
    "content": { "$ref": "nodes.shape.output" },
    "encoding": "utf-8",
    "store_artifact": true,
    "artifact_content_type": "application/json"
  }
}`,
        note: 'For JSON content, wrap the value in a JSON object for core.json_transform or pass a JSON string.'
      }
    ]
  },
  'core.file_list': {
    anchor: 'doc-method-core-file-list',
    title: 'core.file_list',
    name: 'File list',
    versions: '1.0.0',
    tags: ['builtin', 'no side effect', 'timeout 60s'],
    summary: 'List files in a work-directory folder with cursor paging.',
    fields: [
      ['directory', 'string', 'no', 'Relative subdirectory; defaults to the work directory root.'],
      ['after', 'string', 'no', 'Cursor from the previous <code>next_after</code>.'],
      ['limit', 'integer', 'no', '1–500, default 100.']
    ],
    outputs: `<p><code>{ items: [{ path, size_bytes, modified_at }], next_after }</code>.</p>`,
    examples: [
      {
        title: 'List report files',
        code: `{
  "method_id": "core.file_list",
  "method_version": "1.0.0",
  "inputs": { "directory": "reports", "limit": 100 }
}`,
        note: 'Hidden internal entries starting with .duracron are skipped.'
      }
    ]
  },
  'core.file_info': {
    anchor: 'doc-method-core-file-info',
    title: 'core.file_info',
    name: 'File info',
    versions: '1.0.0',
    tags: ['builtin', 'no side effect', 'timeout 60s'],
    summary: 'Return metadata for a file in the work directory.',
    fields: [['path', 'string', 'yes', 'Relative file path.']],
    outputs: `<p><code>{ path, size_bytes, modified_at }</code>. Missing files fail with <code>FILE_PATH_INVALID</code>.</p>`,
    examples: [
      {
        title: 'Inspect an output file',
        code: `{
  "method_id": "core.file_info",
  "method_version": "1.0.0",
  "inputs": { "path": "reports/summary.json" }
}`,
        note: 'Use core.file_exists first if a missing file is an expected branch.'
      }
    ]
  },
  'core.file_exists': {
    anchor: 'doc-method-core-file-exists',
    title: 'core.file_exists',
    name: 'File exists',
    versions: '1.0.0',
    tags: ['builtin', 'no side effect', 'timeout 60s'],
    summary: 'Check whether a regular file exists in the work directory.',
    fields: [['path', 'string', 'yes', 'Relative file path.']],
    outputs: `<p><code>{ exists }</code>.</p>`,
    examples: [
      {
        title: 'Check for a cached report',
        code: `{
  "method_id": "core.file_exists",
  "method_version": "1.0.0",
  "inputs": { "path": "reports/summary.json" }
}`,
        note: 'Branch on nodes.<id>.output.exists with an If block.'
      }
    ]
  },
  'core.file_copy': {
    anchor: 'doc-method-core-file-copy',
    title: 'core.file_copy',
    name: 'File copy',
    versions: '1.0.0',
    tags: ['builtin', 'side effect', 'timeout 60s'],
    summary: 'Copy a file inside the Run work directory.',
    fields: [
      ['source', 'string', 'yes', 'Relative source path.'],
      ['destination', 'string', 'yes', 'Relative destination path.']
    ],
    outputs: `<p><code>{ path, size_bytes }</code> for the destination.</p>`,
    examples: [
      {
        title: 'Copy a template before editing',
        code: `{
  "method_id": "core.file_copy",
  "method_version": "1.0.0",
  "inputs": { "source": "templates/base.json", "destination": "output/copy.json" }
}`,
        note: 'Marked as a side effect; requires allow_side_effects in Node Test.'
      }
    ]
  },
  'core.file_move': {
    anchor: 'doc-method-core-file-move',
    title: 'core.file_move',
    name: 'File move',
    versions: '1.0.0',
    tags: ['builtin', 'side effect', 'timeout 60s'],
    summary: 'Atomically move or rename a file inside the Run work directory.',
    fields: [
      ['source', 'string', 'yes', 'Relative source path.'],
      ['destination', 'string', 'yes', 'Relative destination path.']
    ],
    outputs: `<p><code>{ path, size_bytes }</code> at the new location.</p>`,
    examples: [
      {
        title: 'Move a draft into place',
        code: `{
  "method_id": "core.file_move",
  "method_version": "1.0.0",
  "inputs": { "source": "output/draft.json", "destination": "output/final.json" }
}`,
        note: 'Side-effecting method; enable allow_side_effects in Node Test.'
      }
    ]
  },
  'core.file_delete': {
    anchor: 'doc-method-core-file-delete',
    title: 'core.file_delete',
    name: 'File delete',
    versions: '1.0.0',
    tags: ['builtin', 'side effect', 'timeout 60s'],
    summary: 'Delete a file from the Run work directory.',
    fields: [
      ['path', 'string', 'yes', 'Relative file path.'],
      ['missing_ok', 'boolean', 'no', 'When true, a missing file returns deleted=false instead of failing.']
    ],
    outputs: `<p><code>{ deleted }</code>.</p>`,
    examples: [
      {
        title: 'Remove a temporary file safely',
        code: `{
  "method_id": "core.file_delete",
  "method_version": "1.0.0",
  "inputs": { "path": "tmp/upload.bin", "missing_ok": true }
}`,
        note: 'Side-effecting method; enable allow_side_effects in Node Test.'
      }
    ]
  }
};

/* Disabled-by-default methods: keep short docs so the page explains why they are unavailable. */
const NODE_DOC_DISABLED_METHODS = {
  'core.python_eval': 'Evaluate Python code in a subprocess. Disabled unless ENGINE_ENABLE_SCRIPT_METHODS=true.',
  'core.python_exec': 'Execute Python code in a subprocess. Disabled unless ENGINE_ENABLE_SCRIPT_METHODS=true.',
  'core.shell_exec': 'Execute a shell command in a subprocess. Disabled unless ENGINE_ENABLE_SCRIPT_METHODS=true.'
};

function nodeDocFieldsTable(fields) {
  if (!Array.isArray(fields) || !fields.length) return '';
  return `<div class="table-wrap doc-fields"><table class="table">
    <thead><tr><th>Field</th><th>Type</th><th>Required</th><th>Description</th></tr></thead>
    <tbody>${fields.map(([name, type, req, desc]) => `<tr>
      <td class="mono strong">${esc(name)}</td>
      <td class="mono">${esc(type)}</td>
      <td>${esc(req)}</td>
      <td>${desc}</td>
    </tr>`).join('')}</tbody></table></div>`;
}

function nodeDocEntryHtml(entry, opts = {}) {
  if (!entry) return '';
  const tags = (entry.tags || []).map(t => `<span class="chip">${esc(t)}</span>`).join('');
  const examples = (entry.examples || []).map(ex => `<div class="doc-example">
      ${ex.title ? `<div class="doc-example-title">${esc(ex.title)}</div>` : ''}
      <pre class="doc-code">${jsonHtml(ex.code || '')}</pre>
      ${ex.note ? `<div class="doc-example-note">${esc(ex.note)}</div>` : ''}
    </div>`).join('');
  const tips = (entry.tips || []).length
    ? `<div class="doc-tips"><div class="doc-label">Notes</div><ul>${entry.tips.map(t => `<li>${t}</li>`).join('')}</ul></div>`
    : '';
  return `<article class="doc-entry" id="${esc(entry.anchor)}"${opts.compact ? ' data-compact="1"' : ''}>
    <div class="doc-entry-head">
      <div>
        <h3 class="doc-entry-title">${esc(entry.title)}${entry.name ? ` <span class="doc-entry-name">${esc(entry.name)}</span>` : ''}</h3>
        ${entry.subtitle ? `<div class="doc-entry-sub">${esc(entry.subtitle)}</div>` : ''}
        ${entry.versions ? `<div class="doc-entry-sub mono">versions ${esc(entry.versions)}</div>` : ''}
      </div>
      <div class="row wrap gap-6">${tags}</div>
    </div>
    ${entry.summary ? `<p class="doc-summary">${esc(entry.summary)}</p>` : ''}
    ${entry.usage ? `<div class="doc-block doc-usage">${entry.usage}</div>` : ''}
    ${entry.fields ? `<div class="doc-block"><div class="doc-label">Inputs / fields</div>${nodeDocFieldsTable(entry.fields)}</div>` : ''}
    ${entry.outputs ? `<div class="doc-block doc-outputs"><div class="doc-label">Output</div>${entry.outputs}</div>` : ''}
    ${examples ? `<div class="doc-block doc-examples"><div class="doc-label">Examples</div>${examples}</div>` : ''}
    ${tips}
  </article>`;
}

function nodeDocForBlock(block) {
  if (!block) return null;
  if (block.kind === 'method' && block.method_id) {
    const doc = NODE_DOC_METHODS[block.method_id];
    if (doc) return { key: block.method_id, type: 'method', doc, anchor: doc.anchor };
    const meta = typeof builderMethodInfo === 'function' ? builderMethodInfo(block.method_id, block.method_version) : null;
    if (meta) return { key: block.method_id, type: 'method', doc: nodeDocFromMethodMeta(meta), anchor: NODE_DOC_ANCHOR('method', block.method_id) };
    if (NODE_DOC_DISABLED_METHODS[block.method_id]) {
      return {
        key: block.method_id, type: 'method', anchor: NODE_DOC_ANCHOR('method', block.method_id),
        doc: {
          title: block.method_id, name: 'Disabled by default', anchor: NODE_DOC_ANCHOR('method', block.method_id),
          summary: NODE_DOC_DISABLED_METHODS[block.method_id],
          usage: '<p>Enable <code>ENGINE_ENABLE_SCRIPT_METHODS=true</code> and restart the instance to make this method available. It cannot be selected for new blocks while disabled.</p>'
        }
      };
    }
    const fallback = NODE_DOC_BLOCKS.method;
    return { key: 'block:method', type: 'block', doc: fallback, anchor: fallback.anchor };
  }
  const blockDoc = NODE_DOC_BLOCKS[block.kind];
  if (blockDoc) return { key: 'block:' + block.kind, type: 'block', doc: blockDoc, anchor: blockDoc.anchor };
  return null;
}

function nodeDocFromMethodMeta(meta) {
  const mid = meta.method_id || 'method';
  const props = (meta.input_schema && meta.input_schema.properties) || {};
  const required = new Set((meta.input_schema && meta.input_schema.required) || []);
  const fields = Object.entries(props).map(([name, p]) => {
    const type = p && p.type ? (Array.isArray(p.type) ? p.type.join(' | ') : p.type) : (p && p.enum ? p.enum.join(' | ') : 'any');
    const desc = (p && p.enum && !p.type ? 'One of: ' + p.enum.map(v => String(v)).join(', ') + '. ' : '')
      + (p && p.description ? p.description : 'Declared by the method input schema.');
    return [name, type, required.has(name) ? 'yes' : 'no', esc(desc)];
  });
  const outputs = Object.keys((meta.output_schema && meta.output_schema.properties) || {});
  const sample = {};
  for (const [name, p] of Object.entries(props)) {
    if (p && p.enum && p.enum.length) sample[name] = p.enum[0];
    else if (p && p.type === 'string') sample[name] = '';
    else if (p && (p.type === 'number' || p.type === 'integer')) sample[name] = 0;
    else if (p && p.type === 'boolean') sample[name] = false;
    else if (p && p.type === 'array') sample[name] = [];
    else if (p && p.type === 'object') sample[name] = {};
    else sample[name] = null;
  }
  const example = {
    method_id: mid,
    method_version: meta.version || (meta.versions && meta.versions[0]) || '1.0.0',
    inputs: sample
  };
  return {
    title: mid,
    name: meta.name || '',
    versions: meta.version || '',
    anchor: NODE_DOC_ANCHOR('method', mid),
    tags: [meta.provider_type || 'method', meta.status || 'available', meta.side_effect ? 'side effect' : 'no side effect'],
    summary: meta.description || 'Provider method. The input schema is loaded from the instance.',
    usage: `<p>This method is provided by <code>${esc(meta.provider_id || meta.provider_type || 'the instance')}</code>. Its input schema below is derived from the live method metadata. Use the Methods page for the full raw schema and provider details.</p>`,
    fields,
    outputs: outputs.length
      ? `<p>Declared output fields: ${outputs.map(o => `<code>${esc(o)}</code>`).join(', ')}.</p>`
      : '<p>Output schema is not declared in detail; inspect a test result or the Methods page.</p>',
    examples: [{ title: 'Generic config skeleton', code: JSON.stringify(example, null, 2), note: 'Replace the sample values with literal values or $ref expressions.' }]
  };
}

function nodeDocMethodsSorted() {
  const ids = Object.keys(NODE_DOC_METHODS);
  return ids.map(id => NODE_DOC_METHODS[id]);
}
