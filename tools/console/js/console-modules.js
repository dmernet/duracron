/* DuraCron Console — native More pages, part 2: overview, queue, routes,
 * schedules, methods, plugins. */
'use strict';

const PLUGIN_STATUSES = ['uploaded', 'enabled', 'disabled', 'failed', 'uninstalled'];

function parseMaybeJson(v) {
  if (typeof v === 'string') {
    const s = v.trim();
    if (!s) return v;
    try { return JSON.parse(s); } catch (e) { return v; }
  }
  return v;
}

function splitTaskVersionValue(v) {
  const s = String(v || '');
  const i = s.indexOf('@');
  if (i < 0) return { task_id: s, version: '' };
  return { task_id: s.slice(0, i), version: s.slice(i + 1) };
}



/* ------------------------------ task binding ------------------------------- */
async function loadBindableTasks() {
  const res = await fetchAll('/tasks');
  return res.ok ? res.items : [];
}

function taskVersionSelectHtml(tasks, selectedTaskId, selectedVersion) {
  const opts = [];
  (tasks || []).forEach(t => (t.versions || []).forEach(v => {
    if (v.status !== 'published') return;
    opts.push({ value: `${t.task_id}@${v.version}`, label: `${t.task_id}@${v.version}${t.name ? ' - ' + t.name : ''}` });
  }));
  opts.sort((a, b) => a.label.localeCompare(b.label));
  const selected = selectedTaskId && selectedVersion ? `${selectedTaskId}@${selectedVersion}` : '';
  let current = null;
  if (selected && !opts.some(o => o.value === selected)) {
    current = { value: selected, label: `${selected} | current binding (deprecated, cannot be bound to new records)` };
    opts.unshift(current);
  }
  if (!opts.length) {
    return { html: '<select class="select" id="tvSelect" disabled><option value="">No bindable task versions; create and publish a task first</option></select>', empty: true };
  }
  return {
    html: `<select class="select" id="tvSelect">${opts.map(o => `<option value="${esc(o.value)}" ${o.value === selected ? 'selected' : ''}>${esc(o.label)}</option>`).join('')}</select>`,
    empty: false
  };
}

/* ================================================================== */
/* Overview                                                            */
/* ================================================================== */
async function renderOverviewView(root) {
  root.innerHTML = `<div class="page">
    <div class="page-head"><div><h1>Overview</h1></div>
      <div class="head-actions"><button class="btn ghost" id="ovRef" type="button">${icon('refresh', 13)} Refresh</button></div></div>
    <div id="ovStats" class="stat-grid"></div>
    <div class="panel" style="margin-bottom:14px">
      <div class="section-head"><div class="sub-title">Instance status</div><span class="muted small" id="ovUpdated"></span></div>
      <div id="ovEngine"><div class="empty">Loading…</div></div>
    </div>
    <div class="panel">
      <div class="section-head"><div class="sub-title">Recent runs</div><a class="btn ghost sm" href="/console/runs">All runs ${icon('arrowRight', 12)}</a></div>
      <div id="ovRecent"><div class="empty">Loading…</div></div>
    </div>
    <div class="panel" style="margin-top:14px">
      <div class="section-head"><div class="sub-title">Quick actions</div></div>
      <div class="head-actions" style="justify-content:flex-start">
        <a class="btn sm" href="/console/tasks">${icon('tasks', 13)} Tasks</a>
        <a class="btn sm" href="/console/routes">${icon('route', 13)} Routes</a>
        <a class="btn sm" href="/console/schedules">${icon('calendar', 13)} Schedules</a>
        <a class="btn sm" href="/console/plugins">${icon('plugin', 13)} Plugins</a>
        <a class="btn sm" href="/console/tester">${icon('terminal', 13)} Request tester</a>
      </div>
    </div>
  </div>`;
  $('#ovRef', root).addEventListener('click', () => loadOverviewData(root, true));
  root.addEventListener('click', (e) => {
    const row = e.target.closest('[data-open-run]');
    if (row && !e.target.closest('a, button, input, select')) openRunDrawer(row.getAttribute('data-open-run'));
  });
  await loadOverviewData(root, false);
}

async function loadOverviewData(root, silent) {
  const stat = (label, value, foot, href) => href
    ? `<a class="stat-card" href="${href}" style="text-decoration:none;color:inherit"><div class="stat-label">${esc(label)}</div><div class="stat-value">${esc(value)}</div><div class="muted small">${esc(foot)}</div></a>`
    : `<div class="stat-card"><div class="stat-label">${esc(label)}</div><div class="stat-value">${esc(value)}</div><div class="muted small">${esc(foot)}</div></div>`;
  const one = async (path) => { const r = await request('GET', path, { timeout: 8000 }); return r.ok ? r.data : null; };
  const [health, ready, tasks, methods, plugins, routes, schedules, runs, q] = await Promise.all([
    request('GET', '/healthz', { auth: false, timeout: 8000 }),
    request('GET', '/readyz', { auth: false, timeout: 8000 }),
    one('/tasks?page=1&page_size=1'), one('/methods?page=1&page_size=1'), one('/plugins?page=1&page_size=1'),
    one('/routes?page=1&page_size=1'), one('/schedules?page=1&page_size=1'), one('/runs?page=1&page_size=8'),
    one('/api/v1/queue')
  ]);
  const el = (id) => $('#' + id, root);
  if (!el('ovStats')) return;
  if (health.network) {
    el('ovStats').innerHTML = `<div class="err-box" style="grid-column:1/-1"><b>Instance unreachable</b>${esc(errText(health).message)}</div>`;
    return;
  }
  let activeTotal = 0;
  const activeItems = [];
  if (q && q.active_runs !== undefined) activeTotal = Number(q.active_runs || 0);
  const activeCalls = await Promise.all(ACTIVE_STATUSES.map(s => request('GET', `/runs?status=${s}&page=1&page_size=5`, { timeout: 8000 })));
  ACTIVE_STATUSES.forEach((s, i) => {
    const r = activeCalls[i];
    if (r && r.ok && r.data) { (r.data.items || []).forEach(it => activeItems.push(it)); }
  });
  activeItems.sort((a, b) => new Date(b.created_at).getTime() - new Date(a.created_at).getTime());

  el('ovStats').innerHTML = [
    stat('Tasks', tasks ? tasks.total : '-', 'imported tasks', '/console/tasks'),
    stat('Active runs', q ? `${activeTotal}${q.active_runs_limit ? ' / ' + q.active_runs_limit : ''}` : '-', 'pending / running / waiting', '/console/queue'),
    stat('All runs', runs ? runs.total : '-', 'run history', '/console/runs'),
    stat('Methods', methods ? methods.total : '-', 'built-in + plugin', '/console/methods'),
    stat('Plugins', plugins ? plugins.total : '-', 'plugin versions', '/console/plugins'),
    stat('Routes', routes ? routes.total : '-', 'webhook routes', '/console/routes'),
    stat('Schedules', schedules ? schedules.total : '-', 'cron schedules', '/console/schedules'),
  ].join('');

  const upd = el('ovUpdated');
  if (upd) upd.textContent = 'Updated ' + fmtShort(new Date().toISOString());

  const eng = el('ovEngine');
  if (eng) {
    const checks = (ready.data && ready.data.checks) || {};
    const checkItems = Object.keys(checks).map(k =>
      `<span class="st ${checks[k] ? 'ok' : 'bad'}"><i></i>${esc(k)}</span>`).join(' ');
    eng.innerHTML = `<div class="kv-row"><div class="k">Instance URL</div><div class="mono">${esc(hostOf(state.baseUrl))}</div></div>
      <div class="kv-row"><div class="k">Health</div><div>${stChip('ok', 'reachable')} <span class="muted small">GET /healthz ok</span></div></div>
      <div class="kv-row"><div class="k">Readiness</div><div>${stChip(ready.ok ? 'ready' : 'failed', ready.ok ? 'Ready' : 'Not ready')} <span class="muted small">${checkItems || ''}</span></div></div>
      <div class="kv-row"><div class="k">Scheduler</div><div>${q ? stChip(q.scheduler_paused ? 'disabled' : 'enabled', q.scheduler_paused ? 'Paused' : 'Running') : '-'} <span class="muted small">${q ? `queue ${q.queue_paused ? 'paused' : 'running'}` : ''}</span></div></div>`;
  }

  const recent = el('ovRecent');
  if (recent) {
    const items = (runs && runs.items) || [];
    recent.innerHTML = items.length ? `<div class="tbl-wrap"><table class="tbl">
      <thead><tr><th>Run</th><th>Task</th><th>Status</th><th>Trigger</th><th>Created</th><th>Duration</th></tr></thead>
      <tbody>${items.map(r => `<tr class="clickable" data-open-run="${esc(r.run_id)}">
        <td class="mono">${esc(shortId(r.run_id, 16))}</td>
        <td>${esc(r.task_id)} <span class="muted">@${esc(r.task_version)}</span></td>
        <td>${statusDot(r.status)}</td>
        <td class="muted small">${esc(TRIGGER[r.trigger_source] || r.trigger_source || '-')}</td>
        <td class="muted small nowrap">${esc(fmtShort(r.created_at))}</td>
        <td class="muted small nowrap">${esc(durBetween(r.started_at || r.created_at, r.finished_at))}</td>
      </tr>`).join('')}</tbody></table></div>`
      : '<div class="empty"><b>No runs yet</b>Trigger a task via API, webhook or schedule.</div>';
  }
  state.refresh = () => loadOverviewData(root, true);
}

/* ================================================================== */
/* Queue                                                               */
/* ================================================================== */
const QUEUE_META = {
  pending: { label: 'Pending', desc: 'Waiting for a worker' },
  running: { label: 'Running', desc: 'Worker processing' },
  waiting: { label: 'Waiting', desc: 'Parallel branches / subflows' },
  cancelling: { label: 'Cancelling', desc: 'Cooperative shutdown' }
};

async function renderQueueView(root) {
  root.innerHTML = `<div class="page">
    <div class="page-head"><div><h1>Queue</h1></div>
      <div class="head-actions">
        <span class="muted small mono" id="qState"></span>
        <button class="btn ghost" id="qToggle" type="button">Pause queue</button>
        <button class="btn ghost" id="qRef" type="button">${icon('refresh', 13)} Refresh</button>
      </div></div>
    <div id="qSummary" class="qsum"></div>
    <div id="qBoard" class="qboard"></div>
  </div>`;
  $('#qRef', root).addEventListener('click', () => loadQueueData(root, true));
  $('#qToggle', root).addEventListener('click', async () => {
    const paused = !!root.dataset.paused;
    const res = await request('POST', paused ? '/api/v1/queue/resume' : '/api/v1/queue/pause', { body: {} });
    if (!res.ok) { openModal({ title: paused ? 'Resume failed' : 'Pause failed', body: modalErrHtml(res, 'Queue control failed') }); return; }
    toast(paused ? 'Queue resumed' : 'Queue paused');
    loadQueueData(root, true);
  });
  root.addEventListener('click', (e) => {
    const cancel = e.target.closest('[data-cancel-run]');
    if (cancel) {
      e.stopPropagation();
      const rid = cancel.getAttribute('data-cancel-run');
      cancel.disabled = true;
      request('POST', `/runs/${encodeURIComponent(rid)}/cancel`, { body: {} }).then(res => {
        if (res.ok) toast('Cancel requested'); else toast(errText(res).message, 'bad');
        loadQueueData(root, true);
      });
      return;
    }
    const card = e.target.closest('[data-open-run]');
    if (card && !e.target.closest('button')) openRunDrawer(card.getAttribute('data-open-run'));
  });
  await loadQueueData(root, false);
}

async function loadQueueData(root, silent) {
  const boardEl = $('#qBoard', root);
  if (!boardEl) return;
  const activeReqs = ACTIVE_STATUSES.map(s => request('GET', `/runs?status=${s}&page=1&page_size=12`, { timeout: 8000 }));
  const [recent, q, ...activeRes] = await Promise.all([
    request('GET', '/runs?page=1&page_size=8', { timeout: 8000 }),
    request('GET', '/api/v1/queue', { timeout: 8000 }),
    ...activeReqs
  ]);
  if (!$('#qBoard', root)) return;
  if (q.ok && q.data) {
    const st = $('#qState', root);
    const tg = $('#qToggle', root);
    if (st) st.textContent = `queue ${q.data.queue_paused ? 'PAUSED' : 'running'} · scheduler ${q.data.scheduler_paused ? 'PAUSED' : 'running'} · active ${q.data.active_runs}/${q.data.active_runs_limit}`;
    if (tg) { tg.textContent = q.data.queue_paused ? 'Resume queue' : 'Pause queue'; root.dataset.paused = q.data.queue_paused ? '1' : ''; }
  }
  const groups = {};
  ACTIVE_STATUSES.forEach((s, i) => {
    const r = activeRes[i];
    const items = (r && r.ok && r.data && r.data.items) || [];
    groups[s] = { items, total: r && r.data ? Number(r.data.total || 0) : items.length };
  });

  const sum = $('#qSummary', root);
  if (sum) sum.innerHTML = ACTIVE_STATUSES.map(s => `
    <div class="stat-card"><div class="stat-label">${esc(QUEUE_META[s].label)}</div><div class="stat-value">${groups[s].total}</div><div class="muted small">${esc(QUEUE_META[s].desc)}</div></div>`).join('');

  const visibleRuns = [];
  ACTIVE_STATUSES.forEach(s => groups[s].items.forEach(r => visibleRuns.push(r)));
  const nodeResList = await Promise.all(visibleRuns.map(r => request('GET', `/runs/${r.run_id}/nodes?page=1&page_size=100`, { timeout: 8000 }).catch(() => null)));
  const nodesByRun = {};
  visibleRuns.forEach((r, i) => {
    const res = nodeResList[i];
    nodesByRun[r.run_id] = (res && res.ok && res.data && res.data.items) || [];
  });

  if (!$('#qBoard', root)) return;
  boardEl.innerHTML = ACTIVE_STATUSES.map(s => {
    const g = groups[s];
    const cards = g.items.map(r => queueCardHtml(r, nodesByRun[r.run_id] || [])).join('');
    return `<div class="qcol"><div class="qcol-head">${esc(QUEUE_META[s].label)}<span class="chip">${g.total}</span></div>
      <div class="qcol-body">${cards || '<div class="qempty">None</div>'}</div></div>`;
  }).join('');
  state.refresh = () => loadQueueData(root, true);
}

function queueCardHtml(r, nodes) {
  const current = nodes.find(n => n.status === 'running') || nodes.find(n => n.status === 'pending') || null;
  const done = nodes.filter(n => ['success', 'failed', 'skipped', 'cancelled', 'timeout'].includes(n.status)).length;
  const pct = nodes.length ? Math.round(done / nodes.length * 100) : 0;
  return `<div class="qcard" data-open-run="${esc(r.run_id)}">
    <div class="qcard-title">${statusDot(r.status)}<span class="tname" title="${esc(r.task_id)}@${esc(r.task_version)}">${esc(r.task_id)}@${esc(r.task_version)}</span></div>
    <div class="qcard-meta"><span class="mono" title="${esc(r.run_id)}">${esc(shortId(r.run_id, 14))}</span><span>${esc(durBetween(r.started_at || r.created_at, null))}</span></div>
    ${current ? `<div class="qcard-meta"><span class="mono">${esc(current.node_id)}</span><span>${esc(current.status)}</span></div>` : ''}
    ${nodes.length ? `<div class="qbar" title="${done}/${nodes.length} nodes"><i style="width:${pct}%"></i></div>` : ''}
    <div class="inline-group" style="justify-content:space-between;margin-top:7px">
      <span class="muted small">${nodes.length ? `${done}/${nodes.length} nodes` : ''}</span>
      <button class="btn ghost sm" data-cancel-run="${esc(r.run_id)}" type="button">Cancel</button>
    </div>
  </div>`;
}

/* ================================================================== */
/* Routes                                                              */
/* ================================================================== */
const routesUI = { items: [], filter: { task_id: '', enabled: '' }, loaded: false };

async function renderRoutesView(root) {
  root.innerHTML = `<div class="page">
    <div class="page-head"><div><h1>Routes ${helpTip('Bind an HTTP method and webhook path to a published task version.')}</h1></div>
      <div class="head-actions">
        <button class="btn primary" id="rtNew" type="button">${icon('plus', 13)} New route</button>
        <button class="btn ghost" id="rtRef" type="button">${icon('refresh', 13)} Refresh</button>
      </div></div>
    <div class="toolbar">
      <input class="input" id="rtTask" placeholder="Filter by task ID" value="${esc(routesUI.filter.task_id)}" style="width:180px">
      <select class="select" id="rtEnabled" style="width:auto">
        <option value="">All</option>
        <option value="true" ${routesUI.filter.enabled === 'true' ? 'selected' : ''}>Enabled only</option>
        <option value="false" ${routesUI.filter.enabled === 'false' ? 'selected' : ''}>Disabled only</option>
      </select>
      <span class="spacer"></span><span class="muted small" id="rtCount"></span>
    </div>
    <div id="rtBody"><div class="empty">Loading…</div></div>
  </div>`;
  $('#rtNew', root).addEventListener('click', () => openRouteModal(null, root));
  $('#rtRef', root).addEventListener('click', () => loadRoutesData(root, true));
  const applyFilter = () => {
    routesUI.filter.task_id = $('#rtTask', root).value.trim();
    routesUI.filter.enabled = $('#rtEnabled', root).value;
    renderRoutesList(root);
  };
  $('#rtTask', root).addEventListener('keydown', e => { if (e.key === 'Enter') applyFilter(); });
  $('#rtEnabled', root).addEventListener('change', applyFilter);
  await loadRoutesData(root, false);
}

function routeExampleInput(route) {
  const mapping = (route.config && route.config.input_mapping) || {};
  const sample = {};
  Object.entries(mapping).forEach(([field, spec]) => {
    const src = (spec && (spec.$request || (spec.$ref || '').replace(/^\$request\.?/, ''))) || '';
    sample[field] = src.startsWith('body.') ? 'example' : null;
  });
  return { body: sample };
}

async function loadRoutesData(root, silent) {
  const body = $('#rtBody', root);
  if (!body) return;
  if (!silent && !routesUI.loaded) body.innerHTML = '<div class="empty">Loading…</div>';
  const res = await fetchAll('/routes');
  if (!$('#rtBody', root)) return;
  if (!res.ok) { body.innerHTML = modalErrHtml(res, 'Could not load routes'); return; }
  routesUI.items = res.items;
  routesUI.loaded = true;
  renderRoutesList(root);
  state.refresh = () => loadRoutesData(root, true);
}

function renderRoutesList(root) {
  const body = $('#rtBody', root);
  if (!body) return;
  const f = routesUI.filter;
  const items = routesUI.items.filter(r =>
    (!f.task_id || (r.task_id || '').toLowerCase().includes(f.task_id.toLowerCase()))
    && (!f.enabled || String(!!r.enabled) === f.enabled));
  const count = $('#rtCount', root);
  if (count) count.textContent = `${items.length} / ${routesUI.items.length} routes`;
  if (!routesUI.items.length) {
    body.innerHTML = '<div class="empty"><b>No routes yet</b>Create one to expose a webhook endpoint.</div>';
    return;
  }
  const acts = [
    { key: 'toggle', label: r => r.enabled ? 'Disable' : 'Enable', run: r => toggleRoute(r, root) },
    { key: 'simulate', label: 'Simulate', run: r => openRouteSimulateModal(r) },
    { key: 'test', label: 'Test', run: r => openRouteInTester(r) },
    { key: 'edit', label: 'Edit', run: r => openRouteModal(r, root) },
    { key: 'delete', label: 'Delete', danger: true, run: r => deleteRoute(r, root) },
  ];
  body.innerHTML = ctTableHtml({
    columns: [
      { label: 'Name', value: r => r.name || r.route_id },
      { label: 'Endpoint', value: r => r, render: (v) => `<span class="chip">${esc(v.http_method)}</span> <span class="mono">${esc('/webhooks/' + v.path)}</span>` },
      { label: 'Task', value: r => `${r.task_id}@${r.task_version}` },
      { label: 'Enabled', value: r => r.enabled, render: v => stChip(v ? 'enabled' : 'disabled', v ? 'Yes' : 'No') },
      { label: 'Updated', value: r => r.updated_at, render: v => esc(fmtShort(v)) },
    ],
    rows: items,
    actions: acts,
    empty: 'No matching routes. Clear the filters to see all.',
  });
  bindCtActions(body, items, acts);
}

function openRouteInTester(route) {
  try {
    sessionStorage.setItem('duracron_tester_prefill', JSON.stringify({
      method: route.http_method || 'POST',
      url: `/webhooks/${route.path}`,
      bodyMode: 'json',
      body: JSON.stringify(sampleFromSchema(routeExampleInput(route)), null, 2)
    }));
  } catch (err) { /* ignore */ }
  goto('/console/tester');
}

async function toggleRoute(route, root) {
  const enable = !route.enabled;
  const res = await request('POST', `/routes/${encodeURIComponent(route.route_id)}/${enable ? 'enable' : 'disable'}`, { body: {} });
  if (!res.ok) { openModal({ title: 'Toggle failed', body: modalErrHtml(res, enable ? 'Enable failed' : 'Disable failed') }); return; }
  toast(enable ? 'Route enabled' : 'Route disabled');
  loadRoutesData(root, true);
}

async function deleteRoute(route, root) {
  const ok = await confirmDialog({ title: 'Delete route', message: `Delete route "${route.name || route.route_id}" (${route.http_method} /webhooks/${route.path})? The URL will return 404 after deletion.`, confirmText: 'Delete', danger: true });
  if (!ok) return;
  const res = await request('DELETE', `/routes/${encodeURIComponent(route.route_id)}`);
  if (!res.ok) { openModal({ title: 'Delete failed', body: modalErrHtml(res, 'Delete failed') }); return; }
  toast('Route deleted');
  loadRoutesData(root, true);
}

async function openRouteModal(route, pageRoot) {
  const isEdit = !!route;
  const tasks = await loadBindableTasks();
  const taskSel = taskVersionSelectHtml(tasks, isEdit ? route.task_id : null, isEdit ? route.task_version : null);
  const methods = ['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'];
  const configText = isEdit ? JSON.stringify(route.config || {}, null, 2) : JSON.stringify({ input_mapping: {} }, null, 2);
  openModal({
    title: isEdit ? 'Edit route' : 'New route',
    wide: true,
    body: `
      ${taskSel.empty ? '<div class="errors">' + errorBox({ error: { code: 'NO_BINDING', message: 'No bindable task versions. Create and publish a task that allows the webhook trigger first.' } }, 'Cannot bind') + '</div>' : ''}
      <div class="field"><label>Name</label><input class="input" id="rtName" placeholder="Inventory order webhook" value="${esc(isEdit ? (route.name || '') : '')}"></div>
      <div class="filters">
        <div class="field"><label>HTTP method</label><select class="select" id="rtMethod">${methods.map(m => `<option ${m === (isEdit ? route.http_method : 'POST') ? 'selected' : ''}>${m}</option>`).join('')}</select></div>
        <div class="field" style="flex:1"><label>Webhook path (after /webhooks/)</label><input class="input mono" id="rtPath" placeholder="inventory/orders" value="${esc(isEdit ? route.path : '')}" spellcheck="false"></div>
      </div>
      <div class="field"><label>Task version (must be published and allow webhook trigger)</label>${taskSel.html}</div>
      <div class="field"><label class="st" style="cursor:pointer"><input type="checkbox" id="rtEnabledChk" ${isEdit ? (route.enabled ? 'checked' : '') : 'checked'}> Enabled</label></div>
      <div class="field"><label>Config JSON (optional; supports config.input_mapping)</label><textarea class="textarea mono" id="rtConfig" rows="7" spellcheck="false">${esc(configText)}</textarea>
        <div class="field-hint">Example: {"sku": {"$request": "body.sku"}}. When omitted, the webhook input is {body, query, headers, path_params, method, path, route}.</div></div>
      <div id="rtErr"></div>`,
    footer: `<button class="btn" data-cancel type="button">Cancel</button><button class="btn primary" data-save type="button" ${taskSel.empty ? 'disabled' : ''}>${isEdit ? 'Save changes' : 'Create route'}</button>`,
    onMount(rootEl, close) {
      rootEl.querySelector('[data-cancel]').addEventListener('click', close);
      rootEl.querySelector('[data-save]').addEventListener('click', async () => {
        const errEl = rootEl.querySelector('#rtErr');
        errEl.innerHTML = '';
        let config = {};
        const cfgRaw = rootEl.querySelector('#rtConfig').value.trim();
        if (cfgRaw) {
          try { config = JSON.parse(cfgRaw); } catch (e) { errEl.innerHTML = errorBox({ error: { code: 'INVALID_JSON', message: e.message } }, 'Config JSON invalid'); return; }
          if (!config || typeof config !== 'object' || Array.isArray(config)) { errEl.innerHTML = errorBox({ error: { code: 'INVALID_JSON', message: 'Config must be a JSON object.' } }, 'Config invalid'); return; }
        }
        let rawPath = rootEl.querySelector('#rtPath').value.trim();
        rawPath = rawPath.replace(/^https?:\/\/[^/]+\//i, '').replace(/^\/?webhooks\//i, '').replace(/^\/+|\/+$/g, '');
        const tv = splitTaskVersionValue(rootEl.querySelector('#tvSelect').value);
        const payload = {
          name: rootEl.querySelector('#rtName').value.trim(),
          path: rawPath,
          http_method: rootEl.querySelector('#rtMethod').value,
          task_id: tv.task_id,
          task_version: tv.version,
          enabled: rootEl.querySelector('#rtEnabledChk').checked,
          config
        };
        const res = isEdit
          ? await request('PUT', `/routes/${encodeURIComponent(route.route_id)}`, { body: payload })
          : await request('POST', '/routes', { body: payload });
        if (!res.ok) { errEl.innerHTML = errorBox(res, 'Save failed'); return; }
        close();
        toast(isEdit ? 'Route updated' : 'Route created');
        const pr = $('#view');
        if (pr && state.view === 'routes') loadRoutesData(pr, true);
      });
    }
  });
}

function openRouteSimulateModal(route) {
  openModal({
    title: 'Simulate route request',
    wide: true,
    body: `
      <div class="run-meta-line"><span class="mono">${esc(route.route_id)}</span><span class="chip">${esc(route.http_method || '')}</span><span class="mono">/webhooks/${esc(route.path || '')}</span><span class="muted small">does not create a run</span></div>
      <div class="field"><label>Body JSON (optional)</label><textarea class="textarea mono" id="simBody" rows="4" spellcheck="false"></textarea></div>
      <div class="field"><label>Query JSON (optional)</label><textarea class="textarea mono" id="simQuery" rows="3" spellcheck="false">{}</textarea></div>
      <div class="field"><label>Headers JSON (optional)</label><textarea class="textarea mono" id="simHeaders" rows="3" spellcheck="false">{}</textarea></div>
      <div id="simMsg"></div><div id="simResult" style="margin-top:10px"></div>`,
    footer: `<button class="btn" data-cancel type="button">Cancel</button><button class="btn primary" data-go type="button">Simulate</button>`,
    onMount(rootEl, close) {
      rootEl.querySelector('[data-cancel]').addEventListener('click', close);
      const btn = rootEl.querySelector('[data-go]');
      const parseField = (sel, expectObject) => {
        const raw = rootEl.querySelector(sel).value.trim();
        if (!raw) return { ok: true, value: expectObject ? {} : undefined };
        try {
          const v = JSON.parse(raw);
          if (expectObject && (!v || typeof v !== 'object' || Array.isArray(v))) return { ok: false, field: sel, message: 'must be a JSON object' };
          return { ok: true, value: v };
        } catch (e) { return { ok: false, field: sel, message: e.message }; }
      };
      btn.addEventListener('click', async () => {
        const msgEl = rootEl.querySelector('#simMsg');
        msgEl.innerHTML = '';
        const b = parseField('#simBody', false);
        const q = parseField('#simQuery', true);
        const h = parseField('#simHeaders', true);
        for (const [name, parsed] of [['body', b], ['query', q], ['headers', h]]) {
          if (!parsed.ok) { msgEl.innerHTML = errorBox({ error: { code: 'INVALID_JSON', message: `${name} ${parsed.message}` } }, 'JSON invalid'); return; }
        }
        const payload = {};
        if (b.value !== undefined) payload.body = b.value;
        if (q.value !== undefined) payload.query = q.value;
        if (h.value !== undefined) payload.headers = h.value;
        btn.disabled = true;
        const res = await request('POST', `/api/v1/routes/${encodeURIComponent(route.route_id)}/test`, { body: payload });
        btn.disabled = false;
        if (!res.ok) { msgEl.innerHTML = errorBox(res, 'Simulation failed'); return; }
        const d = res.data || {};
        const accepted = !!d.would_accept;
        msgEl.innerHTML = `<div class="${accepted ? 'ok-box' : 'errors'}">${accepted ? 'would_accept: true — no validation errors' : errorBox({ error: { code: 'WOULD_REJECT', message: (d.errors || []).map(e => `${e.field}: ${e.code} ${e.message || ''}`).join('; ') || 'Validation failed' } }, 'would_accept: false')}</div>`;
        rootEl.querySelector('#simResult').innerHTML = jsonBlock(d);
      });
    }
  });
}

/* ================================================================== */
/* Schedules                                                           */
/* ================================================================== */
const schedUI = { items: [], loaded: false };

async function renderSchedulesView(root) {
  root.innerHTML = `<div class="page">
    <div class="page-head"><div><h1>Schedules ${helpTip('Cron schedules trigger published task versions. Run now uses the stored input.')}</h1></div>
      <div class="head-actions">
        <span class="muted small mono" id="scState"></span>
        <button class="btn ghost" id="scPause" type="button" hidden>Pause all</button>
        <button class="btn ghost" id="scResume" type="button" hidden>Resume all</button>
        <button class="btn primary" id="scNew" type="button">${icon('plus', 13)} New schedule</button>
        <button class="btn ghost" id="scRef" type="button">${icon('refresh', 13)} Refresh</button>
      </div></div>
    <div id="scBody"><div class="empty">Loading…</div></div>
  </div>`;
  $('#scNew', root).addEventListener('click', () => openScheduleModal(null, root));
  $('#scRef', root).addEventListener('click', () => loadSchedulesData(root, true));
  $('#scPause', root).addEventListener('click', () => schedulerPauseToggle(true, root));
  $('#scResume', root).addEventListener('click', () => schedulerPauseToggle(false, root));
  await loadSchedulesData(root, false);
}

async function schedulerPauseToggle(pause, root) {
  const res = await request('POST', `/api/v1/schedules/${pause ? 'pause-all' : 'resume-all'}`, { body: {} });
  if (!res.ok) { openModal({ title: pause ? 'Pause failed' : 'Resume failed', body: modalErrHtml(res, 'Scheduler control failed') }); return; }
  toast(pause ? 'Scheduler paused' : 'Scheduler resumed');
  loadSchedulesData(root, true);
}

async function loadSchedulesData(root, silent) {
  const body = $('#scBody', root);
  if (!body) return;
  if (!silent && !schedUI.loaded) body.innerHTML = '<div class="empty">Loading…</div>';
  const [res, qRes] = await Promise.all([fetchAll('/schedules'), request('GET', '/api/v1/queue', { timeout: 8000 })]);
  if (!$('#scBody', root)) return;
  if (!res.ok) { body.innerHTML = modalErrHtml(res, 'Could not load schedules'); return; }
  schedUI.items = res.items;
  schedUI.loaded = true;
  const paused = qRes.ok && qRes.data ? qRes.data.scheduler_paused : undefined;
  const stEl = $('#scState', root);
  if (stEl) stEl.textContent = paused === undefined ? '' : `scheduler ${paused ? 'paused' : 'running'}`;
  const pauseBtn = $('#scPause', root), resumeBtn = $('#scResume', root);
  if (pauseBtn) pauseBtn.hidden = paused !== false;
  if (resumeBtn) resumeBtn.hidden = paused !== true;
  body.innerHTML = ctTableHtml({
    columns: [
      { label: 'Name', value: r => r.name || r.schedule_id },
      { label: 'Cron', value: r => r, render: v => `<span class="mono">${esc(v.cron_expression)}</span> <span class="muted small">${esc(v.timezone)}</span>` },
      { label: 'Task', value: r => `${r.task_id}@${r.task_version}` },
      { label: 'Next fire', value: r => r.next_fire_at, render: v => v ? esc(fmtShort(v)) : '-' },
      { label: 'Enabled', value: r => r.enabled, render: v => stChip(v ? 'enabled' : 'disabled', v ? 'Yes' : 'No') },
    ],
    rows: schedUI.items,
    actions: [
      { key: 'run', label: 'Run now', run: r => runScheduleNow(r) },
      { key: 'events', label: 'Events', run: r => openScheduleEventsModal(r) },
      { key: 'toggle', label: r => r.enabled ? 'Disable' : 'Enable', run: r => toggleSchedule(r, root) },
      { key: 'edit', label: 'Edit', run: r => openScheduleModal(r, root) },
      { key: 'delete', label: 'Delete', danger: true, run: r => deleteSchedule(r, root) },
    ],
    empty: 'No schedules yet.',
  });
  bindCtActions(body, schedUI.items, [
    { key: 'run' }, { key: 'events' }, { key: 'toggle' }, { key: 'edit' }, { key: 'delete' },
  ]);
  state.refresh = () => loadSchedulesData(root, true);
}

async function runScheduleNow(schedule) {
  const ok = await confirmDialog({ title: 'Run schedule now', message: `Trigger a manual run for "${schedule.name || schedule.schedule_id}" using the stored input?`, confirmText: 'Run now' });
  if (!ok) return;
  const res = await request('POST', `/api/v1/schedules/${encodeURIComponent(schedule.schedule_id)}/run`, { body: {} });
  if (!res.ok) { openModal({ title: 'Manual run failed', body: modalErrHtml(res, 'Manual run failed') }); return; }
  const data = res.data || {};
  const run = data.run || {};
  toast(data.duplicate ? 'Idempotent replay: existing run' : 'Run created');
  if (run.run_id) openRunDrawer(run.run_id);
}

async function toggleSchedule(schedule, root) {
  const enable = !schedule.enabled;
  const res = await request('POST', `/schedules/${encodeURIComponent(schedule.schedule_id)}/${enable ? 'enable' : 'disable'}`, { body: {} });
  if (!res.ok) { openModal({ title: 'Toggle failed', body: modalErrHtml(res, 'Toggle failed') }); return; }
  toast(enable ? 'Schedule enabled' : 'Schedule disabled');
  loadSchedulesData(root, true);
}

async function deleteSchedule(schedule, root) {
  const ok = await confirmDialog({ title: 'Delete schedule', message: `Delete schedule "${schedule.name || schedule.schedule_id}" (${schedule.cron_expression})? No new runs will be triggered after deletion.`, confirmText: 'Delete', danger: true });
  if (!ok) return;
  const res = await request('DELETE', `/schedules/${encodeURIComponent(schedule.schedule_id)}`);
  if (!res.ok) { openModal({ title: 'Delete failed', body: modalErrHtml(res, 'Delete failed') }); return; }
  toast('Schedule deleted');
  loadSchedulesData(root, true);
}

function openScheduleEventsModal(schedule) {
  openModal({
    title: `Scheduler events — ${schedule.name || schedule.schedule_id}`,
    wide: true,
    body: '<div class="empty">Loading…</div>',
    onMount: async (rootEl) => {
      const res = await request('GET', `/api/v1/schedules/${encodeURIComponent(schedule.schedule_id)}/events?limit=200`);
      const box = rootEl.querySelector('.modal-body');
      if (!box) return;
      if (!res.ok) { box.innerHTML = modalErrHtml(res, 'Could not load events'); return; }
      const items = (res.data && res.data.items) || [];
      box.innerHTML = items.length ? `<div class="tbl-wrap"><table class="tbl">
        <thead><tr><th>ID</th><th>Time</th><th>Event</th><th>Detail</th></tr></thead>
        <tbody>${items.map(ev => `<tr>
          <td class="mono">${esc(String(ev.id))}</td>
          <td class="nowrap muted small">${esc(fmtShort(ev.created_at))}</td>
          <td><span class="chip">${esc(ev.event_type)}</span></td>
          <td class="mono small">${ev.detail ? esc(JSON.stringify(ev.detail)) : '-'}</td>
        </tr>`).join('')}</tbody></table></div>` : '<div class="empty"><b>No scheduler events yet</b></div>';
    }
  });
}

async function openScheduleModal(schedule, pageRoot) {
  const isEdit = !!schedule;
  const tasks = await loadBindableTasks();
  const taskSel = taskVersionSelectHtml(tasks, isEdit ? schedule.task_id : null, isEdit ? schedule.task_version : null);
  let browserTz = 'UTC';
  try { browserTz = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'; } catch (e) { /* ignore */ }
  const tzDefault = isEdit ? schedule.timezone : (browserTz || 'UTC');
  const inputText = isEdit ? JSON.stringify(schedule.input || {}, null, 2) : '{}';
  const tzList = ['UTC', 'Asia/Shanghai', 'Asia/Hong_Kong', 'Asia/Tokyo', 'Asia/Singapore', 'Europe/London', 'Europe/Berlin', 'America/New_York', 'America/Los_Angeles'];
  const cronPresets = [['Every minute', '*/1 * * * *'], ['Every 5 minutes', '*/5 * * * *'], ['Every 15 minutes', '*/15 * * * *'], ['Every hour', '0 * * * *'], ['Every day 09:00', '0 9 * * *']];
  openModal({
    title: isEdit ? 'Edit schedule' : 'New schedule',
    wide: true,
    body: `
      ${taskSel.empty ? '<div class="errors">' + errorBox({ error: { code: 'NO_BINDING', message: 'No bindable task versions. Create and publish a task that allows the schedule trigger first.' } }, 'Cannot bind') + '</div>' : ''}
      <div class="field"><label>Name</label><input class="input" id="scName" placeholder="Scheduled report" value="${esc(isEdit ? (schedule.name || '') : '')}"></div>
      <div class="field"><label>Task version (must be published and allow schedule trigger)</label>${taskSel.html}</div>
      <div class="field"><label>Cron expression (minute hour day month weekday)</label>
        <input class="input mono" id="scCron" placeholder="*/5 * * * *" value="${esc(isEdit ? schedule.cron_expression : '*/5 * * * *')}" spellcheck="false">
        <div class="inline-group" style="gap:6px;margin-top:6px">${cronPresets.map(([label, expr]) => `<button class="btn ghost sm" data-cron="${esc(expr)}" type="button">${esc(label)}</button>`).join('')}</div>
        <div class="inline-group" style="gap:8px;margin-top:8px"><button class="btn ghost sm" id="scPreviewBtn" type="button">Preview next 5 fires</button><span class="muted small" id="scPreviewMsg"></span></div>
        <div id="scPreviewOut" style="margin-top:6px"></div>
      </div>
      <div class="filters">
        <div class="field"><label>Time zone</label><input class="input mono" id="scTz" list="tzList" value="${esc(tzDefault)}" spellcheck="false"><datalist id="tzList">${tzList.map(t => `<option value="${esc(t)}">`).join('')}</datalist></div>
        <div class="field"><label>Misfire policy</label><select class="select" id="scMisfire"><option value="skip" ${!isEdit || schedule.misfire_policy === 'skip' ? 'selected' : ''}>skip</option><option value="run_once" ${isEdit && schedule.misfire_policy === 'run_once' ? 'selected' : ''}>run_once</option></select></div>
        <div class="field"><label>Overlap policy</label><select class="select" id="scOverlap"><option value="skip" ${!isEdit || schedule.overlap_policy === 'skip' ? 'selected' : ''}>skip</option><option value="allow" ${isEdit && schedule.overlap_policy === 'allow' ? 'selected' : ''}>allow</option></select></div>
      </div>
      <div class="field"><label>Input JSON (must match the task input_schema)</label><textarea class="textarea mono" id="scInput" rows="6" spellcheck="false">${esc(inputText)}</textarea></div>
      <div class="field"><label class="st" style="cursor:pointer"><input type="checkbox" id="scEnabledChk" ${isEdit ? (schedule.enabled ? 'checked' : '') : 'checked'}> Enabled</label></div>
      <div id="scErr"></div>`,
    footer: `<button class="btn" data-cancel type="button">Cancel</button><button class="btn primary" data-save type="button" ${taskSel.empty ? 'disabled' : ''}>${isEdit ? 'Save changes' : 'Create schedule'}</button>`,
    onMount(rootEl, close) {
      rootEl.querySelector('[data-cancel]').addEventListener('click', close);
      $$('[data-cron]', rootEl).forEach(btn => btn.addEventListener('click', () => { rootEl.querySelector('#scCron').value = btn.getAttribute('data-cron'); }));
      rootEl.querySelector('#scPreviewBtn').addEventListener('click', async () => {
        const msgEl = rootEl.querySelector('#scPreviewMsg');
        const outEl = rootEl.querySelector('#scPreviewOut');
        msgEl.textContent = '';
        outEl.innerHTML = '<div class="muted small">Previewing…</div>';
        const res = await request('POST', '/api/v1/cron/preview', { body: { cron_expression: rootEl.querySelector('#scCron').value.trim(), timezone: rootEl.querySelector('#scTz').value.trim() || 'UTC', count: 5 } });
        if (!res.ok) { outEl.innerHTML = errorBox(res, 'Cron preview failed'); return; }
        const times = (res.data && res.data.next_fire_times) || [];
        msgEl.textContent = res.data && res.data.truncated ? '(truncated at the 5-year horizon)' : '';
        outEl.innerHTML = `<div class="inline-group" style="gap:6px">${times.map(t => `<span class="chip mono" title="${esc(t)}">${esc(fmtDate(t))}</span>`).join('')}</div>`;
      });
      rootEl.querySelector('[data-save]').addEventListener('click', async () => {
        const errEl = rootEl.querySelector('#scErr');
        errEl.innerHTML = '';
        let input = {};
        const rawInput = rootEl.querySelector('#scInput').value.trim();
        if (rawInput) {
          try { input = JSON.parse(rawInput); } catch (e) { errEl.innerHTML = errorBox({ error: { code: 'INVALID_JSON', message: e.message } }, 'Input JSON invalid'); return; }
          if (!input || typeof input !== 'object' || Array.isArray(input)) { errEl.innerHTML = errorBox({ error: { code: 'INVALID_JSON', message: 'Schedule input must be a JSON object.' } }, 'Input invalid'); return; }
        }
        const tv = splitTaskVersionValue(rootEl.querySelector('#tvSelect').value);
        const payload = {
          name: rootEl.querySelector('#scName').value.trim(),
          cron_expression: rootEl.querySelector('#scCron').value.trim(),
          timezone: rootEl.querySelector('#scTz').value.trim(),
          task_id: tv.task_id,
          task_version: tv.version,
          input,
          enabled: rootEl.querySelector('#scEnabledChk').checked,
          misfire_policy: rootEl.querySelector('#scMisfire').value,
          overlap_policy: rootEl.querySelector('#scOverlap').value
        };
        const res = isEdit
          ? await request('PUT', `/schedules/${encodeURIComponent(schedule.schedule_id)}`, { body: payload })
          : await request('POST', '/schedules', { body: payload });
        if (!res.ok) { errEl.innerHTML = errorBox(res, 'Save failed'); return; }
        close();
        toast(isEdit ? 'Schedule updated' : 'Schedule created');
        const pr = $('#view');
        if (pr && state.view === 'schedules') loadSchedulesData(pr, true);
      });
    }
  });
}

/* ================================================================== */
/* Methods                                                             */
/* ================================================================== */
const methodsUI = { filter: { method_id: '', provider_type: '', status: '', plugin_id: '', page: 1, page_size: 50 }, total: 0 };

async function renderMethodsView(root) {
  root.innerHTML = `<div class="page">
    <div class="page-head"><div><h1>Methods ${helpTip('Global method registry: built-in methods (core@1.0.0) and plugin methods.')}</h1></div>
      <div class="head-actions"><button class="btn ghost" id="mRef" type="button">${icon('refresh', 13)} Refresh</button></div></div>
    <form class="filters" id="mFilter">
      <div class="field"><label>Method ID</label><input class="input" id="mfId" placeholder="core.log" value="${esc(methodsUI.filter.method_id)}"></div>
      <div class="field"><label>Provider type</label><select class="select" id="mfType"><option value="">All</option><option value="builtin" ${methodsUI.filter.provider_type === 'builtin' ? 'selected' : ''}>builtin</option><option value="plugin" ${methodsUI.filter.provider_type === 'plugin' ? 'selected' : ''}>plugin</option></select></div>
      <div class="field"><label>Status</label><select class="select" id="mfStatus"><option value="">All</option><option value="available" ${methodsUI.filter.status === 'available' ? 'selected' : ''}>available</option><option value="disabled" ${methodsUI.filter.status === 'disabled' ? 'selected' : ''}>disabled</option></select></div>
      <div class="field"><label>Plugin ID</label><input class="input" id="mfPlugin" placeholder="inventory" value="${esc(methodsUI.filter.plugin_id)}"></div>
      <button class="btn primary" type="submit">${icon('search', 13)} Query</button>
      <button class="btn ghost" type="button" id="mReset">Reset</button>
    </form>
    <div id="mBody"><div class="empty">Loading…</div></div>
    <div class="pager" id="mPager"></div>
  </div>`;
  $('#mFilter', root).addEventListener('submit', (e) => {
    e.preventDefault();
    methodsUI.filter.method_id = $('#mfId', root).value.trim();
    methodsUI.filter.provider_type = $('#mfType', root).value;
    methodsUI.filter.status = $('#mfStatus', root).value;
    methodsUI.filter.plugin_id = $('#mfPlugin', root).value.trim();
    methodsUI.filter.page = 1;
    loadMethodsData(root, false);
  });
  $('#mReset', root).addEventListener('click', () => {
    methodsUI.filter = { method_id: '', provider_type: '', status: '', plugin_id: '', page: 1, page_size: 50 };
    renderMethodsView(root);
  });
  $('#mRef', root).addEventListener('click', () => loadMethodsData(root, true));
  $('#mPager', root).addEventListener('click', (e) => {
    const btn = e.target.closest('[data-page]');
    if (!btn || btn.disabled) return;
    methodsUI.filter.page = Number(btn.getAttribute('data-page')) || 1;
    loadMethodsData(root, false);
  });
  root.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-method-detail]');
    if (btn) openMethodDetailModal(btn.getAttribute('data-method-id'), btn.getAttribute('data-method-version'));
  });
  await loadMethodsData(root, false);
}

async function loadMethodsData(root, silent) {
  const body = $('#mBody', root);
  if (!body) return;
  if (!silent && !body.dataset.loaded) body.innerHTML = '<div class="empty">Loading…</div>';
  const f = methodsUI.filter;
  const params = new URLSearchParams();
  params.set('page', String(f.page));
  params.set('page_size', String(f.page_size));
  ['method_id', 'provider_type', 'status', 'plugin_id'].forEach(k => { if (f[k]) params.set(k, f[k]); });
  const res = await request('GET', '/methods?' + params.toString());
  if (!$('#mBody', root)) return;
  if (!res.ok) { body.innerHTML = modalErrHtml(res, 'Failed to load methods'); return; }
  const data = res.data || { total: 0, items: [] };
  const items = data.items || [];
  methodsUI.total = Number(data.total || 0);
  body.dataset.loaded = '1';
  body.innerHTML = items.length ? ctTableHtml({
    columns: [
      { label: 'Method', value: r => r.method_id, render: v => `<span class="mono">${esc(v)}</span>` },
      { label: 'Version', value: r => r.version, render: v => `<span class="mono">${esc(v)}</span>` },
      { label: 'Name', value: r => r.name || '-' },
      { label: 'Provider', value: r => r, render: v => `<span class="chip">${esc(v.provider_type)}</span> <span class="mono small">${esc(v.provider_id)}@${esc(v.provider_version)}</span>` },
      { label: 'Side effect', value: r => r.side_effect, render: v => v ? '<span class="chip">side effect</span>' : '<span class="chip line">pure</span>' },
      { label: 'Status', value: r => r.status, render: v => stChip(v) },
    ],
    rows: items,
    actions: [{ key: 'detail', label: 'Details' }],
    empty: 'No methods match the filter.',
  }) : '<div class="empty"><b>No methods match the filter</b></div>';
  body.querySelectorAll('[data-act]').forEach(btn => {
    const r = items[Number(btn.getAttribute('data-idx'))];
    if (r) btn.addEventListener('click', () => openMethodDetailModal(r.method_id, r.version));
  });
  const pager = $('#mPager', root);
  if (pager) {
    const pages = Math.max(1, Math.ceil(methodsUI.total / f.page_size));
    pager.innerHTML = `<span>Total ${methodsUI.total} · page ${f.page}/${pages}</span><span class="spacer"></span>
      <button class="btn ghost sm" data-page="${f.page - 1}" ${f.page <= 1 ? 'disabled' : ''} type="button">Previous</button>
      <button class="btn ghost sm" data-page="${f.page + 1}" ${f.page >= pages ? 'disabled' : ''} type="button">Next</button>`;
  }
  state.refresh = () => loadMethodsData(root, true);
}

async function openMethodDetailModal(methodId, version) {
  const res = await request('GET', `/methods/${encodeURIComponent(methodId)}/versions/${encodeURIComponent(version)}`);
  if (!res.ok) { openModal({ title: 'Method details', body: modalErrHtml(res, 'Failed to read method details') }); return; }
  const m = res.data || {};
  const inputSchema = parseMaybeJson(m.input_schema_json !== undefined ? m.input_schema_json : m.input_schema);
  const outputSchema = parseMaybeJson(m.output_schema_json !== undefined ? m.output_schema_json : m.output_schema);
  const retry = parseMaybeJson(m.retry_policy_json !== undefined ? m.retry_policy_json : m.retry_policy);
  openModal({
    title: `Method ${methodId}@${version}`,
    wide: true,
    body: `
      <div class="run-meta-line">${stChip(m.status)}<span class="chip">${esc(m.provider_type)}</span><span class="mono small">${esc(m.provider_id)}@${esc(m.provider_version)}</span>${m.side_effect ? '<span class="chip">side effect</span>' : '<span class="chip line">pure</span>'}<span class="chip mono">${esc(m.idempotency || 'none')}</span></div>
      ${m.name ? `<p class="muted" style="margin:8px 0">${esc(m.name)}${m.description ? ' — ' + esc(m.description) : ''}</p>` : ''}
      <div class="sub-title">Input schema</div>${jsonBlock(inputSchema)}
      <div class="sub-title" style="margin-top:12px">Output schema</div>${jsonBlock(outputSchema)}
      <div class="sub-title" style="margin-top:12px">Default retry policy</div>${jsonBlock(retry)}
      <div class="inline-group" style="margin-top:12px"><button class="btn ghost sm" id="copyMethodJson" type="button">${icon('copy', 12)} Copy JSON</button></div>
      <details style="margin-top:10px"><summary class="muted small">Raw JSON</summary>${jsonBlock(m)}</details>`,
    onMount(rootEl, close) {
      const btn = rootEl.querySelector('#copyMethodJson');
      if (btn) btn.addEventListener('click', () => copyText(JSON.stringify(m, null, 2), 'Method JSON copied'));
    }
  });
}

/* ================================================================== */
/* Plugins                                                             */
/* ================================================================== */
const pluginsUI = { filter: { status: '', plugin_id: '' }, items: [], loaded: false, page: 1, pageSize: 50, total: 0 };

async function renderPluginsView(root) {
  root.innerHTML = `<div class="page">
    <div class="page-head"><div><h1>Plugins ${helpTip('Upload Python plugin ZIPs (manifest.json + __init__.py + method modules). Uploaded plugins start as uploaded; enable to register methods. Dependencies must already exist in the runtime environment.')}</h1></div>
      <div class="head-actions"><button class="btn ghost" id="plRef" type="button">${icon('refresh', 13)} Refresh</button></div></div>
    <div class="panel" style="margin-bottom:14px">
      <div class="section-head"><div class="sub-title">Upload plugin ZIP</div></div>
      <div class="upload-zone" id="plZone">
        <div class="grow"><b id="plFileName">Drag a plugin ZIP here, or click to choose a file</b><span id="plFileMeta">Example ZIPs are on the Examples page</span></div>
        <input type="file" id="plFile" accept=".zip,application/zip" class="hidden">
        <button class="btn sm" id="plChoose" type="button">Choose ZIP</button>
        <button class="btn primary sm" id="plUpload" type="button" disabled>${icon('download', 13)} Upload</button>
      </div>
    </div>
    <div class="toolbar">
      <select class="select" id="plStatus" style="width:auto">
        <option value="">All statuses</option>
        ${PLUGIN_STATUSES.map(s => `<option value="${s}" ${pluginsUI.filter.status === s ? 'selected' : ''}>${s}</option>`).join('')}
      </select>
      <input class="input" id="plId" placeholder="Filter by plugin_id" value="${esc(pluginsUI.filter.plugin_id)}" style="width:180px">
      <button class="btn sm" id="plApply" type="button">Filter</button>
      <span class="spacer"></span><span class="muted small" id="plCount"></span>
    </div>
    <div id="plBody"><div class="empty">Loading…</div></div>
    <div class="pager" id="plPager"></div>
  </div>`;
  // upload zone
  const zone = $('#plZone', root);
  const fileInput = $('#plFile', root);
  const uploadBtn = $('#plUpload', root);
  let selectedFile = null;
  const setSelectedFile = (file) => {
    selectedFile = file || null;
    const nameEl = $('#plFileName', root), metaEl = $('#plFileMeta', root);
    if (!selectedFile) {
      nameEl.textContent = 'Drag a plugin ZIP here, or click to choose a file';
      metaEl.textContent = 'Example ZIPs are on the Examples page';
      uploadBtn.disabled = true;
      return;
    }
    const kb = selectedFile.size / 1024;
    nameEl.textContent = selectedFile.name;
    metaEl.textContent = kb > 1024 ? `${(kb / 1024).toFixed(2)} MB` : `${kb.toFixed(1)} KB`;
    uploadBtn.disabled = false;
  };
  $('#plChoose', root).addEventListener('click', () => fileInput.click());
  zone.addEventListener('click', (e) => { if (e.target === zone || e.target.closest('.grow')) fileInput.click(); });
  fileInput.addEventListener('change', () => setSelectedFile(fileInput.files && fileInput.files[0]));
  ['dragenter', 'dragover'].forEach(ev => zone.addEventListener(ev, (e) => { e.preventDefault(); zone.classList.add('drag'); }));
  ['dragleave', 'drop'].forEach(ev => zone.addEventListener(ev, (e) => { e.preventDefault(); zone.classList.remove('drag'); }));
  zone.addEventListener('drop', (e) => {
    const files = e.dataTransfer && e.dataTransfer.files;
    if (files && files.length) {
      if (!/\.zip$/i.test(files[0].name)) { toast('Please choose a .zip plugin package', 'bad'); return; }
      setSelectedFile(files[0]);
    }
  });
  uploadBtn.addEventListener('click', async () => {
    if (!selectedFile) return;
    if (!/\.zip$/i.test(selectedFile.name)) { toast('Please choose a .zip plugin package', 'bad'); return; }
    const fd = new FormData();
    fd.append('file', selectedFile, selectedFile.name);
    uploadBtn.disabled = true;
    uploadBtn.textContent = 'Uploading…';
    const res = await requestForm('POST', '/plugins/upload', fd);
    uploadBtn.disabled = false;
    uploadBtn.innerHTML = `${icon('download', 13)} Upload`;
    if (!res.ok) { openModal({ title: 'Plugin upload failed', body: modalErrHtml(res, 'Upload failed') }); return; }
    const p = res.data || {};
    toast(`Plugin uploaded: ${p.plugin_id || ''}@${p.version || ''} (${p.status || 'uploaded'})`);
    setSelectedFile(null);
    fileInput.value = '';
    loadPluginsData(root, true);
    if (p.plugin_id && p.version) openPluginDetailModal(p.plugin_id, p.version);
  });
  // filters
  $('#plApply', root).addEventListener('click', () => {
    pluginsUI.filter.status = $('#plStatus', root).value;
    pluginsUI.filter.plugin_id = $('#plId', root).value.trim();
    pluginsUI.page = 1;
    loadPluginsData(root, false);
  });
  $('#plId', root).addEventListener('keydown', (e) => { if (e.key === 'Enter') $('#plApply', root).click(); });
  $('#plStatus', root).addEventListener('change', () => $('#plApply', root).click());
  $('#plRef', root).addEventListener('click', () => loadPluginsData(root, true));
  $('#plPager', root).addEventListener('click', (e) => {
    const btn = e.target.closest('[data-page]');
    if (!btn || btn.disabled) return;
    pluginsUI.page = Number(btn.getAttribute('data-page')) || 1;
    loadPluginsData(root, false);
  });
  await loadPluginsData(root, false);
}

async function loadPluginsData(root, silent) {
  const body = $('#plBody', root);
  if (!body) return;
  if (!silent && !pluginsUI.loaded) body.innerHTML = '<div class="empty">Loading…</div>';
  const f = pluginsUI.filter;
  const params = new URLSearchParams();
  params.set('page', String(pluginsUI.page));
  params.set('page_size', String(pluginsUI.pageSize));
  if (f.status) params.set('status', f.status);
  if (f.plugin_id) params.set('plugin_id', f.plugin_id);
  const res = await request('GET', '/plugins?' + params.toString());
  if (!$('#plBody', root)) return;
  if (!res.ok) { body.innerHTML = modalErrHtml(res, 'Failed to load plugins'); return; }
  const data = res.data || { total: 0, items: [] };
  pluginsUI.items = data.items || [];
  pluginsUI.total = Number(data.total || 0);
  pluginsUI.loaded = true;
  const count = $('#plCount', root);
  if (count) count.textContent = `${pluginsUI.total} versions`;
  const items = pluginsUI.items;
  body.innerHTML = items.length ? ctTableHtml({
    columns: [
      { label: 'Plugin', value: r => r.plugin_id, render: v => `<span class="mono">${esc(v)}</span>` },
      { label: 'Version', value: r => r.version, render: v => `<span class="mono">${esc(v)}</span>` },
      { label: 'Status', value: r => r.status, render: v => stChip(v) },
      { label: 'Methods', value: r => r.method_count !== undefined ? r.method_count : '-' },
      { label: 'Description / last error', value: r => r.last_error || r.description || '-', render: (v, r) => r.last_error ? `<span class="small" style="color:var(--bad)" title="${esc(v)}">${esc(shortId(v, 80))}</span>` : esc(v) },
      { label: 'Updated', value: r => r.updated_at, render: v => esc(fmtShort(v)) },
    ],
    rows: items,
    actions: [
      { key: 'detail', label: 'Details', run: r => openPluginDetailModal(r.plugin_id, r.version) },
      { key: 'enable', label: 'Enable', hidden: r => !['uploaded', 'disabled', 'failed', 'uninstalled'].includes(r.status), run: r => handlePluginAction('enable', r.plugin_id, r.version, root) },
      { key: 'disable', label: 'Disable', hidden: r => r.status !== 'enabled', run: r => handlePluginAction('disable', r.plugin_id, r.version, root) },
      { key: 'uninstall', label: 'Uninstall', hidden: r => !['enabled', 'disabled', 'uploaded', 'failed'].includes(r.status), run: r => handlePluginAction('uninstall', r.plugin_id, r.version, root) },
      { key: 'delete', label: 'Delete', danger: true, run: r => handlePluginAction('delete', r.plugin_id, r.version, root) },
    ],
    empty: 'No plugin versions yet. Upload a ZIP to get started.',
  }) : '<div class="empty"><b>No plugin versions yet</b>Upload a ZIP package above to get started.</div>';
  bindCtActions(body, items, [{ key: 'detail' }, { key: 'enable' }, { key: 'disable' }, { key: 'uninstall' }, { key: 'delete' }]);
  const pager = $('#plPager', root);
  if (pager) {
    const pages = Math.max(1, Math.ceil(pluginsUI.total / pluginsUI.pageSize));
    pager.innerHTML = `<span>Total ${pluginsUI.total} · page ${pluginsUI.page}/${pages}</span><span class="spacer"></span>
      <button class="btn ghost sm" data-page="${pluginsUI.page - 1}" ${pluginsUI.page <= 1 ? 'disabled' : ''} type="button">Previous</button>
      <button class="btn ghost sm" data-page="${pluginsUI.page + 1}" ${pluginsUI.page >= pages ? 'disabled' : ''} type="button">Next</button>`;
  }
  state.refresh = () => loadPluginsData(root, true);
}

async function handlePluginAction(action, pluginId, version, root) {
  const label = `${pluginId}@${version}`;
  if (action === 'uninstall') {
    const ok = await confirmDialog({ title: 'Uninstall plugin version', message: `Uninstall ${label}? Installed files move to cold backup and methods are disabled; the version can be enabled again later.`, confirmText: 'Uninstall', danger: true });
    if (!ok) return;
  } else if (action === 'delete') {
    const ok = await confirmDialog({ title: 'Delete plugin version', message: `Delete plugin ${label}? This removes records and files and cannot be undone. Active runs or published task references reject the request.`, confirmText: 'Delete permanently', danger: true });
    if (!ok) return;
  }
  let res;
  if (action === 'enable') res = await request('POST', `/plugins/${encodeURIComponent(pluginId)}/versions/${encodeURIComponent(version)}/enable`, { body: {} });
  else if (action === 'disable') res = await request('POST', `/plugins/${encodeURIComponent(pluginId)}/versions/${encodeURIComponent(version)}/disable`, { body: {} });
  else if (action === 'uninstall') res = await request('POST', `/plugins/${encodeURIComponent(pluginId)}/versions/${encodeURIComponent(version)}/uninstall`, { body: {} });
  else if (action === 'delete') res = await request('DELETE', `/plugins/${encodeURIComponent(pluginId)}/versions/${encodeURIComponent(version)}`);
  if (res && res.ok) {
    toast(`${label} ${({ enable: 'enabled', disable: 'disabled', uninstall: 'uninstalled', delete: 'deleted' })[action] || 'updated'}`);
  } else if (res) {
    openModal({ title: 'Plugin operation failed', body: modalErrHtml(res, 'Plugin operation failed') });
  }
  if (root && state.view === 'plugins') loadPluginsData(root, true);
}

async function openPluginDetailModal(pluginId, version) {
  const res = await request('GET', `/plugins/${encodeURIComponent(pluginId)}/versions/${encodeURIComponent(version)}`);
  if (!res.ok) { openModal({ title: 'Plugin details', body: modalErrHtml(res, 'Failed to read plugin details') }); return; }
  const p = res.data || {};
  const methods = p.methods || [];
  const assetsHtml = Object.keys(p.public_assets || {}).length
    ? `<div class="sub-title" style="margin-top:12px">Declared assets</div>` + Object.entries(p.public_assets).map(([name, a]) =>
      `<div class="mono small"><a style="color:var(--accent)" target="_blank" rel="noopener noreferrer" href="${esc(String(state.baseUrl).replace(/\/+$/, '') + '/assets/' + encodeURIComponent(p.plugin_id) + '/' + encodeURIComponent(p.version) + '/' + name)}">${esc(name)}</a> · ${esc(a.size_bytes)} bytes</div>`).join('')
    : '';
  openModal({
    title: `Plugin ${pluginId}@${version}`,
    wide: true,
    body: `
      <div class="run-meta-line">${stChip(p.status)}<span class="mono small">${esc(p.plugin_id)}@${esc(p.version)}</span>${p.name && p.name !== p.plugin_id ? `<span class="muted small">${esc(p.name)}</span>` : ''}</div>
      ${p.last_error ? `<div class="errors">${errorBox({ error: { code: 'LAST_ERROR', message: p.last_error } }, 'Last load error')}</div>` : ''}
      ${assetsHtml}
      <div class="kv-row"><div class="k">DuraCron API version</div><div class="mono">${esc(p.engine_api_version || '-')}</div></div>
      <div class="kv-row"><div class="k">Entrypoint</div><div class="mono">${esc(p.entrypoint || '-')}</div></div>
      <div class="kv-row"><div class="k">Uploaded</div><div>${esc(fmtShort(p.created_at))}</div></div>
      <div class="kv-row"><div class="k">Install path</div><div class="mono small" style="word-break:break-all">${esc(p.install_path || '-')}</div></div>
      ${p.description ? `<div class="kv-row"><div class="k">Description</div><div>${esc(p.description)}</div></div>` : ''}
      <div class="sub-title" style="margin-top:12px">Declared methods (${methods.length})</div>
      ${methods.length ? methods.map(m => `
        <details class="doc-entry"><summary class="mono">${esc(m.method_id)}@${esc(m.version)} ${m.side_effect ? '· side effect' : '· pure'}</summary>
          ${m.name ? `<div class="small" style="margin-top:8px"><b>${esc(m.name)}</b>${m.description ? ' — ' + esc(m.description) : ''}</div>` : ''}
          <div class="doc-label">Input schema</div>${jsonBlock(m.input_schema || {})}
          <div class="doc-label">Output schema</div>${jsonBlock(m.output_schema || {})}
        </details>`).join('') : '<div class="muted small">No methods declared in manifest</div>'}
      <details style="margin-top:10px"><summary class="muted small">Raw JSON</summary>${jsonBlock(p)}</details>`,
    onMount(rootEl, close) {
      const btn = rootEl.querySelector('#copyPluginJson');
      if (btn) btn.addEventListener('click', () => copyText(JSON.stringify(p, null, 2), 'Plugin JSON copied'));
    }
  });
}
