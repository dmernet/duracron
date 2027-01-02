/* Task Builder: nested block editor that compiles to a Task definition
 * (nodes + edges). Blocks: method, response, if, case, loop, parallel,
 * subflow. Ordering uses per-slot add + move buttons; there is no canvas. */
'use strict';

const BUILDER_TRIGGERS = ['api', 'webhook', 'schedule', 'subflow'];
const BUILDER_INPUT_TYPES = ['string', 'number', 'integer', 'boolean', 'object', 'array'];
const BUILDER_BLOCK_KINDS = ['method', 'response', 'if', 'case', 'loop', 'parallel', 'subflow'];
const BUILDER_BLOCK_LABELS = {
  method: 'Method', response: 'Response', if: 'Condition IF', case: 'Switch CASE',
  loop: 'Loop', parallel: 'Parallel', subflow: 'Subflow'
};
const BUILDER_NODE_TYPES = {
  method: 'method', response: 'response', if: 'condition.if', case: 'condition.case',
  loop: 'loop', parallel: 'parallel', subflow: 'subflow'
};
const BUILDER_OPERATORS = ['eq', 'ne', 'gt', 'gte', 'lt', 'lte', 'in', 'not_in', 'contains', 'starts_with', 'ends_with'];
const BUILDER_CONDITION_OPERATORS = [...BUILDER_OPERATORS, 'is_null', 'not_null', 'not', 'and', 'or'];

let builderSeq = 0;
const builderId = (prefix) => prefix + (++builderSeq);

/* ---------------------------- Constructors ---------------------------- */
function builderField(name, type, required, description = '') {
  return { id: builderId('f'), name, type, required, description };
}
function builderRow(key, type, required, mode, value, ref, custom = false, expr = '') {
  return { id: builderId('r'), key, type, required, mode, value: value || '', ref: ref || '', expr: expr || '', custom };
}
function builderMethodBlock(o) {
  return {
    id: builderId('b'), kind: 'method', node_id: o.node_id || '', name: o.name || '',
    method_id: o.method_id || 'core.log', method_version: o.method_version || '1.0.0',
    inputs: o.inputs || [], timeout: o.timeout ?? '', max_attempts: o.max_attempts ?? ''
  };
}
function builderResponseBlock(o) {
  return {
    id: builderId('b'), kind: 'response', node_id: o.node_id || '', name: o.name || '',
    body_mode: o.body_mode || 'json', status_code: o.status_code ?? 200,
    body: o.body ?? '{\n  "success": true\n}'
  };
}
function builderIfBlock(o) {
  return {
    id: builderId('b'), kind: 'if', node_id: o.node_id || '', name: o.name || '',
    condition: o.condition || '{\n  "operator": "gte",\n  "left": {"$ref": "input.amount"},\n  "right": 100\n}',
    conditionMode: o.conditionMode || 'object', conditionExpr: o.conditionExpr || '',
    then: o.then || [], else: o.else || []
  };
}
function builderCaseRow(o) {
  return {
    id: builderId('c'), case_id: o.case_id || '', operator: o.operator || 'eq',
    valueMode: o.valueMode || 'json', valueRef: o.valueRef || '', valueJson: o.valueJson || '',
    body: o.body || []
  };
}
function builderCaseBlock(o) {
  return {
    id: builderId('b'), kind: 'case', node_id: o.node_id || '', name: o.name || '',
    expressionMode: o.expressionMode || 'ref', expressionRef: o.expressionRef || '',
    expressionJson: o.expressionJson || '', expressionExpr: o.expressionExpr || '',
    cases: o.cases || [], defaultBody: o.defaultBody || []
  };
}
function builderLoopBlock(o) {
  return {
    id: builderId('b'), kind: 'loop', node_id: o.node_id || '', name: o.name || '',
    collectionMode: o.collectionMode || 'ref', collectionRef: o.collectionRef || '',
    collectionJson: o.collectionJson || '', collectionExpr: o.collectionExpr || '',
    max_iterations: o.max_iterations ?? 50,
    item_variable: o.item_variable || '', index_variable: o.index_variable || '', body: o.body || []
  };
}
function builderBranch(o) {
  return { id: builderId('br'), branch_id: o.branch_id || '', body: o.body || [] };
}
function builderParallelBlock(o) {
  return {
    id: builderId('b'), kind: 'parallel', node_id: o.node_id || '', name: o.name || '',
    failure_policy: o.failure_policy || 'continue', branches: o.branches || []
  };
}
function builderSubflowBlock(o) {
  return {
    id: builderId('b'), kind: 'subflow', node_id: o.node_id || '', name: o.name || '',
    task_id: o.task_id || '', task_version: o.task_version || '1.0.0',
    failure_policy: o.failure_policy || 'fail_parent',
    input_mapping: o.input_mapping || '', output_mapping: o.output_mapping || '', error: o.error || []
  };
}

/* ---------------------------- Templates ---------------------------- */
function builderTemplateLog() {
  return {
    meta: { task_id: 'my_log_task', name: 'My log task', version: '1.0.0',
      description: 'Receives input.message, writes a structured log and returns the step output.',
      timeout: 60, triggers: ['api'] },
    inputs: [builderField('message', 'string', true)],
    blocks: [builderMethodBlock({
      node_id: 'log', name: 'Write log', method_id: 'core.log',
      inputs: [
        builderRow('message', 'string', true, 'ref', '', 'input.message'),
        builderRow('data', 'any', false, 'ref', '', 'input')
      ]
    })],
    end: { mode: 'auto', rows: [] }
  };
}
function builderTemplateDataPassing() {
  return {
    meta: { task_id: 'step_data_passing', name: 'Pass data between steps', version: '1.0.0',
      description: 'query reshapes Run input; use reads nodes.query.output through $ref expressions.',
      timeout: 60, triggers: ['api'] },
    inputs: [
      builderField('order_id', 'string', true),
      builderField('customer', 'string', true),
      builderField('amount', 'number', true)
    ],
    blocks: [
      builderMethodBlock({
        node_id: 'query', name: 'Reshape input', method_id: 'core.json_transform',
        inputs: [
          builderRow('data', 'any', true, 'ref', '', 'input'),
          builderRow('mapping', 'object', false, 'literal', '{"order_id": "order_id", "customer": "customer", "amount": "amount"}', '')
        ]
      }),
      builderMethodBlock({
        node_id: 'use', name: 'Consume previous output', method_id: 'core.json_transform',
        inputs: [
          builderRow('data', 'any', true, 'literal',
            '{"order": {"$ref": "nodes.query.output"}, "order_id": {"$ref": "nodes.query.output.order_id"}, "amount": {"$ref": "nodes.query.output.amount"}}', ''),
          builderRow('mapping', 'object', false, 'literal',
            '{"reference": "order_id", "total": "amount", "customer": "order.customer"}', '')
        ]
      })
    ],
    end: { mode: 'auto', rows: [] }
  };
}
function builderTemplateWebhook() {
  return {
    meta: { task_id: 'my_webhook_task', name: 'My webhook task', version: '1.0.0',
      description: 'Webhook task: logs the request, then responds with JSON from a Response node.',
      timeout: 60, triggers: ['webhook'] },
    inputs: [builderField('name', 'string', false)],
    blocks: [
      builderMethodBlock({
        node_id: 'log', name: 'Log incoming request', method_id: 'core.log',
        inputs: [
          builderRow('message', 'string', true, 'literal', 'webhook received', ''),
          builderRow('data', 'any', false, 'ref', '', 'input')
        ]
      }),
      builderResponseBlock({
        node_id: 'respond', name: 'Respond JSON', body_mode: 'json', status_code: 200,
        body: '{"success": true, "data": {"message": {"$ref": "nodes.log.output.message"}}, "error": null}'
      })
    ],
    end: { mode: 'auto', rows: [] }
  };
}
function builderTemplateHttp() {
  return {
    meta: { task_id: 'http_call', name: 'HTTP call', version: '1.0.0',
      description: 'Calls an external HTTP endpoint and returns status, headers and body.',
      timeout: 60, triggers: ['api'] },
    inputs: [builderField('url', 'string', true, 'Absolute http(s) URL')],
    blocks: [builderMethodBlock({
      node_id: 'request', name: 'HTTP request', method_id: 'core.http_request',
      inputs: [
        builderRow('url', 'string', true, 'ref', '', 'input.url'),
        builderRow('method', 'string', false, 'literal', 'GET', '')
      ]
    })],
    end: { mode: 'auto', rows: [] }
  };
}
function builderTemplateIfCase() {
  return {
    meta: { task_id: 'if_case_routing', name: 'If + Case routing', version: '1.0.0',
      description: 'Routes on input.amount with an If block, then buckets it with a Case block.',
      timeout: 60, triggers: ['api'] },
    inputs: [
      builderField('amount', 'number', true),
      builderField('currency', 'string', false)
    ],
    blocks: [builderIfBlock({
      node_id: 'check_amount',
      condition: '{\n  "operator": "gte",\n  "left": {"$ref": "input.amount"},\n  "right": 100\n}',
      then: [builderMethodBlock({
        node_id: 'manual_review', method_id: 'core.log',
        inputs: [
          builderRow('message', 'string', true, 'literal', 'manual review required', ''),
          builderRow('data', 'any', false, 'ref', '', 'input')
        ]
      })],
      else: [builderCaseBlock({
        node_id: 'review_bucket', expressionMode: 'ref', expressionRef: 'input.amount',
        cases: [
          builderCaseRow({ case_id: 'zero', operator: 'eq', valueMode: 'json', valueJson: '0', body: [
            builderMethodBlock({ node_id: 'mark_zero', method_id: 'core.log',
              inputs: [builderRow('message', 'string', true, 'literal', 'zero amount', '')] })
          ] }),
          builderCaseRow({ case_id: 'small', operator: 'lt', valueMode: 'json', valueJson: '50', body: [
            builderMethodBlock({ node_id: 'mark_small', method_id: 'core.log',
              inputs: [builderRow('message', 'string', true, 'literal', 'small amount', '')] })
          ] })
        ],
        defaultBody: [builderMethodBlock({ node_id: 'mark_regular', method_id: 'core.log',
          inputs: [builderRow('message', 'string', true, 'literal', 'regular amount', '')] })]
      })]
    })],
    end: { mode: 'auto', rows: [] }
  };
}
function builderTemplateLoop() {
  return {
    meta: { task_id: 'loop_items', name: 'Loop over items', version: '1.0.0',
      description: 'Iterates input.items and logs each item with its index.',
      timeout: 60, triggers: ['api'] },
    inputs: [builderField('items', 'array', true)],
    blocks: [builderLoopBlock({
      node_id: 'each_item', collectionMode: 'ref', collectionRef: 'input.items',
      max_iterations: 50, item_variable: 'item', index_variable: 'index',
      body: [builderMethodBlock({
        node_id: 'log_item', name: 'Log each item', method_id: 'core.log',
        inputs: [
          builderRow('message', 'string', true, 'literal', 'processing item', ''),
          builderRow('data', 'any', true, 'literal',
            '{"item": {"$ref": "loop.item"}, "index": {"$ref": "loop.index"}}', '')
        ]
      })]
    })],
    end: { mode: 'auto', rows: [] }
  };
}
function builderTemplateParallel() {
  return {
    meta: { task_id: 'parallel_fanout', name: 'Parallel branches', version: '1.0.0',
      description: 'Runs two branches in parallel and joins them before the end.',
      timeout: 60, triggers: ['api'] },
    inputs: [builderField('order_id', 'string', true)],
    blocks: [builderParallelBlock({
      node_id: 'fork', failure_policy: 'continue',
      branches: [
        builderBranch({ branch_id: 'billing', body: [builderMethodBlock({
          node_id: 'bill_order', method_id: 'core.log',
          inputs: [
            builderRow('message', 'string', true, 'literal', 'billing branch', ''),
            builderRow('data', 'any', false, 'ref', '', 'input.order_id')
          ]
        })] }),
        builderBranch({ branch_id: 'notification', body: [builderMethodBlock({
          node_id: 'notify_user', method_id: 'core.log',
          inputs: [builderRow('message', 'string', true, 'literal', 'notify user', '')]
        })] })
      ]
    })],
    end: { mode: 'auto', rows: [] }
  };
}
function builderTemplateSubflow() {
  return {
    meta: { task_id: 'subflow_parent', name: 'Subflow with error handler', version: '1.0.0',
      description: 'Calls subflow_child; handles both success and the error port.',
      timeout: 60, triggers: ['api'] },
    inputs: [builderField('text', 'string', true)],
    blocks: [
      builderSubflowBlock({
        node_id: 'call_child', task_id: 'subflow_child', task_version: '1.0.0',
        failure_policy: 'handle_error',
        input_mapping: '{\n  "text": {"$ref": "input.text"}\n}',
        output_mapping: '{\n  "result": "processed_text"\n}',
        error: [builderMethodBlock({
          node_id: 'on_error', method_id: 'core.log',
          inputs: [
            builderRow('message', 'string', true, 'literal', 'child failed', ''),
            builderRow('level', 'string', false, 'literal', 'error', ''),
            builderRow('data', 'any', false, 'ref', '', 'nodes.call_child.error')
          ]
        })]
      }),
      builderMethodBlock({
        node_id: 'on_success', method_id: 'core.log',
        inputs: [
          builderRow('message', 'string', true, 'literal', 'child succeeded', ''),
          builderRow('data', 'any', false, 'ref', '', 'nodes.call_child.output')
        ]
      })
    ],
    end: { mode: 'auto', rows: [] }
  };
}
const BUILDER_TEMPLATES = {
  log: { label: 'Log a message · API', build: builderTemplateLog },
  data_passing: { label: 'Pass data between steps · API', build: builderTemplateDataPassing },
  webhook: { label: 'Webhook · Return JSON', build: builderTemplateWebhook },
  http: { label: 'HTTP request · API', build: builderTemplateHttp },
  if_case: { label: 'Conditional routing · API', build: builderTemplateIfCase },
  loop: { label: 'Iterate over items · API', build: builderTemplateLoop },
  parallel: { label: 'Parallel branches · API', build: builderTemplateParallel },
  subflow: { label: 'Subflow with error handling · API', build: builderTemplateSubflow }
};

/* --------------------------- State helpers -------------------------- */
let builderDetached = null;
function builderCurrent() {
  const t = wb.active;
  if (t && t.kind === 'builder') {
    if (!t.builder) t.builder = builderTemplateLog();
    if (!t.builderGraph) t.builderGraph = { zoom: 1 };
    if (!Array.isArray(t.builder.blocks)) t.builder.blocks = [];
    return t.builder;
  }
  if (!builderDetached) builderDetached = builderTemplateLog();
  if (!Array.isArray(builderDetached.blocks)) builderDetached.blocks = [];
  return builderDetached;
}
function builderMethods() {
  return Array.isArray(wb.methods) ? wb.methods : [];
}
function builderMethodAvailable(method) {
  return !!method && (method.status || 'available') === 'available';
}
function builderAvailableMethods() {
  return builderMethods().filter(builderMethodAvailable);
}
function builderMethodInfo(methodId, version) {
  return builderMethods().find(m => m.method_id === methodId && m.version === version) || null;
}
function builderAvailableMethodIds() {
  return Array.from(new Set(builderAvailableMethods().map(m => m.method_id))).sort();
}
function builderAvailableVersions(methodId) {
  return builderAvailableMethods().filter(m => m.method_id === methodId)
    .map(m => m.version)
    .sort((a, b) => String(b).localeCompare(String(a), undefined, { numeric: true }));
}
function builderDefaultNodeId(methodId) {
  const tail = String(methodId || '').split('.').pop() || 'step';
  let id = tail.replace(/[^A-Za-z0-9_]/g, '_');
  if (!/^[A-Za-z_]/.test(id)) id = '_' + id;
  return id.slice(0, 60) || 'step';
}
function builderValidNodeId(id) {
  return /^[A-Za-z_][A-Za-z0-9_-]{0,127}$/.test(id);
}
function builderSchemaType(prop) {
  if (!prop || typeof prop !== 'object') return 'any';
  if (typeof prop.type === 'string') return prop.type;
  if (Array.isArray(prop.type)) return prop.type.find(t => t !== 'null') || 'any';
  if (prop.properties) return 'object';
  if (prop.items) return 'array';
  return 'any';
}
function builderRebuildStepInputs(step) {
  const meta = builderMethodInfo(step.method_id, step.method_version) || {};
  const schema = meta.input_schema && typeof meta.input_schema === 'object' ? meta.input_schema : {};
  const props = schema.properties && typeof schema.properties === 'object' ? schema.properties : {};
  const required = new Set(Array.isArray(schema.required) ? schema.required : []);
  const old = new Map((step.inputs || []).filter(r => r.key).map(r => [r.key, r]));
  const rows = Object.keys(props).map(key => {
    const prev = old.get(key);
    return {
      id: prev?.id || builderId('r'),
      key,
      type: builderSchemaType(props[key]),
      required: required.has(key),
      mode: prev?.mode === 'ref' ? 'ref' : (prev?.mode === 'expr' ? 'expr' : 'literal'),
      value: prev?.value || '',
      ref: prev?.ref || '',
      expr: prev?.expr || '',
      custom: false
    };
  });
  for (const row of step.inputs || []) {
    if (row.custom && !Object.hasOwn(props, row.key)) rows.push(row);
  }
  step.inputs = rows;
}

/* ------------------------- Tree navigation -------------------------- */
function builderChildLists(b) {
  const out = [];
  if (!b) return out;
  if (b.kind === 'if') {
    out.push({ slot: 'then', arr: b.then || (b.then = []) });
    out.push({ slot: 'else', arr: b.else || (b.else = []) });
  } else if (b.kind === 'case') {
    for (const c of b.cases || []) out.push({ slot: 'case:' + c.id, arr: c.body || (c.body = []) });
    out.push({ slot: 'defaultBody', arr: b.defaultBody || (b.defaultBody = []) });
  } else if (b.kind === 'loop') {
    out.push({ slot: 'body', arr: b.body || (b.body = []) });
  } else if (b.kind === 'parallel') {
    for (const br of b.branches || []) out.push({ slot: 'branch:' + br.id, arr: br.body || (br.body = []) });
  } else if (b.kind === 'subflow' && b.failure_policy === 'handle_error') {
    out.push({ slot: 'error', arr: b.error || (b.error = []) });
  }
  return out;
}
function builderLocate(id, list, parent = null) {
  for (let i = 0; i < (list || []).length; i++) {
    const b = list[i];
    if (b.id === id) return { block: b, list, index: i, parent };
    for (const { arr } of builderChildLists(b)) {
      const r = builderLocate(id, arr, b);
      if (r) return r;
    }
  }
  return null;
}
function builderSlotList(block, slot) {
  if (slot === 'then' || slot === 'else' || slot === 'body' || slot === 'defaultBody' || slot === 'error') {
    if (!Array.isArray(block[slot])) block[slot] = [];
    return block[slot];
  }
  if (slot.startsWith('case:')) {
    const c = (block.cases || []).find(x => x.id === slot.slice(5));
    if (!c) return null;
    if (!Array.isArray(c.body)) c.body = [];
    return c.body;
  }
  if (slot.startsWith('branch:')) {
    const br = (block.branches || []).find(x => x.id === slot.slice(7));
    if (!br) return null;
    if (!Array.isArray(br.body)) br.body = [];
    return br.body;
  }
  return null;
}
function builderWalkBlocks(list, fn) {
  for (const b of list || []) {
    fn(b);
    for (const { arr } of builderChildLists(b)) builderWalkBlocks(arr, fn);
  }
}
function builderNodeEntries(st) {
  const out = [];
  builderWalkBlocks(st.blocks, b => {
    const id = String(b.node_id || '').trim();
    if (!id) return;
    out.push({ id, kind: b.kind, block: b });
    if (b.kind === 'parallel') out.push({ id: id + '_join', kind: 'join', block: b });
  });
  return out;
}
function builderUsedIds(st) {
  const used = new Set(['start', 'end']);
  for (const e of builderNodeEntries(st)) used.add(e.id);
  return used;
}
function builderUniqueId(base, used) {
  let id = base || 'step';
  let n = 2;
  while (used.has(id)) id = (base || 'step') + '_' + (n++);
  return id;
}
function builderCloneBlock(b, used) {
  const copy = JSON.parse(JSON.stringify(b));
  const regenList = (list) => { for (const x of list || []) regen(x); };
  const regen = (x) => {
    x.id = builderId('b');
    if (x.collapsed) x.collapsed = false;
    const base = String(x.node_id || '').trim() || builderDefaultNodeId(x.method_id || x.kind || 'block');
    x.node_id = builderUniqueId(base, used);
    used.add(x.node_id);
    for (const row of x.inputs || []) row.id = builderId('r');
    for (const c of x.cases || []) {
      c.id = builderId('c');
      regenList(c.body);
    }
    regenList(x.then);
    regenList(x.else);
    regenList(x.defaultBody);
    if (Array.isArray(x.body)) regenList(x.body);
    regenList(x.error);
    for (const br of x.branches || []) {
      br.id = builderId('br');
      regenList(br.body);
    }
  };
  regen(copy);
  return copy;
}

/* ------------------------ Definition builder ------------------------ */
function builderJsonObj(text, label, warnings) {
  const raw = String(text ?? '').trim();
  if (!raw) {
    warnings.push(`${label}: enter a JSON object`);
    return {};
  }
  try {
    const v = JSON.parse(raw);
    if (v === null || typeof v !== 'object' || Array.isArray(v)) {
      warnings.push(`${label}: must be a JSON object`);
      return {};
    }
    return v;
  } catch (e) {
    warnings.push(`${label}: not valid JSON (${e.message})`);
    return {};
  }
}
function builderJsonValue(text) {
  const raw = String(text ?? '').trim();
  if (raw === '') return null;
  try {
    return JSON.parse(raw);
  } catch (e) {
    return raw;
  }
}
/* ---- dc1 expressions (functions) ---- */
function builderExprText(value) {
  if (typeof value !== 'string' || !value.startsWith('${') || !value.endsWith('}') || value.length < 3) return null;
  const inner = value.slice(2, -1);
  if (inner.includes('${') || inner.includes('}')) return null;
  return inner;
}
function builderDc1On(meta) {
  return !!(meta && meta.dc1);
}
function builderFunctionNames() {
  const names = new Set(typeof FUNCTION_DOC_IDS !== 'undefined' ? FUNCTION_DOC_IDS : []);
  for (const f of (wb.functions || [])) {
    if (f && f.function_id) names.add(f.function_id);
  }
  return names;
}
function builderExprProblems(expr, label) {
  const warnings = [];
  const text = String(expr ?? '');
  if (!text.trim()) return warnings;
  if (text.includes('${')) warnings.push(`${label}: enter the expression body only — the \${ } wrapper is added automatically`);
  let depth = 0, quote = '', balanced = true;
  for (let i = 0; i < text.length && balanced; i++) {
    const ch = text[i];
    if (quote) {
      if (ch === '\\') i++;
      else if (ch === quote) quote = '';
      continue;
    }
    if (ch === '"' || ch === "'") { quote = ch; continue; }
    if ('([{'.includes(ch)) depth++;
    else if (')]}'.includes(ch)) { depth--; if (depth < 0) balanced = false; }
  }
  if (!balanced || depth !== 0 || quote) warnings.push(`${label}: unbalanced brackets or quotes in expression`);
  const known = builderFunctionNames();
  const families = new Set(typeof FUNCTION_DOC_FAMILY_IDS !== 'undefined' ? FUNCTION_DOC_FAMILY_IDS : []);
  const re = /(?<![.\w$])([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?)\s*\(/g;
  let m;
  while ((m = re.exec(text))) {
    const name = m[1];
    if (!name.includes('.')) {
      if (name !== 'now' && families.has(name)) warnings.push(`${label}: "${name}()" needs a function name, for example ${name}.something()`);
      continue;
    }
    if (!families.has(name.split('.')[0])) continue;
    if (!known.has(name)) warnings.push(`${label}: unknown function "${name}"`);
  }
  return warnings;
}
function builderExprWarningList(expr, label, dc1) {
  const warnings = builderExprProblems(expr, label);
  if (!dc1) warnings.push(`${label}: expression requires dc1 — tick "Enable dc1 expressions and functions" in Task info`);
  return warnings;
}
function builderEnableDc1(st) {
  if (!st || !st.meta || st.meta.dc1) return;
  st.meta.dc1 = true;
  toast('dc1 expressions enabled for this Task', 'info', 2200);
}
function builderValueExpr(mode, ref, json, label, warnings, expr = '', dc1 = false) {
  if (mode === 'ref') {
    const r = String(ref || '').trim();
    if (!r) {
      warnings.push(`${label}: reference is empty`);
      return { $ref: '' };
    }
    return { $ref: r };
  }
  if (mode === 'expr') {
    const ex = String(expr || '').trim();
    if (!ex) {
      warnings.push(`${label}: expression is empty`);
      return '${}';
    }
    for (const w of builderExprWarningList(ex, label, dc1)) warnings.push(w);
    return '${' + ex + '}';
  }
  const raw = String(json ?? '').trim();
  if (!raw) {
    warnings.push(`${label}: value is empty`);
    return null;
  }
  try {
    return JSON.parse(raw);
  } catch (e) {
    warnings.push(`${label}: not valid JSON (${e.message})`);
    return raw;
  }
}
function builderParseObject(text, label, warnings) {
  const raw = String(text ?? '').trim();
  if (!raw) return null;
  try {
    const v = JSON.parse(raw);
    if (v === null || typeof v !== 'object' || Array.isArray(v)) {
      warnings.push(`${label}: must be a JSON object`);
      return null;
    }
    return v;
  } catch (e) {
    warnings.push(`${label}: not valid JSON (${e.message})`);
    return null;
  }
}
function builderInputSchema(state) {
  const props = {};
  const required = [];
  for (const f of state.inputs || []) {
    const name = String(f.name || '').trim();
    if (!name) continue;
    const p = { type: BUILDER_INPUT_TYPES.includes(f.type) ? f.type : 'string' };
    if (f.description && String(f.description).trim()) p.description = String(f.description).trim();
    props[name] = p;
    if (f.required) required.push(name);
  }
  const schema = { type: 'object', properties: props };
  if (required.length) schema.required = required;
  return schema;
}
function builderCoerce(type, raw, label, warnings) {
  const t = type || 'any';
  if (t === 'string') return { ok: true, value: raw };
  if (t === 'number' || t === 'integer') {
    const n = Number(raw);
    if (!Number.isFinite(n) || (t === 'integer' && !Number.isInteger(n))) {
      warnings.push(`${label}: expected ${t}, got "${raw}"`);
      return { ok: false };
    }
    return { ok: true, value: n };
  }
  if (t === 'boolean') {
    if (raw === 'true' || raw === 'false') return { ok: true, value: raw === 'true' };
    warnings.push(`${label}: expected true or false, got "${raw}"`);
    return { ok: false };
  }
  try {
    return { ok: true, value: JSON.parse(raw) };
  } catch (e) {
    if (t === 'any') return { ok: true, value: raw };
    warnings.push(`${label}: expected JSON (${t}): ${e.message}`);
    return { ok: false };
  }
}
function builderBlockConfig(b, warnings, dc1 = false) {
  const nid = b._nid;
  if (b.kind === 'method') {
    const mid = String(b.method_id || '').trim();
    const mver = String(b.method_version || '').trim();
    if (!mid) warnings.push(`Step "${nid}": select a method`);
    if (!mver) warnings.push(`Step "${nid}": select a method version`);
    const inputs = {};
    for (const row of b.inputs || []) {
      const key = String(row.key || '').trim();
      if (!key) continue;
      if (row.mode === 'ref') {
        const ref = String(row.ref || '').trim();
        if (!ref) {
          warnings.push(`Step "${nid}": input "${key}" has an empty reference`);
          if (row.required) warnings.push(`Step "${nid}": required input "${key}" is empty`);
          continue;
        }
        inputs[key] = { $ref: ref };
      } else if (row.mode === 'expr') {
        const ex = String(row.expr || '').trim();
        if (!ex) {
          warnings.push(`Step "${nid}": input "${key}" expression is empty`);
          if (row.required) warnings.push(`Step "${nid}": required input "${key}" is empty`);
          continue;
        }
        for (const w of builderExprWarningList(ex, `Step "${nid}": input "${key}"`, dc1)) warnings.push(w);
        inputs[key] = '${' + ex + '}';
      } else {
        const raw = row.value === undefined || row.value === null ? '' : String(row.value);
        if (raw.trim() === '') {
          if (row.required) warnings.push(`Step "${nid}": required input "${key}" is empty`);
          continue;
        }
        const c = builderCoerce(row.type, raw, `Step "${nid}": input "${key}"`, warnings);
        if (c.ok) inputs[key] = c.value;
      }
    }
    const config = { method_id: mid, method_version: mver, inputs };
    const tRaw = String(b.timeout ?? '').trim();
    if (tRaw) {
      const t = Number(tRaw);
      if (Number.isFinite(t) && t > 0) config.timeout = t;
      else warnings.push(`Step "${nid}": timeout must be a positive number`);
    }
    const aRaw = String(b.max_attempts ?? '').trim();
    if (aRaw) {
      const a = Number(aRaw);
      if (Number.isInteger(a) && a >= 1) config.retry = { max_attempts: a };
      else warnings.push(`Step "${nid}": retry max_attempts must be an integer >= 1`);
    }
    return config;
  }
  if (b.kind === 'response') {
    const mode = ['json', 'text', 'empty'].includes(b.body_mode) ? b.body_mode : 'json';
    const statusText = String(b.status_code ?? '').trim();
    let statusCode = statusText === '' ? (mode === 'empty' ? 204 : 200) : Number(statusText);
    if (!Number.isInteger(statusCode) || statusCode < 100 || statusCode > 599) {
      warnings.push(`Step "${nid}": status code must be an integer 100-599; using ${mode === 'empty' ? 204 : 200}`);
      statusCode = mode === 'empty' ? 204 : 200;
    }
    const config = { status_code: statusCode };
    if (mode === 'text') {
      config.body_mode = 'text';
      config.headers = { 'Content-Type': 'text/plain; charset=utf-8' };
      config.body = String(b.body || '');
    } else if (mode === 'empty') {
      config.body_mode = 'empty';
    } else {
      config.headers = { 'Content-Type': 'application/json' };
      const raw = String(b.body || '').trim();
      if (!raw) config.body = {};
      else {
        try {
          config.body = JSON.parse(raw);
        } catch (e) {
          warnings.push(`Step "${nid}": response body is not valid JSON: ${e.message}`);
          config.body = raw;
        }
      }
    }
    if (mode !== 'empty' && (statusCode === 204 || statusCode === 205 || statusCode === 304)) {
      warnings.push(`Step "${nid}": status ${statusCode} cannot include a body`);
    }
    return config;
  }
  if (b.kind === 'if') {
    let expression;
    if (b.conditionMode === 'expr') {
      const ex = String(b.conditionExpr || '').trim();
      if (!ex) {
        warnings.push(`If "${nid}": condition expression is empty`);
        expression = '${}';
      } else {
        for (const w of builderExprWarningList(ex, `If "${nid}" condition`, dc1)) warnings.push(w);
        expression = '${' + ex + '}';
      }
    } else {
      expression = builderJsonObj(b.condition, `If "${nid}" condition`, warnings);
    }
    return { expression };
  }
  if (b.kind === 'case') {
    const expression = builderValueExpr(b.expressionMode, b.expressionRef, b.expressionJson,
      `Case "${nid}" expression`, warnings, b.expressionExpr, dc1);
    const cases = [];
    const seen = new Set();
    for (const c of b.cases || []) {
      const cid = String(c.case_id || '').trim();
      if (!cid) warnings.push(`Case "${nid}": every case needs a case_id`);
      else if (cid === 'default') warnings.push(`Case "${nid}": case_id "default" is reserved`);
      else if (seen.has(cid)) warnings.push(`Case "${nid}": duplicate case_id "${cid}"`);
      if (cid && cid !== 'default') seen.add(cid);
      let value;
      if (c.valueMode === 'ref') {
        const ref = String(c.valueRef || '').trim();
        if (!ref) warnings.push(`Case "${nid}" / ${cid || '?'}: value reference is empty`);
        value = { $ref: ref };
      } else {
        const raw = String(c.valueJson ?? '').trim();
        if (raw === '') warnings.push(`Case "${nid}" / ${cid || '?'}: value is empty`);
        value = builderJsonValue(raw);
      }
      cases.push({ case_id: cid, operator: c.operator || 'eq', value });
    }
    if (!cases.length) warnings.push(`Case "${nid}": add at least one case`);
    return { expression, cases, default: true };
  }
  if (b.kind === 'loop') {
    const collection = builderValueExpr(b.collectionMode, b.collectionRef, b.collectionJson,
      `Loop "${nid}" collection`, warnings, b.collectionExpr, dc1);
    let mi = Number(String(b.max_iterations ?? '').trim());
    if (!Number.isInteger(mi) || mi < 1) {
      warnings.push(`Loop "${nid}": max_iterations must be an integer >= 1; using 50`);
      mi = 50;
    }
    const config = { mode: 'for_each', collection, max_iterations: mi };
    const iv = String(b.item_variable || '').trim();
    const xv = String(b.index_variable || '').trim();
    if (iv) config.item_variable = iv;
    if (xv) config.index_variable = xv;
    return config;
  }
  if (b.kind === 'parallel') {
    const branches = (b.branches || []).map(br => {
      const bid = String(br.branch_id || '').trim();
      const body = br.body || [];
      return { branch_id: bid, entry_node_id: body.length ? (body[0]._nid || '') : '' };
    });
    return { branches, failure_policy: b.failure_policy === 'fail_fast' ? 'fail_fast' : 'continue' };
  }
  if (b.kind === 'subflow') {
    const taskId = String(b.task_id || '').trim();
    const taskVersion = String(b.task_version || '').trim();
    if (!taskId) warnings.push(`Subflow "${nid}": task_id is required`);
    if (!taskVersion) warnings.push(`Subflow "${nid}": task_version is required`);
    const config = {
      task_id: taskId, task_version: taskVersion,
      failure_policy: b.failure_policy === 'handle_error' ? 'handle_error' : 'fail_parent'
    };
    const im = builderParseObject(b.input_mapping, `Subflow "${nid}" input_mapping`, warnings);
    if (im) config.input_mapping = im;
    const om = builderParseObject(b.output_mapping, `Subflow "${nid}" output_mapping`, warnings);
    if (om) config.output_mapping = om;
    return config;
  }
  return {};
}
function builderBuild(state) {
  const warnings = [];
  const meta = state.meta || {};
  const taskId = String(meta.task_id || '').trim();
  const name = String(meta.name || '').trim() || taskId;
  const version = String(meta.version || '').trim();
  const def = { task_id: taskId, name, version };
  const description = String(meta.description || '').trim();
  if (description) def.description = description;
  def.input_schema = builderInputSchema(state);
  def.output_schema = {};
  def.entry_node_id = 'start';
  const triggers = Array.isArray(meta.triggers) ? meta.triggers.filter(t => BUILDER_TRIGGERS.includes(t)) : [];
  if (triggers.length) def.trigger_types = triggers;
  else warnings.push('Select at least one trigger type (all four are allowed when omitted)');
  const timeout = Number(meta.timeout);
  const dc1 = builderDc1On(meta);
  const settings = { timeout: Number.isFinite(timeout) && timeout > 0 ? Math.trunc(timeout) : 60 };
  if (!(Number.isFinite(timeout) && timeout > 0)) warnings.push('Run timeout must be a positive number; using 60');
  if (dc1) {
    settings.expression_language = 'dc1';
    const tz = String(meta.expression_timezone || '').trim();
    if (tz) {
      if (/^[A-Za-z_][A-Za-z0-9_+-]*(\/[A-Za-z0-9_+-]+)*$/.test(tz)) settings.expression_timezone = tz;
      else warnings.push(`expression_timezone "${tz}" is not a valid IANA zone name; using UTC`);
    }
    const clock = String(meta.expression_clock || 'run_start');
    if (clock === 'node_start' || clock === 'scheduled') settings.expression_clock = clock;
    else if (clock && clock !== 'run_start') warnings.push(`Unknown expression_clock "${clock}"; using run_start`);
    if (settings.expression_clock === 'scheduled' && !(triggers.length === 1 && triggers[0] === 'schedule')) {
      warnings.push('Expression clock "scheduled" requires the schedule trigger type only');
    }
  }
  def.settings = settings;

  const blocks = Array.isArray(state.blocks) ? state.blocks : [];
  if (!blocks.length) warnings.push('Add at least one block');
  let hasResponse = false;
  const order = [];
  const used = new Set(['start', 'end']);

  const claimNodeId = (b, base, label) => {
    let nid = String(b.node_id || '').trim();
    if (!nid) {
      nid = builderUniqueId(base, used);
      warnings.push(`${label}: node_id was empty; using "${nid}"`);
    } else if (!builderValidNodeId(nid)) {
      warnings.push(`${label}: node_id "${nid}" must match [A-Za-z_][A-Za-z0-9_-]*`);
    } else if (used.has(nid)) {
      warnings.push(`${label}: duplicate node_id "${nid}"`);
    }
    used.add(nid);
    return nid;
  };
  const assignList = (list) => { for (const b of list || []) assignBlock(b); };
  const assignBlock = (b) => {
    const label = BUILDER_BLOCK_LABELS[b.kind] || 'Block';
    let base = 'step';
    if (b.kind === 'method') base = builderDefaultNodeId(b.method_id || 'step');
    else if (b.kind === 'response') base = 'respond';
    else if (b.kind === 'if') base = 'check';
    else if (b.kind === 'case') base = 'bucket';
    else if (b.kind === 'loop') base = 'each_item';
    else if (b.kind === 'parallel') base = 'fork';
    else if (b.kind === 'subflow') base = 'call_child';
    const nid = claimNodeId(b, base, label);
    b._nid = nid;
    if (b.kind === 'response') hasResponse = true;
    order.push(b);
    if (b.kind === 'if') {
      assignList(b.then);
      assignList(b.else);
    } else if (b.kind === 'case') {
      for (const c of b.cases || []) assignList(c.body);
      assignList(b.defaultBody);
    } else if (b.kind === 'loop') {
      assignList(b.body);
    } else if (b.kind === 'parallel') {
      for (const br of b.branches || []) assignList(br.body);
      const joinId = builderUniqueId(`${nid}_join`, used);
      used.add(joinId);
      b._joinNid = joinId;
      order.push({ __join: true, block: b, node_id: joinId });
    } else if (b.kind === 'subflow' && b.failure_policy === 'handle_error') {
      assignList(b.error);
    }
  };
  assignList(blocks);

  const edges = [];
  const addEdge = (source, sourcePort, target, targetPort) => {
    edges.push({ source, source_port: sourcePort, target, target_port: targetPort });
  };
  const isControlExit = (after) => after && after.port !== 'in';
  const compileBlock = (b, after) => {
    const nid = b._nid;
    if (b.kind === 'method' || b.kind === 'response') {
      addEdge(nid, 'out', after.node, after.port);
      return nid;
    }
    if (b.kind === 'if') {
      const t = compileSeq(b.then, after);
      const f = compileSeq(b.else, after);
      addEdge(nid, 'true', t.node, t.port);
      addEdge(nid, 'false', f.node, f.port);
      return nid;
    }
    if (b.kind === 'case') {
      for (const c of b.cases || []) {
        const cid = String(c.case_id || '').trim();
        const t = compileSeq(c.body, after);
        addEdge(nid, cid, t.node, t.port);
      }
      const d = compileSeq(b.defaultBody, after);
      addEdge(nid, 'default', d.node, d.port);
      return nid;
    }
    if (b.kind === 'loop') {
      if ((b.body || []).length) {
        const t = compileSeq(b.body, { node: nid, port: 'body_return' });
        addEdge(nid, 'body', t.node, t.port);
      } else {
        warnings.push(`Loop "${nid}": add at least one block inside the loop body`);
      }
      if (isControlExit(after)) {
        warnings.push(`Loop "${nid}": a loop cannot be the last block inside a loop body or parallel branch; add a block after it`);
      }
      addEdge(nid, 'done', after.node, after.port);
      return nid;
    }
    if (b.kind === 'parallel') {
      if ((b.branches || []).length < 2) warnings.push(`Parallel "${nid}": needs at least two branches`);
      for (const br of b.branches || []) {
        const bid = String(br.branch_id || '').trim();
        if (!(br.body || []).length) {
          warnings.push(`Parallel "${nid}": branch "${bid || '?'}" is empty — add at least one block`);
          continue;
        }
        const t = compileSeq(br.body, { node: b._joinNid, port: bid });
        addEdge(nid, bid, t.node, t.port);
      }
      if (isControlExit(after)) {
        warnings.push(`Parallel "${nid}": a parallel block cannot be the last block inside a loop body or parallel branch; add a block after it`);
      }
      addEdge(b._joinNid, 'out', after.node, after.port);
      return nid;
    }
    if (b.kind === 'subflow') {
      if (b.failure_policy === 'handle_error') {
        const t = compileSeq(b.error, after);
        addEdge(nid, 'error', t.node, t.port);
      }
      addEdge(nid, 'out', after.node, after.port);
      return nid;
    }
    return nid;
  };
  const compileSeq = (list, after) => {
    let target = after;
    for (let i = (list || []).length - 1; i >= 0; i--) {
      const entry = compileBlock(list[i], target);
      target = { node: entry, port: 'in' };
    }
    return target;
  };
  const entry = compileSeq(blocks, { node: 'end', port: 'in' });
  addEdge('start', 'out', entry.node, entry.port);

  const endConfig = {};
  if (state.end && state.end.mode === 'map') {
    const mapping = {};
    for (const row of state.end.rows || []) {
      const key = String(row.key || '').trim();
      const ref = String(row.ref || '').trim();
      if (!key || !ref) continue;
      mapping[key] = { $ref: ref };
    }
    if (Object.keys(mapping).length) endConfig.output_mapping = mapping;
    else warnings.push('Output mapping has no complete rows');
  }

  const nodes = [{ node_id: 'start', node_type: 'start', config: {} }];
  for (const item of order) {
    if (item.__join) {
      nodes.push({
        node_id: item.node_id, node_type: 'parallel.join',
        config: { parallel_id: item.block._nid, wait_policy: 'all' }
      });
      continue;
    }
    const b = item;
    const node = {
      node_id: b._nid, node_type: BUILDER_NODE_TYPES[b.kind] || b.kind,
      config: builderBlockConfig(b, warnings, dc1)
    };
    if (String(b.name || '').trim()) node.name = String(b.name).trim();
    nodes.push(node);
  }
  nodes.push({ node_id: 'end', node_type: 'end', config: endConfig });

  if (hasResponse && !triggers.some(t => t === 'api' || t === 'webhook')) {
    warnings.push('A response node needs an api or webhook trigger type');
  }
  def.nodes = nodes;
  def.edges = edges;
  if (state.original) preserveTaskFields(def, state);
  return { def, warnings };
}
function builderProblems(state, def, warnings) {
  const seen = new Set();
  const out = [];
  const add = (msg) => {
    if (msg && !seen.has(msg)) {
      seen.add(msg);
      out.push(msg);
    }
  };
  for (const w of warnings) add(w);
  try {
    for (const p of problemsFor(def)) add(p);
  } catch (e) { /* local checker is best effort */ }
  const seenNames = new Set();
  for (const f of state.inputs || []) {
    const n = String(f.name || '').trim();
    if (!n) continue;
    if (seenNames.has(n)) add(`Duplicate input field "${n}"`);
    seenNames.add(n);
  }
  return out;
}

/* ----------------------------- Rendering ---------------------------- */
function builderRefList() {
  const st = builderCurrent();
  const refs = ['input'];
  for (const f of st.inputs || []) {
    const name = String(f.name || '').trim();
    if (name) refs.push('input.' + name);
  }
  refs.push('run.id', 'run.parent_id', 'loop.item', 'loop.index');
  for (const e of builderNodeEntries(st)) {
    refs.push(`nodes.${e.id}.output`, `nodes.${e.id}.error`);
    if (e.kind === 'method') {
      const meta = builderMethodInfo(e.block.method_id, e.block.method_version);
      const props = meta?.output_schema?.properties;
      if (props && typeof props === 'object') {
        for (const k of Object.keys(props)) refs.push(`nodes.${e.id}.output.${k}`);
      }
    }
  }
  return Array.from(new Set(refs));
}
function refreshBuilderRefs() {
  const dl = $('#builderRefs');
  if (!dl) return;
  dl.innerHTML = builderRefList().map(r => `<option value="${esc(r)}"></option>`).join('');
}

/* ------------------- Visual $ref controls and picker ------------------- */
const BUILDER_REF_PROPS = new Set(['ref', 'expressionRef', 'valueRef', 'collectionRef']);

function builderRefInfo(ref) {
  const r = String(ref || '').trim();
  if (!r) return '';
  const st = builderCurrent();
  const parts = r.split('.');
  if (parts[0] === 'input') {
    if (parts.length === 1) return 'object · all Run inputs';
    if (parts.length === 2) {
      const f = (st.inputs || []).find(x => String(x.name || '').trim() === parts[1]);
      if (f) return `${f.type || 'any'}${f.required ? ' · required' : ''}`;
    }
  }
  if (parts[0] === 'run') return parts[1] === 'parent_id' ? 'parent Run ID' : 'current Run ID';
  if (parts[0] === 'loop') {
    if (parts[1] === 'item') return 'current iteration item';
    if (parts[1] === 'index') return 'iteration index';
    if (parts[1] === 'nodes') return 'iteration step output';
    return 'loop scope';
  }
  if (parts[0] === 'nodes' && parts.length >= 2) {
    const entry = builderNodeEntries(st).find(e => e.id === parts[1]);
    if (!entry) return '';
    if (parts[2] === 'error') return 'error object';
    if (parts[2] === 'output') {
      if (parts.length === 3) return `${entry.kind} output`;
      if (entry.kind === 'method' && parts.length === 4) {
        const meta = builderMethodInfo(entry.block.method_id, entry.block.method_version);
        const prop = meta?.output_schema?.properties?.[parts[3]];
        return prop ? builderSchemaType(prop) : 'output field';
      }
      return 'output field';
    }
  }
  return '';
}
function builderRefChipsHtml(ref) {
  const r = String(ref || '').trim();
  if (!r) return '<span class="ref-empty">No reference selected</span>';
  const parts = r.split('.');
  let html = parts.map((p, i) => {
    const cls = i === 0 ? ' root' : (/^\d+$/.test(p) ? ' idx' : '');
    return (i ? '<span class="ref-sep">›</span>' : '') +
      `<span class="ref-chip${cls}">${esc(p === '' ? '·' : p)}</span>`;
  }).join('');
  const info = builderRefInfo(r);
  if (info) html += `<span class="ref-type">${esc(info)}</span>`;
  return html;
}
function builderRefFieldHtml(value, attrs, opts = {}) {
  const cls = opts.sm === false ? 'input mono' : 'input sm mono';
  return `<div class="ref-field">
    <div class="ref-line">
      <input class="${cls}" list="builderRefs" ${attrs} value="${esc(value || '')}" placeholder="${esc(opts.placeholder || 'input.message')}" aria-label="${esc(opts.label || 'Reference path')}" autocomplete="off" spellcheck="false">
      <button class="btn ghost sm ref-pick-btn" type="button" data-action="pick-ref" title="Pick a reference" aria-label="Pick a reference">${icon('search', 12)}</button>
    </div>
    <div class="ref-chips">${builderRefChipsHtml(value)}</div>
  </div>`;
}
function builderUpdateRefChips(el) {
  if (!el || !el.closest) return;
  const wrap = el.closest('.ref-field');
  if (!wrap) return;
  const chips = wrap.querySelector('.ref-chips');
  if (chips) chips.innerHTML = builderRefChipsHtml(el.value);
}
function builderRefChain(blockId) {
  const st = builderCurrent();
  const chain = [];
  if (!blockId) return chain;
  const walk = (list, parents) => {
    for (const b of list || []) {
      if (b.id === blockId) {
        chain.push(...parents);
        return true;
      }
      for (const { arr } of builderChildLists(b)) {
        if (walk(arr, parents.concat([b]))) return true;
      }
    }
    return false;
  };
  walk(st.blocks || [], []);
  return chain;
}
function builderRefGroups(blockId) {
  const st = builderCurrent();
  const chain = builderRefChain(blockId);
  const inLoop = chain.some(b => b.kind === 'loop');
  const inputItems = [{ ref: 'input', meta: 'object · all inputs' }];
  for (const f of st.inputs || []) {
    const name = String(f.name || '').trim();
    if (!name) continue;
    inputItems.push({ ref: 'input.' + name, meta: `${f.type || 'string'}${f.required ? ' · required' : ''}` });
  }
  const groups = [{ title: 'Task input', items: inputItems }];
  const loopItems = [
    { ref: 'loop.item', meta: 'current item' },
    { ref: 'loop.index', meta: 'index' }
  ];
  for (const b of chain.filter(x => x.kind === 'loop')) {
    for (const e of builderNodeEntries({ blocks: b.body || [] })) {
      loopItems.push({ ref: `loop.nodes.${e.id}.output`, meta: `${e.kind} output` });
    }
  }
  groups.push({ title: inLoop ? 'Loop scope' : 'Loop scope (inside loop bodies)', items: loopItems });
  groups.push({
    title: 'Run', items: [
      { ref: 'run.id', meta: 'Run ID' },
      { ref: 'run.parent_id', meta: 'parent Run ID' }
    ]
  });
  const nodes = builderNodeEntries(st).map(e => {
    const items = [
      { ref: `nodes.${e.id}.output`, meta: 'output' },
      { ref: `nodes.${e.id}.error`, meta: 'error' }
    ];
    if (e.kind === 'method') {
      const meta = builderMethodInfo(e.block.method_id, e.block.method_version);
      const props = meta?.output_schema?.properties;
      if (props && typeof props === 'object') {
        for (const k of Object.keys(props)) {
          items.push({ ref: `nodes.${e.id}.output.${k}`, meta: builderSchemaType(props[k]) });
        }
      }
    }
    return { id: e.id, kind: e.kind, items };
  });
  if (nodes.length) groups.push({ title: 'Step outputs', nodes });
  return groups;
}
let builderRefPicker = null;
function builderCloseRefPicker() {
  if (!builderRefPicker) return;
  if (builderRefPicker.cleanup) builderRefPicker.cleanup();
  if (builderRefPicker.el) builderRefPicker.el.remove();
  builderRefPicker = null;
}
function builderOpenRefPicker(btn) {
  const field = btn.closest('.ref-field');
  const input = field ? field.querySelector('input') : null;
  if (!input) return;
  builderCloseRefPicker();
  const stepEl = btn.closest('.builder-step');
  const blockId = stepEl ? stepEl.dataset.blockId : '';
  const groups = builderRefGroups(blockId);
  const el = document.createElement('div');
  el.className = 'ref-picker';
  el.id = 'builderRefPicker';
  const groupHtml = groups.map((g, gi) => {
    if (g.nodes) {
      const rows = g.nodes.map(n => `<div class="ref-node-row" data-picker-row>
          <span class="ref-node-id">${esc(n.id)}</span><span class="ref-node-kind">${esc(n.kind)}</span>
          ${n.items.map(it => `<button class="ref-chip-btn" type="button" data-ref="${esc(it.ref)}" title="${esc(it.ref)}">${esc(it.ref.slice(('nodes.' + n.id + '.').length))}${it.meta && it.meta !== 'output' && it.meta !== 'error' ? ' · ' + esc(it.meta) : ''}</button>`).join('')}
        </div>`).join('');
      return `<div class="ref-group" data-picker-group><div class="ref-group-title"><span>${esc(g.title)}</span><span>${g.nodes.length}</span></div><div class="ref-group-items">${rows}</div></div>`;
    }
    const items = g.items.map(it => `<button class="ref-item" type="button" data-ref="${esc(it.ref)}" data-picker-row>
        <span class="ref-path">${esc(it.ref)}</span><span class="ref-meta">${esc(it.meta || '')}</span>
      </button>`).join('');
    return `<div class="ref-group" data-picker-group><div class="ref-group-title"><span>${esc(g.title)}</span><span>${g.items.length}</span></div><div class="ref-group-items">${items}</div></div>`;
  }).join('');
  el.innerHTML = `<div class="ref-picker-head">
      <span class="ref-picker-title">Pick a reference</span>
      <input class="input sm" type="search" placeholder="Filter paths…" aria-label="Filter references" autocomplete="off">
      <button class="btn ghost sm" type="button" data-close-picker title="Close" aria-label="Close">×</button>
    </div>
    <div class="ref-picker-list">${groupHtml}<div class="ref-picker-empty" hidden>No matching references.</div></div>`;
  document.body.appendChild(el);
  const filterInput = el.querySelector('.ref-picker-head input');
  const emptyEl = el.querySelector('.ref-picker-empty');
  const applyFilter = () => {
    const q = String(filterInput.value || '').trim().toLowerCase();
    let visible = 0;
    for (const group of el.querySelectorAll('[data-picker-group]')) {
      let groupVisible = 0;
      for (const row of group.querySelectorAll('[data-picker-row]')) {
        const targets = row.matches('[data-ref]') ? [row] : Array.from(row.querySelectorAll('[data-ref]'));
        let rowVisible = false;
        for (const target of targets) {
          const text = (target.dataset.ref + ' ' + target.textContent).toLowerCase();
          const ok = !q || text.includes(q);
          target.hidden = !ok;
          if (ok) rowVisible = true;
        }
        if (!row.matches('[data-ref]')) row.hidden = !rowVisible;
        if (rowVisible) groupVisible++;
      }
      group.hidden = groupVisible === 0;
      visible += groupVisible;
    }
    emptyEl.hidden = visible > 0;
  };
  filterInput.addEventListener('input', applyFilter);
  el.addEventListener('click', (e) => {
    if (e.target.closest('[data-close-picker]')) { builderCloseRefPicker(); return; }
    const pick = e.target.closest('[data-ref]');
    if (!pick) return;
    input.value = pick.dataset.ref;
    input.dispatchEvent(new Event('input', { bubbles: true }));
    builderUpdateRefChips(input);
    builderCloseRefPicker();
    input.focus();
  });
  const rect = btn.getBoundingClientRect();
  const width = Math.min(380, window.innerWidth - 16);
  el.style.left = Math.max(8, Math.min(rect.right - width, window.innerWidth - width - 8)) + 'px';
  el.style.top = (rect.bottom + 6) + 'px';
  if (rect.bottom + 6 + el.offsetHeight > window.innerHeight - 8) {
    el.style.top = Math.max(8, rect.top - el.offsetHeight - 6) + 'px';
  }
  const onDocClick = (e) => {
    if (!builderRefPicker) return;
    const target = e.target;
    if (!target || typeof target.nodeType !== 'number') return;
    if (builderRefPicker.el.contains(target)) return;
    if (builderRefPicker.anchor && builderRefPicker.anchor.contains(target)) return;
    builderCloseRefPicker();
  };
  const onKey = (e) => { if (e.key === 'Escape') builderCloseRefPicker(); };
  const onScroll = (e) => {
    if (!builderRefPicker) return;
    const target = e.target;
    if (target && typeof target.nodeType === 'number' && builderRefPicker.el.contains(target)) return;
    builderCloseRefPicker();
  };
  document.addEventListener('mousedown', onDocClick, true);
  document.addEventListener('keydown', onKey);
  window.addEventListener('scroll', onScroll, true);
  window.addEventListener('resize', onScroll);
  builderRefPicker = {
    el, anchor: btn,
    cleanup: () => {
      document.removeEventListener('mousedown', onDocClick, true);
      document.removeEventListener('keydown', onKey);
      window.removeEventListener('scroll', onScroll, true);
      window.removeEventListener('resize', onScroll);
    }
  };
  filterInput.focus();
}

/* --------------------- Visual JSON + $ref tree editor -------------------- */
function builderJsonParse(raw) {
  const text = String(raw ?? '').trim();
  if (!text) return { empty: true };
  try {
    return { ok: true, value: JSON.parse(text) };
  } catch (e) {
    return { ok: false, error: e.message };
  }
}
function builderJsonLoose(text) {
  const raw = String(text ?? '').trim();
  if (!raw) return '';
  try {
    return JSON.parse(raw);
  } catch (e) {
    return String(text);
  }
}
function builderJsonIsRef(v) {
  return !!v && typeof v === 'object' && !Array.isArray(v) &&
    Object.keys(v).length === 1 && Object.prototype.hasOwnProperty.call(v, '$ref') &&
    typeof v.$ref === 'string';
}
function builderTreeGetAt(value, path) {
  let cur = value;
  for (const key of path) {
    if (cur === null || cur === undefined) return undefined;
    cur = cur[key];
  }
  return cur;
}
function builderTreeSetAt(value, path, next) {
  if (!path.length) return next;
  let cur = value;
  for (let i = 0; i < path.length - 1; i++) cur = cur[path[i]];
  cur[path[path.length - 1]] = next;
  return value;
}
function builderJsonObjectRowHtml(key, val, parentPath, opts) {
  const itemPath = parentPath.concat([key]);
  const rowPath = esc(JSON.stringify(parentPath));
  const valPath = esc(JSON.stringify(itemPath));
  return `<div class="jt-row">
    <input class="input sm mono jt-key" type="text" data-json-role="key" data-json-path="${rowPath}" data-json-key="${esc(key)}" value="${esc(key)}" placeholder="key" aria-label="Property key" autocomplete="off" spellcheck="false">
    <span class="jt-colon">:</span>
    <div class="jt-val">${builderJsonNodeHtml(val, itemPath, opts, key)}</div>
    <button class="jt-icon-btn" type="button" data-json-action="remove" data-json-path="${valPath}" title="Remove property" aria-label="Remove property">×</button>
  </div>`;
}
function builderJsonNodeHtml(value, path, opts, keyName) {
  const pathAttr = esc(JSON.stringify(path));
  const isRoot = path.length === 0;
  const togglable = (opts.allowRef !== false) && (!isRoot || opts.allowRootRef);
  const refToggle = (label, title) => togglable
    ? `<button class="jt-icon-btn jt-ref-toggle" type="button" data-json-action="toggle-ref" data-json-path="${pathAttr}" title="${esc(title)}">${esc(label)}</button>`
    : '';
  if (builderJsonIsRef(value) && togglable) {
    return `<div class="jt-ref">
      ${builderRefFieldHtml(value.$ref, `data-json-role="ref" data-json-path="${pathAttr}"`, { placeholder: 'input.message', label: 'Reference path' })}
      <button class="jt-icon-btn jt-ref-toggle" type="button" data-json-action="toggle-ref" data-json-path="${pathAttr}" title="Convert to literal value">value</button>
    </div>`;
  }
  if (Array.isArray(value)) {
    const items = value.map((item, i) => {
      const itemPath = path.concat([i]);
      return `<div class="jt-arr-item">
        <span class="jt-arr-idx">${i}</span>
        <div class="jt-val">${builderJsonNodeHtml(item, itemPath, opts)}</div>
        <button class="jt-icon-btn" type="button" data-json-action="remove" data-json-path="${esc(JSON.stringify(itemPath))}" title="Remove item" aria-label="Remove item">×</button>
      </div>`;
    }).join('');
    return `<div class="jt-arr${isRoot ? ' jt-root' : ' nested'}">
      ${items || '<span class="jt-null">[ ]</span>'}
      <div class="jt-add-row"><button class="jt-add" type="button" data-json-action="add-item" data-json-path="${pathAttr}">+ Item</button>${refToggle('$ref', 'Convert to $ref')}</div>
    </div>`;
  }
  if (value && typeof value === 'object') {
    const keys = Object.keys(value);
    const rows = keys.map(k => builderJsonObjectRowHtml(k, value[k], path, opts)).join('');
    return `<div class="jt-obj${isRoot ? ' jt-root' : ' nested'}">
      ${rows || '<span class="jt-null">{ }</span>'}
      <div class="jt-add-row"><button class="jt-add" type="button" data-json-action="add-key" data-json-path="${pathAttr}">+ Property</button>${refToggle('$ref', 'Convert to $ref')}</div>
    </div>`;
  }
  if (typeof value === 'string') {
    if (keyName === 'operator') {
      const ops = Array.from(new Set([...(BUILDER_CONDITION_OPERATORS || []), value].filter(Boolean)));
      return `<select class="select sm mono" data-json-role="value" data-json-kind="string" data-json-path="${pathAttr}" aria-label="Operator">
        ${ops.map(op => `<option value="${esc(op)}"${op === value ? ' selected' : ''}>${esc(op)}</option>`).join('')}
      </select>`;
    }
    return `<input class="input sm" type="text" data-json-role="value" data-json-kind="string" data-json-path="${pathAttr}" value="${esc(value)}" placeholder="string" aria-label="String value" spellcheck="false">`;
  }
  if (typeof value === 'number') {
    return `<input class="input sm" type="number" step="any" data-json-role="value" data-json-kind="number" data-json-path="${pathAttr}" value="${esc(value)}" aria-label="Number value">`;
  }
  if (typeof value === 'boolean') {
    return `<select class="select sm" data-json-role="value" data-json-kind="boolean" data-json-path="${pathAttr}" aria-label="Boolean value">
      <option value="true"${value ? ' selected' : ''}>true</option>
      <option value="false"${!value ? ' selected' : ''}>false</option>
    </select>`;
  }
  return `<span class="jt-null">null</span>`;
}
function builderJsonFieldHtml(raw, rawAttrs, treeAttrs, opts = {}) {
  const text = String(raw ?? '');
  const parsed = builderJsonParse(text);
  const allowRef = opts.allowRef !== false;
  const allowRootRef = !!opts.allowRootRef && allowRef;
  const rootAttrs = `${treeAttrs} data-tree="1" data-json-allow-ref="${allowRef ? '1' : '0'}"${opts.emptyDefault !== undefined ? ` data-json-default="${esc(opts.emptyDefault)}"` : ''}`;
  const rawDetails = `<details class="builder-raw"><summary>Edit as JSON</summary><textarea class="textarea mono" rows="${opts.rows || 2}" ${rawAttrs} spellcheck="false" placeholder="${esc(opts.placeholder || '')}">${esc(text)}</textarea></details>`;
  const tree = (value) => `<div class="json-tree" ${rootAttrs}>${builderJsonNodeHtml(value, [], { allowRootRef, allowRef })}</div>`;
  if (parsed.ok) {
    return `<div class="json-field">${tree(parsed.value)}${rawDetails}</div>`;
  }
  if (parsed.empty && opts.emptyDefault !== undefined) {
    const def = opts.emptyDefault === '{}' ? {} : opts.emptyDefault === '[]' ? [] : builderJsonLoose(opts.emptyDefault);
    return `<div class="json-field">${tree(def)}${rawDetails}</div>`;
  }
  if (parsed.empty) {
    return `<div class="json-field">
      <div class="json-tree" ${rootAttrs}><input class="input sm mono" type="text" data-json-role="loose" data-json-path="[]" value="" placeholder="${esc(opts.placeholder || 'value or {"$ref": "input.x"}')}" aria-label="JSON value" autocomplete="off" spellcheck="false"></div>
      ${rawDetails}
    </div>`;
  }
  return `<div class="json-field">
    <textarea class="textarea mono" rows="${opts.rows || 3}" ${rawAttrs} spellcheck="false">${esc(text)}</textarea>
    <div class="jt-error">Invalid JSON — fix the raw value to use the visual editor. ${esc(parsed.error)}</div>
  </div>`;
}
function builderTreeCtx(el) {
  const root = el && el.closest ? el.closest('[data-tree]') : null;
  if (!root) return null;
  const ds = root.dataset;
  const st = builderCurrent();
  const loc = builderLocate(ds.treeBlock, st.blocks || []);
  if (!loc) return null;
  let holder = loc.block;
  if (ds.treeCase) holder = (loc.block.cases || []).find(c => c.id === ds.treeCase);
  else if (ds.treeRow !== undefined) holder = (loc.block.inputs || [])[Number(ds.treeRow)];
  if (!holder) return null;
  return { root, st, holder, prop: ds.treeProp, allowRef: ds.jsonAllowRef !== '0' };
}
function builderTreeRead(ctx) {
  const parsed = builderJsonParse(ctx.holder[ctx.prop]);
  if (parsed.ok) return { ok: true, value: parsed.value };
  if (parsed.empty) {
    const def = ctx.root.dataset.jsonDefault;
    if (def !== undefined) {
      const value = def === '{}' ? {} : def === '[]' ? [] : builderJsonLoose(def);
      return { ok: true, value };
    }
    return { ok: true, value: '' };
  }
  return { ok: false };
}
function builderTreeWrite(ctx, value) {
  ctx.holder[ctx.prop] = JSON.stringify(value, null, 2);
  markBuilderDirty();
  updateBuilderPreview();
  const raw = ctx.root.closest('.json-field')?.querySelector('details.builder-raw textarea');
  if (raw) raw.value = ctx.holder[ctx.prop];
}
function builderTreeInput(el) {
  if (!el || el.dataset.jsonPath === undefined) return;
  const ctx = builderTreeCtx(el);
  if (!ctx) return;
  const role = el.dataset.jsonRole;
  const path = JSON.parse(el.dataset.jsonPath || '[]');
  if (role === 'loose') {
    builderTreeWrite(ctx, builderJsonLoose(el.value));
    return;
  }
  const read = builderTreeRead(ctx);
  if (!read.ok) return;
  let value = read.value;
  if (role === 'ref') {
    if (!ctx.allowRef) return;
    const next = { $ref: el.value };
    value = path.length ? builderTreeSetAt(value, path, next) : next;
    builderTreeWrite(ctx, value);
    builderUpdateRefChips(el);
    return;
  }
  if (role === 'key') {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return;
    const parentPath = path;
    const parent = parentPath.length ? builderTreeGetAt(value, parentPath) : value;
    if (!parent || typeof parent !== 'object' || Array.isArray(parent)) return;
    const oldKey = el.dataset.jsonKey ?? '';
    const newKey = el.value;
    if (oldKey === newKey) return;
    if (Object.prototype.hasOwnProperty.call(parent, newKey)) return;
    const rebuilt = {};
    for (const key of Object.keys(parent)) {
      if (key === oldKey) rebuilt[newKey] = parent[key];
      else rebuilt[key] = parent[key];
    }
    value = parentPath.length ? builderTreeSetAt(value, parentPath, rebuilt) : rebuilt;
    builderTreeWrite(ctx, value);
    el.dataset.jsonKey = newKey;
    const oldFull = parentPath.concat([oldKey]);
    const newFull = parentPath.concat([newKey]);
    const row = el.closest('.jt-row');
    if (row) {
      for (const node of row.querySelectorAll('[data-json-path]')) {
        if (node === el) continue;
        let p;
        try { p = JSON.parse(node.dataset.jsonPath || '[]'); } catch (err) { continue; }
        if (p.length < oldFull.length) continue;
        let match = true;
        for (let i = 0; i < oldFull.length; i++) {
          if (p[i] !== oldFull[i]) { match = false; break; }
        }
        if (!match) continue;
        node.dataset.jsonPath = JSON.stringify(newFull.concat(p.slice(oldFull.length)));
      }
    }
    return;
  }
  if (role === 'value') {
    const kind = el.dataset.jsonKind;
    let next;
    if (kind === 'string') next = el.value;
    else if (kind === 'number') {
      if (String(el.value).trim() === '') return;
      const n = Number(el.value);
      if (!Number.isFinite(n)) return;
      next = n;
    } else if (kind === 'boolean') next = el.value === 'true';
    else return;
    value = path.length ? builderTreeSetAt(value, path, next) : next;
    builderTreeWrite(ctx, value);
  }
}
function builderTreeAction(btn) {
  const action = btn.dataset.jsonAction;
  if (!action) return;
  const ctx = builderTreeCtx(btn);
  if (!ctx) return;
  const read = builderTreeRead(ctx);
  if (!read.ok) return;
  let value = read.value;
  const path = JSON.parse(btn.dataset.jsonPath || '[]');
  const after = () => {
    renderBuilderForm();
    updateBuilderPreview();
  };
  if (action === 'toggle-ref') {
    const cur = path.length ? builderTreeGetAt(value, path) : value;
    let next;
    if (builderJsonIsRef(cur)) next = '';
    else {
      if (!ctx.allowRef) return;
      next = { $ref: '' };
    }
    value = path.length ? builderTreeSetAt(value, path, next) : next;
    builderTreeWrite(ctx, value);
    after();
    return;
  }
  if (action === 'add-key') {
    const obj = path.length ? builderTreeGetAt(value, path) : value;
    if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return;
    let key = 'key';
    let n = 2;
    while (Object.prototype.hasOwnProperty.call(obj, key)) key = 'key_' + (n++);
    obj[key] = '';
    builderTreeWrite(ctx, value);
    after();
    return;
  }
  if (action === 'add-item') {
    const arr = path.length ? builderTreeGetAt(value, path) : value;
    if (!Array.isArray(arr)) return;
    arr.push('');
    builderTreeWrite(ctx, value);
    after();
    return;
  }
  if (action === 'remove') {
    if (!path.length) return;
    const parentPath = path.slice(0, -1);
    const last = path[path.length - 1];
    const parent = parentPath.length ? builderTreeGetAt(value, parentPath) : value;
    if (Array.isArray(parent)) parent.splice(Number(last), 1);
    else if (parent && typeof parent === 'object') delete parent[last];
    else return;
    builderTreeWrite(ctx, value);
    after();
  }
}

function builderInfoCard(st) {
  const m = st.meta || {};
  const triggers = new Set(m.triggers || []);
  return `<section class="card">
    <div class="card-head"><div class="card-title">Task settings ${taskHelp('Saving the same task ID and version updates your draft. Change either field to create a separate draft. Publishing locks that version.')}</div><div class="card-sub">Identity, triggers and Run timeout</div></div>
    <div class="card-body">
      <div class="form-grid">
        <div class="field"><label for="bfTaskId">task_id</label><input id="bfTaskId" class="input mono" data-meta="task_id" value="${esc(m.task_id || '')}" placeholder="my_task" spellcheck="false"></div>
        <div class="field"><label for="bfName">name</label><input id="bfName" class="input" data-meta="name" value="${esc(m.name || '')}" placeholder="My task"></div>
        <div class="field"><label for="bfVersion">version</label><input id="bfVersion" class="input mono" data-meta="version" value="${esc(m.version || '')}" placeholder="1.0.0" spellcheck="false"></div>
        <div class="field"><label for="bfTimeout">timeout (seconds)</label><input id="bfTimeout" class="input" type="number" min="1" step="1" data-meta="timeout" value="${esc(m.timeout ?? 60)}"></div>
        <div class="field full"><label for="bfDesc">description</label><input id="bfDesc" class="input" data-meta="description" value="${esc(m.description || '')}" placeholder="Optional"></div>
        <div class="field full"><label>Triggers</label>
          <div class="row wrap gap-6">${BUILDER_TRIGGERS.map(t => `<label class="check-label"><input type="checkbox" data-trigger="${t}" ${triggers.has(t) ? 'checked' : ''}>${esc(t)}</label>`).join('')}</div>
          ${taskHelp("api = direct Run, webhook = HTTP Route, schedule = cron, subflow = called by another Task.")}
        </div>
        <div class="field full">
          <label>Expressions and functions</label>
          <label class="check-label"><input type="checkbox" data-meta-check="dc1" ${m.dc1 ? 'checked' : ''}>Enable dc1 expressions and functions (<code>settings.expression_language = "dc1"</code>)</label>
                    ${taskHelp("Use ƒ Expression for values, conditions, case subjects and loop collections. Try ${string.trim(input.name)}. Existing $ref values still work.")}
          ${m.dc1 ? `<div class="form-grid mt-8">
            <div class="field"><label for="bfExprTz">expression_timezone</label><input id="bfExprTz" class="input mono" data-meta="expression_timezone" value="${esc(m.expression_timezone || '')}" placeholder="UTC" spellcheck="false"></div>
            <div class="field"><label for="bfExprClock">expression_clock</label><select id="bfExprClock" class="select" data-meta="expression_clock">
              <option value="run_start" ${(m.expression_clock || 'run_start') === 'run_start' ? 'selected' : ''}>run_start (default)</option>
              <option value="node_start" ${m.expression_clock === 'node_start' ? 'selected' : ''}>node_start</option>
              <option value="scheduled" ${m.expression_clock === 'scheduled' ? 'selected' : ''}>scheduled (schedule trigger only)</option>
            </select></div>
          </div>` : ''}
          <div class="row wrap gap-6 mt-8">
            <button class="btn ghost sm" type="button" data-action="open-functions">ƒ Function reference</button>
            ${taskHelp("Review parameters, examples and plugin functions.")}
          </div>
        </div>
      </div>
    </div>
  </section>`;
}
function builderInputsCard(st) {
  const fields = st.inputs || [];
  const rows = fields.map((f, i) => `<div class="builder-row">
    <input class="input sm mono" data-field-index="${i}" data-prop="name" value="${esc(f.name || '')}" placeholder="field name" aria-label="Input field name">
    <select class="select sm" data-field-index="${i}" data-prop="type" aria-label="Input field type">${BUILDER_INPUT_TYPES.map(t => `<option value="${t}" ${t === f.type ? 'selected' : ''}>${t}</option>`).join('')}</select>
    <label class="check-label"><input type="checkbox" data-field-index="${i}" data-prop="required" ${f.required ? 'checked' : ''}>required</label>
    <input class="input sm" data-field-index="${i}" data-prop="description" value="${esc(f.description || '')}" placeholder="description (optional)" aria-label="Input field description">
    <button class="btn ghost sm" type="button" data-action="remove-input" data-index="${i}" title="Remove field" aria-label="Remove field">×</button>
  </div>`).join('');
  return `<section class="card">
    <div class="card-head">
      <div class="card-title">Input fields ${taskHelp('Declare the values supplied when a run starts. Use input.field_name in a method reference to read one.')} <span class="counter">${fields.length}</span></div>
      <button class="btn sm" type="button" data-action="add-input">${icon('plus', 12)} Add field</button>
    </div>
    <div class="card-body">

      ${rows ? `<div class="builder-rows">${rows}</div>` : '<div class="table-empty">No input fields.</div>'}
    </div>
  </section>`;
}
function builderExprEditorHtml(attrs, value, placeholder = '') {
  return `<div class="bi-expr"><span class="bi-expr-open" aria-hidden="true">\${</span><input class="input mono bi-expr-input" ${attrs} value="${esc(value || '')}" placeholder="${esc(placeholder)}" spellcheck="false" autocomplete="off" aria-label="dc1 expression"><span class="bi-expr-close" aria-hidden="true">}</span><button class="btn ghost sm" type="button" data-action="edit-expression" title="Edit and preview an expression">ƒ Edit</button></div>`;
}
function builderExprInputs(mode, ref, json, blockId, modeProp, refProp, jsonProp, placeholder, jsonOpts = {}, expr = '', exprProp = '') {
  const modeSel = `<select class="select sm" data-block-id="${blockId}" data-prop="${modeProp}" aria-label="Expression mode">
      <option value="ref" ${mode === 'ref' ? 'selected' : ''}>$ref</option>
      <option value="json" ${mode === 'json' ? 'selected' : ''}>JSON</option>
      <option value="expr" ${mode === 'expr' ? 'selected' : ''}>ƒ Expression</option>
    </select>`;
  let control;
  if (mode === 'ref') {
    control = builderRefFieldHtml(ref, `data-block-id="${blockId}" data-prop="${refProp}"`, { placeholder, sm: false });
  } else if (mode === 'expr') {
    control = builderExprEditorHtml(`data-block-id="${blockId}" data-prop="${exprProp || jsonProp}"`, expr, placeholder);
  } else {
    control = builderJsonFieldHtml(json || '',
      `data-block-id="${blockId}" data-prop="${jsonProp}"`,
      `data-tree-block="${blockId}" data-tree-prop="${jsonProp}"`,
      Object.assign({ allowRootRef: false, rows: 2, placeholder }, jsonOpts));
  }
  return `<div class="builder-expr">${modeSel}<div class="builder-expr-control">${control}</div></div>`;
}
function builderSlotHtml(slotKey, title, list, emptyText = 'Empty — connects straight to the next block.') {
  const items = list || [];
  const body = items.length
    ? items.map((b, i) => builderRenderBlock(b, i, items.length)).join('')
    : `<div class="builder-slot-empty">${esc(emptyText)}</div>`;
  return `<div class="builder-slot" data-slot="${esc(slotKey)}">
    <div class="builder-slot-head"><span>${esc(title)}</span><span class="muted small">${items.length}</span></div>
    <div class="builder-slot-list">${body}</div>
    <select class="select sm builder-add" data-action="add-block" aria-label="Add block to ${esc(title)}">
      <option value="">+ Add block…</option>
      ${BUILDER_BLOCK_KINDS.map(k => `<option value="${k}">+ ${esc(BUILDER_BLOCK_LABELS[k])}</option>`).join('')}
    </select>
  </div>`;
}
function builderCompactJson(text, max = 72) {
  const raw = String(text ?? '').replace(/\s+/g, ' ').trim();
  return raw.length > max ? raw.slice(0, max - 1) + '…' : raw;
}
function builderBlockSummaryHtml(b) {
  const mono = (t) => `<span class="mono">${esc(t)}</span>`;
  const sep = '<span class="sum-sep">·</span>';
  if (b.kind === 'method') {
    const mid = String(b.method_id || '').trim() || 'no method';
    const ver = String(b.method_version || '').trim();
    const rows = (b.inputs || []).filter(r => String(r.key || '').trim());
    const refs = rows.filter(r => r.mode === 'ref' && String(r.ref || '').trim()).length;
    const exprs = rows.filter(r => r.mode === 'expr').length;
    const literals = rows.length - refs - exprs;
    const parts = [`${mono(mid)}${ver ? '@' + esc(ver) : ''}`, `${rows.length} input${rows.length === 1 ? '' : 's'}`];
    if (refs) parts.push(`${refs} $ref`);
    if (exprs) parts.push(`${exprs} expr`);
    if (literals) parts.push(`${literals} literal`);
    return parts.join(sep);
  }
  if (b.kind === 'response') return `${esc(b.status_code ?? 200)}${sep}${esc(b.body_mode || 'json')} body`;
  if (b.kind === 'if') {
    const cond = b.conditionMode === 'expr' ? (b.conditionExpr || '—') : builderCompactJson(b.condition);
    return `condition ${mono(cond)}${sep}${(b.then || []).length} then${sep}${(b.else || []).length} else`;
  }
  if (b.kind === 'case') {
    const expr = b.expressionMode === 'expr' ? (b.expressionExpr || '—')
      : b.expressionMode === 'json' ? builderCompactJson(b.expressionJson) : (b.expressionRef || '—');
    const n = (b.cases || []).length;
    return `over ${mono(expr)}${sep}${n} case${n === 1 ? '' : 's'}${sep}default ${(b.defaultBody || []).length}`;
  }
  if (b.kind === 'loop') {
    const coll = b.collectionMode === 'expr' ? (b.collectionExpr || '—')
      : b.collectionMode === 'json' ? builderCompactJson(b.collectionJson) : (b.collectionRef || '—');
    const n = (b.body || []).length;
    return `over ${mono(coll)}${sep}${n} body block${n === 1 ? '' : 's'}${sep}max ${esc(b.max_iterations ?? 50)}`;
  }
  if (b.kind === 'parallel') {
    const n = (b.branches || []).length;
    return `${n} branch${n === 1 ? '' : 'es'}${sep}${esc(b.failure_policy === 'fail_fast' ? 'fail_fast' : 'continue')}`;
  }
  if (b.kind === 'subflow') {
    const policy = b.failure_policy === 'handle_error' ? 'handle_error' : 'fail_parent';
    const errCount = policy === 'handle_error' ? `${sep}${(b.error || []).length} on error` : '';
    return `${mono((b.task_id || 'no task') + '@' + (b.task_version || '?'))}${sep}${esc(policy)}${errCount}`;
  }
  return '';
}
function builderBlockHeadHtml(b, i, count) {
  const badge = BUILDER_BLOCK_LABELS[b.kind] || b.kind;
  const collapsed = !!b.collapsed;
  const toggleLabel = collapsed ? 'Expand block' : 'Collapse block';
  return `<div class="builder-step-head">
    <span class="step-num">${i + 1}</span>
    ${studioTrace(b)}
    <span class="badge">${esc(badge)}</span>
    <input class="input sm mono builder-nodeid" data-block-id="${b.id}" data-prop="node_id" value="${esc(b.node_id || '')}" placeholder="node_id" title="node_id" aria-label="Block node_id">
    <input class="input sm builder-stepname" data-block-id="${b.id}" data-prop="name" value="${esc(b.name || '')}" placeholder="Step name (optional)" aria-label="Block label">
    <span class="spacer"></span>
    <span class="builder-step-actions">
      ${state.devTools && ['method','if','case','loop','subflow','response'].includes(b.kind) ? `<button type="button" class="btn sm" data-action="simulate" data-block-id="${b.id}">Preview</button>` : ''}
      <button type="button" class="btn ghost sm" data-action="place" data-block-id="${b.id}" title="Move to another branch or insert a step">Move / Insert</button>
      <button class="btn ghost sm" type="button" data-action="move-block" data-block-id="${b.id}" data-dir="-1" title="Move up" aria-label="Move block up" ${i === 0 ? 'disabled' : ''}>↑</button>
      <button class="btn ghost sm" type="button" data-action="move-block" data-block-id="${b.id}" data-dir="1" title="Move down" aria-label="Move block down" ${i === count - 1 ? 'disabled' : ''}>↓</button>
      <button class="btn ghost sm" type="button" data-action="duplicate-block" data-block-id="${b.id}" title="Duplicate block" aria-label="Duplicate block">Duplicate</button>
      <button class="btn ghost sm" type="button" data-action="remove-block" data-block-id="${b.id}" title="Remove block" aria-label="Remove block">×</button>
    </span>
    <button class="btn ghost sm builder-toggle" type="button" data-action="toggle-block" data-block-id="${b.id}" aria-expanded="${collapsed ? 'false' : 'true'}" title="${toggleLabel}" aria-label="${toggleLabel}">${icon('chevron', 22)}</button>
  </div>`;
}
function builderStepInputRowHtml(b, row, j) {
  const type = row.type || 'any';
  const keyCell = row.custom
    ? `<div class="bi-key"><input class="input sm mono" data-block-id="${b.id}" data-row="${j}" data-prop="key" value="${esc(row.key || '')}" placeholder="key" aria-label="Input key"><select class="select sm" data-block-id="${b.id}" data-row="${j}" data-prop="type" aria-label="Input type">${BUILDER_INPUT_TYPES.map(t => `<option value="${t}" ${t === type ? 'selected' : ''}>${t}</option>`).join('')}</select></div>`
    : `<div class="bi-key"><span class="mono">${esc(row.key)}</span>${row.required ? '<span class="bi-req" title="required">*</span>' : ''}<span class="bi-type">${esc(type)}</span></div>`;
  const modeSel = `<select class="select sm" data-block-id="${b.id}" data-row="${j}" data-prop="mode" aria-label="Value source"><option value="literal" ${row.mode !== 'ref' && row.mode !== 'expr' ? 'selected' : ''}>Value</option><option value="ref" ${row.mode === 'ref' ? 'selected' : ''}>$ref</option><option value="expr" ${row.mode === 'expr' ? 'selected' : ''}>ƒ Expression</option></select>`;
  let control;
  if (row.mode === 'ref') {
    control = builderRefFieldHtml(row.ref, `data-block-id="${b.id}" data-row="${j}" data-prop="ref"`, { placeholder: 'input.message / nodes.step.output' });
  } else if (row.mode === 'expr') {
    control = builderExprEditorHtml(`data-block-id="${b.id}" data-row="${j}" data-prop="expr"`, row.expr || '',
      type === 'number' || type === 'integer' ? "nodes.q.output.count * 2"
        : type === 'boolean' ? "input.amount > 100"
          : "string.trim(input.name)");
  } else if (type === 'boolean') {
    control = `<select class="select" data-block-id="${b.id}" data-row="${j}" data-prop="value" aria-label="Value"><option value="">(not set)</option><option value="true" ${row.value === 'true' ? 'selected' : ''}>true</option><option value="false" ${row.value === 'false' ? 'selected' : ''}>false</option></select>`;
  } else if (type === 'number' || type === 'integer') {
    control = `<input class="input" type="number" step="${type === 'integer' ? '1' : 'any'}" data-block-id="${b.id}" data-row="${j}" data-prop="value" value="${esc(row.value || '')}" placeholder="${type}" aria-label="Value">`;
  } else if (type === 'object' || type === 'array' || type === 'any') {
    const treeOpts = {
      allowRootRef: false, rows: 2,
      placeholder: type === 'any' ? 'value or {"$ref": "input.x"}' : '{"$ref": "input"}'
    };
    if (type === 'object') treeOpts.emptyDefault = '{}';
    else if (type === 'array') treeOpts.emptyDefault = '[]';
    control = builderJsonFieldHtml(row.value || '',
      `data-block-id="${b.id}" data-row="${j}" data-prop="value"`,
      `data-tree-block="${b.id}" data-tree-row="${j}" data-tree-prop="value"`,
      treeOpts);
  } else {
    control = `<input class="input" data-block-id="${b.id}" data-row="${j}" data-prop="value" value="${esc(row.value || '')}" placeholder="value" aria-label="Value">`;
  }
  return `<div class="bi-row${row.custom ? ' custom' : ''}">${keyCell}${modeSel}<div class="bi-control">${control}</div>${row.custom ? `<button class="btn ghost sm" type="button" data-action="remove-step-input" data-block-id="${b.id}" data-row="${j}" title="Remove input" aria-label="Remove input">×</button>` : ''}</div>`;
}
function builderMethodBodyHtml(b) {
  const available = builderAvailableMethods();
  const ids = builderAvailableMethodIds();
  const list = ids.includes(b.method_id) || !b.method_id ? ids : [b.method_id, ...ids];
  const options = list.map(id => {
    const ms = available.filter(m => m.method_id === id);
    const all = builderMethods().filter(m => m.method_id === id);
    const label = ms.length ? `${id} — ${ms[0].name || ''}`
      : (all.length ? `${id} (disabled)` : `${id} (not loaded)`);
    return `<option value="${esc(id)}" ${id === b.method_id ? 'selected' : ''}>${esc(label)}</option>`;
  }).join('');
  const versions = builderAvailableVersions(b.method_id);
  if (b.method_version && !versions.includes(b.method_version)) versions.push(b.method_version);
  if (!versions.length) versions.push(b.method_version || '1.0.0');
  const versionOpts = versions.map(v => {
    const meta = builderMethodInfo(b.method_id, v);
    const suffix = !meta ? (builderMethods().length ? ' (missing)' : '') : (builderMethodAvailable(meta) ? '' : ' (disabled)');
    return `<option value="${esc(v)}" ${v === b.method_version ? 'selected' : ''}>${esc(v + suffix)}</option>`;
  }).join('');
  const meta = builderMethodInfo(b.method_id, b.method_version);
  const desc = meta
    ? `${builderMethodAvailable(meta) ? '' : 'Method is disabled and cannot be used in a new Task. · '}${meta.description || ''}${meta.side_effect ? ' · side effects' : ''} · default timeout ${meta.timeout}s`
    : (builderMethods().length ? 'Method not loaded from the instance.' : 'Methods not loaded yet.');
  const rows = (b.inputs || []).map((row, j) => builderStepInputRowHtml(b, row, j)).join('');
  const canTest = !!(b.method_id && meta && builderMethodAvailable(meta));
  const testTitle = canTest ? 'Run this method node synchronously without creating a Run' : 'Select an available method to test this node';
  return `<div class="form-grid">
      <div class="field"><label>Method</label><select class="select" data-block-id="${b.id}" data-prop="method_id">${b.method_id ? '' : '<option value="">Select method…</option>'}${options}</select></div>
      <div class="field"><label>Method version</label><select class="select mono" data-block-id="${b.id}" data-prop="method_version">${versionOpts}</select></div>
    </div>
    <div class="row wrap gap-6">
      <button class="btn sm" type="button" data-find-method="${b.id}">Find method</button>
      <button class="btn ghost sm" type="button" data-method-info="${b.id}">View schema</button>
      <button class="btn sm" type="button" data-action="test-node" data-block-id="${b.id}" ${canTest ? '' : 'disabled'} title="${esc(testTitle)}">${icon('play', 12)} Execute method</button>
            ${taskHelp(desc)}
    </div>
    <div class="builder-inputs-head"><span class="section-title">Inputs ${taskHelp('Value sets a constant. $ref reads a run input or an earlier output, such as nodes.fetch.output.body. ƒ Expression evaluates a dc1 expression with functions, for example string.trim(input.name). An asterisk marks a required input.')}</span><button class="btn ghost sm" type="button" data-action="add-custom-input"  data-block-id="${b.id}">+ Custom input</button></div>
    ${rows ? `<div class="builder-inputs">${rows}</div>` : '<div class="muted small">No declared inputs. Use “ + Custom input ” to add one.</div>'}
    <details class="builder-adv"><summary>Timeout and retries</summary>
      <div class="form-grid">
        <div class="field"><label>node timeout (s)</label><input class="input" type="number" min="0.1" step="any" data-block-id="${b.id}" data-prop="timeout" value="${esc(b.timeout ?? '')}" placeholder="method default"></div>
        <div class="field"><label>retry max_attempts</label><input class="input" type="number" min="1" step="1" data-block-id="${b.id}" data-prop="max_attempts" value="${esc(b.max_attempts ?? '')}" placeholder="default 1"></div>
      </div>
    </details>`;
}
function builderResponseBodyHtml(b) {
  const mode = ['json', 'text', 'empty'].includes(b.body_mode) ? b.body_mode : 'json';
  let bodyField;
  if (mode === 'empty') {
    bodyField = '<div class="field full"><div class="hint">Empty mode sends no body. Use status 204 or another 2xx/3xx code.</div></div>';
  } else if (mode === 'text') {
    bodyField = `<div class="field full"><label>body</label><textarea class="textarea mono" rows="4" data-block-id="${b.id}" data-prop="body" spellcheck="false" placeholder="Hello world">${esc(b.body || '')}</textarea><div class="hint">Raw text body with Content-Type text/plain; charset=utf-8.</div></div>`;
  } else {
    bodyField = `<div class="field full"><label>body</label>
        ${builderJsonFieldHtml(b.body || '',
          `data-block-id="${b.id}" data-prop="body"`,
          `data-tree-block="${b.id}" data-tree-prop="body"`,
          { allowRootRef: true, rows: 4, placeholder: '{\n  "ok": true\n}' })}
        ${taskHelp("JSON body. Build it as a tree; nested $ref values such as nodes.<id>.output resolve at runtime.")}
      </div>`;
  }
  return `<div class="form-grid">
      <div class="field"><label>body mode</label><select class="select" data-block-id="${b.id}" data-prop="body_mode">
        <option value="json" ${mode === 'json' ? 'selected' : ''}>JSON</option>
        <option value="text" ${mode === 'text' ? 'selected' : ''}>Text</option>
        <option value="empty" ${mode === 'empty' ? 'selected' : ''}>Empty (status only)</option>
      </select></div>
      <div class="field"><label>status code</label><input class="input" type="number" min="100" max="599" step="1" data-block-id="${b.id}" data-prop="status_code" value="${esc(b.status_code ?? 200)}"></div>
      ${bodyField}
    </div>`;
}
function builderIfBodyHtml(b) {
  const mode = b.conditionMode === 'expr' ? 'expr' : 'object';
  const modeSel = `<select class="select sm" data-block-id="${b.id}" data-prop="conditionMode" aria-label="Condition mode">
      <option value="object" ${mode === 'object' ? 'selected' : ''}>Structured condition</option>
      <option value="expr" ${mode === 'expr' ? 'selected' : ''}>ƒ Expression (dc1)</option>
    </select>`;
  const control = mode === 'expr'
    ? builderExprEditorHtml(`data-block-id="${b.id}" data-prop="conditionExpr"`, b.conditionExpr || '', "input.amount >= 100 && !value.isEmpty(input.code)")
    : builderJsonFieldHtml(b.condition || '',
      `data-block-id="${b.id}" data-prop="condition"`,
      `data-tree-block="${b.id}" data-tree-prop="condition"`,
      { emptyDefault: '{}', allowRootRef: false, rows: 3, placeholder: '{"operator": "gte", "left": {"$ref": "input.amount"}, "right": 100}' });
  const hint = mode === 'expr'
    ? 'A dc1 expression that evaluates to true or false, for example <code>${string.startsWith(input.code, \'A\')}</code>. Requires dc1.'
    : 'Build the expression as a tree: <code>operator</code> picks an allowed operator, <code>left</code> / <code>right</code> accept literals or <code>$ref</code>. <code>true</code> and <code>false</code> ports are generated automatically.';
  return `<div class="field full"><label>condition ${mode === 'expr' ? 'expression' : 'expression (JSON)'}</label>
      <div class="builder-expr">${modeSel}<div class="builder-expr-control">${control}</div></div>
            ${taskHelp(hint.replace(/<\/?code>/g,''))}
    </div>
    ${builderSlotHtml('then', 'Then (true)', b.then)}
    ${builderSlotHtml('else', 'Else (false)', b.else)}`;
}
function builderCaseBodyHtml(b) {
  const mode = b.expressionMode === 'json' ? 'json' : (b.expressionMode === 'expr' ? 'expr' : 'ref');
  const cases = b.cases || [];
  const rows = cases.map((c, ci) => {
    const vmode = c.valueMode === 'ref' ? 'ref' : 'json';
    const valueControl = vmode === 'ref'
      ? builderRefFieldHtml(c.valueRef, `data-block-id="${b.id}" data-case-id="${c.id}" data-prop="valueRef"`, { placeholder: 'input.limit', label: 'Case value reference' })
      : builderJsonFieldHtml(c.valueJson || '',
        `data-block-id="${b.id}" data-case-id="${c.id}" data-prop="valueJson"`,
        `data-tree-block="${b.id}" data-tree-case="${c.id}" data-tree-prop="valueJson"`,
        { allowRootRef: false, rows: 1, placeholder: '0 or "text"' });
    const opOpts = BUILDER_OPERATORS.map(o => `<option value="${o}" ${o === (c.operator || 'eq') ? 'selected' : ''}>${o}</option>`).join('');
    return `<div class="builder-case" data-case-id="${c.id}">
      <div class="builder-case-head">
        <span class="badge">case ${ci + 1}</span>
        <input class="input sm mono" data-block-id="${b.id}" data-case-id="${c.id}" data-prop="case_id" value="${esc(c.case_id || '')}" placeholder="case_id" aria-label="Case id">
        <select class="select sm" data-block-id="${b.id}" data-case-id="${c.id}" data-prop="operator" aria-label="Case operator">${opOpts}</select>
        <select class="select sm" data-block-id="${b.id}" data-case-id="${c.id}" data-prop="valueMode" aria-label="Case value mode">
          <option value="json" ${vmode === 'json' ? 'selected' : ''}>Value</option>
          <option value="ref" ${vmode === 'ref' ? 'selected' : ''}>$ref</option>
        </select>
        <div class="builder-case-value">${valueControl}</div>
        <button class="btn ghost sm" type="button" data-action="move-case" data-block-id="${b.id}" data-case-id="${c.id}" data-dir="-1" title="Move case up" aria-label="Move case up" ${ci === 0 ? 'disabled' : ''}>↑</button>
        <button class="btn ghost sm" type="button" data-action="move-case" data-block-id="${b.id}" data-case-id="${c.id}" data-dir="1" title="Move case down" aria-label="Move case down" ${ci === cases.length - 1 ? 'disabled' : ''}>↓</button>
        <button class="btn ghost sm" type="button" data-action="remove-case" data-block-id="${b.id}" data-case-id="${c.id}" title="Remove case" aria-label="Remove case">×</button>
      </div>
      ${builderSlotHtml('case:' + c.id, 'Then', c.body)}
    </div>`;
  }).join('');
  return `<div class="field full"><label>expression (left operand)</label>
      ${builderExprInputs(mode, b.expressionRef, b.expressionJson, b.id, 'expressionMode', 'expressionRef', 'expressionJson', 'input.amount', {}, b.expressionExpr, 'expressionExpr')}
            ${taskHelp("The first matching case runs. Otherwise the default runs. Try ${string.toLowerCase(input.kind)} in expression mode.")}
    </div>
    <div class="builder-cases">${rows || '<div class="table-empty">No cases yet — add at least one case.</div>'}</div>
    <div class="row gap-6"><button class="btn sm" type="button" data-action="add-case" data-block-id="${b.id}">${icon('plus', 12)} Add case</button></div>
    ${builderSlotHtml('defaultBody', 'Default', b.defaultBody)}`;
}
function builderLoopBodyHtml(b) {
  const mode = b.collectionMode === 'json' ? 'json' : (b.collectionMode === 'expr' ? 'expr' : 'ref');
  return `<div class="field full"><label>collection (array expression)</label>
      ${builderExprInputs(mode, b.collectionRef, b.collectionJson, b.id, 'collectionMode', 'collectionRef', 'collectionJson', 'input.items', {}, b.collectionExpr, 'collectionExpr')}
            ${taskHelp("Use loop.item, loop.index and loop.nodes.<id>.output inside a loop. Try ${string.split(input.csv, ',')} for the collection.")}
    </div>
    <div class="form-grid">
      <div class="field"><label>max_iterations</label><input class="input" type="number" min="1" step="1" data-block-id="${b.id}" data-prop="max_iterations" value="${esc(b.max_iterations ?? 50)}"></div>
      <div class="field"><label>item_variable</label><input class="input mono" data-block-id="${b.id}" data-prop="item_variable" value="${esc(b.item_variable || '')}" placeholder="item"></div>
      <div class="field"><label>index_variable</label><input class="input mono" data-block-id="${b.id}" data-prop="index_variable" value="${esc(b.index_variable || '')}" placeholder="index"></div>
    </div>
    <div class="row wrap gap-6">
      <button class="btn sm" type="button" data-action="test-loop" data-block-id="${b.id}" title="Run the loop body for every collection row with Node Test and capture nodes.node_id.output">${icon('play', 12)} Test loop</button>
      ${taskHelp("Executes each row of a method-only loop without a Run and captures nodes.<loop node_id>.output so later node tests can use it.")}
    </div>
    ${builderSlotHtml('body', 'Loop body', b.body, 'Empty — add at least one block; the loop body cannot be empty.')}`;
}
function builderParallelBodyHtml(b) {
  const branches = b.branches || [];
  const rows = branches.map((br, bi) => `<div class="builder-branch" data-branch-id="${br.id}">
      <div class="builder-branch-head">
        <span class="badge">branch ${bi + 1}</span>
        <input class="input sm mono" data-block-id="${b.id}" data-branch-id="${br.id}" data-prop="branch_id" value="${esc(br.branch_id || '')}" placeholder="branch_id" aria-label="Branch id">
        <span class="spacer"></span>
        <button class="btn ghost sm" type="button" data-action="move-branch" data-block-id="${b.id}" data-branch-id="${br.id}" data-dir="-1" title="Move branch up" aria-label="Move branch up" ${bi === 0 ? 'disabled' : ''}>↑</button>
        <button class="btn ghost sm" type="button" data-action="move-branch" data-block-id="${b.id}" data-branch-id="${br.id}" data-dir="1" title="Move branch down" aria-label="Move branch down" ${bi === branches.length - 1 ? 'disabled' : ''}>↓</button>
        <button class="btn ghost sm" type="button" data-action="remove-branch" data-block-id="${b.id}" data-branch-id="${br.id}" title="Remove branch" aria-label="Remove branch" ${branches.length <= 2 ? 'disabled' : ''}>×</button>
      </div>
      ${builderSlotHtml('branch:' + br.id, 'Branch body', br.body, 'Empty — add at least one block; each branch needs a path to the join.')}
    </div>`).join('');
  return `<div class="field full"><label>failure policy</label>
      <select class="select" data-block-id="${b.id}" data-prop="failure_policy">
        <option value="continue" ${b.failure_policy !== 'fail_fast' ? 'selected' : ''}>continue — branch failures are reported in the join output</option>
        <option value="fail_fast" ${b.failure_policy === 'fail_fast' ? 'selected' : ''}>fail_fast — cancel other branches on first failure</option>
      </select>
      ${taskHelp("A matching parallel.join node and all branch edges are generated automatically.")}
    </div>
    <div class="builder-branches">${rows || '<div class="table-empty">No branches yet — a parallel block needs at least two branches.</div>'}</div>
    <div class="row gap-6"><button class="btn sm" type="button" data-action="add-branch" data-block-id="${b.id}">${icon('plus', 12)} Add branch</button></div>`;
}
function builderSubflowBodyHtml(b) {
  const policy = b.failure_policy === 'handle_error' ? 'handle_error' : 'fail_parent';
  return `<div class="form-grid">
      <div class="field"><label>task_id</label><input class="input mono" data-block-id="${b.id}" data-prop="task_id" value="${esc(b.task_id || '')}" placeholder="subflow_child" spellcheck="false"></div>
      <div class="field"><label>task_version</label><input class="input mono" data-block-id="${b.id}" data-prop="task_version" value="${esc(b.task_version || '')}" placeholder="1.0.0" spellcheck="false"></div>
      <div class="field full"><label>failure policy</label>
        <select class="select" data-block-id="${b.id}" data-prop="failure_policy">
          <option value="fail_parent" ${policy === 'fail_parent' ? 'selected' : ''}>fail_parent — child failure fails this Task</option>
          <option value="handle_error" ${policy === 'handle_error' ? 'selected' : ''}>handle_error — continue on the error port</option>
        </select>
      </div>
      <div class="field full"><label>input_mapping (JSON object, supports $ref)</label>
        ${builderJsonFieldHtml(b.input_mapping || '',
          `data-block-id="${b.id}" data-prop="input_mapping"`,
          `data-tree-block="${b.id}" data-tree-prop="input_mapping"`,
          { emptyDefault: '{}', allowRootRef: false, rows: 2, placeholder: '{"text": {"$ref": "input.text"}}' })}
      </div>
      <div class="field full"><label>output_mapping (JSON object: parent field → child output path)</label>
        ${builderJsonFieldHtml(b.output_mapping || '',
          `data-block-id="${b.id}" data-prop="output_mapping"`,
          `data-tree-block="${b.id}" data-tree-prop="output_mapping"`,
          { emptyDefault: '{}', allowRef: false, allowRootRef: false, rows: 2, placeholder: '{"result": "processed_text"}' })}
      </div>
    </div>
    ${taskHelp("The called Task version must already be published. out continues to the next block; nodes.<id>.output / nodes.<id>.error expose child results.")}
    ${policy === 'handle_error' ? builderSlotHtml('error', 'On error', b.error, 'Empty — continues to the next block after a child failure.') : ''}`;
}
function builderRenderBlock(b, i, count) {
  let body = '';
  if (b.kind === 'method') body = builderMethodBodyHtml(b);
  else if (b.kind === 'response') body = builderResponseBodyHtml(b);
  else if (b.kind === 'if') body = builderIfBodyHtml(b);
  else if (b.kind === 'case') body = builderCaseBodyHtml(b);
  else if (b.kind === 'loop') body = builderLoopBodyHtml(b);
  else if (b.kind === 'parallel') body = builderParallelBodyHtml(b);
  else if (b.kind === 'subflow') body = builderSubflowBodyHtml(b);
  const collapsed = !!b.collapsed;
  return `<div class="builder-step builder-block-${esc(b.kind)}${collapsed ? ' collapsed' : ''}" data-block-id="${b.id}" data-block-kind="${esc(b.kind)}">
    ${builderBlockHeadHtml(b, i, count)}
    <div class="builder-summary"${collapsed ? '' : ' hidden'}>${builderBlockSummaryHtml(b)}</div>
    <div class="builder-step-body">${body}</div>
    ${studioBoundary(b)}
  </div>`;
}
function builderRenderBlocks(list) {
  return (list || []).map((b, i, arr) => builderRenderBlock(b, i, arr.length)).join('');
}
function builderBlocksCard(st) {
  const blocks = st.blocks || [];
  let count = 0;
  builderWalkBlocks(blocks, () => { count++; });
  return `<section class="card">
    <div class="card-head">
      <div>
        <div class="card-title">Workflow <span class="counter">${count}</span> ${taskHelp('Steps run from top to bottom. Move or insert steps inside branches. Choose Value for constants, $ref for a field or Expression to calculate a value. Preview does not call methods.')}</div>

      </div>
      <div class="row gap-6">
        <button class="btn ghost sm" type="button" data-find-method="">+ Method</button><button class="btn ghost sm" type="button" data-action="collapse-all" title="Collapse every block">Collapse all</button>
        <button class="btn ghost sm" type="button" data-action="expand-all" title="Expand every block">Expand all</button>
      </div>
    </div>
    <div class="card-body">
      <div class="builder-root" data-root-slot="1">
        <div class="builder-slot-list">${blocks.length ? builderRenderBlocks(blocks) : '<div class="builder-slot-empty">Add your first block below.</div>'}</div>
        <select class="select sm builder-add" data-action="add-block" aria-label="Add block">
          <option value="">+ Add block…</option>
          ${BUILDER_BLOCK_KINDS.map(k => `<option value="${k}">+ ${esc(BUILDER_BLOCK_LABELS[k])}</option>`).join('')}
        </select>
      </div>
    </div>
  </section>`;
}
function builderOutputCard(st) {
  const mode = st.end && st.end.mode === 'map' ? 'map' : 'auto';
  const rows = mode === 'map'
    ? (st.end.rows || []).map((row, i) => `<div class="builder-row end-row">
        <input class="input sm mono" data-end-row="${i}" data-prop="key" value="${esc(row.key || '')}" placeholder="output key" aria-label="Output key">
        ${builderRefFieldHtml(row.ref, `data-end-row="${i}" data-prop="ref"`, { placeholder: 'nodes.log.output', label: 'Output reference' })}
        <button class="btn ghost sm" type="button" data-action="remove-end-row" data-index="${i}" title="Remove mapping" aria-label="Remove mapping">×</button>
      </div>`).join('')
    : '';
  return `<section class="card">
    <div class="card-head"><div class="card-title">Run output</div><div class="card-sub">Result from the <code>end</code> node</div></div>
    <div class="card-body">
      <div class="row wrap gap-6">
        <label class="check-label"><input type="radio" name="builderEndMode" data-end-mode="auto" value="auto" ${mode === 'auto' ? 'checked' : ''}> Last step output (default)</label>
        <label class="check-label"><input type="radio" name="builderEndMode" data-end-mode="map" value="map" ${mode === 'map' ? 'checked' : ''}> Custom mapping</label>
      </div>
      ${mode === 'map'
        ? `<div class="builder-rows mt-8">${rows || '<div class="table-empty">No mappings yet.</div>'}</div><button class="btn sm mt-8" type="button" data-action="add-end-row">+ Add mapping</button>`
        : '<div class="hint mt-8">An empty workflow returns an empty object.</div>'}
    </div>
  </section>`;
}
function builderFormHtml(st) {
  const setup = `<details class="studio-setup" ${wb.active?.setupOpen ? 'open' : ''}>
    <summary>Task settings and inputs · <span>${esc(st.meta.name || st.meta.task_id)} · ${esc(st.meta.triggers.join(' / '))} · ${st.inputs.length} input${st.inputs.length===1?'':'s'}</span></summary>
    ${builderInfoCard(st)}${builderInputsCard(st)}
  </details>`;
  return studioToolbar(st) + setup + builderBlocksCard(st) + builderOutputCard(st);
}
function renderBuilderForm() {
  const box = $('#builderForm');
  if (!box) return;
  builderCloseRefPicker();
  const tab = wb.active;
  const setup = box.querySelector('.studio-setup');
  if (setup && tab) tab.setupOpen = setup.open;
  box.innerHTML = builderFormHtml(builderCurrent());
  const next = box.querySelector('.studio-setup');
  next.ontoggle = () => { if (tab && next.isConnected) tab.setupOpen = next.open; };
  refreshBuilderRefs();
  builderRenderHelp(false);
}

/* ------------------- Preview, validation and saving ----------------- */
function builderSetViewMode(mode) {
  const t = wb.active;
  if (!t || t.kind !== 'builder') return;
  t.builderView = mode === 'graph' ? 'graph' : 'json';
  const jsonEl = $('#builderJson'), graphEl = $('#builderGraph');
  if (jsonEl) jsonEl.hidden = t.builderView === 'graph';
  if (graphEl) graphEl.hidden = t.builderView !== 'graph';
  const jb = $('#builderTabJson'), gb = $('#builderTabGraph');
  if (jb) jb.classList.toggle('primary', t.builderView === 'json');
  if (gb) gb.classList.toggle('primary', t.builderView === 'graph');
  if (t.builderView === 'graph') updateBuilderPreview();
}
function updateBuilderPreview() {
  builderContext();
  const st = builderCurrent();
  const { def, warnings } = builderBuild(st);
  studioRecord();
  const jsonEl = $('#builderJson');
  if (jsonEl) jsonEl.value = JSON.stringify(def, null, 2);
  const problems = builderProblems(st, def, warnings);
  const problemsEl = $('#builderProblems');
  if (problemsEl) {
    problemsEl.innerHTML = problems.length
      ? `<div class="builder-problems"><div class="section-title">Local checks <span class="counter">${problems.length}</span></div><ul>${problems.map(p => `<li>${esc(p)}</li>`).join('')}</ul></div>`
      : '<div class="builder-ok">Local checks passed.</div>';
  }
  refreshBuilderRefs();
  const graphEl = $('#builderGraph');
  if (graphEl && !graphEl.hidden) {
    try {
      const view = wb.active && wb.active.kind === 'builder' ? wb.active : { zoom: 1 };
      if (!view.builderGraph) view.builderGraph = { zoom: 1 };
      drawGraph(graphEl, def, [], view.builderGraph, null);
    } catch (e) {
      graphEl.textContent = 'Graph preview unavailable for this definition.';
    }
  }
}
function markBuilderDirty() {
  const t = wb.active;
  if (t && t.kind === 'builder' && !t.dirty) {
    t.dirty = true;
    tabBar();
  }
  const msg = $('#builderServerMsg');
  if (msg) msg.innerHTML = '';
}
function builderApplyTemplate(key, force) {
  const tpl = BUILDER_TEMPLATES[key];
  if (!tpl) return;
  if (!force && wb.active?.dirty && !confirm('Replace the current builder content with this template?')) return;
  const t = wb.active;
  if (t && t.kind === 'builder') {
    delete t.studioSample;
    delete t.studioHistory;
    t.base = t.source = null;
    t.published = false;
    t.label = 'New builder';
    t.builder = tpl.build();
    t.builderGraph = { zoom: 1 };
    t.dirty = true;
  } else {
    builderDetached = tpl.build();
  }
  renderBuilderForm();
  updateBuilderPreview();
  const msg = $('#builderServerMsg');
  if (msg) msg.innerHTML = '';
  tabBar();
}
async function builderValidate(mode) {
  const { def } = builderBuild(builderCurrent());
  const box = $('#builderServerMsg');
  if (box) box.innerHTML = `<div class="validation-box"><div class="v-title"><span class="spinner"></span> Validating (${esc(mode)})...</div></div>`;
  const res = state.devTools ? await studioPost('validate',{definition:def,mode}) : await api('POST', `/tasks/validate?mode=${encodeURIComponent(mode)}`, { body: def });
  if (!box || !box.isConnected || !equalJson(builderBuild(builderCurrent()).def, def)) return;
  if (res.ok && res.data?.valid === false) return studioErrors(box,res.data.errors);
  if (res.ok) {
    box.innerHTML = `<div class="validation-box success"><div class="v-title">Validation passed (${esc(mode)})</div><div>Definition is valid${mode === 'publish' ? '; ready to publish' : '; can be saved as a draft'}. </div></div>`;
    toast(`Validation passed (${mode})`, 'success', 2000);
  } else {
    box.innerHTML = errorBoxHtml(errorOf(res), `Validation failed (${mode})`);
  }
}
async function builderSave(publish) {
  const st = builderCurrent();
  const { def } = builderBuild(st);
  const box = $('#builderServerMsg');
  const tid = def.task_id, ver = def.version;
  if (!tid || !ver) {
    toast('task_id and version are required', 'warn');
    return;
  }
  const tab = wb.active;
  const update = tab.base?.task_id === tid && tab.base.version === ver;
  if (tab.saving || (update && tab.published)) return;

  tab.saving = true;
  builderContext();
  try {
    if (update && !await checkDraft({identity:['edit',tid,ver],base:tab.base}, def)) return;
    const res = await api(update ? 'PUT' : 'POST', update ? taskPath([tid,ver]) : '/tasks', { body: def });
    if (!res.ok) {
      if (box) box.innerHTML = errorBoxHtml(errorOf(res), 'Save failed');
      toast('Save failed', 'error');
      return;
    }
    if (typeof unhideVersionInDebugger === 'function') unhideVersionInDebugger(tid, ver);
    toast(`Draft saved: ${tid}@${ver}`, 'success');
    tab.base = def;
    tab.published = false;
    tab.label = 'Build ' + tid + '@' + ver;
    tab.dirty = !equalJson(builderBuild(tab.builder).def, def);
    tabBar();
    if (!publish || tab.dirty) {
      if (box) {
        box.innerHTML = `<div class="validation-box success">Draft saved: ${esc(tid)}@${esc(ver)} ${tab.dirty ? 'New edits are unsaved. Publishing skipped.' : ''} <button class="btn sm" type="button" data-builder-open-saved>View in Tasks</button></div>`;
        $('[data-builder-open-saved]',box).onclick = () => showBuilderTask(tid);
      }
      return;
    }
    if (!await studioPublish(tab,def)) {
      if(box) box.textContent = 'Draft saved. Not published.';
      return;
    }
    const pubRes = await api('POST', `/tasks/${encodeURIComponent(tid)}/versions/${encodeURIComponent(ver)}/publish`, { body: {} });
    if (!pubRes.ok) {
      if (box) box.innerHTML = `<div class="validation-box success"><div class="v-title">Draft saved, but publishing failed</div><div>Edit and try publishing again.</div></div>` + errorBoxHtml(errorOf(pubRes), 'Publish failed');
      toast('Publish failed', 'error');
      return;
    }
    tab.published = true;
    toast(`Published ${tid}@${ver}`, 'success');
    if (box) {
      box.innerHTML = `<div class="validation-box success">Published ${esc(tid)}@${esc(ver)}. Change version to save a copy.
        <button class="btn sm" type="button" data-run>Run</button>
        <button class="btn sm" type="button" data-tasks>View in Tasks</button></div>`;
      $('[data-run]',box).onclick = () => openRunDialog(tid,ver);
      $('[data-tasks]',box).onclick = () => showBuilderTask(tid);
    }
  } finally {
    tab.saving = false;
    if (wb.active === tab) builderContext();
  }
}
function showBuilderTask(id) {
  state.taskFilter = id;
  setView('tasks');
  const field = $('#taskFilter');
  if (field) { field.value = id; renderTasksList(); }
}
async function loadBuilderFunctions() {
  try {
    const result = await fetchAllPages('/api/v1/functions', 100);
    if (result.res?.ok && !result.partial) {
      wb.functions = result.items || [];
      wb.functionsLoaded = true;
      if (wb.active && wb.active.kind === 'builder' && $('#builderForm')) updateBuilderPreview();
    }
  } catch (e) {
    if (!(e instanceof ExpiredRequest)) throw e;
  }
}
async function loadBuilderMethods() {
  try {
    const result = await fetchAllPages('/methods', 100);
    if (result.res?.ok && !result.partial) wb.methods = result.items;
    if (!result.res?.ok || result.partial) toast('Method list incomplete. Reopen Builder to retry.', 'warn');
  } catch (e) {
    if (!(e instanceof ExpiredRequest)) throw e;
    return;
  }
  if (wb.active && wb.active.kind === 'builder' && $('#builderForm')) {
    const st = builderCurrent();
    builderWalkBlocks(st.blocks, b => {
      if (b.kind !== 'method' || !builderMethodInfo(b.method_id,b.method_version)) return;
      const candidate = {...b};
      builderRebuildStepInputs(candidate);
      if (equalJson(builderBlockConfig(candidate,[]),builderBlockConfig(b,[]))) b.inputs = candidate.inputs;
    });
    renderBuilderForm();
    studioRecord(true);
    updateBuilderPreview();
  }
}

/* ------------------------------ Events ------------------------------ */
function builderMakeBlock(kind, st) {
  const used = builderUsedIds(st);
  if (kind === 'method') {
    const avail = builderAvailableMethods();
    const hasLog = avail.some(m => m.method_id === 'core.log');
    const mid = hasLog ? 'core.log' : (builderAvailableMethodIds()[0] || 'core.log');
    const b = builderMethodBlock({ node_id: builderUniqueId(builderDefaultNodeId(mid), used), method_id: mid });
    const versions = builderAvailableVersions(mid);
    b.method_version = versions[0] || '1.0.0';
    builderRebuildStepInputs(b);
    return b;
  }
  if (kind === 'response') return builderResponseBlock({ node_id: builderUniqueId('respond', used) });
  if (kind === 'if') return builderIfBlock({ node_id: builderUniqueId('check', used) });
  if (kind === 'case') return builderCaseBlock({
    node_id: builderUniqueId('bucket', used),
    cases: [builderCaseRow({ case_id: 'case_1', operator: 'eq', valueMode: 'json', valueJson: '' })]
  });
  if (kind === 'loop') {
    return builderLoopBlock({
      node_id: builderUniqueId('each_item', used), collectionMode: 'ref', collectionRef: '',
      max_iterations: 50, body: [builderMethodBlock({
        node_id: builderUniqueId('log_item', used), method_id: 'core.log',
        inputs: [builderRow('message', 'string', true, 'literal', 'processing item', '')]
      })]
    });
  }
  if (kind === 'parallel') 	return builderParallelBlock({
    node_id: builderUniqueId('fork', used),
    branches: [
      builderBranch({ branch_id: 'branch_a', body: [builderMethodBlock({ node_id: builderUniqueId('branch_a_step', used), method_id: 'core.log', inputs: [builderRow('message', 'string', true, 'literal', 'branch a', '')] })] }),
      builderBranch({ branch_id: 'branch_b', body: [builderMethodBlock({ node_id: builderUniqueId('branch_b_step', used), method_id: 'core.log', inputs: [builderRow('message', 'string', true, 'literal', 'branch b', '')] })] })
    ]
  });
  if (kind === 'subflow') return builderSubflowBlock({ node_id: builderUniqueId('call_child', used) });
  return null;
}
function builderAddBlockFromSelect(select) {
  const kind = select.value;
  if (!kind) return;
  const st = builderCurrent();
  let list = null;
  const slotEl = select.closest('[data-slot]');
  if (slotEl) {
    const blockEl = select.closest('[data-block-id]');
    if (!blockEl) return;
    const loc = builderLocate(blockEl.dataset.blockId, st.blocks || []);
    if (!loc) return;
    list = builderSlotList(loc.block, slotEl.dataset.slot);
  } else if (select.closest('[data-root-slot]')) {
    list = Array.isArray(st.blocks) ? st.blocks : (st.blocks = []);
  }
  if (!list) return;
  const nb = builderMakeBlock(kind, st);
  if (!nb) return;
  list.push(nb);
  markBuilderDirty();
  renderBuilderForm();
  updateBuilderPreview();
  const el = $(`#builderForm .builder-step[data-block-id="${nb.id}"] .builder-nodeid`);
  if (el) el.focus();
}
function builderInputChanged(e) {
  const el = e.target;
  if (el.tagName === 'SELECT' || el.type === 'checkbox' || el.type === 'radio') return;
  const ds = el.dataset;
  if (el.classList.contains('bi-expr-input')) {
    const inner = builderExprText(el.value.trim());
    if (inner!==null) el.value=inner;
  }
  if (ds.jsonPath !== undefined) {
    builderTreeInput(el);
    return;
  }
  const st = builderCurrent();
  if (ds.meta) {
    st.meta[ds.meta] = el.value;
  } else if (ds.fieldIndex !== undefined && ds.prop) {
    const f = (st.inputs || [])[Number(ds.fieldIndex)];
    if (f) f[ds.prop] = el.value;
  } else if (ds.blockId) {
    const loc = builderLocate(ds.blockId, st.blocks || []);
    if (!loc) return;
    const block = loc.block;
    if (ds.caseId) {
      const c = (block.cases || []).find(x => x.id === ds.caseId);
      if (c) c[ds.prop] = el.value;
    } else if (ds.branchId) {
      const br = (block.branches || []).find(x => x.id === ds.branchId);
      if (br) br[ds.prop] = el.value;
    } else if (ds.row !== undefined) {
      const row = (block.inputs || [])[Number(ds.row)];
      if (row) row[ds.prop] = el.value;
    } else if (ds.prop) {
      block[ds.prop] = el.value;
    }
  } else if (ds.endRow !== undefined) {
    const row = (st.end.rows || [])[Number(ds.endRow)];
    if (row) row[ds.prop] = el.value;
  } else {
    return;
  }
  if (BUILDER_REF_PROPS.has(ds.prop)) builderUpdateRefChips(el);
  markBuilderDirty();
  updateBuilderPreview();
}
function builderChange(e) {
  const el = e.target;
  const ds = el.dataset;
  if (ds.jsonPath !== undefined) {
    builderTreeInput(el);
    return;
  }
  const st = builderCurrent();
  let structural = false;
  if (ds.action === 'add-block') {
    builderAddBlockFromSelect(el);
    return;
  }
  if (ds.metaCheck === 'dc1') {
    st.meta.dc1 = !!el.checked;
    structural = true;
  } else if (ds.meta) {
    st.meta[ds.meta] = el.value;
  } else if (ds.trigger !== undefined) {
    const set = new Set(Array.isArray(st.meta.triggers) ? st.meta.triggers : []);
    if (el.checked) set.add(ds.trigger); else set.delete(ds.trigger);
    st.meta.triggers = BUILDER_TRIGGERS.filter(t => set.has(t));
  } else if (ds.fieldIndex !== undefined && ds.prop) {
    const f = (st.inputs || [])[Number(ds.fieldIndex)];
    if (f) f[ds.prop] = ds.prop === 'required' ? el.checked : el.value;
  } else if (ds.blockId) {
    const loc = builderLocate(ds.blockId, st.blocks || []);
    if (!loc) return;
    const block = loc.block;
    if (ds.caseId) {
      const c = (block.cases || []).find(x => x.id === ds.caseId);
      if (!c) return;
      if (ds.prop === 'valueMode') { c.valueMode = el.value === 'ref' ? 'ref' : 'json'; structural = true; }
      else if (ds.prop === 'operator') c.operator = el.value;
    } else if (ds.branchId) {
      const br = (block.branches || []).find(x => x.id === ds.branchId);
      if (br) br[ds.prop] = el.value;
    } else if (ds.row !== undefined && ds.prop === 'mode') {
      const row = (block.inputs || [])[Number(ds.row)];
      if (row) {
        row.mode = ['ref', 'expr'].includes(el.value) ? el.value : 'literal';
        if (row.mode === 'expr') {
          if (row.expr === undefined) row.expr = '';
          builderEnableDc1(st);
        }
      }
      structural = true;
    } else if (ds.row !== undefined && ds.prop === 'type') {
      const row = (block.inputs || [])[Number(ds.row)];
      if (row) row.type = el.value;
      structural = true;
    } else if (ds.row !== undefined && ds.prop === 'value') {
      const row = (block.inputs || [])[Number(ds.row)];
      if (row) row.value = el.value;
    } else if (ds.prop === 'method_id' || ds.prop === 'method_version') {
      const id = ds.prop === 'method_id' ? el.value : block.method_id;
      const version = ds.prop === 'method_version' ? el.value : (builderAvailableVersions(id)[0] || '1.0.0');
      if (!setBuilderMethod(block,id,version)) { el.value = block[ds.prop]; return; }
      structural = true;
    } else if (ds.prop === 'body_mode') {
      block.body_mode = el.value;
      if (el.value === 'empty' && String(block.status_code ?? '') === '200') block.status_code = 204;
      structural = true;
    } else if (ds.prop === 'conditionMode') {
      block.conditionMode = el.value === 'expr' ? 'expr' : 'object';
      if (block.conditionMode === 'expr') builderEnableDc1(st);
      structural = true;
    } else if (ds.prop === 'expressionMode') {
      block.expressionMode = ['json', 'expr'].includes(el.value) ? el.value : 'ref';
      if (block.expressionMode === 'expr') builderEnableDc1(st);
      structural = true;
    } else if (ds.prop === 'collectionMode') {
      block.collectionMode = ['json', 'expr'].includes(el.value) ? el.value : 'ref';
      if (block.collectionMode === 'expr') builderEnableDc1(st);
      structural = true;
    } else if (ds.prop === 'failure_policy') {
      block.failure_policy = el.value;
      structural = true;
    } else {
      return;
    }
  } else if (ds.endMode !== undefined) {
    st.end = st.end || { mode: 'auto', rows: [] };
    st.end.mode = ds.endMode === 'map' ? 'map' : 'auto';
    if (st.end.mode === 'map' && !(st.end.rows || []).length) {
      st.end.rows = [{ id: builderId('e'), key: '', ref: '' }];
    }
    structural = true;
  } else {
    return;
  }
  markBuilderDirty();
  if (structural) renderBuilderForm();
  updateBuilderPreview();
}
async function builderClick(btn) {
  const st = builderCurrent();
  const action = btn.dataset.action;
  if (studioAction(action,btn,st)) return;
  if (action === 'pick-ref') {
    builderOpenRefPicker(btn);
    return;
  }
  if (action === 'open-functions') {
    if (typeof openFunctionsPage === 'function') openFunctionsPage('doc-functions');
    return;
  }
  const loc = btn.dataset.blockId ? builderLocate(btn.dataset.blockId, st.blocks || []) : null;
  const block = loc ? loc.block : null;
  let focusSelector = '';
  if (action === 'test-node') {
    if (block) openBuilderNodeTest(block);
    return;
  }
  if (action === 'test-loop') {
    if (block) openBuilderLoopTest(block);
    return;
  }
  if (action === 'toggle-block') {
    if (!loc) return;
    const collapsed = !loc.block.collapsed;
    loc.block.collapsed = collapsed;
    const stepEl = btn.closest('.builder-step');
    if (stepEl) {
      stepEl.classList.toggle('collapsed', collapsed);
      const toggle = stepEl.querySelector('.builder-step-head [data-action="toggle-block"]') || btn;
      const label = collapsed ? 'Expand block' : 'Collapse block';
      toggle.setAttribute('aria-expanded', String(!collapsed));
      toggle.title = label;
      toggle.setAttribute('aria-label', label);
      const summary = stepEl.querySelector('.builder-summary');
      if (summary) {
        summary.hidden = !collapsed;
        summary.innerHTML = builderBlockSummaryHtml(loc.block);
      }
    }
    return;
  }
  if (action === 'collapse-all' || action === 'expand-all') {
    const collapsed = action === 'collapse-all';
    builderWalkBlocks(st.blocks || [], b => { b.collapsed = collapsed; });
    renderBuilderForm();
    studioRecord();
    return;
  }
  if (action === 'add-input') {
    st.inputs = st.inputs || [];
    st.inputs.push(builderField('', 'string', false));
    focusSelector = `[data-field-index="${st.inputs.length - 1}"][data-prop="name"]`;
  } else if (action === 'remove-input') {
    (st.inputs || []).splice(Number(btn.dataset.index), 1);
  } else if (action === 'remove-block') {
    if (!loc) return;
    const label = block.name?.trim() || block.node_id || BUILDER_BLOCK_LABELS[block.kind] || block.kind;
    let nested = 0;
    for (const { arr } of builderChildLists(block)) builderWalkBlocks(arr, () => nested++);
    const confirmed = await confirmModal({
      title: 'Remove block?',
      message: nested
        ? `This will remove “${label}” and ${nested} nested ${nested === 1 ? 'block' : 'blocks'} from this workflow.`
        : `This will remove “${label}” from this workflow.`,
      confirmText: 'Remove',
      danger: true
    });
    if (!confirmed || wb.active?.builder !== st || loc.list[loc.index] !== block) return;
    loc.list.splice(loc.index, 1);
  } else if (action === 'move-block') {
    if (!loc) return;
    const dir = Number(btn.dataset.dir) || 0;
    const target = loc.index + dir;
    if (target < 0 || target >= loc.list.length) return;
    const tmp = loc.list[loc.index];
    loc.list[loc.index] = loc.list[target];
    loc.list[target] = tmp;
  } else if (action === 'duplicate-block') {
    if (!loc) return;
    const copy = builderCloneBlock(block, builderUsedIds(st));
    loc.list.splice(loc.index + 1, 0, copy);
  } else if (action === 'add-custom-input') {
    if (!block) return;
    block.inputs = block.inputs || [];
    block.inputs.push(builderRow('', 'string', false, 'literal', '', '', true));
    focusSelector = `[data-block-id="${block.id}"][data-row="${block.inputs.length - 1}"][data-prop="key"]`;
  } else if (action === 'remove-step-input') {
    if (!block) return;
    (block.inputs || []).splice(Number(btn.dataset.row), 1);
  } else if (action === 'add-case') {
    if (!block) return;
    block.cases = block.cases || [];
    const existing = new Set(block.cases.map(c => String(c.case_id || '').trim()).filter(Boolean));
    let n = block.cases.length + 1;
    let cid = 'case_' + n;
    while (existing.has(cid)) cid = 'case_' + (++n);
    const row = builderCaseRow({ case_id: cid, operator: 'eq', valueMode: 'json', valueJson: '' });
    block.cases.push(row);
    focusSelector = `[data-block-id="${block.id}"][data-case-id="${row.id}"][data-prop="valueJson"]`;
  } else if (action === 'remove-case') {
    if (!block) return;
    const ci = (block.cases || []).findIndex(c => c.id === btn.dataset.caseId);
    if (ci >= 0) block.cases.splice(ci, 1);
  } else if (action === 'move-case') {
    if (!block) return;
    const cases = block.cases || [];
    const i = cases.findIndex(c => c.id === btn.dataset.caseId);
    const target = i + (Number(btn.dataset.dir) || 0);
    if (i < 0 || target < 0 || target >= cases.length) return;
    const tmp = cases[i];
    cases[i] = cases[target];
    cases[target] = tmp;
  } else if (action === 'add-branch') {
    if (!block) return;
    block.branches = block.branches || [];
    const existing = new Set(block.branches.map(br => String(br.branch_id || '').trim()).filter(Boolean));
    let n = block.branches.length + 1;
    let bid = 'branch_' + String.fromCharCode(96 + n);
    while (existing.has(bid)) {
      n++;
      bid = 'branch_' + String.fromCharCode(96 + n);
    }
    const br = builderBranch({ branch_id: bid });
    block.branches.push(br);
    focusSelector = `[data-block-id="${block.id}"][data-branch-id="${br.id}"][data-prop="branch_id"]`;
  } else if (action === 'remove-branch') {
    if (!block) return;
    const branches = block.branches || [];
    if (branches.length <= 2) return;
    const bi = branches.findIndex(br => br.id === btn.dataset.branchId);
    if (bi >= 0) branches.splice(bi, 1);
  } else if (action === 'move-branch') {
    if (!block) return;
    const branches = block.branches || [];
    const i = branches.findIndex(br => br.id === btn.dataset.branchId);
    const target = i + (Number(btn.dataset.dir) || 0);
    if (i < 0 || target < 0 || target >= branches.length) return;
    const tmp = branches[i];
    branches[i] = branches[target];
    branches[target] = tmp;
  } else if (action === 'add-end-row') {
    st.end = st.end || { mode: 'map', rows: [] };
    st.end.rows = st.end.rows || [];
    st.end.rows.push({ id: builderId('e'), key: '', ref: '' });
  } else if (action === 'remove-end-row') {
    (st.end.rows || []).splice(Number(btn.dataset.index), 1);
  } else {
    return;
  }
  markBuilderDirty();
  renderBuilderForm();
  updateBuilderPreview();
  if (focusSelector) {
    const el = $('#builderForm ' + focusSelector);
    if (el) el.focus();
  }
}
/* ------------------------- Node help panel ------------------------- */
function builderHelpCurrentAnchor() {
  const t = wb.active;
  return (t && t.kind === 'builder' && t.helpAnchor) || 'doc-concepts';
}

function builderSetHelpOpen(open) {
  const t = wb.active;
  if (!t || t.kind !== 'builder') return;
  t.helpOpen = !!open;
  const layout = $('.builder-layout');
  if (layout) layout.classList.toggle('help-collapsed', !open);
  const btn = $('#builderHelpToggle');
  if (btn) {
    btn.textContent = open ? 'Hide help' : 'Help';
    btn.setAttribute('aria-pressed', String(open));
  }
  const aside = $('#builderHelp');
  if (aside) aside.hidden = !open;
  if (open) {
    builderRenderHelp(true);
    aside?.scrollIntoView({block:'nearest'});
  }
}

function builderHelpOverviewHtml() {
  const kinds = ['method', 'response', 'if', 'case', 'loop', 'parallel', 'subflow']
    .map(k => NODE_DOC_BLOCKS[k]).filter(Boolean);
  const methods = ['core.log', 'core.http_request', 'core.json_transform', 'core.db_query', 'core.db_execute']
    .map(id => NODE_DOC_METHODS[id]).filter(Boolean);
  return `<div class="builder-help-intro">
    <p class="small muted">Focus or click any block in the form. The panel jumps to that node's detailed usage and examples.</p>
    <div class="doc-label">Node types</div>
    <div class="builder-help-links">${kinds.map(d => `<button class="btn ghost sm" type="button" data-open-doc="${esc(d.anchor)}">${esc(d.title)}</button>`).join('')}</div>
    <div class="doc-label">Common methods</div>
    <div class="builder-help-links">${methods.map(d => `<button class="btn ghost sm" type="button" data-open-doc="${esc(d.anchor)}"><span class="mono">${esc(d.title)}</span></button>`).join('')}</div>
    <div class="doc-label">Functions (dc1)</div>
    <p class="small muted">79+ value helpers such as <code>string.trim</code>, <code>date.now</code>, <code>array.join</code> and <code>regex.extract</code> work in any <strong>ƒ Expression</strong> field once dc1 is enabled.</p>
    <div class="builder-help-links"><button class="btn sm" type="button" data-open-functions>Open Functions reference ↗</button></div>
    <p class="small muted">All entries open in <a href="#" data-open-doc="doc-concepts">Node Docs</a>, or use <strong>Docs ↗</strong> above.</p>
  </div>`;
}

function builderRenderHelp(jump = false) {
  const body = $('#builderHelpBody');
  const sub = $('#builderHelpSub');
  if (!body) return;
  const t = wb.active;
  if (!t || t.kind !== 'builder') return;
  const st = builderCurrent();
  let block = null;
  if (t.helpBlockId) {
    const loc = builderLocate(t.helpBlockId, st.blocks || []);
    if (loc) block = loc.block;
    else t.helpBlockId = null;
  }
  $$('#builderForm .builder-step').forEach(step => {
    step.classList.toggle('help-active', !!t.helpBlockId && step.dataset.blockId === t.helpBlockId);
  });
  const target = block ? nodeDocForBlock(block) : null;
  if (!target) {
    t.helpAnchor = 'doc-concepts';
    if (sub) sub.textContent = 'Focus a block to see its docs';
    body.innerHTML = builderHelpOverviewHtml();
    body.scrollTop = 0;
    return;
  }
  t.helpAnchor = target.anchor;
  const nodeId = block._nid || block.node_id || '';
  const label = BUILDER_BLOCK_LABELS[block.kind] || block.kind;
  const methodPart = block.kind === 'method' && block.method_id
    ? ' · ' + block.method_id + (block.method_version ? '@' + block.method_version : '') : '';
  if (sub) sub.textContent = (nodeId ? nodeId + ' · ' : '') + label + methodPart;
  body.innerHTML = `<div class="builder-help-doc" data-doc-key="${esc(target.key)}">
      ${nodeDocEntryHtml(target.doc)}
      <div class="builder-help-foot">
        <button class="btn sm" type="button" data-open-doc="${esc(target.anchor)}">Open in Node Docs ↗</button>
        <button class="btn ghost sm" type="button" data-open-functions title="Open the Functions reference">ƒ Functions</button>
        <span class="small muted">Same content as Node Docs</span>
      </div>
    </div>`;
  if (jump) {
    body.scrollTop = 0;
    body.classList.remove('help-flash');
    void body.offsetWidth;
    body.classList.add('help-flash');
  }
}

function builderFocusHelpBlock(blockId) {
  const t = wb.active;
  if (!t || t.kind !== 'builder' || !blockId) return;
  if (t.helpBlockId === blockId) return;
  t.helpBlockId = blockId;
  builderRenderHelp(true);
}

/* --------------------------- Node test ---------------------------- */
function builderTestState(st) {
  if (!st.testCtx || typeof st.testCtx !== 'object' || Array.isArray(st.testCtx)) st.testCtx = {};
  if (!st.testCtx.nodes || typeof st.testCtx.nodes !== 'object' || Array.isArray(st.testCtx.nodes)) st.testCtx.nodes = {};
  return st.testCtx;
}
function builderTestSampleInput(st) {
  const input = {};
  for (const f of st.inputs || []) {
    const name = String(f.name || '').trim();
    if (!name) continue;
    const type = f.type || 'string';
    input[name] = type === 'number' || type === 'integer' ? 0
      : type === 'boolean' ? false
      : type === 'object' ? {}
      : type === 'array' ? []
      : type === 'string' ? '' : null;
  }
  return input;
}
function builderTestDef(st) {
  const { def } = builderBuild(st);
  const map = new Map();
  for (const n of def.nodes || []) map.set(n.node_id, n);
  return { def, map };
}
function builderTestCapturedNodes(st, known = null) {
  const { nodes } = builderTestState(st);
  const out = {};
  for (const [nid, rec] of Object.entries(nodes)) {
    if (known && !known.has(nid)) continue;
    if (!rec || typeof rec !== 'object' || !Object.hasOwn(rec, 'output')) continue;
    out[nid] = { output: rec.output };
  }
  return out;
}
function builderTestContext(st) {
  const input = builderTestSampleInput(st);
  const { map } = builderTestDef(st);
  const nodes = builderTestCapturedNodes(st, new Set(map.keys()));
  const sample = wb.active?.studioSample?.context;
  if (sample) return {...sample,nodes:{...sample.nodes,...nodes}};
  return Object.keys(nodes).length ? { input, nodes } : { input };
}
function builderCaptureTestOutput(st, nid, output) {
  builderTestState(st).nodes[nid] = { output: output === undefined ? {} : output, at: Date.now() };
}
function builderTestResolvePath(path, st) {
  const clean = String(path || '').trim();
  if (!clean) return { ok: false };
  const { map } = builderTestDef(st);
  let cur = builderTestContext(st);
  for (const seg of clean.split('.')) {
    if (cur && typeof cur === 'object' && !Array.isArray(cur) && Object.hasOwn(cur, seg)) cur = cur[seg];
    else if (Array.isArray(cur) && /^\d+$/.test(seg) && Number(seg) < cur.length) cur = cur[Number(seg)];
    else return { ok: false };
  }
  return { ok: true, value: cur };
}
function builderTestSummaryText(output) {
  if (Array.isArray(output)) return `array(${output.length})`;
  if (output && typeof output === 'object') {
    const keys = Object.keys(output);
    return keys.length ? `{${keys.slice(0, 4).join(', ')}${keys.length > 4 ? ', …' : ''}}` : '{}';
  }
  return output === undefined ? 'undefined' : JSON.stringify(output);
}
function builderTestRowPreview(row) {
  let text;
  try { text = JSON.stringify(row); } catch { text = String(row); }
  text = String(text ?? '');
  return text.length > 90 ? text.slice(0, 87) + '…' : text;
}
function builderLoopRows(st, loopBlock) {
  if (!loopBlock || loopBlock.kind !== 'loop') return { ok: false, reason: 'not a loop block' };
  const mode = loopBlock.collectionMode === 'json' ? 'json' : (loopBlock.collectionMode === 'expr' ? 'expr' : 'ref');
  if (mode === 'json') {
    let val;
    try { val = JSON.parse(loopBlock.collectionJson || 'null'); } catch { return { ok: false, reason: 'collection JSON is invalid' }; }
    if (Array.isArray(val)) return { ok: true, rows: val, source: 'collection JSON literal' };
    if (val && typeof val === 'object' && typeof val.$ref === 'string' && Object.keys(val).length === 1) {
      const r = builderTestResolvePath(val.$ref, st);
      if (r.ok && Array.isArray(r.value)) return { ok: true, rows: r.value, source: val.$ref };
      return { ok: false, reason: `cannot resolve ${val.$ref} from sample input or captured node outputs` };
    }
    return { ok: false, reason: 'collection JSON is not an array or {"$ref": ...}' };
  }
  const source = String(mode === 'expr' ? (loopBlock.collectionExpr || '') : (loopBlock.collectionRef || '')).trim();
  if (!source) return { ok: false, reason: 'collection is empty' };
  if (mode === 'expr' && !/^[A-Za-z_][\w-]*(\.[A-Za-z0-9_-]+)+$/.test(source)) {
    return { ok: false, reason: 'expression collections are resolved here only when they are a plain reference path' };
  }
  const r = builderTestResolvePath(source, st);
  if (r.ok && Array.isArray(r.value)) return { ok: true, rows: r.value, source };
  return { ok: false, reason: `cannot resolve ${source} from sample input or captured node outputs` };
}
function builderEnclosingLoop(st, blockId) {
  let found = null;
  const walk = (list, loop) => {
    for (const b of list || []) {
      if (b.id === blockId) { found = loop; return true; }
      const next = b.kind === 'loop' ? b : loop;
      for (const { arr } of builderChildLists(b)) { if (walk(arr, next)) return true; }
    }
    return false;
  };
  walk(st.blocks || [], null);
  return found;
}
function builderTestReferencedNodes(inputs, def) {
  const ids = new Set();
  const text = JSON.stringify(inputs || {});
  const re = /(?<![.\w])nodes\.([A-Za-z_][A-Za-z0-9_-]*)/g;
  let m;
  while ((m = re.exec(text))) ids.add(m[1]);
  const out = [];
  for (const id of ids) {
    const node = (def.nodes || []).find(n => n.node_id === id);
    if (node) out.push({ id, type: node.node_type });
  }
  return out;
}
function builderTestCapturedHtml(st, def, inputs, selfNid) {
  const known = new Set((def.nodes || []).map(n => n.node_id));
  const captured = builderTestCapturedNodes(st, known);
  const entries = Object.entries(captured);
  const missing = [];
  for (const ref of builderTestReferencedNodes(inputs, def)) {
    if (ref.id === selfNid || Object.hasOwn(wb.active?.studioSample?.context.nodes || {},ref.id) || Object.hasOwn(captured, ref.id)) continue;
    if (ref.type === 'method') {
      missing.push(`<code>nodes.${esc(ref.id)}.output</code> is referenced by this node's inputs but not captured yet — run <strong>Test node</strong> on <code>${esc(ref.id)}</code> first; its output is saved automatically.`);
    } else if (ref.type === 'loop') {
      missing.push(`<code>nodes.${esc(ref.id)}.output</code> is referenced but loop <code>${esc(ref.id)}</code> has no captured output yet — use <strong>Test loop</strong> on that loop block (or add it to Context JSON manually).`);
    } else {
      missing.push(`<code>nodes.${esc(ref.id)}.output</code> is referenced but <code>${esc(ref.id)}</code> is a <code>${esc(ref.type)}</code> node and cannot be node-tested — add its output under <code>nodes</code> in Context JSON manually.`);
    }
  }
  const list = entries.length
    ? `<div class="row wrap gap-6">${entries.map(([nid, v]) =>
        `<span class="chip"><span class="mono">nodes.${esc(nid)}.output</span> · ${esc(builderTestSummaryText(v.output))}<button class="btn ghost sm" type="button" data-test-capture-clear="${esc(nid)}" title="Forget this captured output" aria-label="Forget captured output for ${esc(nid)}">×</button></span>`).join('')}
        <button class="btn ghost sm" type="button" data-test-capture-clear="*">Clear all</button></div>`
    : '<div class="hint">No captured outputs yet. After a successful Test node or Loop Test its output is stored here and added to Context JSON as <code>nodes.&lt;id&gt;.output</code> for later node tests.</div>';
  const warn = missing.length
    ? `<div class="validation-box error mt-12"><div class="v-title">Upstream test data missing</div><ul>${missing.map(x => `<li>${x}</li>`).join('')}</ul></div>`
    : '';
  return list + warn;
}
function builderRenderNodeTestCaptured(body, st, def, inputs, selfNid) {
  const host = $('#builderNodeTestCaptured', body);
  if (host) host.innerHTML = builderTestCapturedHtml(st, def, inputs, selfNid);
}
function builderMutateTestContext(body, fn) {
  const ta = $('#builderNodeTestContext', body);
  if (!ta) return;
  let ctx;
  try { ctx = JSON.parse(ta.value || '{}'); } catch { return; }
  if (!ctx || typeof ctx !== 'object' || Array.isArray(ctx)) return;
  fn(ctx);
  ta.value = JSON.stringify(ctx, null, 2);
}
function builderRenderNodeTestLoop(body, loop, rowsInfo, loopIndex) {
  if (!loop) return;
  const loopNid = loop._nid || loop.node_id || '';
  const sel = $('#builderNodeTestLoopRow', body);
  const idxEl = $('#builderNodeTestLoopIndex', body);
  const hint = $('#builderNodeTestLoopHint', body);
  if (rowsInfo && rowsInfo.ok && rowsInfo.rows.length) {
    if (sel) {
      sel.disabled = false;
      sel.innerHTML = rowsInfo.rows.map((row, i) => `<option value="${i}">Row ${i} — ${esc(builderTestRowPreview(row))}</option>`).join('');
      Array.from(sel.options || []).forEach(o => { if (Number(o.value) === loopIndex) o.setAttribute('selected', ''); });
    }
    if (idxEl) { idxEl.disabled = false; idxEl.value = String(loopIndex); }
    if (hint) hint.innerHTML = `Collection resolved from <code>${esc(rowsInfo.source)}</code> (${rowsInfo.rows.length} row(s)). Changing the row rewrites <code>loop.item</code> / <code>loop.index</code> in Context JSON.`;
  } else {
    if (sel) { sel.disabled = true; sel.innerHTML = '<option value="">(collection rows unavailable)</option>'; }
    if (idxEl) idxEl.disabled = true;
    if (hint) hint.innerHTML = `Cannot resolve the collection of loop <code>${esc(loopNid)}</code> from sample input or captured outputs: ${esc(rowsInfo?.reason || 'empty collection')}. Run the upstream node test first, or add <code>loop.item</code> in Context JSON manually.`;
  }
}
function builderLoopTestPlan(st, blockId) {
  const loc = builderLocate(blockId, st.blocks || []);
  const block = loc?.block;
  if (!block || block.kind !== 'loop') return { ok: false, reason: 'Loop block not found' };
  const { def } = builderBuild(st);
  const nid = block._nid || block.node_id || '';
  const loopNode = (def.nodes || []).find(n => n.node_id === nid && n.node_type === 'loop');
  if (!loopNode) return { ok: false, reason: 'Loop block did not compile to a loop node' };
  const bodyBlocks = block.body || [];
  if (!bodyBlocks.length) return { ok: false, reason: 'Add at least one method block to the loop body first' };
  const bad = bodyBlocks.find(b => b.kind !== 'method');
  if (bad) return { ok: false, reason: `Loop test runs method blocks only; found ${BUILDER_BLOCK_LABELS[bad.kind] || bad.kind} in the loop body` };
  const bodyNodes = [];
  for (const b of bodyBlocks) {
    const bnid = b._nid;
    const node = (def.nodes || []).find(n => n.node_id === bnid && n.node_type === 'method');
    const meta = builderMethodInfo(b.method_id, b.method_version);
    if (!node || !meta || !builderMethodAvailable(meta)) {
      return { ok: false, reason: `Method ${b.method_id || '(none)'}@${b.method_version || ''} in the loop body is not available` };
    }
    bodyNodes.push({ block: b, nid: bnid, node, meta });
  }
  const resolved = builderLoopRows(st, block);
  if (!resolved.ok) return { ok: false, reason: `Cannot resolve the loop collection: ${resolved.reason}` };
  let maxIt = Number(String(block.max_iterations ?? '').trim());
  if (!Number.isInteger(maxIt) || maxIt < 1) maxIt = 50;
  if (resolved.rows.length > maxIt) {
    return { ok: false, reason: `Collection has ${resolved.rows.length} row(s), above max_iterations ${maxIt} (LOOP_LIMIT_EXCEEDED)` };
  }
  return { ok: true, block, def, nid, loopNode, bodyNodes, rows: resolved.rows, source: resolved.source, sideEffect: bodyNodes.some(x => x.meta.side_effect) };
}

async function builderEnsureDraftForTest(tab, def, msgEl) {
  const tid = String(def.task_id || '').trim();
  const ver = String(def.version || '').trim();
  if (!tid || !ver) {
    msgEl.innerHTML = '<div class="validation-box error"><div class="v-title">Cannot save draft</div><div>task_id and version are required before testing a node.</div></div>';
    return false;
  }
  const update = tab.base?.task_id === tid && tab.base.version === ver;
  if (update && equalJson(def, tab.base)) return true;
  if (update && tab.published) {
    msgEl.innerHTML = '<div class="validation-box error"><div class="v-title">Version is published</div><div>Change the version to save a draft, then test this node.</div></div>';
    return false;
  }
  tab.saving = true;
  builderContext();
  try {
    if (update && !await checkDraft({ identity: ['edit', tid, ver], base: tab.base }, def)) {
      msgEl.innerHTML = '<div class="validation-box error"><div class="v-title">Draft not saved</div><div>The remote draft changed or is unavailable. Resolve the conflict and try again.</div></div>';
      return false;
    }
    const res = await api(update ? 'PUT' : 'POST', update ? taskPath([tid, ver]) : '/tasks', { body: def });
    if (!res.ok) {
      msgEl.innerHTML = errorBoxHtml(errorOf(res), 'Save draft before node test failed');
      return false;
    }
    if (typeof unhideVersionInDebugger === 'function') unhideVersionInDebugger(tid, ver);
    tab.base = def;
    tab.published = false;
    tab.label = 'Build ' + tid + '@' + ver;
    tab.dirty = !equalJson(builderBuild(tab.builder).def, def);
    tabBar();
    toast(`Draft saved: ${tid}@${ver}`, 'success');
    return true;
  } finally {
    tab.saving = false;
    if (wb.active === tab) builderContext();
  }
}

function openBuilderNodeTest(block) {
  const st = builderCurrent();
  const { def } = builderBuild(st);
  const nid = block._nid || block.node_id || '';
  const node = def.nodes.find(n => n.node_id === nid && n.node_type === 'method');
  const meta = builderMethodInfo(block.method_id, block.method_version);
  if (!node || !meta || !builderMethodAvailable(meta)) {
    toast('Select an available method before testing this node', 'warn');
    return;
  }
  const inputs = node.config?.inputs || {};
  const loop = builderEnclosingLoop(st, block.id);
  const loopInfo = loop ? builderLoopRows(st, loop) : null;
  const loopRows = loopInfo && loopInfo.ok ? loopInfo.rows : [];
  const context = builderTestContext(st);
  if (!context.loop && loop && loopRows.length) context.loop = { item: loopRows[0], index: 0 };
  const apiPath = `/api/v1/tasks/${encodeURIComponent(def.task_id || '')}/versions/${encodeURIComponent(def.version || '')}/nodes/${encodeURIComponent(nid)}/test`;
  showModal({
    title: 'Node test · Execute method',
    subtitle: `${esc(def.task_id || '(task_id)')}@${esc(def.version || '(version)')} · node ${nid} · ${esc(block.method_id)}@${esc(block.method_version)}`,
    size: 'lg',
    body: `<div class="form-grid">
        <div class="field full">
          <div class="row wrap gap-6">
            <span class="badge">method</span>
            <span class="mono strong">${esc(block.method_id)}@${esc(block.method_version)}</span>
            ${meta.side_effect ? '<span class="chip sep-effect">side effect</span>' : '<span class="chip pure">no side effect</span>'}
          </div>
                    <div class="hint">This calls the method and can have external effects. No run is created. ${state.devTools ? 'Uses unsaved changes without saving a draft.' : 'Compatibility mode saves a draft first.POST '+esc(apiPath)}</div>
        </div>
        <div class="field full">
          <label>Captured outputs · New captures override historical values</label>
          ${wb.active?.studioSample ? `<div class="hint">Loaded ${wb.active.studioSample.modified ? 'custom ' : 'historical '}context · ${esc(wb.active.studioSample.run_id || 'current workspace')} · ${esc(studioInstant(wb.active) || 'current time')}</div>` : ''}
          <div id="builderNodeTestCaptured"></div>
        </div>
        <div class="field full">
          <label for="builderNodeTestInputs">Inputs JSON (supports <code>$ref</code>; defaults to this node's configured inputs)</label>
          <textarea class="textarea mono" id="builderNodeTestInputs" rows="8" spellcheck="false"></textarea>
        </div>
        <div class="field full">
          ${state.devTools ? `<label>Test clock · ${esc(st.meta.expression_clock || 'run_start')}<input id="builderNodeInstant" class="input" value="${esc(studioInstant(wb.active) || '')}" placeholder="Offset-aware ISO timestamp, required forscheduled  "></label>` : ''}
          <label for="builderNodeTestContext">context JSON (optional) <code>input</code>, <code>nodes</code>, <code>loop</code>, <code>subflow</code>, <code>parallel</code></label>
          <textarea class="textarea mono" id="builderNodeTestContext" rows="6" spellcheck="false"></textarea>
                    <div class="hint">Sample values come from the Task input fields; captured node outputs are included under <code>nodes</code> automatically. Edit or clear fields to resolve <code>$ref</code> / <code>\${...}</code> expressions in this node's inputs.</div>
        </div>
        ${loop ? `<div class="field full" id="builderNodeTestLoop">
          <label>Loop iteration context — <code>loop.item</code> / <code>loop.index</code> (inside loop <code>${esc(loop._nid || loop.node_id || '')}</code>)</label>
          <div class="row wrap gap-6">
            <select class="select" id="builderNodeTestLoopRow" aria-label="Loop item row" style="flex:1 1 260px;min-width:220px"></select>
            <input class="input" type="number" min="0" step="1" id="builderNodeTestLoopIndex" value="0" aria-label="Loop index" style="width:90px">
          </div>
          <div class="hint" id="builderNodeTestLoopHint"></div>
        </div>` : ''}
        <div class="field full">
          <label class="check-label"><input type="checkbox" id="builderNodeTestSideEffects"> allow_side_effects ${meta.side_effect ? '(required: this method is side-effecting)' : '(not required for this method)'}</label>
        </div>
      </div>
      <div id="builderNodeTestMsg" class="editor-msg"></div>
      <div id="builderNodeTestResult" class="mt-12"></div>
      <div class="modal-actions">
        <button class="btn ghost" data-cancel type="button">Close</button>
        <button class="btn primary" id="builderNodeTestRun" type="button">${icon('play', 12)} Execute method</button>
      </div>`,
    onMount(body, close) {
      $('[data-cancel]', body).addEventListener('click', close);
      $('#builderNodeTestInputs', body).value = JSON.stringify(inputs, null, 2);
      $('#builderNodeTestContext', body).value = JSON.stringify(context, null, 2);
      builderRenderNodeTestCaptured(body, st, def, inputs, nid);
      if (loop) {
        builderRenderNodeTestLoop(body, loop, loopInfo, context.loop?.index ?? 0);
        const sel = $('#builderNodeTestLoopRow', body);
        const idxEl = $('#builderNodeTestLoopIndex', body);
        const applyLoopRow = (rawIdx) => {
          if (!loopRows.length) return;
          let i = Math.trunc(Number(rawIdx));
          if (!Number.isFinite(i)) i = 0;
          i = Math.max(0, Math.min(loopRows.length - 1, i));
          builderMutateTestContext(body, ctx => { ctx.loop = { item: loopRows[i], index: i }; });
          if (idxEl) idxEl.value = String(i);
          if (sel) Array.from(sel.options || []).forEach(o => { if (Number(o.value) === i) o.setAttribute('selected', ''); else o.removeAttribute('selected'); });
        };
        if (sel) sel.addEventListener('change', () => {
          const opts = Array.from(sel.options || []);
          let i = opts.findIndex(o => o.value === sel.value);
          if (i < 0) i = opts.findIndex(o => o.hasAttribute('selected'));
          if (i < 0) i = sel.selectedIndex;
          applyLoopRow(i);
        });
        if (idxEl) idxEl.addEventListener('change', () => applyLoopRow(idxEl.value));
      }
      const capturedHost = $('#builderNodeTestCaptured', body);
      if (capturedHost) capturedHost.addEventListener('click', (e) => {
        const clearBtn = e.target.closest?.('[data-test-capture-clear]');
        if (!clearBtn) return;
        const key = clearBtn.dataset.testCaptureClear;
        const state = builderTestState(st);
        if (key === '*') state.nodes = {};
        else delete state.nodes[key];
        builderMutateTestContext(body, ctx => {
          if (!ctx.nodes || typeof ctx.nodes !== 'object' || Array.isArray(ctx.nodes)) return;
          if (key === '*') delete ctx.nodes;
          else { delete ctx.nodes[key]; if (!Object.keys(ctx.nodes).length) delete ctx.nodes; }
        });
        builderRenderNodeTestCaptured(body, st, def, inputs, nid);
      });
      const btn = $('#builderNodeTestRun', body);
      btn.addEventListener('click', async () => {
        const msgEl = $('#builderNodeTestMsg', body);
        const resultEl = $('#builderNodeTestResult', body);
        msgEl.innerHTML = '';
        let inputs;
        try {
          const raw = $('#builderNodeTestInputs', body).value.trim();
          inputs = raw ? JSON.parse(raw) : {};
        } catch (e) {
          msgEl.innerHTML = `<div class="validation-box error"><div class="v-title">Inputs JSON parse failed</div><div>${esc(e.message)}</div></div>`;
          return;
        }
        if (!inputs || typeof inputs !== 'object' || Array.isArray(inputs)) {
          msgEl.innerHTML = '<div class="validation-box error"><div class="v-title">Invalid inputs</div><div>Inputs must be a JSON object.</div></div>';
          return;
        }
        let ctx = null;
        try {
          const raw = $('#builderNodeTestContext', body).value.trim();
          ctx = raw ? JSON.parse(raw) : {};
        } catch (e) {
          msgEl.innerHTML = `<div class="validation-box error"><div class="v-title">Context JSON parse failed</div><div>${esc(e.message)}</div></div>`;
          return;
        }
        if (!ctx || typeof ctx !== 'object' || Array.isArray(ctx)) {
          msgEl.innerHTML = '<div class="validation-box error"><div class="v-title">Invalid context</div><div>Context must be a JSON object keyed by input, nodes, loop, subflow or parallel.</div></div>';
          return;
        }
        const sideEffects = $('#builderNodeTestSideEffects', body).checked;
        if (meta.side_effect) {
          if (!sideEffects) {
            msgEl.innerHTML = '<div class="validation-box error"><div class="v-title">Side effects not allowed</div><div>This method has side effects. Tick <code>allow_side_effects</code> to run it.</div></div>';
            return;
          }
          if (!confirm('Allow this test to cause side effects?')) return;
        }
        if (btn.disabled) return;
        btn.disabled = true;
        btn.innerHTML = '<span class="spinner"></span> Executing...';
        try {
          const tab = wb.active;
          const { def: currentDef } = builderBuild(builderCurrent());
          if (!state.devTools && !await builderEnsureDraftForTest(tab, currentDef, msgEl)) return;
          const tid = currentDef.task_id, ver = currentDef.version;
          const requestBody = { inputs, allow_side_effects: sideEffects };
          if (Object.keys(ctx).length) requestBody.context = ctx;
          if(state.devTools) Object.assign(requestBody,{definition:currentDef,node_id:nid,execute:true,instant:$('#builderNodeInstant',body).value.trim() || undefined});
          const res = await api('POST', state.devTools ? '/api/v1/developer-tools/node-test' : `/api/v1/tasks/${encodeURIComponent(tid)}/versions/${encodeURIComponent(ver)}/nodes/${encodeURIComponent(nid)}/test`, {
            body: requestBody, timeout: 65000
          });
          if (!res.ok) {
            msgEl.innerHTML = errorBoxHtml(errorOf(res), 'Node test failed');
            return;
          }
          const data = res.data || {};
          const okStatus = data.status === 'success' || data.status === 'ok';
          let captureNote = '';
          if (okStatus) {
            const out = data.output === undefined ? {} : data.output;
            builderCaptureTestOutput(st, nid, out);
            builderMutateTestContext(body, ctx => {
              const nodes = ctx.nodes && typeof ctx.nodes === 'object' && !Array.isArray(ctx.nodes) ? { ...ctx.nodes } : {};
              nodes[nid] = { output: out };
              ctx.nodes = nodes;
            });
            builderRenderNodeTestCaptured(body, st, def, inputs, nid);
            captureNote = `<div class="small">Output saved as <code>nodes.${esc(nid)}.output</code> and added to Context JSON for later node tests.</div>`;
          }
          const statusBadge = badge(data.status || (data.error ? 'failed' : 'success'));
          msgEl.innerHTML = `<div class="validation-box ${okStatus ? 'success' : 'error'}">
            <div class="v-title">Node test result: ${esc(String(data.status || '-'))} ${statusBadge}</div>
            <div class="small">Duration ${esc(fmtDuration(data.duration_ms))}${data.error ? ` | Error ${esc(data.error.code || '')}: ${esc(data.error.message || '')}` : ''}</div>
            ${captureNote}
          </div>`;
          resultEl.innerHTML = jsonBlock(data, 'tall');
        } finally {
          btn.disabled = false;
          btn.innerHTML = `${icon('play', 12)} Execute Node`;
        }
      });
    }
  });
}

function openBuilderLoopTest(block) {
  const st0 = builderCurrent();
  const plan0 = builderLoopTestPlan(st0, block.id);
  if (!plan0.ok) { toast(plan0.reason, 'warn', 3500); return; }
  const sideNames = plan0.bodyNodes.filter(x => x.meta.side_effect).map(x => x.nid).join(', ');
  const btnLabel = `${icon('play', 12)} Run ${plan0.rows.length} iteration(s)`;
  showModal({
    title: 'Loop Test',
    subtitle: `${esc(plan0.def.task_id || '(task_id)')}@${esc(plan0.def.version || '(version)')} · loop ${plan0.nid} · ${plan0.rows.length} iteration(s)`,
    size: 'lg',
    body: `<div class="form-grid">
        <div class="field full">
          <div class="row wrap gap-6"><span class="badge">loop</span><span class="mono strong">${esc(plan0.nid)}</span><span class="hint">Calls the methods for each row without creating a Run.${state.devTools ? 'Uses unsaved changes without saving a draft.' : 'Compatibility mode saves a draft first.'}</span></div>
        </div>
        <div class="field full">
                    <div class="hint">Collection <code>${esc(plan0.source)}</code> → <strong>${plan0.rows.length}</strong> row(s). Body: ${plan0.bodyNodes.map(x => `<code>${esc(x.nid)}</code>`).join(' → ')}</div>
          <details class="builder-adv"><summary>Collection rows</summary>${jsonBlock(plan0.rows, 'tall')}</details>
        </div>
        ${plan0.sideEffect ? `<div class="field full"><label class="check-label"><input type="checkbox" id="builderLoopTestSideEffects"> allow_side_effects (required: ${esc(sideNames)} side-effecting)</label></div>` : ''}
      </div>
      <div id="builderLoopTestMsg" class="editor-msg"></div>
      <div id="builderLoopTestResult" class="mt-12"></div>
      <div class="modal-actions">
        <button class="btn ghost" data-cancel type="button">Close</button>
        <button class="btn primary" id="builderLoopTestRun" type="button">${btnLabel}</button>
      </div>`,
    onMount(body, close) {
      $('[data-cancel]', body).addEventListener('click', close);
      const btn = $('#builderLoopTestRun', body);
      btn.addEventListener('click', async () => {
        const msgEl = $('#builderLoopTestMsg', body);
        const resultEl = $('#builderLoopTestResult', body);
        msgEl.innerHTML = '';
        const plan = builderLoopTestPlan(builderCurrent(), block.id);
        if (!plan.ok) {
          msgEl.innerHTML = `<div class="validation-box error"><div class="v-title">Cannot run loop test</div><div>${esc(plan.reason)}</div></div>`;
          return;
        }
        const sideEffects = !!($('#builderLoopTestSideEffects', body)?.checked);
        if (plan.sideEffect) {
          if (!sideEffects) {
            msgEl.innerHTML = '<div class="validation-box error"><div class="v-title">Side effects not allowed</div><div>Loop body has side-effecting methods. Tick <code>allow_side_effects</code> to run it.</div></div>';
            return;
          }
          if (!confirm('Allow this loop test to cause side effects?')) return;
        }
        if (btn.disabled) return;
        btn.disabled = true;
        btn.innerHTML = '<span class="spinner"></span> Running...';
        try {
          const tab = wb.active;
          const { def: currentDef } = builderBuild(builderCurrent());
          if (!state.devTools && !await builderEnsureDraftForTest(tab, currentDef, msgEl)) return;
          const tid = currentDef.task_id, ver = currentDef.version;
          const run = builderLoopTestPlan(builderCurrent(), block.id);
          if (!run.ok) {
            msgEl.innerHTML = `<div class="validation-box error"><div class="v-title">Cannot run loop test</div><div>${esc(run.reason)}</div></div>`;
            return;
          }
          const baseCtx = builderTestContext(builderCurrent());
          const items = [], iterations = [];
          let failure = null;
          for (let i = 0; i < run.rows.length && !failure; i++) {
            const row = run.rows[i];
            const iterOutputs = {};
            const iterLoopNodes = {};
            const iterSummaryNodes = {};
            let lastOutput = null;
            for (const bn of run.bodyNodes) {
              const nodeCfg = (run.def.nodes || []).find(n => n.node_id === bn.nid && n.node_type === 'method');
              const nodeInputs = nodeCfg?.config?.inputs || {};
              const ctx = {
                ...baseCtx,
                nodes: { ...(baseCtx.nodes || {}), ...iterOutputs },
                loop: { item: row, index: i, nodes: iterLoopNodes, state: {} }
              };
              let res;
              try {
                res = await api('POST', state.devTools ? '/api/v1/developer-tools/node-test' : `/api/v1/tasks/${encodeURIComponent(tid)}/versions/${encodeURIComponent(ver)}/nodes/${encodeURIComponent(bn.nid)}/test`, {
                  body: { ...(state.devTools ? {definition:currentDef,node_id:bn.nid,execute:true,instant:studioInstant(tab)} : {}), inputs: nodeInputs, context: ctx, allow_side_effects: sideEffects && bn.meta.side_effect }, timeout: 65000
                });
              } catch (e) {
                failure = { row: i, nid: bn.nid, code: 'REQUEST_FAILED', message: e?.message || String(e) };
                break;
              }
              if (!res.ok) {
                const err = errorOf(res);
                failure = { row: i, nid: bn.nid, code: err?.code || 'HTTP_ERROR', message: err?.message || `HTTP ${res.status}` };
                break;
              }
              const data = res.data || {};
              if (data.status !== 'success') {
                failure = { row: i, nid: bn.nid, code: data.error?.code || data.status || 'FAILED', message: data.error?.message || 'Node test did not succeed' };
                break;
              }
              const out = data.output === undefined ? {} : data.output;
              iterOutputs[bn.nid] = { output: out };
              iterLoopNodes[bn.nid] = { output: out };
              iterSummaryNodes[bn.nid] = { status: 'success', output: out };
              lastOutput = out;
            }
            if (failure) break;
            items.push(lastOutput);
            iterations.push({ index: i, item: row, nodes: iterSummaryNodes });
          }
          if (failure) {
            msgEl.innerHTML = `<div class="validation-box error"><div class="v-title">Loop test failed at row ${failure.row} · node ${esc(failure.nid)}</div><div class="small">Error ${esc(failure.code)}: ${esc(failure.message)}</div></div>`;
            return;
          }
          const loopOutput = { items, count: run.rows.length, iterations };
          builderCaptureTestOutput(builderCurrent(), run.nid, loopOutput);
          msgEl.innerHTML = `<div class="validation-box success"><div class="v-title">Loop test result: success <span class="badge">loop</span></div><div class="small">${run.rows.length} iteration(s) · output saved as <code>nodes.${esc(run.nid)}.output</code> and added to Context JSON for later node tests.</div></div>`;
          resultEl.innerHTML = jsonBlock(loopOutput, 'tall');
        } finally {
          btn.disabled = false;
          btn.innerHTML = btnLabel;
        }
      });
    }
  });
}

function bindBuilder(root) {
  const form = $('#builderForm', root);
  form.addEventListener('input', builderInputChanged);
  form.addEventListener('change', builderChange);
  form.addEventListener('focusin', (e) => {
    const step = e.target.closest?.('.builder-step');
    if (step && form.contains(step)) builderFocusHelpBlock(step.dataset.blockId);
  });
  form.addEventListener('click', (e) => {
    const step = e.target.closest?.('.builder-step');
    if (step && !e.target.closest?.('.ref-picker')) builderFocusHelpBlock(step.dataset.blockId);
  });
  const helpBody = $('#builderHelpBody', root);
  if (helpBody) {
    helpBody.addEventListener('click', (e) => {
      if (e.target.closest?.('[data-open-functions]')) {
        if (typeof openFunctionsPage === 'function') openFunctionsPage('doc-functions');
        return;
      }
      const link = e.target.closest?.('[data-open-doc]');
      if (link) openNodeDocs(link.dataset.openDoc);
    });
  }
  const helpDocs = $('#builderHelpDocs', root);
  if (helpDocs) helpDocs.onclick = () => openNodeDocs(builderHelpCurrentAnchor());
  $('#builderPreviewToggle',root).onclick = () => {
    const tab = wb.active;
    tab.previewOpen = !tab.previewOpen;
    const panel = $('.builder-preview',root);
    panel.hidden = !tab.previewOpen;
    $('.builder-layout',root).classList.toggle('preview-closed',panel.hidden);
    $('#builderPreviewToggle',root).setAttribute('aria-expanded',String(tab.previewOpen));
    if (tab.previewOpen) {
      updateBuilderPreview();
      panel.scrollIntoView({block:'nearest'});
    }
  };
  const helpToggle = $('#builderHelpToggle', root);
  if (helpToggle) helpToggle.onclick = () => builderSetHelpOpen(!wb.active?.helpOpen);
  const helpCollapse = $('#builderHelpCollapse', root);
  if (helpCollapse) helpCollapse.onclick = () => builderSetHelpOpen(false);
  form.addEventListener('click', (e) => {
    const pick = e.target.closest('[data-find-method],[data-method-info]');
    if (pick) {
      const id = pick.dataset.findMethod || pick.dataset.methodInfo;
      const block = id && builderLocate(id,builderCurrent().blocks)?.block;
      if (pick.dataset.methodInfo) return openMethodDetail(block.method_id,block.method_version);
      return chooseBuilderMethod(block);
    }
    const treeBtn = e.target.closest('[data-json-action]');
    if (treeBtn) {
      builderTreeAction(treeBtn);
      return;
    }
    const btn = e.target.closest('[data-action]');
    if (btn) builderClick(btn);
  });
  $('#builderTasks',root).onclick = () => setView('tasks');
  const tpl = $('#builderTemplate', root);
  tpl.addEventListener('change', () => {
    const key = tpl.value;
    tpl.value = '';
    if (key) builderApplyTemplate(key, false);
  });
  $('#builderReset', root).addEventListener('click', () => {
    if (wb.active?.dirty && !confirm('Reset the builder to the default log template and discard current content?')) return;
    builderApplyTemplate('log', true);
  });
  $('#builderSave', root).addEventListener('click', () => builderSave(false));
  $('#builderPublish', root).addEventListener('click', () => builderSave(true));
  $('#builderValidateDraft', root).addEventListener('click', () => builderValidate('draft'));
  $('#builderValidatePublish', root).addEventListener('click', () => builderValidate('publish'));
  $('#builderCopy', root).addEventListener('click', () => {
    const el = $('#builderJson');
    if (el) copyText(el.value, 'Task definition JSON copied');
  });
  $('#builderDownload', root).addEventListener('click', () => {
    const { def } = builderBuild(builderCurrent());
    downloadJson(`${def.task_id || 'task'}_${def.version || '0.0.0'}.json`, def);
    toast('Task definition downloaded JSON', 'success');
  });
  $('#builderTabJson', root).addEventListener('click', () => builderSetViewMode('json'));
  $('#builderTabGraph', root).addEventListener('click', () => builderSetViewMode('graph'));
}

function viewBuilder(root) {
  if(state.connected && state.devTools===undefined) studioProbe();
  if (!state.connected) {
    renderNotConnected(root, 'Task Builder', 'Build and validate Task definitions with forms; the JSON preview and graph update live.');
    return;
  }
  const t = wb.active;
  if (t && t.kind === 'builder') {
    if (!t.builder) t.builder = builderTemplateLog();
    t.save = () => builderSave(false);
    if (!t.builderView) t.builderView = 'json';
    if (!t.builderGraph) t.builderGraph = { zoom: 1 };
  }
  const helpOpen = !!t?.helpOpen;
  const previewOpen = !!t?.previewOpen;
  root.innerHTML = `
    <div class="page-head">
      <div>
        <h1 class="page-title">Task Builder</h1>
        <p class="page-sub"><span id="builderContext"></span> ${taskHelp('Templates replace the current form. Edit JSON updates the current blocks locally. Save a draft to keep your changes. Validate Publish checks readiness without publishing.')}</p>
      </div>
      <div class="page-actions">
        <button class="btn ghost" id="builderTasks" type="button">← Tasks</button>
        <select class="select sm" id="builderTemplate"  aria-label="Load template">
          <option value="">Load template…</option>
          ${Object.entries(BUILDER_TEMPLATES).map(([k, v]) => `<option value="${k}">${esc(v.label)}</option>`).join('')}
        </select>
        <button class="btn ghost" id="builderPreviewToggle" type="button" aria-controls="builderPreview" aria-expanded="${previewOpen}">JSON / Graph</button>
        <button class="btn ghost" aria-controls="builderHelp" id="builderHelpToggle" type="button" aria-pressed="${helpOpen}">${helpOpen ? 'Hide help' : 'Help'}</button>
        <button class="btn" id="builderReset" type="button">Reset</button>
        <button class="btn" id="builderSave" type="button">Save draft</button>
        <button class="btn primary" id="builderPublish" type="button">Save and publish</button>
      </div>
    </div>
    <div class="builder-checks">
      <button class="btn sm" id="builderValidateDraft" type="button">Validate draft</button>
      <button class="btn sm" id="builderValidatePublish" type="button">Check publication</button>
      <div id="builderProblems"></div>
      <div id="builderServerMsg" class="editor-msg"></div>
    </div>
    <div class="builder-layout${previewOpen ? '' : ' preview-closed'}${helpOpen ? '' : ' help-collapsed'}">
      <div id="builderForm" class="builder-form"></div>
      <div class="builder-preview card" id="builderPreview"${previewOpen ? "" : " hidden"}>
        <div class="card-head">
          <div class="card-title">Definition preview</div>
          <div class="row gap-6">
            <button class="btn sm" id="builderTabJson" type="button">JSON</button>
            <button class="btn sm" id="builderTabGraph" type="button">Read-only graph</button>
          </div>
        </div>
        <div class="card-body">
          <textarea id="builderJson" class="code-editor builder-code" readonly spellcheck="false" aria-label="Generated Task definition JSON"></textarea>
          <div id="builderGraph" hidden></div>
          <div class="builder-actions">
            <button class="btn sm" id="builderCopy" type="button">Copy JSON</button>
            <button class="btn sm" id="builderDownload" type="button">Download</button>
          </div>
        </div>
      </div>
      <aside id="builderHelp" class="builder-help card"${helpOpen ? '' : ' hidden'} aria-label="Node help panel">
        <div class="card-head">
          <div>
            <div class="card-title">Node help</div>
            <div class="card-sub" id="builderHelpSub">Focus a block to see its docs</div>
          </div>
          <div class="row gap-6">
            <button class="btn ghost sm" id="builderHelpDocs" type="button" title="Open the full Node Docs page">Docs ↗</button>
            <button class="btn ghost sm" id="builderHelpCollapse" type="button" title="Collapse help panel" aria-label="Collapse help panel">×</button>
          </div>
        </div>
        <div class="card-body builder-help-body" id="builderHelpBody"></div>
      </aside>
    </div>
    <datalist id="builderRefs"></datalist>`;
  bindBuilder(root);
  renderBuilderForm();
  builderSetViewMode(t && t.kind === 'builder' ? (t.builderView || 'json') : 'json');
  updateBuilderPreview();
  loadBuilderMethods();
  loadBuilderFunctions();
}

// Recover structured sequences only when recompilation reproduces the source.
function preserveTaskFields(def, state) {
  const source = state.original;
  if (source.metadata !== undefined) def.metadata = source.metadata;
  if (source.output_schema === undefined) delete def.output_schema;
  else def.output_schema = source.output_schema;
  if (!source.settings && def.settings.timeout === 60 && Object.keys(def.settings).length === 1) delete def.settings;
  else {
    const merged = { ...(source.settings || {}), ...def.settings };
    for (const key of ['expression_language', 'expression_timezone', 'expression_clock']) {
      if (!(key in def.settings)) delete merged[key];
    }
    def.settings = merged;
  }
  const props = def.input_schema.properties;
  for (const field of state.inputs) {
    if (!field.schema || field.schema.type !== field.type || !Object.hasOwn(props, field.name)) continue;
    const {description, ...rest} = field.schema;
    props[field.name] = {...rest, ...props[field.name]};
  }
  // Retain the original order and omitted default ports when wiring is unchanged.
  const wire = e => JSON.stringify([e.source,e.source_port ?? 'out',e.target,e.target_port ?? 'in']);
  if (equalJson(source.edges.map(wire).sort(), def.edges.map(wire).sort())) def.edges = source.edges;
}
function builderFromDefinition(def) {
  const nodes = new Map(def.nodes.map(n => [n.node_id, n]));
  const edges = new Map();
  for (const e of def.edges) {
    if (!edges.has(e.source)) edges.set(e.source, new Map());
    edges.get(e.source).set(e.source_port ?? 'out', e.target);
  }
  const next = (id, port = 'out') => edges.get(id)?.get(port);
  const visited = new Set();
  const dc1 = def.settings?.expression_language === 'dc1';
  const json = v => JSON.stringify(v, null, 2);
  const refOrJson = (key, v) => v?.$ref
    ? { [key + 'Mode']: 'ref', [key + 'Ref']: v.$ref }
    : { [key + 'Mode']: 'json', [key + 'Json']: json(v) };
  const exprOrRefJson = (key, v) => {
    const ex = dc1 ? builderExprText(v) : null;
    if (ex !== null) return { [key + 'Mode']: 'expr', [key + 'Expr']: ex };
    return refOrJson(key, v);
  };

  // The closest common successor is where conditional branches rejoin.
  function mergePoint(entries, stop) {
    const paths = entries.map(start => {
      const path = new Set([start]);
      for (const id of path) {
        if (id !== stop) for (const target of edges.get(id)?.values() || []) path.add(target);
      }
      return path;
    });
    return [...paths[0]].find(id => paths.every(path => path.has(id)));
  }
  function sequence(id, stop) {
    const list = [];
    while (id !== stop) {
      if (!nodes.has(id) || visited.has(id)) throw Error('Unstructured graph');
      visited.add(id);
      const n = nodes.get(id), c = n.config || {};
      const common = { node_id: id, name: n.name };
      let after = next(id);
      switch (n.node_type) {
        case 'method': {
          const inputs = Object.entries(c.inputs || {}).map(([key, v]) => {
            const ex = dc1 ? builderExprText(v) : null;
            if (ex !== null) return builderRow(key, 'string', false, 'expr', '', '', true, ex);
            const type = Array.isArray(v) ? 'array' : v === null ? 'any' : typeof v;
            return builderRow(key, type, false, v?.$ref ? 'ref' : 'literal',
              v?.$ref ? '' : type === 'string' ? v : json(v), v?.$ref, true);
          });
          list.push(builderMethodBlock({...common, ...c, inputs, max_attempts: c.retry?.max_attempts}));
          break;
        }
        case 'response':
          list.push(builderResponseBlock({...common, ...c, body: c.body_mode === 'text' ? c.body : json(c.body)}));
          break;
        case 'loop':
          after = next(id, 'done');
          list.push(builderLoopBlock({...common, ...c, ...exprOrRefJson('collection', c.collection), body: sequence(next(id,'body'), id)}));
          break;
        case 'parallel': {
          const join = def.nodes.find(x => x.node_type === 'parallel.join' && x.config.parallel_id === id).node_id;
          after = next(join);
          const branches = c.branches.map(({branch_id}) => builderBranch({branch_id, body: sequence(next(id,branch_id), join)}));
          list.push(builderParallelBlock({...common, ...c, branches}));
          break;
        }
        case 'condition.if':
        case 'condition.case': {
          after = mergePoint([...edges.get(id).values()], stop);
          const branch = port => sequence(next(id, port), after);
          if (n.node_type === 'condition.if') {
            const ex = dc1 ? builderExprText(c.expression) : null;
            list.push(builderIfBlock({...common,
              condition: ex === null ? json(c.expression) : '{\n  "operator": "gte",\n  "left": {"$ref": "input.amount"},\n  "right": 100\n}',
              conditionMode: ex === null ? 'object' : 'expr', conditionExpr: ex ?? '',
              then: branch('true'), else: branch('false')}));
          } else {
            const cases = c.cases.map(k => builderCaseRow({...k, ...refOrJson('value', k.value), body: branch(k.case_id)}));
            list.push(builderCaseBlock({...common, ...exprOrRefJson('expression', c.expression), cases, defaultBody: branch('default')}));
          }
          break;
        }
        case 'subflow':
          list.push(builderSubflowBlock({...common, ...c, input_mapping: json(c.input_mapping), output_mapping: json(c.output_mapping),
            error: c.failure_policy === 'handle_error' ? sequence(next(id,'error'), after) : []}));
          break;
        default: throw Error('Unsupported block');
      }
      id = after;
    }
    return list;
  }
  const schema = def.input_schema || {};
  const rows = Object.entries(nodes.get('end').config?.output_mapping || {}).map(([key,v]) => ({key, ref:v.$ref}));
  const st = {
    original: def,
    meta: {task_id:def.task_id, name:def.name, version:def.version, description:def.description,
      triggers:def.trigger_types || [], timeout:def.settings?.timeout || 60,
      dc1, expression_timezone: def.settings?.expression_timezone || '',
      expression_clock: def.settings?.expression_clock || ''},
    inputs: Object.entries(schema.properties || {}).map(([k,p]) => ({...builderField(k,p.type,schema.required?.includes(k),p.description), schema:p})),
    blocks: sequence(next('start'), 'end'), end: {mode: rows.length ? 'map' : 'auto', rows}
  };
  if (!equalJson(builderBuild(st).def, def)) throw Error('Unsupported fields');
  return st;
}

async function openSavedBuilder(id, version) {
  const res = await api('GET', taskPath([id,version]));
  if (!res.ok) return showErrorModal(res, {title:'Cannot open task'});
  const draft = res.data.status === 'draft';
  const def = {...res.data.definition};
  let builder;
  try { builder = builderFromDefinition(def); }
  catch {
    if (confirm('This definition cannot be represented exactly as blocks. Open the original in the JSON editor instead?')) {
      openTaskEditor({mode:draft ? 'edit' : 'copy', taskId:id, version});
    }
    return;
  }
  if (!draft) {
    const task = await api('GET', '/tasks/' + encodeURIComponent(id));
    if (!task.ok) return showErrorModal(task, {title:'Cannot check versions'});
    builder.meta.version = nextSemver(task.data.versions.map(v => v.version), version);
  }
  openTab('builder', [uid()], {builder, base:draft ? def : null, dirty:!draft,
    label:'Build ' + id + '@' + builder.meta.version, source:id + '@' + version});
}

function chooseBuilderMethod(block) {
  const st = builderCurrent();
  showModal({
    title: block ? 'Replace method' : 'Add method',
    subtitle: 'Select a version to load its inputs. Matching keys keep their values.',
    body: '<input class="input" type="search" aria-label="Search methods" placeholder="Search ID, name, description, provider or version"><div class="method-results"></div>',
    onMount(body, close) {
      const search = $('input',body), results = $('.method-results',body);
      const methods = [...builderAvailableMethods()].sort((a,b) => a.method_id.localeCompare(b.method_id) ||
        b.version.localeCompare(a.version, undefined, {numeric:true}));
      function filter() {
        const terms = search.value.trim().toLowerCase().split(/\s+/);
        results.innerHTML = methods.map((m,i) => {
          const text = [m.method_id,m.name,m.description,m.provider_id,m.version].join(' ').toLowerCase();
          if (!terms.every(term => text.includes(term))) return '';
          const required = m.input_schema?.required || [];
          const outputs = Object.keys(m.output_schema?.properties || {});
          return `<button type="button" data-pick="${i}">
            <strong>${esc(m.method_id)} @ ${esc(m.version)}</strong> · ${esc(m.status || '')} ${m.side_effect ? '<span class="chip">Side effects</span>' : ''}
            <span>${esc(m.name)} · ${esc(m.description || m.provider_id || '')}</span>
            <span>Required: ${esc(required.join(', ') || 'none')} · Outputs: ${esc(outputs.join(', ') || 'unspecified')}</span>
          </button>`;
        }).join('') || '<p class="muted">No matching available methods. Check the search or enable the provider plugin first.</p>';
      }
      search.oninput = filter;
      search.onkeydown = e => {
        if (e.key === 'Enter' && results.children.length === 1) $('button',results)?.click();
      };
      results.onclick = e => {
        const button = e.target.closest('[data-pick]');
        if (!button) return;
        const m = methods[button.dataset.pick];
        const step = block || builderMethodBlock({node_id:builderUniqueId(builderDefaultNodeId(m.method_id),builderUsedIds(st))});
        if (!setBuilderMethod(step, m.method_id, m.version)) return;
        if (!block) st.blocks.push(step);
        close();
        markBuilderDirty();
        renderBuilderForm();
        updateBuilderPreview();
        $(`.builder-step[data-block-id="${step.id}"] .builder-nodeid`)?.focus();
      };
      filter();
      search.focus();
    }
  });
}

function setBuilderMethod(step, id, version) {
  const props = builderMethodInfo(id,version)?.input_schema?.properties || {};
  const lost = step.inputs.filter(r => !r.custom && !Object.hasOwn(props,r.key) && (r.value || r.ref));
  if (lost.length && !confirm('Changing method removes these inputs: ' + lost.map(r => r.key).join(', ') + '. Continue?')) return false;
  step.method_id = id;
  step.method_version = version;
  builderRebuildStepInputs(step);
  return true;
}

function builderContext() {
  const tab = wb.active, st = builderCurrent();
  const el = $('#builderContext');
  if (!el) return;
  const {task_id, version} = st.meta;
  const same = tab.base && tab.base.task_id === String(task_id).trim() && tab.base.version === String(version).trim();
  el.textContent = [tab.source && 'From ' + tab.source, same ? (tab.published ? 'Published' : 'Update draft') : 'Create draft',
    (task_id || '?') + '@' + (version || '?'), tab.dirty && 'Unsaved changes'].filter(Boolean).join('  ·  ');
  $('#builderSave').disabled = $('#builderPublish').disabled = !!(tab.saving || (same && tab.published));
}

function useMethodInBuilder(method) {
  if (!builderMethodAvailable(method)) {
    toast(`${method.method_id}@${method.version} is ${method.status || 'unavailable'} and cannot be added to a Task. Enable its provider plugin first.`, 'warn');
    return;
  }
  const targets = wb.tabs.filter(t => t.kind === 'builder' && t.builder && !t.published && !t.saving);
  showModal({
    title: 'Use in Task Builder',
    subtitle: method.method_id + '@' + method.version,
    body: `<div class="method-results">
      <button type="button" data-destination="new"><strong>Start a new task</strong><span>Use this method as the first step.</span></button>
      ${targets.map((t,i) => `<button type="button" data-destination="${i}">Append to ${esc(t.builder.meta.task_id)}@${esc(t.builder.meta.version)}
        <span>${esc(t.label)} · ${t.builder.blocks.length} top-level blocks${t.dirty ? ' · Unsaved changes' : ''}</span></button>`).join('')}
    </div>`,
    onMount(body,close) {
      body.onclick = e => {
        const target = e.target.closest('[data-destination]');
        if (!target) return;
        close();
        const tab = targets[target.dataset.destination];
        const st = tab?.builder || {
          meta:{task_id:'my_' + builderDefaultNodeId(method.method_id),name:method.name || method.method_id,
            version:'1.0.0',timeout:60,triggers:['api']},
          inputs:[],blocks:[],end:{mode:'auto',rows:[]}
        };
        if (!builderMethodInfo(method.method_id,method.version)) wb.methods.push(method);
        const block = builderMethodBlock({method_id:method.method_id,method_version:method.version,
          node_id:builderUniqueId(builderDefaultNodeId(method.method_id),builderUsedIds(st))});
        builderRebuildStepInputs(block);
        st.blocks.push(block);
        if (tab) {
          activateTab(tab.id);
          clearInspector();
          markBuilderDirty();
          renderBuilderForm();
          updateBuilderPreview();
        } else {
          openTab('builder',[uid()],{label:'Build ' + st.meta.task_id,builder:st,dirty:true});
        }
        $(`.builder-step[data-block-id="${block.id}"] .builder-nodeid`)?.focus();
      };
    }
  });
}
