/* Functions reference: dc1 function catalog with search, anchored entries and Try it.
 * Descriptors come from GET /api/v1/functions; notes and examples from function-docs.js. */
'use strict';

function functionDocSignature(desc) {
  if (desc.signature) return desc.signature;
  const id = desc.function_id || 'function';
  const params = (desc.parameters || []).map(p => (p.variadic ? '...' + p.name : p.name)).join(', ');
  return id + '(' + params + ')';
}

function functionTypeText(schema) {
  if (!schema || typeof schema !== 'object' || !Object.keys(schema).length) return 'any';
  let base;
  if (Array.isArray(schema.type)) base = schema.type.map(t => t === 'null' ? 'null' : String(t)).join(' | ');
  else if (typeof schema.type === 'string') base = schema.type;
  else if (Array.isArray(schema.enum)) base = 'enum';
  else base = 'any';
  if (schema.type === 'array' && schema.items) base = 'array<' + functionTypeText(schema.items) + '>';
  if (schema.format === 'date-time') base += ' (date-time)';
  else if (schema.format === 'decimal') base += ' (decimal)';
  if (schema.nullable) base += ' | null';
  return base;
}

function functionParamTableHtml(desc, note) {
  const params = Array.isArray(desc.parameters) ? desc.parameters : [];
  if (!params.length) return '<p class="muted small">No parameters.</p>';
  const rows = params.map(p => {
    const variadic = !!p.variadic;
    const schema = variadic && p.schema && p.schema.items ? p.schema.items : p.schema;
    const hasDefault = Object.hasOwn(p, 'default');
    const required = !variadic && !hasDefault;
    const descText = (note && note.params && note.params[p.name])
      || (variadic ? 'Zero or more values.' : (hasDefault ? 'Optional.' : ''));
    const def = hasDefault && !variadic ? `<span class="fn-default">default ${esc(JSON.stringify(p.default))}</span>` : '';
    const body = [descText ? esc(descText) : '', def].filter(Boolean).join(' ');
    return `<tr>
      <td class="mono strong">${esc(variadic ? '...' + p.name : p.name)}</td>
      <td class="mono">${esc(functionTypeText(schema))}</td>
      <td>${required ? 'yes' : 'no'}</td>
      <td>${body || '—'}</td>
    </tr>`;
  }).join('');
  return `<div class="table-wrap doc-fields"><table class="table">
    <thead><tr><th>Parameter</th><th>Type</th><th>Required</th><th>Description</th></tr></thead>
    <tbody>${rows}</tbody></table></div>`;
}

function functionStarterExpression(desc) {
  const examples = Array.isArray(desc.examples) ? desc.examples : [];
  if (!examples.length) return '';
  const args = Array.isArray(examples[0].args) ? examples[0].args : [];
  return '${' + desc.function_id + '(' + args.map(a => JSON.stringify(a)).join(', ') + ')}';
}

function functionEntryHtml(desc) {
  const id = desc.function_id || '';
  const note = functionDocNote(id) || {};
  const family = id.includes('.') ? id.split('.')[0] : (desc.provider_type || 'function');
  const anchor = functionDocAnchor(id);
  const builtin = desc.provider_type === 'builtin' || desc.provider_id === 'core';
  const tags = [`<span class="chip">${esc(family)}</span>`];
  if (!builtin) {
    tags.push(`<span class="chip">${esc(desc.provider_id || 'plugin')}${desc.provider_version ? '@' + esc(desc.provider_version) : ''}</span>`);
    if (desc.version) tags.push(`<span class="chip">v${esc(desc.version)}</span>`);
  }
  if (desc.status && desc.status !== 'available') tags.push(`<span class="chip warn">${esc(desc.status)}</span>`);

  const summary = note.summary || (builtin
    ? `Built-in dc1 function ${id}.`
    : `Plugin function from ${desc.provider_id || 'the instance'}.`);
  const callSample = note.example ? '${' + note.example + '}' : functionStarterExpression(desc);
  const usageLines = [];
  if (callSample) usageLines.push(`<p>Use inside a dc1 expression: <code>${esc(callSample)}</code></p>`);
  if (note.receiver) usageLines.push(`<p>Receiver form: <code>${esc(note.receiver)}</code> — works when the value on the left has the matching type.</p>`);
  const usage = usageLines.length ? `<div class="doc-block doc-usage">${usageLines.join('')}</div>` : '';

  const descExamples = (Array.isArray(desc.examples) ? desc.examples : []).map(ex => {
    const args = Array.isArray(ex.args) ? ex.args : [];
    const expr = '${' + id + '(' + args.map(a => JSON.stringify(a)).join(', ') + ')}';
    return `<div class="doc-example">
        <div class="doc-example-title">Descriptor example</div>
        <pre class="doc-code">${esc(expr + '\n→ ' + JSON.stringify(ex.result))}</pre>
        <div class="doc-example-note">Built-in descriptor fixture; date-time examples assume Unix epoch 0 in UTC.</div>
      </div>`;
  });
  const handExamples = note.example ? [`<div class="doc-example">
        <div class="doc-example-title">Example</div>
        <pre class="doc-code">${esc('${' + note.example + '}')}</pre>
        ${note.exampleNote ? `<div class="doc-example-note">${esc(note.exampleNote)}</div>` : ''}
      </div>`] : [];
  const examples = [...handExamples, ...descExamples].join('');
  const errors = (Array.isArray(desc.errors) ? desc.errors : []).map(e => `<code>${esc(e)}</code>`).join(' · ');
  const tips = (note.tips || []).length
    ? `<div class="doc-tips"><div class="doc-label">Notes</div><ul>${note.tips.map(t => `<li>${esc(t)}</li>`).join('')}</ul></div>`
    : '';
  const tryExpr = builtin ? functionStarterExpression(desc) : '';
  const tryHtml = tryExpr
    ? `<div class="doc-block fn-try">
        <div class="doc-label">Try it</div>
        <div class="row wrap gap-8">
          <button class="btn sm" type="button" data-fn-try="${esc(id)}" data-fn-expr="${esc(tryExpr)}">${icon('play', 12)} Evaluate descriptor example</button>
          <span class="small muted">Built-in functions only. No run context.</span>
          <label>Time zone<input class="input sm" data-zone value="UTC"></label>
          <label>Fixed time<input class="input sm" data-clock value="1970-01-01T00:00:00+00:00"></label>
          <span class="small muted">Evaluate again after editing the time.</span>
        </div>
        <pre class="doc-code fn-try-result" data-fn-result hidden></pre>
      </div>`
    : `<div class="doc-block fn-try"><div class="doc-label">Try it</div><p class="small muted">Preview evaluates built-in functions only. Test plugin functions in a Task or through Node Test.</p></div>`;

  return `<article class="doc-entry fn-entry" id="${esc(anchor)}" data-fn-entry data-fn-id="${esc(id)}" data-fn-family="${esc(family)}">
    <div class="doc-entry-head">
      <div>
        <h3 class="doc-entry-title"><span class="mono">${esc(id)}</span></h3>
        <div class="doc-entry-sub mono fn-signature">${esc(functionDocSignature(desc))}</div>
      </div>
      <div class="row wrap gap-6">${tags.join('')}</div>
    </div>
    <p class="doc-summary">${esc(summary)}</p>
    ${usage}
    <div class="doc-block"><div class="doc-label">Parameters</div>${functionParamTableHtml(desc, note)}</div>
    <div class="doc-block doc-outputs"><div class="doc-label">Returns</div><p><code>${esc(functionTypeText(desc.return_schema))}</code></p></div>
    ${errors ? `<div class="doc-block"><div class="doc-label">Errors</div><p class="fn-errors">${errors}</p></div>` : ''}
    ${examples ? `<div class="doc-block doc-examples"><div class="doc-label">Examples</div>${examples}</div>` : ''}
    ${tryHtml}
    ${tips}
  </article>`;
}

function functionsConceptHtml() {
  return `<section class="docs-section" id="doc-functions">
    <h2 class="docs-h2">What is a Function?</h2>
    <p class="docs-section-sub">Functions are pure, deterministic value helpers called inside dc1 expressions (<code>\${...}</code>) in a Task. Host operations (HTTP, database, files) are Methods; functions only transform values.</p>
    <div class="docs-concept-grid">
      <div class="doc-entry doc-concept">
        <div class="doc-label">Enable dc1 in a Task</div>
        <p>Set <code>settings.expression_language = "dc1"</code>. In the Task Builder open <strong>Task info</strong> and tick <strong>Enable dc1 expressions and functions</strong>; choosing an expression value mode does this automatically.</p>
        <p>Optional settings: <code>expression_timezone</code> (default UTC) controls the date family and local wall-time arithmetic; <code>expression_clock</code> is <code>run_start</code> (default), <code>node_start</code>, or <code>scheduled</code> for schedule-only Tasks.</p>
      </div>
      <div class="doc-entry doc-concept">
        <div class="doc-label">Writing expressions</div>
        <p>Put <code>\${ ... }</code> in any Task config string. A whole-string expression keeps its native type (number, array, object); mixed text is joined into a string. Expressions also work inside JSON arrays and objects and next to <code>$ref</code> objects.</p>
        <p>Examples: <code>\${string.trim(input.name)}</code>, <code>\${now().add(-1,'day').format('YYYY-MM-DD')}</code>, <code>\${array.sum(array.pluck(input.lines, 'amount'))}</code>.</p>
      </div>
      <div class="doc-entry doc-concept">
        <div class="doc-label">Syntax and limits</div>
        <p>Values: literals, arrays <code>[...]</code>, objects <code>{"k": v}</code>, member <code>a.b</code>, optional <code>a?.b</code>, index <code>a[0]</code>, <code>nullish ??</code>, ternary <code>a ? b : c</code>, comparisons <code>=== !==</code>, logical <code>&amp;&amp; ||</code>, arithmetic <code>+ - * / %</code>. Roots: <code>input</code>, <code>nodes</code>, <code>loop</code>, <code>parallel</code>, <code>subflow</code>, <code>run</code>.</p>
        <p>Limits: nesting depth 32, evaluation budget and 1 MiB result cap (<code>EXPRESSION_LIMIT_EXCEEDED</code>), regex calls expire after 50 ms. <code>now()</code> is shorthand for <code>date.now()</code>.</p>
      </div>
      <div class="doc-entry doc-concept">
        <div class="doc-label">Built-in vs plugin functions</div>
        <p><strong>Built-in</strong> functions ship with the engine (86 in the <code>core</code> provider) and support preview. <strong>Plugin</strong> functions are declared by plugins (<code>manifest_version 2</code>) with qualified ids such as <code>vendor.name</code>, pin via <code>settings.function_versions</code>, and fail with <code>FUNCTION_DISABLED</code> while their plugin is disabled.</p>
        <p>Search below by function id, family, parameter or keyword. Press <kbd>/</kbd> to focus the search box; every entry has a stable <code>#doc-fn-...</code> link.</p>
      </div>
    </div>
  </section>`;
}

function functionsTocHtml() {
  const groups = FUNCTION_DOC_GROUPS.map(group => {
    const fam = functionDocFamily(group.family);
    const links = group.entries.map(e =>
      `<a href="#${esc(functionDocAnchor(e.id))}" data-doc-link="${esc(functionDocAnchor(e.id))}"><span class="mono">${esc(e.id)}</span></a>`).join('');
    return `<div class="doc-toc-group">${esc(fam ? fam.title : group.family)}</div>
      <a class="fn-fam-link" href="#doc-fn-family-${esc(group.family)}" data-doc-link="doc-fn-family-${esc(group.family)}">All ${esc(fam ? fam.title : group.family)} functions</a>
      ${links}`;
  }).join('');
  return `<aside class="docs-toc card">
    <div class="card-head"><div class="card-title">On this page</div></div>
    <div class="card-body docs-toc-body">
      <a href="#doc-functions" data-doc-link="doc-functions" class="doc-toc-top">Overview</a>
      ${groups}
      <div class="doc-toc-group" id="functionsTocPluginGroup" hidden>Plugin functions</div>
      <div id="functionsTocPlugin"></div>
    </div>
  </aside>`;
}

function functionsSkeletonHtml() {
  const sections = FUNCTION_DOC_GROUPS.map(group => {
    const fam = functionDocFamily(group.family);
    return `<section class="docs-section" id="doc-fn-family-${esc(group.family)}" data-fn-section>
      <h2 class="docs-h2">${esc(fam ? fam.title : group.family)} functions <span class="counter">${group.entries.length}</span></h2>
      <p class="docs-section-sub">${esc(fam ? fam.blurb : '')}</p>
      <div class="fn-entries" data-fn-family-list="${esc(group.family)}"><div class="table-empty">Loading functions…</div></div>
    </section>`;
  }).join('');
  return `${functionsConceptHtml()}
    ${sections}
    <section class="docs-section" id="doc-fn-plugin" data-fn-section>
      <h2 class="docs-h2">Plugin functions</h2>
      <p class="docs-section-sub">Functions declared by installed plugins and discovered from this instance. Availability follows the provider plugin status.</p>
      <div id="functionsPluginEntries"><div class="table-empty">Loading functions…</div></div>
    </section>`;
}

function filterFunctionsPage(root) {
  const search = $('#functionsSearch', root);
  const q = search ? search.value.trim().toLowerCase() : '';
  $$('[data-fn-entry]', root).forEach(el => {
    el.hidden = !!q && !el.textContent.toLowerCase().includes(q) && !(el.dataset.fnId || '').toLowerCase().includes(q);
  });
  $$('[data-fn-section]', root).forEach(sec => {
    const entries = $$('[data-fn-entry]', sec);
    if (entries.length) sec.hidden = entries.every(el => el.hidden);
  });
  const status = $('#functionsSearchStatus', root);
  if (status) {
    const shown = $$('[data-fn-entry]', root).filter(el => !el.hidden).length;
    status.textContent = q ? `${shown} matching function${shown === 1 ? '' : 's'}` : '';
  }
}

function bindFunctionsPage(root) {
  root.addEventListener('click', (e) => {
    const link = e.target.closest('[data-doc-link]');
    if (link) {
      e.preventDefault();
      scrollToDocAnchor(link.dataset.docLink);
      return;
    }
    const tryBtn = e.target.closest('[data-fn-try]');
    if (tryBtn) {
      runFunctionTry(tryBtn);
      return;
    }
    const retry = e.target.closest('#functionsRetry');
    if (retry) loadFunctionsPage(root);
  });
  const search = $('#functionsSearch', root);
  if (search) {
    search.addEventListener('input', () => filterFunctionsPage(root));
    if (state.functionsQuery) {
      search.value = state.functionsQuery;
      filterFunctionsPage(root);
    }
  }
  const back = $('#functionsBackBuilder', root);
  if (back) back.onclick = () => setView('builder');
  if (!window.__duracronFnKeys) {
    window.__duracronFnKeys = true;
    document.addEventListener('keydown', (e) => {
      if (state.view !== 'functions') return;
      if (e.key !== '/' || e.ctrlKey || e.metaKey || e.altKey) return;
      const tag = (e.target && e.target.tagName) || '';
      if (/^(INPUT|TEXTAREA|SELECT)$/.test(tag)) return;
      const box = $('#functionsSearch');
      if (box) { e.preventDefault(); box.focus(); }
    });
  }
}

async function runFunctionTry(btn) {
  const wrap = btn.closest('.fn-try');
  const out = wrap ? wrap.querySelector('[data-fn-result]') : null;
  const expr = btn.dataset.fnExpr || '';
  if (!expr) return;
  btn.disabled = true;
  if (out) { out.hidden = false; out.textContent = 'Evaluating…'; }
  try {
    const res = await api('POST', '/api/v1/functions/preview', {
      body: { expression: expr, input: {}, instant: wrap.querySelector('[data-clock]').value.trim(), timezone: wrap.querySelector('[data-zone]').value.trim() },
      log: false
    });
    if (!out) return;
    if (res.ok) {
      const value = res.data && Object.hasOwn(res.data, 'value') ? res.data.value : res.data;
      out.textContent = 'value  ' + JSON.stringify(value);
    } else {
      const err = res.error || {};
      out.textContent = 'error  ' + (err.code ? err.code + ': ' : '') + (err.message || 'Preview failed');
    }
  } catch (e) {
    if (!(e instanceof ExpiredRequest) && out) out.textContent = 'Preview request failed.';
  } finally {
    btn.disabled = false;
  }
}

async function loadFunctionsPage(root) {
  const result = await fetchAllPages('/api/v1/functions', 100);
  if (state.view !== 'functions') return;
  if (!result.res?.ok) {
    const msg = `<div class="table-empty">Cannot load functions from this instance.${result.res?.error?.message ? ' ' + esc(result.res.error.message) : ''} <button class="btn sm" type="button" id="functionsRetry">Retry</button></div>`;
    $$('[data-fn-family-list]', root).forEach(el => { el.innerHTML = msg; });
    const pluginBox = $('#functionsPluginEntries', root);
    if (pluginBox) pluginBox.innerHTML = msg;
    return;
  }
  if (result.partial) toast('Function list incomplete. Search may miss some plugin functions.', 'warn');
  wb.functions = result.items || [];
  wb.functionsLoaded = true;
  const byId = new Map();
  for (const item of wb.functions) {
    if (item && item.function_id && !byId.has(item.function_id)) byId.set(item.function_id, item);
  }
  for (const group of FUNCTION_DOC_GROUPS) {
    const box = root.querySelector(`[data-fn-family-list="${group.family}"]`);
    if (!box) continue;
    box.innerHTML = group.entries.map(entry => {
      const desc = byId.get(entry.id) || {
        function_id: entry.id, provider_id: 'core', provider_type: 'builtin', status: 'available',
        version: '1.0.0', signature: entry.id, parameters: [], return_schema: {}, errors: [], examples: []
      };
      return functionEntryHtml(desc);
    }).join('');
  }
  const plugin = [];
  const seen = new Set();
  for (const item of wb.functions) {
    if (!item || !item.function_id || functionDocIsBuiltin(item.function_id) || seen.has(item.function_id)) continue;
    seen.add(item.function_id);
    plugin.push(item);
  }
  const pluginBox = $('#functionsPluginEntries', root);
  if (pluginBox) {
    pluginBox.innerHTML = plugin.length
      ? plugin.map(item => functionEntryHtml(item)).join('')
      : '<p class="muted small">No plugin functions are registered on this instance.</p>';
  }
  const toc = $('#functionsTocPlugin', root);
  const groupLabel = $('#functionsTocPluginGroup', root);
  if (toc) {
    toc.innerHTML = plugin.map(item =>
      `<a href="#${esc(functionDocAnchor(item.function_id))}" data-doc-link="${esc(functionDocAnchor(item.function_id))}"><span class="mono">${esc(item.function_id)}</span></a>`).join('');
  }
  if (groupLabel) groupLabel.hidden = !plugin.length;
  filterFunctionsPage(root);
}

function viewFunctions(root) {
  if (!state.connected) {
    renderNotConnected(root, 'Functions', 'Reference for dc1 functions: built-in helpers, plugin functions, examples and preview.');
    return;
  }
  const anchor = state.functionsAnchor || (typeof location !== 'undefined' && /^#doc-fn-/.test(location.hash) ? location.hash.slice(1) : '');
  root.innerHTML = `
    <div class="page-head">
      <div>
        <h1 class="page-title">Functions</h1>
        <p class="page-sub">dc1 value functions for Task expressions: signatures, parameters, outputs, errors and examples. Use them in Task Builder input values, If conditions, Case subjects and Loop collections.</p>
      </div>
      <div class="page-actions">
        <input class="input doc-search" id="functionsSearch" type="search" placeholder="Search functions…  ( / )" aria-label="Search functions">
        <button class="btn" id="functionsBackBuilder" type="button">Open Task Builder</button>
      </div>
    </div>
    <div class="docs-layout">
      ${functionsTocHtml()}
      <div class="docs-content" id="functionsContent">
        <div class="docs-search-status small muted" id="functionsSearchStatus"></div>
        ${functionsSkeletonHtml()}
      </div>
    </div>`;
  bindFunctionsPage(root);
  const tab = wb.active;
  if (tab && tab.kind === 'functions') {
    tab.refresh = () => loadFunctionsPage($('#view'));
    state.currentRefresh = tab.refresh;
  }
  if (anchor) setTimeout(() => scrollToDocAnchor(anchor), 0);
  loadFunctionsPage(root);
}

function openFunctionsPage(anchor, query) {
  state.functionsAnchor = anchor || 'doc-functions';
  if (query !== undefined) state.functionsQuery = query || '';
  if (state.view === 'functions' && $('#functionsContent')) {
    const box = $('#functionsSearch');
    if (query !== undefined && box) {
      box.value = state.functionsQuery || '';
      filterFunctionsPage($('#view'));
    }
    scrollToDocAnchor(state.functionsAnchor);
    return;
  }
  setView('functions');
  setTimeout(() => scrollToDocAnchor(state.functionsAnchor), 0);
}
