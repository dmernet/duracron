/* Examples: bundled example plugin ZIPs and example Tasks */
'use strict';

function exampleTriggerChips(task) {
  const types = Array.isArray(task.trigger_types) ? task.trigger_types : [];
  return types.length ? types.map(t => triggerBadge(t)).join(' ') : '<span class="muted">-</span>';
}

function renderExamplesPage(root, catalog) {
  const plugins = Array.isArray(catalog.plugins) ? catalog.plugins : [];
  const tasks = Array.isArray(catalog.tasks) ? catalog.tasks : [];
  const pluginCards = plugins.length ? plugins.map(p => `
    <div class="card">
      <div class="card-head">
        <div class="card-title">${icon('plugins', 15)} ${esc(p.name)}</div>
        <span class="card-sub mono">${esc(p.plugin_id)}@${esc(p.version)}</span>
      </div>
      <div class="card-body">
        <p class="muted small">${esc(p.description || '')}</p>
        <div class="row wrap gap-6">${(p.methods || []).map(m => `<span class="chip mono">${esc(m.method_id)}${m.version ? '@' + esc(m.version) : ''}</span>`).join('')}</div>
        <div class="row wrap gap-8 mt-12">
          <button class="btn primary sm" type="button" data-example-download="${esc(p.plugin_id)}" data-example-filename="${esc(p.filename || '')}">${icon('download', 14)} Download ZIP</button>
          <button class="btn ghost sm" type="button" data-example-goto="plugins">Open Plugins to upload</button>
        </div>
      </div>
    </div>`).join('') : '<div class="table-empty">No example plugins found</div>';

  const taskRows = tasks.length ? tasks.map((t, i) => `
    <tr>
      <td><span class="mono">${esc(t.task_id)}@${esc(t.version)}</span></td>
      <td>${esc(t.name)}</td>
      <td>${exampleTriggerChips(t)}</td>
      <td>${t.requires_plugin ? `<span class="chip mono">${esc(t.requires_plugin)}</span>` : '<span class="muted">-</span>'}</td>
      <td class="small muted">${esc(t.description || '')}</td>
      <td class="actions">
        <button class="btn sm" type="button" data-example-task="create" data-idx="${i}">Create draft</button>
        <button class="btn sm ghost" type="button" data-example-task="copy" data-idx="${i}">Copy JSON</button>
        <button class="btn sm ghost" type="button" data-example-task="download" data-idx="${i}">Download JSON</button>
      </td>
    </tr>`).join('') : '<tr><td colspan="6"><div class="table-empty">No example Tasks found</div></td></tr>';

  root.innerHTML = `
    <div class="page-head">
      <div>
        <h1 class="page-title">Examples</h1>
        <p class="page-sub">Bundled example plugins and Tasks for manual testing. Download a plugin ZIP and upload it on the Plugins page, or create a draft from an example Task and run it from the Tasks page.</p>
      </div>
      <div class="page-actions">
        <button class="btn" id="examplesRefresh" type="button">${icon('refresh', 14)} Refresh</button>
      </div>
    </div>
    <div class="card">
      <div class="card-head">
        <div class="card-title">${icon('plugins', 15)} Example Plugins <span class="counter">${plugins.length}</span></div>
        <span class="card-sub">Each ZIP matches the uploadable layout expected by POST /plugins/upload</span>
      </div>
      <div class="card-body">
        <div class="examples-grid">${pluginCards}</div>
      </div>
    </div>
    <div class="card section-gap">
      <div class="card-head">
        <div class="card-title">${icon('tasks', 15)} Example Tasks <span class="counter">${tasks.length}</span></div>
        <span class="card-sub">Create draft saves the definition as a draft version; publish it from the Task editor or Tasks page</span>
      </div>
      <div class="card-body tight">
        <div class="table-wrap">
          <table class="table">
            <thead><tr><th>Task</th><th>Name</th><th>Triggers</th><th>Plugin</th><th>Description</th><th></th></tr></thead>
            <tbody>${taskRows}</tbody>
          </table>
        </div>
      </div>
    </div>`;

  $('#examplesRefresh', root).addEventListener('click', () => viewExamples(root, true));

  root.querySelectorAll('[data-example-goto]').forEach(btn => btn.addEventListener('click', () => {
    setView(btn.getAttribute('data-example-goto'));
  }));

  root.querySelectorAll('[data-example-download]').forEach(btn => btn.addEventListener('click', async () => {
    const pluginId = btn.getAttribute('data-example-download');
    const filename = btn.getAttribute('data-example-filename') || (pluginId + '.zip');
    btn.disabled = true;
    const res = await api('GET', `/api/v1/examples/plugins/${encodeURIComponent(pluginId)}/download`, { binary: true });
    btn.disabled = false;
    if (!res.ok || !res.blob) { showErrorModal(res, { title: 'Example plugin download failed' }); return; }
    downloadBlob(filename, res.blob);
    toast(`Downloaded ${filename}`, 'success');
  }));

  root.querySelectorAll('[data-example-task]').forEach(btn => btn.addEventListener('click', async () => {
    const action = btn.getAttribute('data-example-task');
    const task = tasks[Number(btn.getAttribute('data-idx'))];
    if (!task) return;
    if (action === 'copy') { copyText(JSON.stringify(task.definition, null, 2), `Copied ${task.task_id}@${task.version} JSON`); return; }
    if (action === 'download') { downloadJson(`${task.task_id}_${task.version}.json`, task.definition); toast('Task definition downloaded JSON', 'success'); return; }
    if (action === 'create') {
      btn.disabled = true;
      const res = await api('POST', '/tasks', { body: task.definition });
      btn.disabled = false;
      if (!res.ok) { showErrorModal(res, { title: 'Create draft failed' }); return; }
      state.tasksCache = null;
      toast(`Created draft ${task.task_id}@${task.version}`, 'success');
      openTaskEditor({ mode: 'edit', taskId: task.task_id, version: task.version });
    }
  }));
}

async function viewExamples(root, refresh = false) {
  if (state.view !== 'examples') return;
  if (!state.connected) {
    renderNotConnected(root, 'Examples', 'Download bundled example plugin ZIPs and inspect example Tasks.');
    return;
  }
  if (!refresh) patchHtml(root, '<div class="loading">Loading examples…</div>');
  const res = await api('GET', '/api/v1/examples', { log: true });
  if (state.view !== 'examples') return;
  if (!res.ok) {
    const err = errorOf(res);
    patchHtml(root, `<div class="page-head"><div><h1 class="page-title">Examples</h1><p class="page-sub">Bundled example plugins and Tasks for manual testing.</p></div></div>${errorBoxHtml(err, 'Failed to load examples')}`);
    return;
  }
  state.examplesCache = res.data || {};
  renderExamplesPage(root, state.examplesCache);
}
