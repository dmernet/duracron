/* Tasks: list, JSON editor (create / edit draft / view), validate, publish, run */
'use strict';

const TASK_TPL_LOG = {
  task_id: 'my_log_task',
  name: 'My log task',
  version: '1.0.0',
  description: 'Example task: receives a message  input, writes a structured log, and returns output.',
  input_schema: { type: 'object', properties: { message: { type: 'string' } } },
  output_schema: {},
  entry_node_id: 'start',
  trigger_types: ['api'],
  settings: { timeout: 60 },
  metadata: {},
  nodes: [
    { node_id: 'start', node_type: 'start', config: {} },
    {
      node_id: 'log', node_type: 'method', name: 'Write log',
      config: {
        method_id: 'core.log', method_version: '1.0.0',
        inputs: { message: { $ref: 'input.message' }, data: { $ref: 'input' } }
      }
    },
    { node_id: 'end', node_type: 'end', config: { output_mapping: { logged: { $ref: 'nodes.log.output' } } } }
  ],
  edges: [
    { source: 'start', target: 'log' },
    { source: 'log', target: 'end' }
  ]
};

const ALL_TRIGGER_TYPES = ['api', 'webhook', 'schedule', 'subflow'];

const TASK_TPL_WEBHOOK = {
  task_id: 'my_webhook_task',
  name: 'My webhook task',
  version: '1.0.0',
  description: 'Example Webhook task: logs the request and sends JSON via a Response Response node JSON (bind it via a Route).',
  input_schema: { type: 'object', properties: { name: { type: 'string' } } },
  output_schema: {},
  entry_node_id: 'start',
  trigger_types: ['webhook'],
  settings: { timeout: 60 },
  metadata: {},
  nodes: [
    { node_id: 'start', node_type: 'start', config: {} },
    {
      node_id: 'log', node_type: 'method', name: 'Log incoming request',
      config: {
        method_id: 'core.log', method_version: '1.0.0',
        inputs: { message: 'webhook received', data: { $ref: 'input' } }
      }
    },
    {
      node_id: 'respond', node_type: 'response', name: 'Respond JSON',
      config: {
        status_code: 200,
        headers: { 'Content-Type': 'application/json' },
        body: { success: true, data: { message: { $ref: 'nodes.log.output.message' } }, error: null }
      }
    },
    { node_id: 'end', node_type: 'end', config: {} }
  ],
  edges: [
    { source: 'start', target: 'log' },
    { source: 'log', target: 'respond' },
    { source: 'respond', target: 'end' }
  ]
};

const responseSamples = {
  text:{body_mode:'text',body:'Hello world'},
  binary:{body_mode:'binary',encoding:'base64',body:'AP8='},
  empty:{body_mode:'empty',status_code:204},
  redirect:{body_mode:'redirect',location:'/accounts'},
  sse:{body_mode:'sse',stream_options:{heartbeat_seconds:15,idle_seconds:60,max_seconds:120}},
  stream:{body_mode:'stream',headers:{'Content-Type':'text/plain; charset=utf-8'}}
};
function responseTask(mode){
  const task=structuredClone(TASK_TPL_WEBHOOK);
  task.name='Webhook '+mode;
  task.description='Return '+mode+' from a Webhook';
  task.task_id='my_'+mode+'_task';
  task.nodes[2].config=structuredClone(responseSamples[mode]);
  task.nodes[2].name='Respond '+mode;
  if(['stream','sse'].includes(mode)){
    task.nodes.splice(3,0,{node_id:'produce',node_type:'method',config:{method_id:'demo.generate',method_version:'1.0.0',inputs:{}}});
    task.edges.splice(2,1,{source:'respond',target:'produce'},{source:'produce',target:'end'});
  }
  return task;
}
function sampleFromSchema(schema, depth = 0) {
  if (!schema || typeof schema !== 'object') return {};
  if (depth > 6) return null;
  if (schema.default !== undefined) return schema.default;
  if (Array.isArray(schema.enum) && schema.enum.length) return schema.enum[0];
  if (Array.isArray(schema.oneOf) && schema.oneOf.length) return sampleFromSchema(schema.oneOf[0], depth + 1);
  if (Array.isArray(schema.anyOf) && schema.anyOf.length) return sampleFromSchema(schema.anyOf[0], depth + 1);
  const type = schema.type || (schema.properties ? 'object' : (schema.items ? 'array' : 'object'));
  if (type === 'object') {
    const obj = {};
    const props = schema.properties || {};
    const required = new Set(schema.required || []);
    Object.keys(props).forEach(k => {
      if (required.has(k) || Object.keys(props).length <= 6) obj[k] = sampleFromSchema(props[k], depth + 1);
    });
    return obj;
  }
  if (type === 'array') return [];
  if (type === 'string') return 'example';
  if (type === 'integer' || type === 'number') return 1;
  if (type === 'boolean') return false;
  return null;
}

function validationDetailsHtml(details) {
  if (!details || !Array.isArray(details) || !details.length) return '';
  const allObjects = details.every(d => d && typeof d === 'object' && !Array.isArray(d));
  if (!allObjects) return jsonBlock(details, 'short');
  const keys = new Set();
  details.forEach(d => Object.keys(d).forEach(k => keys.add(k)));
  const cols = Array.from(keys).slice(0, 6);
  return `<div class="table-wrap"><table class="err-table"><thead><tr>${cols.map(c => `<th>${esc(c)}</th>`).join('')}</tr></thead>
    <tbody>${details.map(d => `<tr>${cols.map(c => `<td>${d[c] === null || d[c] === undefined ? '' : typeof d[c] === 'object' ? esc(JSON.stringify(d[c])) : esc(String(d[c]))}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
}

function errorBoxHtml(err, title) {
  if (!err) return '';
  return `<div class="validation-box error">
    <div class="v-title">${esc(title || 'Operation failed')}:<span class="error-code">${esc(err.code || 'ERROR')}</span></div>
    <div>${esc(err.message || '')}</div>
    ${err.details && err.details.length ? validationDetailsHtml(err.details) : ''}
  </div>`;
}

/* ================================================================== */
/* Debugger-only hidden records (deleted immutable Task versions)      */
/*                                                                     */
/* DuraCron only allows DELETE on draft Task versions; published and */
/* deprecated versions are immutable (409 TASK_VERSION_IMMUTABLE). To  */
/* still offer "Delete" for every version and for whole Tasks, draft   */
/* versions are deleted for real through the API, while immutable      */
/* versions are hidden from the Task list in this browser (localStorage */
/* scoped to the connected instance URL). "Restore hidden" brings them  */
/* back.                                                               */
/* ================================================================== */
const DEBUGGER_HIDDEN_PREFIX = 'duracron_debugger_hidden_v1:';

function hiddenStoreKey() { return DEBUGGER_HIDDEN_PREFIX + baseUrl(); }

function readHiddenStore() {
  const empty = { versions: [] };
  try {
    const raw = localStorage.getItem(hiddenStoreKey());
    if (!raw) return empty;
    const data = JSON.parse(raw);
    return {
      versions: Array.isArray(data && data.versions) ? data.versions.filter(x => typeof x === 'string') : []
    };
  } catch (e) { return empty; }
}

function writeHiddenStore(data) {
  try {
    if (!data.versions.length) localStorage.removeItem(hiddenStoreKey());
    else localStorage.setItem(hiddenStoreKey(), JSON.stringify({ versions: data.versions }));
  } catch (e) { /* storage unavailable */ }
}

function hiddenVersionKey(taskId, version) { return `${taskId}@${version}`; }

function hideVersionInDebugger(taskId, version) {
  const data = readHiddenStore();
  const key = hiddenVersionKey(taskId, version);
  if (!data.versions.includes(key)) { data.versions.push(key); writeHiddenStore(data); }
}

function unhideVersionInDebugger(taskId, version) {
  const data = readHiddenStore();
  const key = hiddenVersionKey(taskId, version);
  const next = data.versions.filter(k => k !== key);
  if (next.length !== data.versions.length) { data.versions = next; writeHiddenStore(data); }
}

function clearHiddenInDebugger() { writeHiddenStore({ versions: [] }); }

function countHiddenInDebugger() { return readHiddenStore().versions.length; }

function filterHiddenTasks(tasks) {
  const hiddenVersions = new Set(readHiddenStore().versions);
  return (tasks || []).reduce((acc, t) => {
    const versions = (t.versions || []).filter(v => !hiddenVersions.has(hiddenVersionKey(t.task_id, v.version)));
    if (!versions.length) return acc;
    acc.push(Object.assign({}, t, { versions, version_count: versions.length }));
    return acc;
  }, []);
}

/* Next semantic version for an edit-as-copy flow: the highest existing version's
   patch number is incremented (the source version is included as a floor). */
function nextSemver(usedVersions, sourceVersion) {
  const used = new Set(usedVersions || []);
  const parse = (v) => {
    const m = /^(\d+)\.(\d+)\.(\d+)$/.exec(String(v || ''));
    return m ? [Number(m[1]), Number(m[2]), Number(m[3])] : null;
  };
  let max = parse(sourceVersion);
  used.forEach(v => {
    const p = parse(v);
    if (!p) return;
    if (!max || p[0] > max[0] || (p[0] === max[0] && (p[1] > max[1] || (p[1] === max[1] && p[2] > max[2])))) max = p;
  });
  if (!max) max = [1, 0, 0];
  let next = [max[0], max[1], max[2] + 1];
  let guard = 0;
  while (used.has(next.join('.')) && guard++ < 10000) next = [next[0], next[1], next[2] + 1];
  return next.join('.');
}

function hiddenBarHtml() {
  const n = countHiddenInDebugger();
  if (!n) return '';
  return `<div class="hidden-bar">${icon('info', 13)}<span>${n} deleted record${n === 1 ? ' is' : 's are'} hidden from this debugger (immutable Task versions stay in DuraCron).</span><span class="spacer"></span><button class="btn ghost sm" data-task-action="restore-hidden" type="button">Restore hidden</button></div>`;
}

/* ================================================================== */
/* Task list view                                                      */
/* ================================================================== */
function viewTasks(root) {
  if (!state.connected) { renderNotConnected(root, 'Tasks', 'Create, validate, publish, export, and run constrained workflow Tasks.'); return; }
  root.innerHTML = `
    <div class="page-head">
      <div>
        <h1 class="page-title">Tasks</h1>
        <p class="page-sub">Edit drafts in blocks or JSON. Publish a draft to run it. ${taskHelp('Published and deprecated versions are locked. Edit copy and Build copy start a separate draft with the next available version. View opens the original.')}</p>
      </div>
      <div class="page-actions">
        <button class="btn" id="taskBuilderBtn" type="button">${icon('builder', 14)} New in Builder</button>
        <button class="btn primary" id="newTaskBtn" type="button">${icon('plus', 14)} New JSON Task</button>
        <button class="btn" id="tasksRefresh" type="button">${icon('refresh', 14)} Refresh</button>
      </div>
    </div>
    <div class="card">
      <div class="card-head">
        <div class="card-title">Task List <span id="taskCount" class="counter">0</span></div>
        <input class="input sm" id="taskFilter" placeholder="Filter task_id / name / description..." style="width:240px" value="${esc(state.taskFilter || '')}">
      </div>
      <div class="card-body" id="taskList" style="padding:14px 16px"><div class="table-empty">Loading...</div></div>
    </div>
    <div class="hint mt-12">Version actions ${taskHelp('Validate Draft checks the definition. Validate Publish also checks methods and subflows. Hide affects this debugger only. Delete removes drafts from the engine.')}</div>`;
  $('#newTaskBtn', root).addEventListener('click', () => openTaskEditor({ mode: 'create' }));
  $('#taskBuilderBtn', root).addEventListener('click', () => openTab('builder', [uid()], {label:'New builder'}));
  $('#tasksRefresh', root).addEventListener('click', () => loadTasks(false));
  $('#taskFilter', root).addEventListener('input', (e) => {
    state.taskFilter = e.target.value;
    renderTasksList();
  });
  const listEl = $('#taskList', root);
  listEl.addEventListener('click', (e) => {
    if (e.target.closest('[data-copy-text]')) return;
    const btn = e.target.closest('[data-task-action]');
    if (!btn) return;
    const action = btn.getAttribute('data-task-action');
    if (action === 'restore-hidden') {
      clearHiddenInDebugger();
      toast('Hidden Task records restored in the debugger view', 'info');
      loadTasks(false);
      return;
    }
    const taskId = btn.getAttribute('data-task-id');
    const version = btn.getAttribute('data-task-version');
    const status = btn.getAttribute('data-task-status');
    if (action === 'builder') return openSavedBuilder(taskId, version);
    if (action === 'edit') {
      if (status === 'draft') openTaskEditor({ mode: 'edit', taskId, version });
      else openTaskEditor({ mode: 'copy', taskId, version });
    }
    else if (action === 'view') openTaskEditor({ mode: 'view', taskId, version });
    else if (action === 'validate') validateSavedTask(taskId, version, btn.getAttribute('data-mode'));
    else if (action === 'publish') handlePublishTask(taskId, version);
    else if (action === 'deprecate') handleDeprecateTask(taskId, version);
    else if (action === 'export') handleExportTask(taskId, version);
    else if (action === 'delete') handleDeleteVersion(taskId, version, status);
    else if (action === 'delete-task') {
      const task = (state.tasksCache || []).find(t => t.task_id === taskId);
      handleDeleteTask(task || { task_id: taskId, versions: [] });
    }
    else if (action === 'run') openRunDialog(taskId, version);
    else if (action === 'node-test') openNodeTestDialog(taskId, version);
  });
  state.currentRefresh = () => loadTasks(true);
  loadTasks(false);
}

async function loadTasks(silent) {
  if (state.view !== 'tasks' || !state.connected) return;
  const listEl = $('#taskList');
  if (!listEl) return;
  const result = await fetchAllPages('/tasks');
  if (state.view !== 'tasks') return;
  if (!result.res || result.res.network) {
    if (patchHtml(listEl, `<div>${connectedBannerHtml()}</div>`)) {
      $$('.copy-btn', listEl).forEach(b => b.addEventListener('click', () => copyText(b.getAttribute('data-copy-text'))));
    }
    return;
  }
  if (!result.res.ok) {
    const err = errorOf(result.res);
    patchHtml(listEl, errorBoxHtml(err, 'Failed to load tasks'));
    return;
  }
  state.tasksCache = filterHiddenTasks(result.items);
  renderTasksList();
}

function renderTasksList() {
  const listEl = $('#taskList');
  if (!listEl) return;
  const all = state.tasksCache || [];
  const q = (state.taskFilter || '').trim().toLowerCase();
  const items = !q ? all : all.filter(t => `${t.task_id} ${t.name || ''} ${t.description || ''}`.toLowerCase().includes(q));
  const countEl = $('#taskCount');
  if (countEl) countEl.textContent = q ? items.length + ' / ' + all.length : String(all.length);
  const bar = hiddenBarHtml();
  if (!all.length) {
    patchHtml(listEl, `${bar}<div class="empty-state">
      <div class="empty-ico">${icon('tasks', 20)}</div>
      <h4>No tasks yet</h4>
      <p>Start with Task Builder or create a JSON task.</p>
    </div>`);
    return;
  }
  if (!items.length) {
    patchHtml(listEl, `${bar}<div class="table-empty">No tasks match the current filter</div>`);
    return;
  }
  patchHtml(listEl, bar + items.map(t => taskCardHtml(t)).join(''));
}

function taskCardHtml(t) {
  const versions = t.versions || [];
  const versionRows = versions.length ? versions.map(v => {
    const st = v.status;
    const btns = [`<button class="btn sm" data-task-action="builder" data-task-id="${esc(t.task_id)}" data-task-version="${esc(v.version)}" type="button">${icon('builder',12)} ${st === 'draft' ? 'Edit blocks' : 'Build copy'}</button>`];
    if (st === 'published') {
      btns.push(`<button class="btn primary sm" data-task-action="run" data-task-id="${esc(t.task_id)}" data-task-version="${esc(v.version)}" type="button">${icon('play', 11)} Run</button>`);
    }
    btns.push(`<button class="btn sm" data-task-action="edit" data-task-id="${esc(t.task_id)}" data-task-version="${esc(v.version)}" data-task-status="${esc(st)}" type="button" title="${st === 'draft' ? 'Edit the draft definition' : 'Edit a copy of this version: creates the next draft version number, Save Draft / Save and Publish'}">${st === 'draft' ? 'Edit JSON' : 'Edit copy'}</button>`);
    if (st !== 'draft') {
      btns.push(`<button class="btn ghost sm" data-task-action="view" data-task-id="${esc(t.task_id)}" data-task-version="${esc(v.version)}" type="button" title="Read-only inspector (structured fields + exact JSON)">View</button>`);
    }
    if (st === 'draft') {
      btns.push(`<button class="btn ghost sm" data-task-action="validate" data-mode="draft" data-task-id="${esc(t.task_id)}" data-task-version="${esc(v.version)}" type="button">Validate Draft</button>`);
      btns.push(`<button class="btn ghost sm" data-task-action="validate" data-mode="publish" data-task-id="${esc(t.task_id)}" data-task-version="${esc(v.version)}" type="button">Validate Publish</button>`);
      btns.push(`<button class="btn primary sm" data-task-action="publish" data-task-id="${esc(t.task_id)}" data-task-version="${esc(v.version)}" type="button">Publish</button>`);
    }
    if (st === 'published') {
      btns.push(`<button class="btn ghost sm" data-task-action="validate" data-mode="publish" data-task-id="${esc(t.task_id)}" data-task-version="${esc(v.version)}" type="button">Validate Publish</button>`);
      btns.push(`<button class="btn warn sm" data-task-action="deprecate" data-task-id="${esc(t.task_id)}" data-task-version="${esc(v.version)}" type="button">Deprecate</button>`);
    }
    if (st === 'deprecated') {
      btns.push(`<button class="btn ghost sm" data-task-action="validate" data-mode="publish" data-task-id="${esc(t.task_id)}" data-task-version="${esc(v.version)}" type="button">Validate Publish</button>`);
    }
    btns.push(`<button class="btn ghost sm" data-task-action="node-test" data-task-id="${esc(t.task_id)}" data-task-version="${esc(v.version)}" type="button" title="Run one method node synchronously without creating a Run">Node Test</button>`);
    btns.push(`<button class="btn ghost sm" data-task-action="export" data-task-id="${esc(t.task_id)}" data-task-version="${esc(v.version)}" type="button" title="Download definition JSON">${icon('download', 12)} Export</button>`);
    btns.push(`<button class="btn ghost sm" data-task-action="delete" data-task-id="${esc(t.task_id)}" data-task-version="${esc(v.version)}" data-task-status="${esc(st)}" type="button" title="${st === 'draft' ? 'Delete this draft version in DuraCron' : 'Delete: DuraCron rejects deleting immutable versions, so this version is hidden from the debugger'}">${icon('trash', 11)} ${st === 'draft' ? 'Delete' : 'Hide'}</button>`);
    if (st === 'published' || st === 'deprecated') {
      btns.push(`<span class="version-lock" title="Published/deprecated versions are immutable in DuraCron: Edit creates a new draft version, Delete only hides it in this debugger">${icon('lock', 11)} Immutable</span>`);
    }
    const hash = v.definition_hash ? `<span class="version-meta mono" title="${esc(v.definition_hash)}">hash ${esc(shortId(v.definition_hash, 22))}</span>` : '';
    const ts = st === 'draft'
      ? `Updated ${esc(fmtShortTime(v.updated_at))}`
      : st === 'published'
        ? `Published at ${esc(fmtDate(v.published_at))}`
        : `Deprecated at ${esc(fmtDate(v.deprecated_at || v.updated_at))}`;
    return `<div class="version-item">
      <div class="version-main">
        <span class="chip mono">v${esc(v.version)}</span>
        ${badge(st)}
        ${hash}
        <span class="version-meta">${ts}</span>
      </div>
      <div class="version-actions">${btns.join('')}</div>
    </div>`;
  }).join('') : '<div class="version-item"><span class="muted small">No version records</span></div>';
  return `<div class="task-card">
    <div class="task-head">
      <div style="min-width:0">
        <div class="task-title">
          <strong>${esc(t.name || t.task_id)}</strong>
          <span class="chip mono">${esc(t.task_id)}</span>
        </div>
        ${t.description ? `<div class="task-desc">${esc(t.description)}</div>` : ''}
      </div>
      <div class="task-head-side">
        <div class="small muted nowrap">${versions.length} version${versions.length === 1 ? '' : 's'} | Updated ${esc(fmtShortTime(t.updated_at))}</div>
        <button class="btn ghost sm task-delete-btn" data-task-action="delete-task" data-task-id="${esc(t.task_id)}" type="button" title="Delete Task: draft versions are deleted in DuraCron; immutable versions are hidden in this debugger only">${icon('trash', 12)} Delete Task</button>
      </div>
    </div>
    <div class="version-list">${versionRows}</div>
  </div>`;
}

/* ================================================================== */
/* Task actions                                                        */
/* ================================================================== */
async function validateSavedTask(taskId, version, mode) {
  const detail = await api('GET', `/tasks/${encodeURIComponent(taskId)}/versions/${encodeURIComponent(version)}`, { log: true });
  if (!detail.ok) { showErrorModal(detail, { title: 'Failed to read Task definition' }); return; }
  const defn = detail.data.definition;
  const res = await api('POST', `/tasks/validate?mode=${encodeURIComponent(mode)}`, { body: defn });
  if (res.ok) {
    toast(`Validation passed (${mode}): ${taskId}@${version}`, 'success');
  } else {
    showErrorModal(res, { title: `Validation failed (${mode})` });
  }
}

async function handlePublishTask(taskId, version) {
  const ok = await confirmModal({
    title: 'Publish Task Version', confirmText: 'Publish', danger: false,
    message: `Publish ${taskId}@${version} ?`,
    detailHtml: '<div class="hint-box">Publishing runs full validation (methods available, subflows published, valid workflow graph, etc.). A published version cannot be edited or deleted, only deprecated; only published versions accept new Runs.</div>'
  });
  if (!ok) return;
  const res = await api('POST', `/tasks/${encodeURIComponent(taskId)}/versions/${encodeURIComponent(version)}/publish`, { body: {} });
  if (res.ok) { toast(`Published ${taskId}@${version}`, 'success'); loadTasks(true); }
  else showErrorModal(res, { title: 'Publish failed' });
}

async function handleDeprecateTask(taskId, version) {
  const ok = await confirmModal({
    title: 'Deprecate Task Version', confirmText: 'Deprecate', danger: true,
    message: `Deprecate ${taskId}@${version} ?`,
    detailHtml: '<div class="hint-box">After deprecation the version status becomes <code>deprecated</code>, and it can no longer be used for new Run, routes, or schedules, nor referenced by new subflow publishes; existing Run  runs are not affected and history remains viewable.</div>'
  });
  if (!ok) return;
  const res = await api('POST', `/tasks/${encodeURIComponent(taskId)}/versions/${encodeURIComponent(version)}/deprecate`, { body: {} });
  if (res.ok) { toast(`Deprecated ${taskId}@${version}`, 'success'); loadTasks(true); }
  else showErrorModal(res, { title: 'Deprecate failed' });
}

async function handleExportTask(taskId, version) {
  const res = await api('GET', `/tasks/${encodeURIComponent(taskId)}/versions/${encodeURIComponent(version)}/export`);
  if (!res.ok) { showErrorModal(res, { title: 'Export failed' }); return; }
  const filename = `${taskId}_${version}.json`.replace(/[^a-zA-Z0-9._-]/g, '_');
  downloadJson(filename, res.data);
  toast(`Exported ${filename}`, 'success');
}

async function handleDeleteVersion(taskId, version, status) {
  if (status === 'draft') {
    const ok = await confirmModal({
      title: 'Delete Draft Version', confirmText: 'Delete Draft', danger: true,
      message: `Delete draft ${taskId}@${version} ? This action cannot be undone.`,
      detailHtml: '<div class="hint-box">The draft version is really deleted in DuraCron (<code>DELETE /tasks/{task_id}/versions/{version}</code>). If this Task has no other versions left, the Task itself is deleted as well.</div>'
    });
    if (!ok) return;
    const res = await api('DELETE', `/tasks/${encodeURIComponent(taskId)}/versions/${encodeURIComponent(version)}`);
    if (res.ok) { toast(`Draft deleted ${taskId}@${version}`, 'success'); loadTasks(true); }
    else showErrorModal(res, { title: 'Delete failed' });
    return;
  }
  const ok = await confirmModal({
    title: 'Delete Task Version', confirmText: 'Delete Version', danger: true,
    message: `Delete ${STATUS_LABELS[status] || status} version ${taskId}@${version} ?`,
    detailHtml: `<div class="hint-box">DuraCron keeps ${esc(status)} versions immutable and rejects <code>DELETE</code> with 409 <code>TASK_VERSION_IMMUTABLE</code>, so this version cannot be removed from DuraCron. In this debugger it is hidden from the Task list (remembered in this browser's localStorage for <code>${esc(baseUrl())}</code>); existing Runs, Routes and Schedules are untouched and the record stays in DuraCron. Use <strong>Restore hidden</strong> to show it again.</div>`
  });
  if (!ok) return;
  hideVersionInDebugger(taskId, version);
  toast(`Removed ${taskId}@${version} from the debugger view (still stored in DuraCron)`, 'warn', 4600);
  await loadTasks(true);
}

async function handleDeleteTask(task) {
  const taskId = task.task_id;
  const versions = task.versions || [];
  const drafts = versions.filter(v => v.status === 'draft');
  const immutable = versions.filter(v => v.status !== 'draft');
  const detailBits = [];
  if (drafts.length) {
    detailBits.push(`<div><strong>${drafts.length} draft version${drafts.length === 1 ? '' : 's'}</strong> (${drafts.map(v => esc(v.version)).join(', ')}) will be deleted in DuraCron via <code>DELETE</code>${drafts.length === versions.length ? '; the Task itself is removed together with its last draft.' : '; the Task row stays because immutable versions remain.'}</div>`);
  }
  if (immutable.length) {
    detailBits.push(`<div><strong>${immutable.length} immutable version${immutable.length === 1 ? '' : 's'}</strong> (${immutable.map(v => esc(v.version) + ' ' + esc(STATUS_LABELS[v.status] || v.status)).join(', ')}) cannot be deleted by DuraCron (409 <code>TASK_VERSION_IMMUTABLE</code>); they are hidden from the Task list in this debugger only (localStorage). Their records, existing Runs and Route/Schedule bindings stay in DuraCron.</div>`);
  }
  const ok = await confirmModal({
    title: 'Delete Task', confirmText: 'Delete Task', danger: true,
    message: `Delete Task ${taskId}${task.name ? ' (' + task.name + ')' : ''} ?`,
    detailHtml: `<div class="hint-box stack">${detailBits.join('')}<div>This action cannot be undone${immutable.length ? ' for deleted drafts; hidden immutable versions can be shown again with Restore hidden' : ''}.</div></div>`
  });
  if (!ok) return;
  let failed = null;
  let deletedDrafts = 0;
  for (const v of drafts) {
    const res = await api('DELETE', `/tasks/${encodeURIComponent(taskId)}/versions/${encodeURIComponent(v.version)}`);
    if (res.ok) deletedDrafts += 1;
    else { failed = res; break; }
  }
  if (failed) {
    if (deletedDrafts) toast(`${deletedDrafts} draft version(s) deleted before the failure`, 'warn');
    showErrorModal(failed, { title: 'Delete Task failed' });
    await loadTasks(true);
    return;
  }
  if (immutable.length) {
    /* Hidden on the debugger side only; a future version of the same Task id
       created later becomes visible again while these stay hidden. */
    immutable.forEach(v => hideVersionInDebugger(taskId, v.version));
    toast(`Task ${taskId}: ${deletedDrafts ? deletedDrafts + ' draft version(s) deleted; ' : ''}${immutable.length} immutable version(s) hidden from the debugger only`, 'warn', 4800);
  } else {
    toast(`Task ${taskId} deleted`, 'success');
  }
  await loadTasks(true);
}

/* ================================================================== */
/* Task editor modal                                                   */
/* ================================================================== */
async function openTaskVersion(taskId, version) {
  await openTaskEditor({ mode: 'view', taskId, version });
}

async function mountTaskEditor({ mode = 'create', taskId = null, version = null, definition = null }) {
  /* mode = 'create' | 'edit' (draft) | 'copy' (published/deprecated -> new draft) | 'view' (read-only inspector) */
  const copyMode = mode === 'copy';
  const sourceVersion = copyMode ? version : null;
  let sourceStatus = null;
  let targetVersion = null;
  let status = null;
  let defn = definition;
  let versionDetail = null;
  if (mode !== 'create') {
    const res = await api('GET', `/tasks/${encodeURIComponent(taskId)}/versions/${encodeURIComponent(version)}`, { log: false });
    if (!res.ok) {
      const t=wb.active,draft=readStore(draftKey(t));
      $('#view').innerHTML=`<p>${esc(taskId)} @ ${esc(version)} · ${esc(errorOf(res).message)}</p><button class="btn" id="retryTask">Retry</button><button class="btn" id="copyTid">Copy ID</button>`;
      $('#retryTask').onclick=()=>renderView('task');
      $('#copyTid').onclick=()=>copyText(taskId);
      if(res.status===404&&draft?.rawText&&confirm('Task missing. Recover as a new draft?'))openTab('task',['create',null,null,uid()],{label:'Recovered draft',raw:draft.rawText});
      return;
    }
    versionDetail = res.data || {};
    status = res.data.status;
    defn = res.data.definition;
    if (copyMode) {
      /* Edit on an immutable version = copy its definition into a new draft version.
         The next version number is computed from every version DuraCron holds
         (not the filtered cache, which may hide locally-deleted records). */
      sourceStatus = status;
      const taskRes = await api('GET', `/tasks/${encodeURIComponent(taskId)}`, { log: false });
      const cached = (state.tasksCache || []).find(t => t.task_id === taskId);
      const usedVersions = taskRes.ok && taskRes.data && Array.isArray(taskRes.data.versions)
        ? taskRes.data.versions.map(v => v.version)
        : (((cached && cached.versions) || []).map(v => v.version));
      targetVersion = nextSemver(usedVersions, version);
      defn = Object.assign({}, defn, { task_id: defn.task_id || taskId, version: targetVersion });
      status = 'draft';
    }
  }
  const currentVersion = copyMode ? targetVersion : version;
  const editable = mode !== 'view';
  const isDraft = status === 'draft';
  const isPublished = status === 'published';
  const isDeprecated = status === 'deprecated';
  const isImmutable = mode === 'view' && (isPublished || isDeprecated);
  const initialText = mode === 'create' ? JSON.stringify(TASK_TPL_LOG, null, 2) : JSON.stringify(defn, null, 2);
  const title = mode === 'create'
    ? 'New Task'
    : copyMode
      ? `Edit Task | ${taskId}@${sourceVersion}`
      : (editable ? `Edit Draft | ${taskId}@${version}` : `View Task | ${taskId}@${version}${STATUS_LABELS[status] ? ' (' + STATUS_LABELS[status] + ')' : ''}`);
  const subtitle = mode === 'create'
    ? 'After saving, status is draft; click Publish when done to make it runnable'
    : copyMode
      ? `${STATUS_LABELS[sourceStatus] || sourceStatus} ${taskId}@${sourceVersion} is immutable; editing a copy saved as new draft ${taskId}@${targetVersion} (Save Draft creates it, Publish makes it live)`
      : isImmutable
        ? `${STATUS_LABELS[status] || status} | ${taskId}@${version} | Read-only inspector. Use Edit in the list to edit a copy as a new draft version.`
        : `${STATUS_LABELS[status] || status} | ${taskId}@${version}`;
  const primaryPublishLabel = (mode === 'create' || copyMode) ? 'Save and Publish' : 'Publish';

  let modalRef = null;
  const footerButtons = [];
  if (mode === 'create' || editable) {
    footerButtons.push(`<button class="btn ghost" data-copy-editor type="button">Copy JSON</button>`);
    footerButtons.push(`<span class="spacer"></span>`);
    footerButtons.push(`<button class="btn ghost" data-cancel type="button">Cancel</button>`);
    footerButtons.push(`<button class="btn" id="saveDraftBtn" type="button">Save Draft</button>`);
    footerButtons.push(`<button class="btn primary" id="publishBtn" type="button">${primaryPublishLabel}</button>`);
  } else if (isImmutable) {
    footerButtons.push(`<button class="btn ghost" id="toggleTaskViewBtn" type="button">View JSON</button>`);
    footerButtons.push(`<button class="btn ghost" data-copy-editor type="button">Copy JSON</button>`);
    footerButtons.push(`<button class="btn ghost" id="downloadTaskBtn" type="button">Download JSON</button>`);
    footerButtons.push(`<span class="spacer"></span>`);
    if (isPublished) {
      footerButtons.push(`<button class="btn warn" id="deprecateFromViewBtn" type="button">Deprecate</button>`);
      footerButtons.push(`<button class="btn primary" id="runFromViewBtn" type="button">${icon('play', 12)} Run Task</button>`);
    } else {
      footerButtons.push(`<span class="badge st-deprecated"><i class="dot"></i>Deprecated, cannot run</span>`);
    }
    footerButtons.push(`<button class="btn ghost" data-cancel type="button">Close</button>`);
  } else {
    footerButtons.push(`<button class="btn ghost" data-copy-editor type="button">Copy JSON</button>`);
    footerButtons.push(`<button class="btn ghost" id="downloadTaskBtn" type="button">Download JSON</button>`);
    footerButtons.push(`<span class="spacer"></span>`);
    footerButtons.push(`<button class="btn ghost" data-cancel type="button">Close</button>`);
  }
  const editorHintText = copyMode
    ? `New draft ${taskId}@${targetVersion} copied from ${sourceVersion} - Save Draft to create it`
    : isImmutable
      ? (isDeprecated ? 'Deprecated version: read-only, cannot run' : 'Published version: read-only, immutable')
      : (editable ? 'Save draft or publish after editing' : 'This version is read-only');

  const toolbar = `
    <div class="toolbar">
      ${mode === 'create' ? `<select class="select sm" id="tplSelect" title="Select template">
        <option value="log">Template: basic log task (API)</option>
        ${Object.keys(responseSamples).map(m=>`<option value="${m}">Webhook: ${m}${['sse','stream'].includes(m)?' (response_kit)':''}</option>`).join('')}
        <option value="webhook">Template: log + Response Task (Webhook)</option>
      </select>` : ''}
      <button class="btn ghost sm" id="fmtTaskBtn" type="button">Format</button>
      <button class="btn ghost sm" id="validateDraftBtn" type="button">Validate Draft</button>
      <button class="btn ghost sm" id="validatePublishBtn" type="button">Validate Publish</button>
      <span class="spacer"></span>
      <span class="template-hint" id="editorHint">${esc(editorHintText)}</span>
    </div>`;
  const jsonEditor = `${toolbar}
    <textarea id="taskJson" class="code-editor" spellcheck="false" ${editable ? '' : 'readonly'}>${esc(initialText)}</textarea>`;
  const structuredView = isImmutable ? taskReadonlyFormHtml(defn, versionDetail) : '';
  const body = `
    <div id="taskRoForm" class="${isImmutable ? '' : 'hidden'}">${structuredView}</div>
    <div id="jsonEditorWrap" class="${isImmutable ? 'hidden' : ''}">${jsonEditor}</div>
    <div id="taskEditorMsg" class="editor-msg"></div>
    <div class="modal-actions">${footerButtons.join('')}</div>`;

  modalRef = taskPanel({initialText,
    title, subtitle, size: 'xl', body,
    onMount(bodyEl, close) {
      const ta = $('#taskJson', bodyEl);
      const msgEl = $('#taskEditorMsg', bodyEl);
      /* Copy mode starts as an unsaved new version: the first Save Draft POSTs
         the copied definition (creating the new draft), later saves PUT it. */
      let exists = mode !== 'create' && !copyMode;
      let createdPublished = false;

      if (isImmutable) {
        bindTaskReadonlyView(bodyEl, { taskId, version, defn, versionDetail, status, close });
        updateTaskDatalist();
        return;
      }

      function setMsg(html) { msgEl.innerHTML = html; }
      function parseEditor() {
        try {
          const val = JSON.parse(ta.value);
          if (!val || typeof val !== 'object' || Array.isArray(val)) {
            setMsg('<div class="validation-box error"><div class="v-title">JSON Format error</div><div>Task definition must be a JSON object</div></div>');
            return null;
          }
          return val;
        } catch (e) {
          setMsg(`<div class="validation-box error"><div class="v-title">JSON parse failed</div><div>${esc(e.message)}</div></div>`);
          return null;
        }
      }
      function populate(def) { ta.value = JSON.stringify(def, null, 2); ta.dispatchEvent(new Event('input',{bubbles:true})); setMsg(''); }

      $('#fmtTaskBtn', bodyEl).addEventListener('click', () => {
        const v = parseEditor();
        if (v) { populate(v); setMsg('<div class="validation-box success"><div class="v-title">Formatted JSON</div></div>'); }
      });
      const tplSel = $('#tplSelect', bodyEl);
      if (tplSel) tplSel.addEventListener('change', () => { populate(responseSamples[tplSel.value] ? responseTask(tplSel.value) : tplSel.value === 'webhook' ? TASK_TPL_WEBHOOK : TASK_TPL_LOG); });

      const copyBtn = $('[data-copy-editor]', bodyEl);
      if (copyBtn) copyBtn.addEventListener('click', () => copyText(ta.value, 'Task definition JSON copied'));
      const cancelBtn = $('[data-cancel]', bodyEl);
      if (cancelBtn) cancelBtn.addEventListener('click', close);
      const downloadBtn = $('#downloadTaskBtn', bodyEl);
      if (downloadBtn) downloadBtn.addEventListener('click', () => {
        const v = parseEditor();
        if (!v) return;
        downloadJson(`${v.task_id || 'task'}_${v.version || '0.0.0'}.json`, v);
        toast('Task definition downloaded JSON', 'success');
      });

      async function validateCurrent(validateMode) {
        const v = parseEditor();
        if (!v) return;
        setMsg(`<div class="validation-box"><div class="v-title"><span class="spinner"></span> Validating (${esc(validateMode)})...</div></div>`);
        const res = await api('POST', `/tasks/validate?mode=${encodeURIComponent(validateMode)}`, { body: v });
        if (res.ok) {
          setMsg(`<div class="validation-box success"><div class="v-title">Validation passed (${esc(validateMode)})</div><div>Definition is valid${validateMode === 'publish' ? '; ready to publish' : '; can be saved as a draft'}. </div></div>`);
          toast(`Validation passed (${validateMode})`, 'success', 2000);
        } else {
          const err = errorOf(res);
          setMsg(errorBoxHtml(err, `Validation failed (${validateMode})`));
        }
      }
      $('#validateDraftBtn', bodyEl).addEventListener('click', () => validateCurrent('draft'));
      $('#validatePublishBtn', bodyEl).addEventListener('click', () => validateCurrent('publish'));

      const tab=wb.active;
      let saving=false;
      tab.save=saveDraft;
      async function saveDraft(showToast=true){
        if(saving||ta.readOnly)return null;
        saving=true;
        try{return await submitDraft(showToast);}finally{saving=false;}
      }
      async function submitDraft(showToast) {
        const submitted=ta.value;
        const v = parseEditor();
        if (!v) return null;
        const creating = !exists;
        const tid = v.task_id || taskId;
        const ver = v.version || currentVersion;
        let res;
        if (creating) {
          res = await api('POST', '/tasks', { body: v });
          if (res.ok) {
            exists = true;
            const hint = $('#editorHint', bodyEl);
            if (hint) hint.textContent = copyMode ? `New draft saved: ${tid}@${ver} (copied from ${sourceVersion})` : `Draft saved: ${tid}@${ver}`;
          }
        } else {
          if(!await checkDraft(tab,v)||submitted!==ta.value)return null;
          res = await api('PUT', `/tasks/${encodeURIComponent(tid)}/versions/${encodeURIComponent(ver)}`, { body: v });
        }
        if (res.ok) {
          tab.identity=['edit',tid,ver];tab.label='edit '+tid+'@'+ver;tab.base=v;
          if(submitted===ta.value){tab.dirty=false;forgetDraft(tab);delete tab.raw;}
          else storeDraft(tab);
          tabBar();
          unhideVersionInDebugger(tid, ver);
          if (showToast) toast(creating && copyMode ? `New draft version ${tid}@${ver} created` : 'Draft saved', 'success');
          setMsg(creating && copyMode
            ? `<div class="validation-box success"><div class="v-title">New draft version ${esc(ver)} created</div><div>Copied from ${esc(sourceVersion)} (${esc(sourceStatus)}); keep editing, or click Publish to make it live.</div></div>`
            : '<div class="validation-box success"><div class="v-title">Draft saved</div><div>status is draft; keep editing, or click Publish to make it runnable.</div></div>');
          loadTasks(true);
          return submitted===ta.value?res.data:null;
        }
        const err = errorOf(res);
        setMsg(errorBoxHtml(err, 'Save failed'));
        return null;
      }

      const saveBtn = $('#saveDraftBtn', bodyEl);
      if (saveBtn) saveBtn.addEventListener('click', async () => {
        saveBtn.disabled = true;
        try { await saveDraft(true); } finally { saveBtn.disabled = false; }
      });

      const publishBtn = $('#publishBtn', bodyEl);
      if (publishBtn) publishBtn.addEventListener('click', async () => {
        const v = parseEditor();
        if (!v) return;
        if (!exists) {
          // Need to create draft first
          publishBtn.disabled = true;
          publishBtn.innerHTML = '<span class="spinner"></span> Publishing...';
          const saved = await saveDraft(false);
          if (!saved) { publishBtn.disabled = false; publishBtn.textContent = primaryPublishLabel; return; }
          const tid = v.task_id, ver = v.version;
          // publish existing task id/version (saved data shape may be version detail or task summary)
          let publishRes = await api('POST', `/tasks/${encodeURIComponent(tid)}/versions/${encodeURIComponent(ver)}/publish`, { body: {} });
          publishBtn.disabled = false;
          publishBtn.textContent = primaryPublishLabel;
          if (publishRes.ok) {
            createdPublished = true;
            unhideVersionInDebugger(tid, ver);
            toast(copyMode ? `New version ${tid}@${ver} published` : `Created and published ${tid}@${ver}`, 'success');
            close();
            loadTasks(true);
          } else {
            const err = errorOf(publishRes);
            setMsg('<div class="validation-box success"><div class="v-title">Draft saved, but publishing failed</div><div>Edit and try publishing again.</div></div>' + errorBoxHtml(err, 'Publish failed'));
          }
          return;
        }
        // existing draft: save current editor content first, then publish
        publishBtn.disabled = true;
        publishBtn.innerHTML = '<span class="spinner"></span> Publishing...';
        const saved = await saveDraft(false);
        if (!saved) { publishBtn.disabled = false; publishBtn.textContent = primaryPublishLabel; return; }
        const tid = v.task_id || taskId;
        const ver = v.version || currentVersion;
        const publishRes = await api('POST', `/tasks/${encodeURIComponent(tid)}/versions/${encodeURIComponent(ver)}/publish`, { body: {} });
        publishBtn.disabled = false;
        publishBtn.textContent = 'Publish';
        if (publishRes.ok) {
          unhideVersionInDebugger(tid, ver);
          toast(`Published ${tid}@${ver}`, 'success');
          close();
          loadTasks(true);
        } else {
          const err = errorOf(publishRes);
          setMsg('<div class="validation-box success"><div class="v-title">Draft saved, but publishing failed</div><div>Edit and try publishing again.</div></div>' + errorBoxHtml(err, 'Publish failed'));
        }
      });

      const runFromView = $('#runFromViewBtn', bodyEl);
      if (runFromView) runFromView.addEventListener('click', () => {
        const tid = defn.task_id || taskId;
        const ver = defn.version || version;
        close();
        openRunDialog(tid, ver);
      });
      const deprecateBtn = $('#deprecateFromViewBtn', bodyEl);
      if (deprecateBtn) deprecateBtn.addEventListener('click', async () => {
        close();
        await handleDeprecateTask(taskId, version);
      });
      void createdPublished;
    }
  });
  updateTaskDatalist();
}

/* ================================================================== */
/* Read-only Task view (published / deprecated versions)               */
/*                                                                     */
/* Published and deprecated versions are immutable in DuraCron (409  */
/* TASK_VERSION_IMMUTABLE), so editing them happens through the copy   */
/* flow: "Edit" in the version list opens an editable copy saved as a  */
/* new draft version. This view is the read-only inspector: the server */
/* definition rendered as a structured form (View JSON shows the exact */
/* JSON), with Validate, Copy, Download, Run and Deprecate available.  */
/* ================================================================== */
function taskReadonlyFormHtml(def, detail) {
  const d = def && typeof def === 'object' ? def : {};
  const settingTriggerTypes = Array.isArray(d.settings && d.settings.trigger_types) ? d.settings.trigger_types : null;
  const triggerTypes = Array.isArray(d.trigger_types) ? d.trigger_types : (settingTriggerTypes || []);
  const timeout = (d.settings && d.settings.timeout !== undefined && d.settings.timeout !== null) ? String(d.settings.timeout) : '';
  const status = detail && detail.status;
  /* "readonly" (not "disabled") keeps the values selectable/copyable and the
     inputs focusable (focus allows horizontal scrolling of long values). */
  const readOnlyAttrs = 'readonly aria-readonly="true"';
  const roInput = (value) => `<input class="input ro-input" value="${esc(value === undefined || value === null ? '' : String(value))}" ${readOnlyAttrs}>`;
  const nodes = Array.isArray(d.nodes) ? d.nodes : [];
  const edges = Array.isArray(d.edges) ? d.edges : [];
  const schemaProps = (d.input_schema && typeof d.input_schema === 'object' && d.input_schema.properties && typeof d.input_schema.properties === 'object') ? Object.keys(d.input_schema.properties) : [];
  const required = (d.input_schema && Array.isArray(d.input_schema.required)) ? d.input_schema.required : [];
  const nodeRows = nodes.map(n => {
    const node = n && typeof n === 'object' ? n : {};
    const cfg = node.config && typeof node.config === 'object' ? node.config : {};
    let summary = '-';
    if (node.node_type === 'method') summary = `${cfg.method_id || '-'}@${cfg.method_version || '-'}`;
    else if (node.node_type === 'response') summary = `${cfg.body_mode || "json"} status ${cfg.status_code === undefined ? 200 : cfg.status_code}`;
    else if (node.node_type === 'end') {
      const mappings = cfg.output_mapping && typeof cfg.output_mapping === 'object' ? Object.keys(cfg.output_mapping) : [];
      summary = mappings.length ? `output_mapping: ${mappings.join(', ')}` : 'default output';
    } else if (node.node_type === 'subflow') summary = `${cfg.task_id || '-'}@${cfg.task_version || '-'}`;
    else if (node.node_type === 'loop') summary = cfg.items ? `items ${typeof cfg.items === 'string' ? cfg.items : JSON.stringify(cfg.items)}` : '-';
    else if (node.node_type && String(node.node_type).indexOf('condition.') === 0) summary = Array.isArray(cfg.branches) ? `${cfg.branches.length} branches` : '-';
    return `<tr>
      <td class="mono strong">${esc(node.node_id || '-')}</td>
      <td>${NODE_TYPE_LABELS[node.node_type] ? `<span class="badge st-info"><i class="dot"></i>${esc(NODE_TYPE_LABELS[node.node_type])}</span>` : `<span class="chip">${esc(node.node_type || '-')}</span>`}</td>
      <td>${esc(node.name || node.description || '-')}</td>
      <td class="mono">${esc(summary)}</td>
    </tr>`;
  }).join('');
  const nodesHtml = nodes.length
    ? `<div class="table-wrap"><table class="table">
        <thead><tr><th>Node ID</th><th>Type</th><th>Name</th><th>Config summary</th></tr></thead>
        <tbody>${nodeRows}</tbody></table></div>`
    : '<div class="table-empty">No nodes in this definition</div>';
  const edgesHtml = edges.length
    ? edges.map(e => `<span class="chip mono">${esc(e && e.source)} &rarr; ${esc(e && e.target)}${e && e.label ? ' (' + esc(e.label) + ')' : ''}</span>`).join('')
    : '<span class="small faint">No edges in this definition</span>';
  const inputsHtml = schemaProps.length
    ? schemaProps.map(k => `<span class="chip mono">${esc(k)}${required.includes(k) ? ' *' : ''}</span>`).join('')
    : '<span class="small faint">No input properties declared</span>';
  const noticeText = status === 'deprecated'
    ? 'Read-only inspector: this version is deprecated (retired) and cannot be edited, deleted or run in DuraCron. Use Edit in the version list to copy it into a new draft version.'
    : 'Read-only inspector: this version is published and immutable and cannot be edited or deleted in DuraCron. Use Edit in the version list to copy it into a new draft version.';
  const metaBits = [];
  if (detail && detail.definition_hash) metaBits.push(`<span class="mono break" style="max-width:100%" title="${esc(detail.definition_hash)}">definition_hash ${esc(detail.definition_hash)}</span>`);
  if (status === 'published' && detail && detail.published_at) metaBits.push(`<span>Published at ${esc(fmtDate(detail.published_at))}</span>`);
  if (status === 'deprecated' && detail && detail.deprecated_at) metaBits.push(`<span>Deprecated at ${esc(fmtDate(detail.deprecated_at))}</span>`);
  if (detail && detail.updated_at) metaBits.push(`<span>Updated ${esc(fmtShortTime(detail.updated_at))}</span>`);
  return `
    <div class="ro-banner">
      <div class="ro-banner-ico">${icon('lock', 15)}</div>
      <div class="ro-banner-text">
        <strong>${esc(noticeText)}</strong>
        <div class="small muted">The fields below follow the request JSON structure and are shown read-only. <strong>View JSON</strong> shows the exact definition; <strong>Edit</strong> in the version list copies it into a new editable draft version.</div>
      </div>
      ${status ? badge(status) : ''}
    </div>
    <div class="chip-row">${metaBits.join('')}</div>
    <div class="form-grid ro-grid">
      <div class="field">
        <label>name</label>
        ${roInput(d.name)}
      </div>
      <div class="field">
        <label>status</label>
        ${roInput(STATUS_LABELS[status] || status || '-')}
      </div>
      <div class="field">
        <label>task_id</label>
        ${roInput(d.task_id)}
      </div>
      <div class="field">
        <label>version</label>
        ${roInput(d.version)}
      </div>
      <div class="field full">
        <label>description</label>
        <textarea class="textarea ro-textarea" rows="2" ${readOnlyAttrs}>${esc(d.description || '')}</textarea>
      </div>
      <div class="field">
        <label>entry_node_id</label>
        ${roInput(d.entry_node_id)}
      </div>
      <div class="field">
        <label>settings.timeout (seconds)</label>
        ${roInput(timeout)}
      </div>
      <div class="field full">
        <label>trigger_types</label>
        <div class="chip-row">
          ${ALL_TRIGGER_TYPES.map(t => `<span class="chip${triggerTypes.includes(t) ? ' trig-on' : ' trig-off'}">${esc(TRIGGER_LABELS[t] || t)}${triggerTypes.includes(t) ? '' : ' (not allowed)'}</span>`).join('')}
        </div>
      </div>
      <div class="field full">
        <label>input_schema properties <span class="faint">(* = required)</span></label>
        <div class="chip-row">${inputsHtml}</div>
      </div>
      <div class="field full">
        <label>nodes (${nodes.length})</label>
        <div class="ro-table">${nodesHtml}</div>
      </div>
      <div class="field full">
        <label>edges (${edges.length})</label>
        <div class="chip-row">${edgesHtml}</div>
      </div>
      <div class="field full">
        <div class="row gap-6 small muted ro-foot">${icon('info', 13)}<span>Fields not shown in this form (for example <code>settings</code>, <code>output_schema</code>, <code>metadata</code>, full node <code>config</code>) are available in <strong>View JSON</strong> and via the API.</span></div>
      </div>
    </div>`;
}

function bindTaskReadonlyView(bodyEl, { taskId, version, defn, versionDetail, status, close }) {
  const formWrap = $('#taskRoForm', bodyEl);
  const jsonWrap = $('#jsonEditorWrap', bodyEl);
  const toggleBtn = $('#toggleTaskViewBtn', bodyEl);
  let jsonMode = false;
  function applyMode() {
    if (formWrap) formWrap.classList.toggle('hidden', jsonMode);
    if (jsonWrap) jsonWrap.classList.toggle('hidden', !jsonMode);
    if (toggleBtn) toggleBtn.textContent = jsonMode ? 'Structured View' : 'View JSON';
  }
  if (toggleBtn) toggleBtn.addEventListener('click', () => { jsonMode = !jsonMode; applyMode(); });
  applyMode();

  // Read-only helpers: Validate, Copy, Download, Run and Deprecate stay available.
  const fmtBtn = $('#fmtTaskBtn', bodyEl);
  if (fmtBtn) fmtBtn.addEventListener('click', () => {
    jsonMode = true; applyMode();
    try {
      $('#taskJson', bodyEl).value = JSON.stringify(JSON.parse($('#taskJson', bodyEl).value), null, 2);
      $('#taskEditorMsg', bodyEl).innerHTML = '<div class="validation-box success"><div class="v-title">Formatted JSON</div></div>';
    } catch (e) {
      $('#taskEditorMsg', bodyEl).innerHTML = `<div class="validation-box error"><div class="v-title">JSON parse failed</div><div>${esc(e.message)}</div></div>`;
    }
  });
  async function validateCurrent(validateMode) {
    const msgEl = $('#taskEditorMsg', bodyEl);
    msgEl.innerHTML = `<div class="validation-box"><div class="v-title"><span class="spinner"></span> Validating (${esc(validateMode)})...</div></div>`;
    const res = await api('POST', `/tasks/validate?mode=${encodeURIComponent(validateMode)}`, { body: defn });
    if (res.ok) {
      msgEl.innerHTML = `<div class="validation-box success"><div class="v-title">Validation passed (${esc(validateMode)})</div></div>`;
      toast(`Validation passed (${validateMode})`, 'success', 2000);
    } else {
      msgEl.innerHTML = errorBoxHtml(errorOf(res), `Validation failed (${validateMode})`);
    }
  }
  const vd = $('#validateDraftBtn', bodyEl);
  if (vd) vd.addEventListener('click', () => validateCurrent('draft'));
  const vp = $('#validatePublishBtn', bodyEl);
  if (vp) vp.addEventListener('click', () => validateCurrent('publish'));
  const copyBtn = $('[data-copy-editor]', bodyEl);
  if (copyBtn) copyBtn.addEventListener('click', () => copyText($('#taskJson', bodyEl).value, 'Task definition JSON copied'));
  const cancelBtn = $('[data-cancel]', bodyEl);
  if (cancelBtn) cancelBtn.addEventListener('click', close);
  const downloadBtn = $('#downloadTaskBtn', bodyEl);
  if (downloadBtn) downloadBtn.addEventListener('click', () => {
    downloadJson(`${defn.task_id || taskId}_${defn.version || version}.json`, defn);
    toast('Task definition JSON downloaded', 'success');
  });
  const runBtn = $('#runFromViewBtn', bodyEl);
  if (runBtn) runBtn.addEventListener('click', () => {
    close();
    openRunDialog(defn.task_id || taskId, defn.version || version);
  });
  const deprecateBtn = $('#deprecateFromViewBtn', bodyEl);
  if (deprecateBtn) deprecateBtn.addEventListener('click', async () => {
    close();
    await handleDeprecateTask(taskId, version);
  });
  void versionDetail;
  void status;
}

function updateTaskDatalist() {
  state.tasksDatalist = (state.tasksCache || []).map(t => ({ task_id: t.task_id, versions: t.versions || [] }));
}

/* ================================================================== */
/* Run task dialog                                                     */
/* ================================================================== */
async function openRunDialog(taskId, version) {
  const detail = await api('GET', `/tasks/${encodeURIComponent(taskId)}/versions/${encodeURIComponent(version)}`, { log: false });
  let defn = null;
  if (detail.ok && detail.data) defn = detail.data.definition;
  if (!detail.ok) { showErrorModal(detail, { title: 'Failed to read Task definition' }); return; }
  const schema = defn && defn.input_schema ? defn.input_schema : {};
  const sample = sampleFromSchema(schema);
  const sampleText = JSON.stringify(sample, null, 2);
  const triggers = (defn && (defn.trigger_types || (defn.settings && defn.settings.trigger_types))) || ['api'];
  showModal({
    title: 'Run Task', subtitle: `${taskId}@${version}`, size: 'md',
    body: `
      <div class="row wrap gap-6" style="margin-bottom:10px">
        <span class="small muted">Allowed trigger types:</span>${(Array.isArray(triggers) ? triggers : [triggers]).map(x => `<span class="chip">${esc(x)}</span>`).join('')}
        <span class="small muted">will be created with <code>trigger_source=api</code> Create Run</span>
      </div>
      <div class="field">
        <label>Input JSON(Run input, must be an object)</label>
        <textarea id="runInput" class="textarea" rows="8" spellcheck="false" placeholder='{"message": "hello"}'>${esc(sampleText)}</textarea>
        <div class="hint">Sample input generated from input_schema ; edit as needed. Empty means <code>{}</code>. </div>
      </div>
      <div class="field" style="margin-top:12px">
        <label>Idempotency key Idempotency-Key (optional)</label>
        <input id="runIdemKey" class="input" placeholder="same Key + same input returns the existing Run (200 duplicate=true)" maxlength="255">
      </div>
      <details style="margin-top:10px">
        <summary class="small muted" style="cursor:pointer">View input_schema</summary>
        <div style="margin-top:6px">${jsonBlock(schema, 'short')}</div>
      </details>
      <div id="runDialogMsg" class="editor-msg"></div>
      <div id="runDialogResult"></div>
      <div class="modal-actions">
        <button class="btn ghost" data-cancel type="button">Cancel</button>
        <button class="btn primary" id="runSubmitBtn" type="button">${icon('play', 12)} Create Run</button>
      </div>`,
    onMount(body, close) {
      $('[data-cancel]', body).addEventListener('click', close);
      const btn = $('#runSubmitBtn', body);
      async function doRun() {
        const raw = $('#runInput', body).value.trim();
        let input = {};
        if (raw) {
          try { input = JSON.parse(raw); } catch (e) {
            $('#runDialogMsg', body).innerHTML = `<div class="validation-box error"><div class="v-title">Input JSON parse failed</div><div>${esc(e.message)}</div></div>`;
            return;
          }
        }
        if (!input || typeof input !== 'object' || Array.isArray(input)) {
          $('#runDialogMsg', body).innerHTML = '<div class="validation-box error"><div class="v-title">Invalid input</div><div>Run input must be a JSON object (not an array or primitive)</div></div>';
          return;
        }
        const idemKey = $('#runIdemKey', body).value.trim();
        const headers = idemKey ? { 'Idempotency-Key': idemKey } : {};
        btn.disabled = true;
        btn.innerHTML = '<span class="spinner"></span> Creating...';
        $('#runDialogMsg', body).innerHTML = '';
        const res = await api('POST', `/tasks/${encodeURIComponent(taskId)}/versions/${encodeURIComponent(version)}/run`, { body: { input }, headers });
        btn.disabled = false;
        btn.innerHTML = `${icon('play', 12)} Create Run`;
        if (res.ok && res.data && res.data.run) {
          const run = res.data.run;
          const dup = !!res.data.duplicate;
          const status = res.status;
          $('#runDialogMsg', body).innerHTML = `<div class="validation-box ${dup ? '' : 'success'}">
            <div class="v-title">${dup ? 'Idempotent replay: returning existing Run' : 'Run created'} ${status === 201 ? '<span class="badge st-success"><i class="dot"></i>201</span>' : '<span class="badge st-pending"><i class="dot"></i>200</span>'}</div>
            <div>Run ID:<span class="mono">${esc(run.run_id)}</span> | Status ${badge(run.status)}${res.data.idempotency ? ` | Idempotency key <span class="mono">${esc(res.data.idempotency.scope)}:${esc(res.data.idempotency.key)}</span>` : ''}</div>
          </div>`;
          $('#runDialogResult', body).innerHTML = `<div class="row mt-12 wrap">
            <button class="btn primary" id="openCreatedRunBtn" type="button">Open Run Monitoring</button>
            <button class="btn ghost" id="createAnotherBtn" type="button">Run another</button>
            <span class="small muted">You can also close this dialog and find the Run in Execution Queue /  / Runs</span>
          </div>`;
          $('#openCreatedRunBtn', body).addEventListener('click', () => { close(); if (state.view !== 'queue' && state.view !== 'runs' && state.view !== 'overview') setView('queue'); openRunDrawer(run.run_id); });
          $('#createAnotherBtn', body).addEventListener('click', () => { $('#runDialogMsg', body).innerHTML = ''; $('#runDialogResult', body).innerHTML = ''; });
          toast(dup ? 'Idempotent replay: returning existing Run' : 'Run created', dup ? 'info' : 'success');
          if (state.currentRefresh) { try { state.currentRefresh(); } catch (e) { /* ignore */ } }
        } else {
          const err = errorOf(res);
          $('#runDialogMsg', body).innerHTML = errorBoxHtml(err, 'Create Run Failed');
        }
      }
      btn.addEventListener('click', doRun);
      $('#runInput', body).addEventListener('keydown', (e) => {
        if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') { e.preventDefault(); doRun(); }
      });
    }
  });
}

/* ================================================================== */
/* Single-node test dialog                                             */
/* ================================================================== */
async function openNodeTestDialog(taskId, version, method=null) {
  const detail = await api('GET', `/tasks/${encodeURIComponent(taskId)}/versions/${encodeURIComponent(version)}`, { log: false });
  if (!detail.ok) { showErrorModal(detail, { title: 'Failed to read Task definition' }); return; }
  const defn = (detail.data && detail.data.definition) || {};
  const methodNodes = (Array.isArray(defn.nodes) ? defn.nodes : []).filter(n => n && n.node_type === 'method' && (!method || (n.config?.method_id===method.method_id && n.config?.method_version===method.version)));
  if(method && !methodNodes.length){
    if(confirm('No matching method node. Open Task editor?'))openTaskEditor({mode:detail.data.status==='draft'?'edit':'copy',taskId,version});
    return;
  }
  if (!methodNodes.length) {
    showModal({
      title: 'Node Test', subtitle: `${taskId}@${version}`, size: 'md',
      body: '<div class="alert warn"><div>This Task version has no <code>method</code> nodes. Node test only supports method nodes.</div></div><div class="modal-actions"><button class="btn primary" data-close-only type="button">Close</button></div>',
      onMount(body, close) { $('[data-close-only]', body).addEventListener('click', close); }
    });
    return;
  }
  const initialNode = methodNodes[0];
  const initialInputs = JSON.stringify((initialNode.config && initialNode.config.inputs) || {}, null, 2);
  showModal({
    title: 'Node Test', subtitle: `${taskId}@${version} | POST /api/v1/tasks/{task_id}/versions/{version}/nodes/{node_id}/test`,
    size: 'lg',
    body: `
      <div class="form-grid">
        <div class="field full">
          <label>Method node (node_id)</label>
          <select class="select" id="nodeTestNode">
            ${methodNodes.map(n => {
              const c = n.config || {};
              return `<option value="${esc(n.node_id)}">${esc(n.node_id)} | ${esc(c.method_id || '-')}@${esc(c.method_version || '-')}${n.name ? ' - ' + esc(n.name) : ''}</option>`;
            }).join('')}
          </select>
          <div class="hint">Node test executes the method once synchronously with DuraCron timeout (<code>ENGINE_NODE_TEST_TIMEOUT_SECONDS</code>) and does not create a Run.</div>
        </div>
        <div class="field full">
          <label>Inputs JSON(inputs, must be an object; defaults to this node's configured inputs)</label>
          <textarea class="textarea" id="nodeTestInputs" rows="8" spellcheck="false">${esc(initialInputs)}</textarea>
        </div>
        <div class="field full">
          <label class="check-label"><input type="checkbox" id="nodeTestSideEffects"> allow_side_effects (required when the method is side-effecting)</label>
        </div>
      </div>
      <div id="nodeTestMsg" class="editor-msg"></div>
      <div id="nodeTestResult" class="mt-12"></div>
      <div class="modal-actions">
        <button class="btn ghost" data-cancel type="button">Cancel</button>
        <button class="btn primary" id="nodeTestRunBtn" type="button">${icon('play', 12)} Execute Node</button>
      </div>`,
    onMount(body, close) {
      $('[data-cancel]', body).addEventListener('click', close);
      const nodeSel = $('#nodeTestNode', body);
      const inputsEl = $('#nodeTestInputs', body);
      nodeSel.addEventListener('change', () => {
        const node = methodNodes.find(n => n.node_id === nodeSel.value);
        inputsEl.value = JSON.stringify(((node && node.config && node.config.inputs) || {}), null, 2);
      });
      const btn = $('#nodeTestRunBtn', body);
      btn.addEventListener('click', async () => {
        const msgEl = $('#nodeTestMsg', body);
        const resultEl = $('#nodeTestResult', body);
        msgEl.innerHTML = '';
        let inputs = {};
        const raw = inputsEl.value.trim();
        if (raw) {
          try { inputs = JSON.parse(raw); } catch (e) {
            msgEl.innerHTML = `<div class="validation-box error"><div class="v-title">Inputs JSON parse failed</div><div>${esc(e.message)}</div></div>`;
            return;
          }
        }
        if (!inputs || typeof inputs !== 'object' || Array.isArray(inputs)) {
          msgEl.innerHTML = '<div class="validation-box error"><div class="v-title">Invalid inputs</div><div>Inputs must be a JSON object</div></div>';
          return;
        }
        btn.disabled = true;
        if($('#nodeTestSideEffects',body).checked&&!confirm('Allow this test to cause side effects?')){btn.disabled=false;return;}
        btn.innerHTML = '<span class="spinner"></span> Executing...';
        const res = await api('POST', `/api/v1/tasks/${encodeURIComponent(taskId)}/versions/${encodeURIComponent(version)}/nodes/${encodeURIComponent(nodeSel.value)}/test`, {
          body: { inputs, allow_side_effects: $('#nodeTestSideEffects', body).checked },
          timeout: 65000
        });
        btn.disabled = false;
        btn.innerHTML = `${icon('play', 12)} Execute Node`;
        if (!res.ok) {
          msgEl.innerHTML = errorBoxHtml(errorOf(res), 'Node test failed');
          return;
        }
        const data = res.data || {};
        const statusBadge = badge(data.status || (data.error ? 'failed' : 'success'));
        msgEl.innerHTML = `<div class="validation-box ${data.status === 'success' || data.status === 'ok' ? 'success' : 'error'}">
          <div class="v-title">Node test result: ${esc(String(data.status || '-'))} ${statusBadge}</div>
          <div class="small">Duration ${esc(fmtDuration(data.duration_ms))}${data.error ? ` | Error ${esc(data.error.code || '')}: ${esc(data.error.message || '')}` : ''}</div>
        </div>`;
        resultEl.innerHTML = jsonBlock(data, 'tall');
      });
    }
  });
}

function taskHelp(message) {
  const id = uid();
  return `<button class="task-help" type="button" aria-label="Help: ${esc(message)}" popovertarget="${id}">?</button><span popover class="task-tip" id="${id}">${esc(message)}</span>`;
}
document.addEventListener('toggle', e => {
  const tip = e.target;
  if (e.newState !== 'open' || !tip.matches?.('.task-tip')) return;
  const rect = tip.previousElementSibling.getBoundingClientRect();
  tip.style.left = Math.max(6, Math.min(rect.left, innerWidth - tip.offsetWidth - 8)) + 'px';
  tip.style.top = (rect.bottom + tip.offsetHeight + 10 < innerHeight ? rect.bottom + 6 : Math.max(6, rect.top - tip.offsetHeight - 6)) + 'px';
}, true);
