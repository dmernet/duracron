/* DuraCron Console — Tasks list, run dialog, JSON editor */
'use strict';

const tasksUI = { tasks: [], routes: [], schedules: [], q: '', expanded: new Set(), loading: false };
const editorUI = { taskId: null, version: null, status: null, original: null, isNew: true, saving: false };

/* ---------------------------- version selection --------------------------- */
function latestPublishedVersion(versions) {
  const pub = (versions || []).filter(v => v.status === 'published');
  if (!pub.length) return null;
  pub.sort((a, b) => (Date.parse(b.published_at || 0) - Date.parse(a.published_at || 0)) || cmpVer(b.version, a.version));
  return pub[0];
}

/* Current = a newer unpublished draft if one exists, otherwise the latest published. */
function taskCurrentVersion(versions) {
  const list = versions || [];
  const pub = latestPublishedVersion(list);
  const drafts = list.filter(v => v.status === 'draft')
    .sort((a, b) => Date.parse(b.updated_at || 0) - Date.parse(a.updated_at || 0));
  if (drafts.length && (!pub || Date.parse(drafts[0].updated_at || 0) > Date.parse(pub.published_at || pub.updated_at || 0))) return drafts[0];
  if (pub) return pub;
  if (drafts.length) return drafts[0];
  return list.slice().sort((a, b) => cmpVer(b.version, a.version))[0] || null;
}

function versionWhen(v) {
  if (!v) return '';
  const iso = v.status === 'published' ? v.published_at : (v.status === 'deprecated' ? (v.deprecated_at || v.updated_at) : v.updated_at);
  return fmtShort(iso);
}

/* --------------------------------- tasks UI ------------------------------- */
function renderTasksView(root) {
  root.innerHTML = `<div class="page">
    <div class="page-head">
      <div><h1>Tasks ${helpTip('The newest published version or a more recent draft is shown. Expand the version to view history.')}</h1></div>
      <div class="head-actions">
        <a class="btn ghost" href="/console/task-versions" title="Export, deprecate or delete versions and test nodes">${icon('list', 14)} Version tools</a>
        <button class="btn ghost" id="tasksRefresh" type="button">${icon('refresh', 14)} Refresh</button>
        <a class="btn primary" href="/console/tasks/new">${icon('plus',14)} New task</a>
      </div>
    </div>
    <div class="toolbar">
      <input class="input" id="taskQ" type="search" aria-label="Filter tasks by name, ID, or description" placeholder="Filter by name, ID, or description" autocomplete="off" spellcheck="false" value="${esc(tasksUI.q)}" style="width:280px">
      <span class="spacer"></span>
      <span class="muted small" id="taskCount"></span>
    </div>
    <div id="taskList"><div class="empty">Loading…</div></div>
  </div>`;

  $('#tasksRefresh', root).addEventListener('click', () => loadTasksData(false));
  $('#taskQ', root).addEventListener('input', (e) => { tasksUI.q = e.target.value; renderTasks(); });
  $('#taskList', root).addEventListener('click', (e) => {
    const compare = e.target.closest('[data-impact]');
    if (compare) return showImpact(compare.dataset.impact, compare.dataset.ver, compare.dataset.against);
    const vt = e.target.closest('[data-vtoggle]');
    if (vt) {
      const card = vt.closest('.task');
      const id = card.getAttribute('data-task');
      card.classList.toggle('open');
      if (tasksUI.expanded.has(id)) tasksUI.expanded.delete(id); else tasksUI.expanded.add(id);
      return;
    }
    const run = e.target.closest('[data-run-task]');
    if (run) { if (!run.disabled) openRunDialog(run.dataset.runTask, run.dataset.ver); return; }
  });
  state.refresh = null;
  loadTasksData(false);
}

async function loadTasksData(silent) {
  if (tasksUI.loading) return;
  tasksUI.loading = true;
  if (!silent && !tasksUI.tasks.length) { const el = $('#taskList'); if (el) el.innerHTML = '<div class="empty">Loading…</div>'; }
  try {
    const [tasksRes, routesRes, schedRes] = await Promise.all([fetchAll('/tasks'), fetchAll('/routes'), fetchAll('/schedules')]);
    if (!$('#taskList')) return;
    if (!tasksRes.ok) {
      const err = errText(tasksRes.error ? { error: tasksRes.error } : tasksRes);
      $('#taskList').innerHTML = `<div class="empty"><b>Could not load tasks · ${esc(err.code)}</b>${esc(err.message)}</div>`;
      return;
    }
    tasksUI.tasks = tasksRes.items.slice().sort((a, b) => Date.parse(b.updated_at || 0) - Date.parse(a.updated_at || 0));
    tasksUI.routes = routesRes.ok ? routesRes.items : [];
    tasksUI.schedules = schedRes.ok ? schedRes.items : [];
    renderTasks();
  } finally {
    tasksUI.loading = false;
  }
}

function renderTasks() {
  const list = $('#taskList');
  if (!list) return;
  const q = (tasksUI.q || '').trim().toLowerCase();
  const all = tasksUI.tasks;
  const items = q ? all.filter(t => `${t.task_id || ''} ${t.name || ''} ${t.description || ''}`.toLowerCase().includes(q)) : all;
  const count = $('#taskCount');
  if (count) count.textContent = q ? `${items.length} / ${all.length} tasks` : `${all.length} tasks`;
  if (!all.length) {
    list.innerHTML = `<div class="empty"><b>No tasks yet</b>Select New task to build your first workflow.</div>`;
    return;
  }
  if (!items.length) {
    list.innerHTML = `<div class="empty"><b>No matching tasks</b>Try another keyword.</div>`;
    return;
  }
  list.innerHTML = items.map(taskCardHtml).join('');
}

function taskCardHtml(t) {
  const versions = t.versions || [];
  const cur = taskCurrentVersion(versions);
  if (!cur) return '';
  const others = versions.filter(v => v.version !== cur.version).sort((a, b) =>
    (Date.parse(b.updated_at || b.published_at || 0) - Date.parse(a.updated_at || a.published_at || 0)) || cmpVer(b.version, a.version));

  const routes = tasksUI.routes.filter(r => r.task_id === t.task_id);
  const schedules = tasksUI.schedules.filter(s => s.task_id === t.task_id);
  const totalBind = routes.length + schedules.length;
  const behindR = routes.filter(r => r.task_version !== cur.version);
  const behindS = schedules.filter(s => s.task_version !== cur.version);

  let bindHtml = '';
  if (!totalBind) {
    bindHtml = '<span class="vmeta">No routes or schedules</span>';
  } else if (!behindR.length && !behindS.length) {
    const parts = [];
    if (routes.length) parts.push(`${routes.length} routes`);
    if (schedules.length) parts.push(`${schedules.length} schedules`);
    bindHtml = `<span class="vmeta">${parts.join(' · ')} on this version</span>`;
  } else {
    const seg = [];
    if (behindR.length) seg.push(`${behindR.length} routes`);
    if (behindS.length) seg.push(`${behindS.length} schedules`);
    const detail = [...behindR.map(r => `Route ${r.name || r.route_id} → v${r.task_version}`), ...behindS.map(s => `Schedule ${s.name || s.schedule_id} → v${s.task_version}`)].join('; ');
    bindHtml = `<span class="vmeta warn">${seg.join(', ')} on other versions ${helpTip('Bindings stay pinned until you change them: ' + detail, true)}</span>`;
  }

  const live = latestPublishedVersion(versions);
  const canRun = !!live;
  const runTitle = canRun ? `Run published version v${live.version}` : 'Publish a version before starting a run.';
  const desc = t.description ? `<div class="task-desc">${esc(t.description)}</div>` : '';
  const hist = others.length
    ? others.map(v => `<div class="vrow">
        <span class="vver">v${esc(v.version)}</span>
        ${versionStatus(v.status)}
        <span class="vtime">${esc(versionWhen(v))}</span>
        <span class="spacer"></span>
        ${v.status === 'published' ? `<button class="linkbtn" data-run-task="${esc(t.task_id)}" data-ver="${esc(v.version)}">Run</button>` : ''}
        ${state.devTools ? `<button class="linkbtn" data-impact="${esc(t.task_id)}" data-ver="${esc(cur.version)}" data-against="${esc(v.version)}">Compare with current</button>` : ''}
        <a class="linkbtn" href="/console/tasks/edit/${encodeURIComponent(t.task_id)}/${encodeURIComponent(v.version)}" title="Edit this version in the JSON editor">Edit</a>
      </div>`).join('')
    : '<div class="vempty">No other versions.</div>';

  return `<div class="task${tasksUI.expanded.has(t.task_id) ? ' open' : ''}" data-task="${esc(t.task_id)}">
    <div class="task-top">
      <div style="min-width:0">
        <div class="task-name-row"><span class="task-name">${esc(t.name || t.task_id)}</span><span class="task-id">${esc(t.task_id)}</span></div>
        ${desc}
      </div>
      <div class="task-actions">
        <button class="btn primary sm" type="button" data-run-task="${esc(t.task_id)}" data-ver="${esc(live?.version || '')}"${canRun ? '' : ' disabled'} title="${esc(runTitle)}">${icon('play', 11)} Run${live ? ' v' + esc(live.version) : ''}</button>
        <a class="btn sm" href="/console/tasks/edit/${encodeURIComponent(t.task_id)}/${encodeURIComponent(cur.version)}" title="Edit this version in the JSON editor">${icon('edit', 13)} Edit</a>
      </div>
    </div>
    <div class="vbar">
      <button class="vbtn" type="button" data-vtoggle title="Show version history" aria-label="Show version history">v${esc(cur.version)} ${icon('chevDown', 12)}</button>
      ${versionStatus(cur.status)}
      ${bindHtml}
      ${state.devTools ? `<button class="linkbtn" data-impact="${esc(t.task_id)}" data-ver="${esc(cur.version)}">Version impact</button>` : ''}
      <span class="spacer"></span>
      <span class="vmeta">${esc(versionWhen(cur))}</span>
    </div>
    <div class="vhistory">${hist}</div>
  </div>`;
}

/* --------------------------------- run dialog ------------------------------ */
async function openRunDialog(taskId, version) {
  const task = tasksUI.tasks.find(t => t.task_id === taskId);
  if (!task) return;
  const cur = version ? task.versions.find(v => v.version === version) : taskCurrentVersion(task.versions || []);
  if (!cur) return;
  if (cur.status !== 'published') { toast('Publish a draft before starting a run.', 'bad'); return; }
  const det = await request('GET', `/tasks/${encodeURIComponent(taskId)}/versions/${encodeURIComponent(cur.version)}`);
  if (!det.ok) { toast(errText(det).message, 'bad'); return; }
  const def = (det.data && det.data.definition) || {};
  const sample = sampleFromSchema(def.input_schema || {});
  openModal({
    title: 'Run task',
    wide: true,
    body: `<div class="run-meta-line"><span class="mono">${esc(taskId)}</span><span class="chip">v${esc(cur.version)}</span><span>${esc(task.name || '')}</span></div>
      <div class="field"><label>Input JSON</label>
        <textarea class="textarea" id="runInput" rows="8" spellcheck="false">${esc(JSON.stringify(sample, null, 2))}</textarea>
        <div class="field-hint">Editable example generated from input_schema .</div>
      </div>
      <div id="runErr"></div>`,
    footer: '<button class="btn" data-cancel type="button">Cancel</button><button class="btn primary" data-go type="button">Run</button>',
    onMount(root, close) {
      root.querySelector('[data-cancel]').addEventListener('click', close);
      const go = root.querySelector('[data-go]');
      go.addEventListener('click', async () => {
        const parsed = parseJson(root.querySelector('#runInput').value);
        const errEl = root.querySelector('#runErr');
        if (!parsed.ok) { errEl.innerHTML = `<div class="errors">${errorBox({ error: { code: 'INVALID_JSON', message: parsed.error } }, 'Invalid JSON')}</div>`; return; }
        if (!parsed.value || typeof parsed.value !== 'object' || Array.isArray(parsed.value)) { errEl.innerHTML = `<div class="errors">${errorBox({ error: { code: 'INVALID_INPUT', message: 'Input must be a JSON object' } }, 'Invalid input')}</div>`; return; }
        go.disabled = true;
        const res = await request('POST', `/tasks/${encodeURIComponent(taskId)}/versions/${encodeURIComponent(cur.version)}/run`, { body: { input: parsed.value } });
        go.disabled = false;
        if (!res.ok) { errEl.innerHTML = `<div class="errors">${errorBox(res, 'Run failed')}</div>`; return; }
        const data = res.data || {};
        const run = data.run || {};
        close();
        toast(data.duplicate ? 'Existing run returned' : 'Run started');
        if (run.run_id) openRunDrawer(run.run_id);
      });
    }
  });
}

/* ---------------------------------- editor -------------------------------- */
function newTaskTemplate() {
  return {
    task_id: 'my_task',
    name: 'My task',
    version: '1.0.0',
    description: '',
    input_schema: { type: 'object', properties: { message: { type: 'string' } } },
    output_schema: {},
    entry_node_id: 'start',
    trigger_types: ['api'],
    settings: { timeout: 60 },
    metadata: {},
    nodes: [
      { node_id: 'start', node_type: 'start', config: {} },
      { node_id: 'log', node_type: 'method', name: 'Write log', config: { method_id: 'core.log', method_version: '1.0.0', inputs: { message: { $ref: 'input.message' }, data: { $ref: 'input' } } } },
      { node_id: 'end', node_type: 'end', config: { output_mapping: { logged: { $ref: 'nodes.log.output' } } } }
    ],
    edges: [{ source: 'start', target: 'log' }, { source: 'log', target: 'end' }]
  };
}

function editorChrome() {
  const badge = $('#edBadge');
  const hint = $('#edHint');
  const title = $('#edTitle');
  const foot = $('#edFootMeta');
  if (!title) return;
  if (editorUI.isNew) {
    title.textContent = 'New task';
  } else {
    title.textContent = editorUI.taskId;
  }
  badge.innerHTML = editorUI.status ? `${versionStatus(editorUI.status)} <span class="muted small" style="margin-left:6px">v${esc(editorUI.version)}</span>` : '';
  hint.textContent = editorUI.isNew ? 'Unsaved' : (editorUI.status === 'draft' ? 'Editable draft' : 'Edits will create a new version');
  if (foot) foot.textContent = editorUI.isNew ? 'New' : `v${editorUI.version}`;
}

function editorFootState() {
  const ta = $('#edText');
  const stat = $('#edStat');
  const dot = $('#edDot');
  if (!ta || !stat || !dot) return;
  const parsed = parseJson(ta.value);
  if (parsed.ok) {
    const def = parsed.value && typeof parsed.value === 'object' ? parsed.value : {};
    const n = Array.isArray(def.nodes) ? def.nodes.length : 0;
    stat.textContent = `JSON valid · ${n} nodes`;
    dot.className = 'dot-ok';
  } else {
    stat.textContent = `JSON invalid: ${parsed.error}`;
    dot.className = 'dot-bad';
  }
}


function sameDefinition(a,b) {
  // Server JSON is serialized with sorted keys. Preserve array order.
  const stable = (_,v)=>v && typeof v==='object' && !Array.isArray(v)
    ? Object.fromEntries(Object.keys(v).sort().map(k=>[k,v[k]])) : v;
  return JSON.stringify(a,stable)===JSON.stringify(b,stable);
}
function editorIsDirty() {
  const ta = $('#edText');
  if (!ta || editorUI.original === null) return false;
  const parsed = parseJson(ta.value);
  return !parsed.ok || !sameDefinition(parsed.value,editorUI.original);
}

async function renderEditorView(root, taskId, version) {
  state.refresh = null;
  editorUI.taskId = taskId || null;
  editorUI.version = version || null;
  editorUI.status = null;
  editorUI.original = null;
  editorUI.isNew = !taskId;

  let def;
  if (editorUI.isNew) {
    def = newTaskTemplate();
    editorUI.version = def.version;
  } else {
    root.innerHTML = `<div class="editor-view"><div class="muted" style="padding:40px 0">Loading…</div></div>`;
    const loading = root.firstElementChild;
    const res = await request('GET', `/tasks/${encodeURIComponent(taskId)}/versions/${encodeURIComponent(version)}`);
    if (!loading.isConnected) return;
    if (!res.ok) {
      const err = errText(res);
      root.innerHTML = `<div class="editor-view"><div class="errors">${errorBox(res, 'Could not load task version')}</div>
        <div style="margin-top:14px"><a class="btn" href="/console/tasks">${icon('back', 14)} Back to tasks</a></div></div>`;
      return;
    }
    const data = res.data || {};
    def = data.definition || {};
    editorUI.status = data.status || 'draft';
  }
  editorUI.original = JSON.parse(JSON.stringify(def));

  root.innerHTML = `<div class="editor-view">
    <div class="editor-head">
      <div class="editor-title">
        <button class="crumb-back" id="edBack" type="button" title="Back to tasks">${icon('back', 16)}</button>
        <h1 id="edTitle"></h1>
        <span id="edBadge"></span>
      </div>
      <div class="head-actions">
        <span class="muted small" id="edHint"></span>
        <button class="btn ghost" id="edExprBtn" type="button" title="dc1 expression preview and function reference">${icon('code', 14)} Expressions</button>
        <button class="btn ghost" id="edValidate" type="button">Validate</button>
        <button class="btn" id="edSave" type="button">Save draft</button>
        <button class="btn primary" id="edPublish" type="button">Publish</button>
        ${helpTip('Saving a draft does not publish it. Published versions are immutable. Routes and schedules stay pinned to their current versions.', true)}
      </div>
    </div>
    <div class="editor-body">
      <div class="editor-panel">
        <textarea class="code-editor" id="edText" spellcheck="false" autocomplete="off" autocapitalize="off" wrap="off"></textarea>
        <div class="editor-foot"><span id="edDot" class="dot-ok"></span><span id="edStat">JSON valid</span><span class="spacer"></span><span id="edFootMeta"></span></div>
      </div>
      <div class="expr-panel" id="exprPanel" hidden></div>
    </div>
    <div class="errors" id="edErrors"></div>
  </div>`;

  const ta = $('#edText');
  ta.value = JSON.stringify(def, null, 2);
  editorChrome();
  editorFootState();

  
  ta.addEventListener('input', () => {
    editorFootState();
    if (!$('#exprPanel').hidden) toggleExprPanel(false);
    const errs = $('#edErrors');
    if (errs && errs.innerHTML) errs.innerHTML = '';
  });
  ta.addEventListener('keydown', (e) => {
    if (e.key === 'Tab' && !e.shiftKey) {
      e.preventDefault();
      const s = ta.selectionStart, t = ta.selectionEnd;
      ta.value = ta.value.slice(0, s) + '  ' + ta.value.slice(t);
      ta.selectionStart = ta.selectionEnd = s + 2;
      ta.dispatchEvent(new Event('input'));
    }
  });
  $('#edBack').addEventListener('click', async () => {
    if (editorIsDirty()) {
      const ok = await confirmDialog({ title: 'Discard unsaved changes?', message: 'Your JSON changes have not been saved.', confirmText: 'Discard', danger: true });
      if (!ok) return;
    }
    editorUI.original = null;
    goto('/console/tasks');
  });
  $('#edExprBtn').addEventListener('click', () => toggleExprPanel());
  $('#edValidate').addEventListener('click', () => validateEditor());
  $('#edSave').addEventListener('click', () => saveEditor(false));
  $('#edPublish').addEventListener('click', () => saveEditor(true));
}

/* ------------------------- expression eval panel --------------------------- */
const exprPanelUI = { functions: null, filter: '' };

function wrappedExpr(raw) {
  const value = raw.trim();
  return value.includes('${') ? value : '${' + value + '}';
}

function expressionTargets(def) {
  const targets = [];
  function visit(x, path, label) {
    if (x && typeof x === 'object' && !Object.hasOwn(x,'$ref')) {
      for (const [k,v] of Object.entries(x)) visit(v, [...path,k], label + '.' + k);
    } else targets.push({path, label});
  }
  if (Array.isArray(def?.nodes)) def.nodes.forEach((n,i) => {
    const keys = {method:['inputs'], subflow:['input_mapping'], end:['output_mapping'],
      response:['body'],loop:['collection','initial_state','update_state'],'condition.case':['expression']}[n?.node_type] || [];
    if (n?.node_type==='condition.if' && typeof n.config?.expression==='string') keys.push('expression');
    for (const k of keys) {
      if (n?.config && Object.hasOwn(n.config,k)) visit(n.config[k], ['nodes',i,'config',k], n.node_id + '.' + k);
    }
  });
  return targets;
}

function toggleExprPanel(forceOpen) {
  const panel = $('#exprPanel');
  const btn = $('#edExprBtn');
  if (!panel || !btn) return;
  const show = forceOpen === true ? true : panel.hidden;
  panel.hidden = !show;
  btn.classList.toggle('active-btn', show);
  if (show) renderExprPanel();
}

function exprNodeIds() {
  const ta = $('#edText');
  if (!ta) return [];
  const parsed = parseJson(ta.value);
  if (!parsed.ok || !parsed.value || !Array.isArray(parsed.value.nodes)) return [];
  return parsed.value.nodes.map(n => n?.node_id).filter(Boolean);
}

function renderExprPanel() {
  const panel = $('#exprPanel');
  if (!panel) return;
  const nodeIds = exprNodeIds();
  const source = $('#edText').value;
  const def = parseJson(source).value;
  const targets = expressionTargets(def);
  const refs = ['input', ...Object.keys(def?.input_schema?.properties || {}).map(k => 'input['+JSON.stringify(k)+']'),
    ...(state.devTools ? ['run.id', ...nodeIds.map(id => 'nodes['+JSON.stringify(id)+'].output')] : []), 'now()'];
  panel.innerHTML = `
    <div class="expr-head">
      <span class="section-title">Expression editor</span>
      ${helpTip('dc1 sandbox. Preview with sample input and insert ${…}  into the task JSON. Saved tasks are unaffected.')}
      <span class="spacer"></span>
      <button class="icon-btn" id="exprClose" type="button" aria-label="Close expression editor">${icon('close', 14)}</button>
    </div>
    <div class="expr-body">
      <div>
        <label class="expr-label" for="exprTarget">Target field</label>
        <select class="input" id="exprTarget"><option value="">Preview only or select a field…</option>${targets.map((t,i)=>`<option value="${i}">${esc(t.label)}</option>`).join('')}</select>
        <div class="expr-label">Expressions · ⌘ / Ctrl + Enter Preview</div>
        <textarea class="textarea" id="exprInput" rows="3" spellcheck="false" placeholder="string.trim(input.name)  ·  also accepts ${'${…}'} syntax"></textarea>
        <div class="expr-actions">
          <button class="btn sm primary" id="exprEval" type="button">Evaluate</button>
          <button class="btn sm" id="exprCopy" type="button" title="Copy as ${'${…}'} syntax">Copy ${'${…}'}</button>
          <button class="btn sm" id="exprApply" disabled>Apply to field</button><span class="muted small" id="exprStatus"></span>
        </div>
        <pre class="code expr-result" id="exprResult" hidden></pre>
      </div>
      <div>
        <div class="expr-label">Sample input · input</div>
        <textarea class="textarea" id="exprInputJson" rows="3" spellcheck="false">${esc(JSON.stringify(sampleFromSchema(def?.input_schema || {}) || {},null,2))}</textarea>
        ${state.devTools ? `<details><summary>Upstream context and clock</summary>
        <textarea id="exprContext" class="textarea" rows="4" aria-label="Upstream context">{"nodes":{},"run":{"id":"sample"}}</textarea>
        </details>` : '<p class="muted small">This instance supports only input and built-in functions.</p>'}
        <label class="expr-label" for="exprInstant">${esc(def?.settings?.expression_clock || 'run_start')} · ${esc(def?.settings?.expression_timezone || 'UTC')}</label>
        <input class="input" id="exprInstant" placeholder="Fixed instant, e.g. 2027-01-01T00:00:00Z">
      </div>
      <div>
        <div class="expr-label">References · Select a path and provide sample data</div>
        <div class="expr-refs" id="exprRefs">${refs.map(r => `<button class="expr-ref" type="button" data-ref="${esc(r)}" title="Insert reference">${esc(r)}</button>`).join('')}</div>
      </div>
      <div>
        <div class="expr-label">Functions</div>
        <input class="input" id="exprFnSearch" type="text" placeholder="Search functions or parameters…" autocomplete="off" spellcheck="false">
        <div class="expr-fn-list" id="exprFnList" style="margin-top:6px"><div class="muted small" style="padding:8px 9px">Loading…</div></div>
      </div>
    </div>`;

  const target = $('#exprTarget'), expression = $('#exprInput');
  panel.oninput = () => { panel.rev = (panel.rev || 0) + 1; $('#exprResult').hidden = true; $('#exprStatus').textContent = ''; };
  const refBox = $('#exprRefs');
  const fallback = refBox.innerHTML;
  target.onchange = async () => {
    refBox.innerHTML = fallback;
    $('#exprApply').disabled = !target.value;
    const item = targets[target.value];
    if (item) {
      const v = item.path.reduce((x,k)=>x[k],def);
      expression.value = v?.$ref || (typeof v === 'string' && v.includes('${') ? v : JSON.stringify(v));
      if (state.devTools) {
        const node_id=def.nodes[item.path[1]].node_id;
        const r=await request('POST','/api/v1/developer-tools/inspect',{body:{definition:def,node_id}});
        if (!target.isConnected || targets[target.value]!==item) return;
        if (r.ok) refBox.innerHTML=r.data.references.map(ref=>
          `<button class="expr-ref" type="button" data-ref="${esc(ref.path)}">${esc(ref.path)} · ${esc(ref.type)}${ref.availability==='conditional'?' · May be missing':''}</button>`).join('');
      }
    }
  };
  $('#exprApply').onclick = () => {
    if ($('#edText').value !== source || editorUI.saving) return toast('Definition changed. Reopen the expression editor.','bad');
    const item = targets[target.value];
    if (!item || !expression.value.trim()) return toast('Choose a field and enter an expression.','bad');
    if (def.settings?.expression_language !== 'dc1' && !confirm('Enable dc1 expressions for this task?')) return;
    def.settings = {...def.settings, expression_language:'dc1'};
    const parent = item.path.slice(0,-1).reduce((x,k)=>x[k],def);
    parent[item.path.at(-1)] = wrappedExpr(expression.value);
    const editor = $('#edText');
    editor.value = JSON.stringify(def,null,2);
    editor.dispatchEvent(new Event('input'));
    toggleExprPanel(false);
    toast('Updated ' + item.label + '. Changes are unsaved.');
  };
  $('#exprClose', panel).addEventListener('click', () => toggleExprPanel(false));
  $('#exprEval', panel).addEventListener('click', evalExpr);
  $('#exprInput', panel).addEventListener('keydown', (e) => { if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') evalExpr(); });
  $('#exprCopy', panel).addEventListener('click', () => {
    const expr = ($('#exprInput', panel).value || '').trim();
    if (!expr) { toast('Enter an expression first', 'bad'); return; }
    copyText(wrappedExpr(expr), 'Copied ${…}');
  });
  refBox.onclick = e => {
    const b=e.target.closest('[data-ref]');
    if (!b) return;
    expression.setRangeText(b.dataset.ref,expression.selectionStart,expression.selectionEnd,'end');
    expression.dispatchEvent(new Event('input',{bubbles:true}));
    expression.focus();
  };
  $('#exprFnSearch', panel).addEventListener('input', (e) => { exprPanelUI.filter = e.target.value.trim().toLowerCase(); renderExprFnList(); });
  loadExprFunctions();
  renderExprFnList();
}

async function loadExprFunctions() {
  if (exprPanelUI.functions) return;
  const res = state.devTools ? await request('GET','/api/v1/developer-tools/functions') : await fetchAll('/api/v1/functions');
  exprPanelUI.functions = res.ok ? (res.data?.items || res.items) : [];
  if (!res.ok) toast(errText({ error: res.error }).message, 'bad');
  renderExprFnList();
}

function renderExprFnList() {
  const list = $('#exprFnList');
  if (!list) return;
  const fns = exprPanelUI.functions;
  if (!fns) return; /* still loading */
  if (!fns.length) { list.innerHTML = '<div class="muted small" style="padding:8px 9px">Function catalog unavailable.</div>'; return; }
  const q = exprPanelUI.filter;
  const items = q ? fns.filter(f => `${f.function_id || ''} ${f.signature || ''} ${f.provider_id || ''} ${(f.parameters || []).map(p => p.name).join(' ')}`.toLowerCase().includes(q)) : fns;
  if (!items.length) { list.innerHTML = '<div class="muted small" style="padding:8px 9px">No matching functions.</div>'; return; }
  list.innerHTML = items.map(f => `<button class="expr-fn" type="button" data-fn-sig="${esc(f.signature || f.function_id)}">
      <div class="sig">${esc(f.signature || f.function_id)}</div>
      <div class="sig-sub">${esc(f.provider_id || '')} · ${esc((f.parameters || []).map(p => p.name).join(', ') || 'No parameters')}${f.preview_supported===false || f.provider_type==='plugin' ? ' · Requires node test' : ''}</div>
    </button>`).join('')
    ;
  list.querySelectorAll('[data-fn-sig]').forEach(b => b.addEventListener('click', () => {
    const ta = $('#exprInput');
    const name = b.dataset.fnSig.split('(')[0];
    const start = ta.selectionStart;
    const text = ta.value.slice(start,ta.selectionEnd);
    ta.setRangeText(name + '(' + text + ')',start,ta.selectionEnd,'end');
    if (!text) ta.setSelectionRange(start + name.length + 1,start + name.length + 1);
    ta.dispatchEvent(new Event('input',{bubbles:true}));
    ta && ta.focus();
  }));
}

async function evalExpr() {
  const panel = $('#exprPanel');
  if (!panel) return;
  const raw = ($('#exprInput', panel).value || '').trim();
  const status = $('#exprStatus', panel);
  const out = $('#exprResult', panel);
  if (!raw) { if (status) status.textContent = ''; if (out) { out.hidden = true; } return; }
  let input = {};
  const parsed = parseJson($('#exprInputJson', panel).value || '{}');
  if (!parsed.ok || parsed.value === null || typeof parsed.value !== 'object' || Array.isArray(parsed.value)) {
    if (out) { out.hidden = false; out.textContent = 'Sample input must be a JSON object: ' + parsed.error; }
    return;
  }
  input = parsed.value;
  /* the preview endpoint expects the wrapped dc1 form; wrap bare expressions */
  const expr = wrappedExpr(raw);
  const btn = $('#exprEval', panel);
  const rev = panel.rev;
  const extra = parseJson($('#exprContext')?.value || '{}').value;
  if (!extra || typeof extra !== 'object' || Array.isArray(extra)) { out.hidden = false; out.textContent = 'Context must be a JSON object'; return; }
  const settings = parseJson($('#edText').value).value?.settings || {};
  if (settings.expression_clock==='scheduled' && !$('#exprInstant')?.value.trim()) {
    out.hidden=false; out.textContent='Provide a scheduled time with a time zone offset.'; return;
  }
  const instant = $('#exprInstant')?.value.trim() || new Date().toISOString();
  btn.disabled = true;
  status.textContent = 'Evaluating…';
  const common = {expression:expr, instant, timezone:settings.expression_timezone || 'UTC'};
  const res = await request('POST', state.devTools ? '/api/v1/developer-tools/preview' : '/api/v1/functions/preview',
    {body:state.devTools ? {...common,context:{...extra,input}} : {...common,input}});
  btn.disabled = false;
  if (rev !== panel.rev || !btn.isConnected) return;
  if (!out) return;
  out.hidden = false;
  if (res.ok) {
    const d = res.data || {};
    const hasValue = Object.prototype.hasOwnProperty.call(d, 'value');
    if (status) status.textContent = '';
    out.textContent = (d.type || 'Result')+' · '+instant+'\n→ ' + (hasValue ? JSON.stringify(d.value, null, 2) : JSON.stringify(d, null, 2));
  } else {
    const err = errText(res);
    if (status) status.textContent = '';
    out.textContent = `→ ${err.code}: ${err.message}`;
  }
}

function showEditorError(res, title) {
  const el = $('#edErrors');
  if (el) el.innerHTML = errorBox(res, title);
}

function setEditorState(def, status) {
  editorUI.taskId = def.task_id;
  editorUI.version = def.version;
  editorUI.status = status;
  editorUI.isNew = false;
  editorUI.original = JSON.parse(JSON.stringify(def));
  editorChrome();
  replaceRoute('/console/tasks/edit/' + encodeURIComponent(def.task_id) + '/' + encodeURIComponent(def.version));
}

async function validateEditor() {
  const ta = $('#edText');
  const parsed = parseJson(ta.value);
  const out = $('#edErrors');
  if (!parsed.ok) { out.innerHTML = errorBox({ error: { code: 'INVALID_JSON', message: parsed.error } }, 'JSON parse error'); return; }
  const source = ta.value;
  const res = state.devTools ? await request('POST', '/api/v1/developer-tools/validate', {body:{definition:parsed.value, mode:'publish'}})
    : await request('POST', '/tasks/validate?mode=publish', { body: parsed.value });
  if (!ta.isConnected || source !== ta.value) return;
  if (res.ok && res.data?.valid === false) {
    out.innerHTML = res.data.errors.map(x => `<div class="callout bad">${esc([x.node_id,x.field,x.message,x.hint].filter(Boolean).join(' · '))}</div>`).join('');
    return;
  }
  if (res.ok) out.innerHTML = '<div class="ok-box">Validation passed. Ready to publish.</div>';
  else out.innerHTML = errorBox(res, 'Validation failed');
}

async function saveEditor(publish = false) {
  if (editorUI.saving) return;
  const ta = $('#edText');
  const saveBtn = $('#edSave');
  const out = $('#edErrors');
  const parsed = parseJson(ta.value);
  if (!parsed.ok) { out.innerHTML = errorBox({ error: { code: 'INVALID_JSON', message: parsed.error } }, 'JSON parse error'); return; }
  const def = parsed.value;
  if (!def || typeof def !== 'object' || Array.isArray(def)) { out.innerHTML = errorBox({ error: { code: 'INVALID_DEFINITION', message: 'The task definition must be a JSON object' } }, 'Cannot save'); return; }
  if (typeof def.task_id !== 'string' || !def.task_id.trim()) { out.innerHTML = errorBox({ error: { code: 'INVALID_DEFINITION', message: 'Missing task field task_id' } }, 'Cannot save'); return; }
  if (!editorUI.isNew && editorUI.status !== 'draft' && editorUI.original && sameDefinition(def,editorUI.original)) {
    toast('No changes');
    return;
  }

  if (!editorUI.isNew && def.task_id !== editorUI.taskId) { toast('Cannot change the task ID. Create a new task instead.', 'bad'); return; }
  const publishBtn = $('#edPublish');
  publishBtn.disabled = true;
  ta.readOnly = true;
  editorUI.saving = true;
  saveBtn.disabled = true;
  saveBtn.innerHTML = '<span class="spin"></span> Saving';
  try {
    let existingVersions = [];
    if (!editorUI.isNew) {
      const taskRes = await request('GET', `/tasks/${encodeURIComponent(editorUI.taskId)}`);
      if (!taskRes.ok) { out.innerHTML = errorBox(taskRes, 'Could not load versions'); return; }
      existingVersions = (taskRes.data && taskRes.data.versions) || [];
    }
    let targetVersion = def.version;
    let res;
    const editingDraft = !editorUI.isNew && editorUI.status === 'draft' && targetVersion === editorUI.version;
    if (editingDraft) {
      const remote = await request('GET', `/tasks/${encodeURIComponent(editorUI.taskId)}/versions/${encodeURIComponent(editorUI.version)}`);
      if (!remote.ok || remote.data.status !== 'draft' || !sameDefinition(remote.data.definition,editorUI.original)) {
        out.textContent='The remote draft changed or could not be verified. Copy your local changes before reloading.';
        return;
      }
      res = await request('PUT', `/tasks/${encodeURIComponent(editorUI.taskId)}/versions/${encodeURIComponent(editorUI.version)}`, { body: def });
      if (!res.ok) { out.innerHTML = errorBox(res, 'Could not save draft'); return; }
    } else {
      if (!editorUI.isNew && targetVersion === editorUI.version) {
        targetVersion = nextPatchVersion(existingVersions, editorUI.version);
      } else if (existingVersions.some(v => v.version === targetVersion)) {
        targetVersion = nextPatchVersion(existingVersions, targetVersion);
      }
      if (!targetVersion) targetVersion = nextPatchVersion(existingVersions, '1.0.0');
      def.version = targetVersion;
      res = await request('POST', '/tasks', { body: def });
      if (!res.ok) { out.innerHTML = errorBox(res, 'Could not create version'); return; }
    }

    ta.value = JSON.stringify(def, null, 2);
    editorFootState();
    setEditorState(def, 'draft');
    out.innerHTML = '<div class="ok-box">Draft saved. Not published.</div>';
    if (!publish) return;
    const impact = state.devTools ? await loadImpact(def.task_id, def.version, latestPublishedVersion(existingVersions)?.version) : null;
    const ok = await confirmDialog({ title: 'Publish ' + def.task_id + ' v' + def.version + '?',
      message: 'Draft saved. Publishing locks this version. Existing bindings will stay pinned.' + impactSummary(impact),
      confirmText: 'Confirm publication' });
    if (!ok) return;
    const pub = await request('POST', `/tasks/${encodeURIComponent(def.task_id)}/versions/${encodeURIComponent(def.version)}/publish`, { body: {} });
    if (!pub.ok) {
      ta.value = JSON.stringify(def, null, 2);
      editorFootState();
      setEditorState(def, 'draft');
      out.innerHTML = errorBox(pub, 'Draft saved. Publication failed.');
      return;
    }
    ta.value = JSON.stringify(def, null, 2);
    editorFootState();
    setEditorState(def, 'published');
    out.innerHTML = '';
    toast('Saved and published');
  } finally {
    editorUI.saving = false;
    saveBtn.disabled = false;
    saveBtn.textContent = 'Save draft';
    publishBtn.disabled = false;
    ta.readOnly = false;
  }
}

async function loadImpact(id, version, against) {
  const url = '/api/v1/developer-tools/tasks/' + encodeURIComponent(id) + '/versions/' + encodeURIComponent(version) + '/impact';
  return request('GET', url + (against ? '?against=' + encodeURIComponent(against) : ''));
}
function impactSummary(res) {
  if (!res?.ok) return ' Impact unavailable. Check bindings manually.';
  const {bindings,diff} = res.data;
  return ' Bindings:  ' + bindings.length + ' total, ' + bindings.filter(x=>!x.matches_target).length + ' on other versions.' +
    (diff ? ' Compared with v' + diff.from_version + ' there are ' + diff.changes.length + ' changes.' : '');
}
async function showImpact(id,version,against) {
  const res = await loadImpact(id,version,against);
  if (!res.ok) return toast(errText(res).message,'bad');
  const {bindings,diff,dependencies} = res.data;
  openModal({title: id+' · '+(against ? 'v'+against+' → ' : '')+'v'+version, wide:true,
    body: `<p>${esc(impactSummary(res))}</p>
    ${bindings.map(x=>`<div class="vrow"><b>${esc(({route:'Route',schedule:'Schedule',subflow:'Subflow'})[x.kind])}</b> ${esc(x.id)} · v${esc(x.task_version)} ${x.enabled===false?'Disabled':''}</div>`).join('')}
    ${(diff?.changes||[]).map(x=>`<details class="raw"><summary>${esc(x.change_type)} · ${esc(x.path)}</summary>${jsonBlock({Before:x.before,After:x.after})}</details>`).join('')}
    <details class="raw"><summary>Method and function dependencies</summary>${jsonBlock(dependencies)}</details>`});
}
