/* DuraCron Console — native Functions reference (dc1 catalog with search and Try-it). */
'use strict';

const fnUI = { items: null, loading: false, q: '', family: '' };

function fnSignature(desc) {
  if (desc.signature) return desc.signature;
  const id = desc.function_id || 'function';
  const params = (desc.parameters || []).map(p => (p.variadic ? '...' + p.name : p.name)).join(', ');
  return id + '(' + params + ')';
}

function fnTypeText(schema) {
  if (!schema || typeof schema !== 'object' || !Object.keys(schema).length) return 'any';
  let base;
  if (Array.isArray(schema.type)) base = schema.type.map(t => String(t)).join(' | ');
  else if (typeof schema.type === 'string') base = schema.type;
  else if (Array.isArray(schema.enum)) base = 'enum';
  else base = 'any';
  if (schema.type === 'array' && schema.items) base = 'array<' + fnTypeText(schema.items) + '>';
  if (schema.format === 'date-time') base += ' (date-time)';
  if (schema.nullable) base += ' | null';
  return base;
}

function fnStarterExpression(desc) {
  const examples = Array.isArray(desc.examples) ? desc.examples : [];
  if (!examples.length) return '';
  const args = Array.isArray(examples[0].args) ? examples[0].args : [];
  return '${' + desc.function_id + '(' + args.map(a => JSON.stringify(a)).join(', ') + ')}';
}

function fnEntryHtml(desc) {
  const id = desc.function_id || '';
  const family = id.includes('.') ? id.split('.')[0] : (desc.provider_type || 'function');
  const builtin = desc.provider_type === 'builtin' || desc.provider_id === 'core';
  const tags = [`<span class="chip">${esc(family)}</span>`];
  if (!builtin) {
    tags.push(`<span class="chip">${esc(desc.provider_id || 'plugin')}${desc.provider_version ? '@' + esc(desc.provider_version) : ''}</span>`);
  }
  if (desc.status && desc.status !== 'available') tags.push(`<span class="chip">${esc(desc.status)}</span>`);
  const params = Array.isArray(desc.parameters) ? desc.parameters : [];
  const paramRows = params.map(p => {
    const variadic = !!p.variadic;
    const schema = variadic && p.schema && p.schema.items ? p.schema.items : p.schema;
    const hasDefault = Object.hasOwn(p, 'default');
    const required = !variadic && !hasDefault;
    return `<tr><td class="mono">${esc(variadic ? '...' + p.name : p.name)}</td>
      <td class="mono">${esc(fnTypeText(schema))}</td>
      <td>${required ? 'yes' : 'no'}</td>
      <td>${hasDefault && !variadic ? `default ${esc(JSON.stringify(p.default))}` : (variadic ? 'zero or more' : '—')}</td></tr>`;
  }).join('');
  const example = fnStarterExpression(desc);
  const tryHtml = builtin && example ? `
    <div class="doc-label">Try it</div>
    <div class="inline-group" style="gap:8px;align-items:center">
      <button class="btn sm" type="button" data-fn-try="${esc(example)}">${icon('play', 11)} Evaluate</button>
      <span class="muted small">built-in functions only</span>
    </div>
    <pre class="doc-code" data-fn-result hidden></pre>` : '';
  return `<details class="doc-entry" data-fn-entry data-fn-id="${esc(id)}">
    <summary><span class="mono">${esc(id)}</span> <span class="muted small mono">${esc(fnSignature(desc))}</span></summary>
    <div style="margin-top:10px">
      <div class="inline-group" style="gap:6px">${tags.join('')}</div>
      <div class="doc-label">Parameters</div>
      ${params.length ? `<div class="tbl-wrap"><table class="tbl"><thead><tr><th>Parameter</th><th>Type</th><th>Required</th><th>Notes</th></tr></thead><tbody>${paramRows}</tbody></table></div>` : '<div class="muted small">No parameters.</div>'}
      <div class="doc-label">Returns</div><p class="mono small">${esc(fnTypeText(desc.return_schema))}</p>
      ${(Array.isArray(desc.errors) && desc.errors.length) ? `<div class="doc-label">Errors</div><p class="small">${desc.errors.map(e => `<span class="chip mono">${esc(e)}</span>`).join(' ')}</p>` : ''}
      ${example ? `<div class="doc-label">Example</div><pre class="doc-code">${esc(example)}</pre>` : ''}
      ${tryHtml}
    </div>
  </details>`;
}

async function renderFunctionsView(root) {
  root.innerHTML = `<div class="page">
    <div class="page-head"><div><h1>Functions ${helpTip('dc1 value functions used inside ${…} expressions in tasks. Host operations (HTTP, database) are Methods; functions only transform values.')}</h1></div>
      <div class="head-actions"><button class="btn ghost" id="fnRef" type="button">${icon('refresh', 13)} Refresh</button></div></div>
    <div class="toolbar">
      <input class="input" id="fnSearch" type="search" placeholder="Search by function, family or parameter… ( / )" style="width:280px">
      <select class="select" id="fnFamily" style="width:auto"><option value="">All families</option></select>
      <span class="spacer"></span><span class="muted small" id="fnStatus"></span>
    </div>
    <div id="fnBody"><div class="empty">Loading functions…</div></div>
  </div>`;
  const search = $('#fnSearch', root);
  search.addEventListener('input', () => { fnUI.q = search.value.trim().toLowerCase(); renderFnList(); });
  search.addEventListener('keydown', (e) => { if (e.key === '/' && !e.ctrlKey && !e.metaKey) { /* typing a slash */ } });
  $('#fnFamily', root).addEventListener('change', (e) => { fnUI.family = e.target.value; renderFnList(); });
  $('#fnRef', root).addEventListener('click', () => { fnUI.items = null; loadFunctionsData(root); });
  root.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-fn-try]');
    if (!btn) return;
    const wrap = btn.closest('.doc-entry');
    const out = wrap.querySelector('[data-fn-result]');
    const expr = btn.getAttribute('data-fn-try');
    btn.disabled = true;
    if (out) { out.hidden = false; out.textContent = 'Evaluating…'; }
    request('POST', '/api/v1/functions/preview', { body: { expression: expr, input: {} } }).then(res => {
      if (out) {
        if (res.ok) {
          const value = res.data && Object.hasOwn(res.data, 'value') ? res.data.value : res.data;
          out.textContent = 'value  ' + JSON.stringify(value);
        } else {
          out.textContent = 'error  ' + (res.error && res.error.code ? res.error.code + ': ' : '') + (res.error && res.error.message || 'Preview failed');
        }
      }
      btn.disabled = false;
    });
  });
  await loadFunctionsData(root);
}

async function loadFunctionsData(root) {
  const body = $('#fnBody', root);
  if (!body || fnUI.loading) return;
  fnUI.loading = true;
  if (!fnUI.items) body.innerHTML = '<div class="empty">Loading functions…</div>';
  const res = await fetchAll('/api/v1/functions');
  fnUI.loading = false;
  if (!$('#fnBody', root)) return;
  if (!res.ok) { body.innerHTML = modalErrHtml(res, 'Cannot load functions from this instance'); return; }
  fnUI.items = res.items || [];
  const families = [...new Set(fnUI.items.map(f => (f.function_id || '').includes('.') ? f.function_id.split('.')[0] : (f.provider_type || 'function')))].sort();
  const sel = $('#fnFamily', root);
  if (sel) sel.innerHTML = '<option value="">All families</option>' + families.map(f => `<option value="${esc(f)}" ${f === fnUI.family ? 'selected' : ''}>${esc(f)}</option>`).join('');
  renderFnList();
}

function renderFnList() {
  const body = $('#fnBody');
  if (!body || !fnUI.items) return;
  const all = fnUI.items;
  let items = all;
  if (fnUI.family) items = items.filter(f => ((f.function_id || '').includes('.') ? f.function_id.split('.')[0] : (f.provider_type || 'function')) === fnUI.family);
  if (fnUI.q) items = items.filter(f => `${f.function_id || ''} ${f.signature || ''} ${(f.parameters || []).map(p => p.name).join(' ')}`.toLowerCase().includes(fnUI.q));
  const status = $('#fnStatus');
  if (status) status.textContent = fnUI.q || fnUI.family ? `${items.length} / ${all.length} functions` : `${all.length} functions`;
  if (!all.length) { body.innerHTML = '<div class="empty"><b>No functions registered</b></div>'; return; }
  body.innerHTML = items.length
    ? items.map(fnEntryHtml).join('')
    : `<div class="empty"><b>No matching functions</b>Try another keyword.</div>`;
}
