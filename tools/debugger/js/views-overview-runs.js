/* Overview, live execution queue, runs list and run detail drawer */
'use strict';

function autoRefreshSelectHtml() {
  const options = [[0, 'Off'], [1000, '1s'], [2000, '2s'], [5000, '5s']];
  return `<label class="row small muted gap-6 nowrap">Auto-refresh
    <select class="select sm" id="autoRefreshSel" style="width:auto">
      ${options.map(([v, l]) => `<option value="${v}" ${state.autoRefreshMs === v ? 'selected' : ''}>${l}</option>`).join('')}
    </select>
  </label>`;
}

function bindAutoRefreshSelect(root) {
  const sel = root.querySelector('#autoRefreshSel');
  if (!sel) return;
  sel.addEventListener('change', () => {
    state.autoRefreshMs = Number(sel.value) || 0;
    savePrefs();
    toast(state.autoRefreshMs ? `Auto-refresh set to every ${state.autoRefreshMs / 1000} seconds` : 'Auto-refresh disabled', 'info', 1600);
  });
}

function onboardingHtml() {
  const bashCmd = "ENGINE_CORS_ORIGINS='*' python -m uvicorn app.main:app --host 127.0.0.1 --port 8000";
  const psCmd = "$env:ENGINE_CORS_ORIGINS='*'; python -m uvicorn app.main:app --host 127.0.0.1 --port 8000";
  const dockerCmd = "docker run -d --name duracron -p 8000:8000 -e ENGINE_CORS_ORIGINS='*' -e ENGINE_SEED_EXAMPLES=true -v duracron_data:/app/data -v duracron_plugins:/app/plugins duracron";
  return `
  <div class="card onboard">
    <h2>Connect to a local DuraCron instance</h2>
    <p>This is a pure static test and debug console: it has no backend of its own, requires no login, and all data is fetched directly from the browser by calling DuraCron's HTTP API  services. Start DuraCron and allow cross-origin requests first, then enter the address at the top and click Test Connection.</p>
    <div class="steps">
      <div class="step">
        <div class="step-num">1</div>
        <h4>Start DuraCron and enable CORS</h4>
        <p>DuraCron does not return CORS  headers by default. When a static page is opened from <code>file://</code> , its origin is <code>null</code>; set <code>ENGINE_CORS_ORIGINS='*'</code> (or <code>null</code>) and restart.</p>
      </div>
      <div class="step">
        <div class="step-num">2</div>
        <h4>Enter the instance URL and Token</h4>
        <p>e.g. <code>http://localhost:8000</code>. If DuraCron has <code>ENGINE_ADMIN_TOKEN</code> configured, enter the same Token; locally it is not set by default and can be left blank.</p>
      </div>
      <div class="step">
        <div class="step-num">3</div>
        <h4>Test connection and start debugging</h4>
        <p>Once connected, it shows health status, the execution queue, event logs, and consoles for Tasks, Methods, Plugins, Routes, Schedules, Webhooks, API and the Database.</p>
      </div>
    </div>
    <div class="section-title">Common startup options (CORS enabled)</div>
    <div class="cmd">${esc(bashCmd)}<button class="btn ghost sm copy-btn" data-copy-text="${esc(bashCmd)}" type="button">Copy</button></div>
    <div class="cmd">${esc(psCmd)}<button class="btn ghost sm copy-btn" data-copy-text="${esc(psCmd)}" type="button">Copy</button></div>
    <div class="cmd">${esc(dockerCmd)}<button class="btn ghost sm copy-btn" data-copy-text="${esc(dockerCmd)}" type="button">Copy</button></div>
    <div class="small muted mt-12">Stricter option:<code>ENGINE_CORS_ORIGINS='null,http://localhost:5173'</code>; only allow the origins you need. Restart DuraCron and refresh this page.</div>
    <div class="row mt-16">
      <button class="btn primary lg" data-onboard-connect type="button">${icon('refresh', 15)} Test Connection</button>
      <span class="small muted">or press Enter  in the top input to test the connection</span>
    </div>
  </div>`;
}

function bindOnboardConnect(root) {
  $$('[data-onboard-connect]', root).forEach(btn => btn.addEventListener('click', () => testConnection(false)));
}

function renderNotConnected(root, title, sub = '') {
  root.innerHTML = `
    <div class="page-head"><div><h1 class="page-title">${esc(title)}</h1>${sub ? `<p class="page-sub">${esc(sub)}</p>` : ''}</div></div>
    ${connIssueHtml()}
    ${onboardingHtml()}`;
  bindOnboardConnect(root);
}

/* ================================================================== */
/* Overview                                                            */
/* ================================================================== */
function connIssueHtml() {
  const c = state.conn;
  if (!c.testAt || !c.healthOk || state.connected) return '';
  if (!c.readyOk) {
    const checks = c.readyChecks || {};
    const bad = Object.keys(checks).filter(k => !checks[k]);
    return `<div class="alert warn"><div><div class="alert-title">Instance is reachable but not ready (/readyz  did not pass)</div>
      <div>Failed checks: ${bad.length ? bad.map(k => `<code>${esc(k)}</code>`).join(', ') : 'unknown'}. Check the database, plugin directory, and Worker  pool status, then retry.</div></div></div>`;
  }
  if (!c.authOk) {
    return `<div class="alert warn"><div><div class="alert-title">Instance is reachable, but management API authentication failed (HTTP 401)</div>
      <div>Enter the correct value in the Admin Token field at the top matching DuraCron <code>ENGINE_ADMIN_TOKEN</code>  value, then click Test Connection again. You can still view health and Webhook, but cannot read management data.</div></div></div>`;
  }
  return '';
}

function viewOverview(root) {
  if (!state.connected) {
    root.innerHTML = `
      <div class="page-head"><div><h1 class="page-title">Overview</h1><p class="page-sub">Connect to a local DuraCron instance to view health status, core stats, active queue, and recent runs.</p></div></div>
      ${connIssueHtml()}
      ${onboardingHtml()}`;
    bindOnboardConnect(root);
    state.currentRefresh = null;
    return;
  }
  root.innerHTML = `
    <div class="page-head">
      <div>
        <h1 class="page-title">Overview <span class="badge st-success"><i class="dot"></i>Connected</span></h1>
        <p class="page-sub">View DuraCron health, core data stats, and an execution queue snapshot.</p>
      </div>
      <div class="page-actions">
        ${autoRefreshSelectHtml()}
        <button class="btn" data-refresh-view type="button">${icon('refresh', 14)} Refresh</button>
      </div>
    </div>
    <div id="ovStats" class="stat-grid"></div>
    <div class="grid grid-2">
      <div class="card">
        <div class="card-head"><div class="card-title">${icon('info', 15)} DuraCron Status</div><span id="ovUpdated" class="card-sub"></span></div>
        <div class="card-body" id="ovEngine"></div>
      </div>
      <div class="card">
        <div class="card-head"><div class="card-title"><i class="live-dot"></i> Active Queue Snapshot</div><button class="btn ghost sm" data-goto-view="queue" type="button">View full queue -></button></div>
        <div class="card-body" id="ovActive"></div>
      </div>
    </div>
    <div class="card section-gap">
      <div class="card-head"><div class="card-title">${icon('runs', 15)} Recent Runs</div><button class="btn ghost sm" data-goto-view="runs" type="button">All runs -></button></div>
      <div class="card-body tight" id="ovRecent"></div>
    </div>
    <div class="card section-gap">
      <div class="card-head"><div class="card-title">Quick Actions</div></div>
      <div class="card-body row wrap gap-12">
        <button class="btn" data-goto-view="tasks" type="button">${icon('tasks', 14)} Tasks and Runs</button>
        <button class="btn" data-goto-view="plugins" type="button">${icon('plugins', 14)} Upload / Manage Plugins</button>
        <button class="btn" data-goto-view="webhooks" type="button">${icon('webhooks', 14)} Webhook Debugging</button>
        <button class="btn" data-goto-view="api" type="button">${icon('api', 14)} API Console</button>
        <button class="btn ghost" id="ovDisconnect" type="button">Disconnect</button>
      </div>
    </div>`;
  bindAutoRefreshSelect(root);
  root.querySelector('[data-refresh-view]').addEventListener('click', () => loadOverview(false));
  $$('[data-goto-view]', root).forEach(b => b.addEventListener('click', () => setView(b.getAttribute('data-goto-view'))));
  const disc = $('#ovDisconnect', root);
  if (disc) disc.addEventListener('click', disconnect);
  bindRunOpenDelegation(root);
  state.currentRefresh = () => loadOverview(true);
  loadOverview(false);
  root.insertAdjacentHTML('beforeend','<details class="card card-body"><summary>Engine statistics</summary><div id="overviewStats">Loading…</div></details>');
  request('GET','/api/v1/stats',{log:false}).then(r=>{
    const box=$('#overviewStats',root);
    if(box)box.innerHTML=r.ok?jsonBlock(r.data,'short'):r.status===403?'Denied':r.status===404?'Unsupported':'Unavailable';
  });
}

async function loadOverview(silent) {
  const root = $('#view');
  if (!root || state.view !== 'overview' || !state.connected) return;
  try {
    const activeCalls = ACTIVE_STATUSES.map(s => request('GET', `/runs?status=${s}&page=1&page_size=5`, { log: false }));
    const [health, ready, tasks, methods, plugins, routes, schedules, runs, ...activeRes] = await Promise.all([
      request('GET', '/healthz', { auth: false, log: false }),
      request('GET', '/readyz', { auth: false, log: false }),
      request('GET', '/tasks?page=1&page_size=1', { log: false }),
      request('GET', '/methods?page=1&page_size=1', { log: false }),
      request('GET', '/plugins?page=1&page_size=1', { log: false }),
      request('GET', '/routes?page=1&page_size=1', { log: false }),
      request('GET', '/schedules?page=1&page_size=1', { log: false }),
      request('GET', '/runs?page=1&page_size=8', { log: false }),
      ...activeCalls
    ]);
    if (health.network) {
      state.connected = false;
      state.conn.healthOk = false;
      updateConnUi();
      updateFootInfo();
      renderView('overview');
      return;
    }
    if(state.conn.readyOk!==ready.ok){state.conn.readyOk=ready.ok;updateConnUi();paintProfiles();}
    const stat = (label, value, foot, color, target) => `
      <div class="stat-card" style="--sc:${color}" ${target ? `data-goto-view="${target}"` : ''}>
        <div class="stat-label">${esc(label)}</div>
        <div class="stat-value">${esc(value)}</div>
        <div class="stat-foot">${esc(foot)}</div>
      </div>`;
    const activeItems = [];
    let activeTotal = 0;
    ACTIVE_STATUSES.forEach((s, i) => {
      const r = activeRes[i];
      if (r && r.ok && r.data) {
        activeTotal += Number(r.data.total || 0);
        (r.data.items || []).forEach(it => activeItems.push(it));
      }
    });
    activeItems.sort((a, b) => new Date(b.created_at).getTime() - new Date(a.created_at).getTime());

    const statsEl = $('#ovStats', root);
    if (statsEl) {
      const statsHtml = [
        stat('Tasks', tasks.data ? tasks.data.total : '-', 'imported Tasks', '#4c9aff', 'tasks'),
        stat('Active Runs', activeTotal, 'Pending / Running / Waiting / Cancelling', '#36d6c3', 'queue'),
        stat('All Runs', runs.data ? runs.data.total : '-', 'run history', '#a78bfa', 'runs'),
        stat('Methods', methods.data ? methods.data.total : '-', 'built-in + plugin methods', '#f5b942', 'methods'),
        stat('Plugins', plugins.data ? plugins.data.total : '-', 'plugin versions', '#38bdf8', 'plugins'),
        stat('Routes', routes.data ? routes.data.total : '-', 'webhook routes', '#fb923c', 'routes'),
        stat('Schedules', schedules.data ? schedules.data.total : '-', 'cron schedules', '#f472b6', 'schedules'),
        stat('Instance latency', (state.conn.latencyMs !== null && state.conn.latencyMs !== undefined ? state.conn.latencyMs : '-') + ' ms', 'GET /healthz round trip', '#3ddc97', null)
      ].join('');
      // Rebuild the cards only when the values changed; rebind their nav handlers with the new nodes
      if (patchHtml(statsEl, statsHtml)) {
        $$('[data-goto-view]', statsEl).forEach(b => b.addEventListener('click', () => setView(b.getAttribute('data-goto-view'))));
      }
    }

    const updatedEl = $('#ovUpdated', root);
    if (updatedEl) updatedEl.textContent = 'Updated at  ' + fmtTime(new Date().toISOString());

    const engEl = $('#ovEngine', root);
    if (engEl) {
      const checks = (ready.data && ready.data.checks) || state.conn.readyChecks || {};
      const checkItems = Object.keys(checks).map(k => {
        const ok = !!checks[k];
        return `<span class="check-item ${ok ? '' : 'bad'}"><span class="ck">${ok ? '✓' : '✕'}</span>${esc(k)}</span>`;
      }).join('');
      const authText = state.conn.authOk
        ? (state.token ? 'Bearer Token verified' : 'No Token required (not configured on DuraCron)')
        : 'Token invalid or missing (401)';
      patchHtml(engEl, `
        <div class="kv-list">
          <div class="kv-item"><div class="kv-label">Instance URL</div><div class="kv-value mono">${esc(baseUrl())}</div></div>
          <div class="kv-item"><div class="kv-label">Service</div><div class="kv-value">DuraCron</div></div>
          <div class="kv-item"><div class="kv-label">Admin API Authentication</div><div class="kv-value">${state.conn.authOk ? `<span style="color:var(--green)">${esc(authText)}</span>` : `<span style="color:var(--red)">${esc(authText)}</span>`}</div></div>
          <div class="kv-item"><div class="kv-label">Readiness</div><div class="kv-value">${ready.ok ? badge('ready', 'Ready') : badge('failed', 'Not ready')}</div></div>
        </div>
        <div class="divider"></div>
        <div class="section-title">Readiness checks</div>
        <div class="check-list">${checkItems || '<span class="muted small">No checks</span>'}</div>
        ${!state.conn.authOk ? '<div class="alert warn"><div>Health check is reachable, but management API returns 401. Enter the correct <code>ENGINE_ADMIN_TOKEN</code>  at the top and test the connection again.</div></div>' : ''}
      `);
    }

    const activeEl = $('#ovActive', root);
    if (activeEl) {
      if (!activeItems.length) {
        patchHtml(activeEl, '<div class="empty-state" style="padding:22px 10px"><h4>No active runs</h4><p>Trigger a task via API, Webhook, or Schedule and active runs will appear here in real time.</p></div>');
      } else {
        patchHtml(activeEl, `<div class="history-list">` + activeItems.slice(0, 6).map(r => `
          <div class="history-item" data-open-run="${esc(r.run_id)}" style="justify-content:space-between">
            <div class="row gap-6" style="min-width:0">
              ${badge(r.status)}
              <span class="mono" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(r.task_id)}@${esc(r.task_version)}</span>
            </div>
            <div class="row gap-6">
              <span class="faint small mono">${esc(runIdShort(r.run_id))}</span>
              <span class="faint small">${esc(durBetween(r.started_at || r.created_at, null))}</span>
            </div>
          </div>`).join('') + `</div>`);
      }
    }

    const recentEl = $('#ovRecent', root);
    if (recentEl) {
      const items = (runs.data && runs.data.items) || [];
      patchHtml(recentEl, items.length ? runsTableMiniHtml(items) : '<div class="table-empty">No runs yet. Select a published task on the Tasks page and run it.</div>');
    }
  } catch (e) {
    // Defensive: don't break polling loop
    if(!(e instanceof ExpiredRequest))diagnostic('Error','Overview refresh failed');
  }
}

function runIdShort(runId) {
  if (!runId) return '-';
  const s = String(runId);
  return s.length > 16 ? s.slice(0, 16) + '...' : s;
}

function runsTableMiniHtml(items) {
  return `<div class="table-wrap"><table class="table">
    <thead><tr><th>Run</th><th>Task</th><th>Status</th><th>Trigger</th><th>Created</th><th>Duration</th></tr></thead>
    <tbody>${items.map(r => `<tr tabindex="0" class="clickable" data-open-run="${esc(r.run_id)}">
      <td class="id-cell"><span class="link-btn">${esc(runIdShort(r.run_id))}</span></td>
      <td><span class="strong">${esc(r.task_id)}</span> <span class="muted">@${esc(r.task_version)}</span></td>
      <td>${badge(r.status)}</td>
      <td>${triggerBadge(r.trigger_source)}</td>
      <td class="nowrap muted">${esc(fmtShortTime(r.created_at))}</td>
      <td class="nowrap muted">${esc(durBetween(r.started_at || r.created_at, r.finished_at))}</td>
    </tr>`).join('')}</tbody></table></div>`;
}

function bindRunOpenDelegation(root) {
  if (!root || root.dataset.runDelegationBound) return;
  root.dataset.runDelegationBound = '1';
  root.addEventListener('keydown',e=>{if(e.key==='Enter'&&e.target.matches('tr[data-open-run]'))openRunDrawer(e.target.dataset.openRun);});
  root.addEventListener('click', (e) => {
    const interactive = e.target.closest('button, a, input, select, textarea, label');
    if (interactive && !interactive.hasAttribute('data-open-run')) return; // action buttons inside a clickable row/card
    if (e.target.closest('[data-copy-text]')) return;
    const el = e.target.closest('[data-open-run]');
    if (!el) return;
    const rid = el.getAttribute('data-open-run');
    if(!rid)return;
    if(el.tagName==='TR'){
      inspect('<h3>Run</h3><code>'+esc(rid)+'</code><div class="row gap-6"><button class="btn primary" id="openPreview">Open</button><button class="btn" id="copyPreview">Copy ID</button></div><div id="runPreview"></div>');
      $('#openPreview').onclick=()=>openRunDrawer(rid);
      $('#copyPreview').onclick=()=>copyText(rid);
      const preview=$('#runPreview');
      request('GET','/runs/'+encodeURIComponent(rid),{resourceKey:'run-preview'}).then(r=>{preview.innerHTML=r.ok?jsonBlock(r.data,'tall'):'Unavailable';});
    }else openRunDrawer(rid);
  });
}

/* ================================================================== */
/* Execution queue                                                     */
/* ================================================================== */
const ACTIVE_META = {
  pending: { label: 'Pending', desc: 'Waiting for a worker to claim', color: 'var(--amber)' },
  running: { label: 'Running', desc: 'Worker processing', color: 'var(--accent)' },
  waiting: { label: 'Waiting', desc: 'Waiting for parallel branches or subflows', color: 'var(--purple)' },
  cancelling: { label: 'Cancelling', desc: 'Waiting for running nodes to exit cooperatively', color: 'var(--orange)' }
};

function viewQueue(root) {
  if (!state.connected) { renderNotConnected(root, 'Execution Queue', 'View active Run  queue, current nodes, and recent runs.'); return; }
  root.innerHTML = `
    <div class="page-head">
      <div>
        <h1 class="page-title"><i class="live-dot"></i> Execution Queue</h1>
        <p class="page-sub">Live view of active runs across pending, running, waiting, and cancelling states, plus current nodes and progress. Click a card for Run details.</p>
      </div>
      <div class="page-actions">
        <span id="queueState" class="small muted mono"></span>
        <button class="btn" id="queueToggleBtn" type="button" title="Pause or resume execution of new jobs (POST /api/v1/queue/pause | /queue/resume)">Pause Queue</button>
        <span id="queueUpdated" class="small muted mono"></span>
        ${autoRefreshSelectHtml()}
        <button class="btn" id="queueRefresh" type="button">${icon('refresh', 14)} Refresh Now</button>
      </div>
    </div>
    <div class="queue-summary" id="queueSummary"></div>
    <div class="queue-board" id="queueBoard"></div>
    <div class="card section-gap">
      <div class="card-head"><div class="card-title">${icon('runs', 15)} Recent Runs</div><button class="btn ghost sm" data-goto-view="runs" type="button">All runs -></button></div>
      <div class="card-body tight" id="queueRecent"></div>
    </div>`;
  bindAutoRefreshSelect(root);
  $('#queueRefresh', root).addEventListener('click', () => loadQueue(false));
  $('#queueToggleBtn', root).addEventListener('click', handleQueueToggle);
  $$('[data-goto-view]', root).forEach(b => b.addEventListener('click', () => setView(b.getAttribute('data-goto-view'))));
  bindRunOpenDelegation(root);
  root.addEventListener('click', (e) => {
    const cancelBtn = e.target.closest('[data-cancel-run]');
    if (!cancelBtn) return;
    e.stopPropagation();
    handleCancelRun(cancelBtn.getAttribute('data-cancel-run'));
  });
  state.currentRefresh = () => loadQueue(true);
  loadQueue(false);
}

async function loadQueue(silent) {
  if (state.view !== 'queue' || !state.connected) return;
  const summaryEl = $('#queueSummary');
  const boardEl = $('#queueBoard');
  if (!summaryEl || !boardEl) return;
  const activeReqs = ACTIVE_STATUSES.map(s => request('GET', `/runs?status=${s}&page=1&page_size=50`, { log: false }));
  const [recent, qRes, ...activeRes] = await Promise.all([
    request('GET', '/runs?page=1&page_size=10', { log: false }),
    request('GET', '/api/v1/queue', { log: false }),
    ...activeReqs
  ]);
  if (qRes && qRes.ok && qRes.data) {
    state.queuePaused = !!qRes.data.queue_paused;
    const stEl = $('#queueState');
    const toggleBtn = $('#queueToggleBtn');
    if (stEl) stEl.textContent = `Queue: ${state.queuePaused ? 'PAUSED' : 'running'} | Scheduler: ${qRes.data.scheduler_paused ? 'PAUSED' : 'running'} | active ${qRes.data.active_runs}/${qRes.data.active_runs_limit}`;
    if (toggleBtn) toggleBtn.textContent = state.queuePaused ? 'Resume Queue' : 'Pause Queue';
  }
  if (recent.network) {
    patchHtml(boardEl, `<div class="card" style="grid-column:1/-1"><div class="card-body">${connectedBannerHtml()}</div></div>`);
    bindCopyButtons(boardEl);
    return;
  }
  if (state.view !== 'queue') return;
  const groups = {};
  let totalActive = 0;
  ACTIVE_STATUSES.forEach((s, i) => {
    const r = activeRes[i];
    const items = (r && r.ok && r.data && r.data.items) || [];
    groups[s] = { items, total: r && r.data ? Number(r.data.total || 0) : items.length };
    totalActive += groups[s].total;
  });

  // Fetch nodes for visible active runs to show current node & progress
  const visibleRuns = [];
  ACTIVE_STATUSES.forEach(s => groups[s].items.slice(0, 12).forEach(r => visibleRuns.push(r)));
  const nodeReqs = visibleRuns.map(r => request('GET', `/runs/${r.run_id}/nodes?page=1&page_size=100`, { log: false }));
  const nodeResList = await Promise.all(nodeReqs);
  if (state.view !== 'queue') return;
  const nodesByRun = {};
  visibleRuns.forEach((r, i) => {
    const res = nodeResList[i];
    nodesByRun[r.run_id] = (res && res.ok && res.data && res.data.items) || [];
  });

  patchHtml(summaryEl, ACTIVE_STATUSES.map(s => `
    <div class="qsum-card" style="--qc:${ACTIVE_META[s].color}">
      <div>
        <div class="qsum-label"><span class="dot"></span>${esc(ACTIVE_META[s].label)}</div>
        <div class="small faint">${esc(ACTIVE_META[s].desc)}</div>
      </div>
      <div class="qsum-num">${groups[s].total}</div>
    </div>`).join(''));

  patchHtml(boardEl, ACTIVE_STATUSES.map(s => {
    const g = groups[s];
    const cards = g.items.slice(0, 12).map(r => queueCardHtml(r, nodesByRun[r.run_id] || [])).join('');
    const more = g.total > 12 ? `<div class="qempty">Plus ${g.total - 12} more; view them by status in Runs</div>` : '';
    return `<div class="qcol" style="--qc:${ACTIVE_META[s].color}">
      <div class="qcol-head"><span class="dot"></span>${esc(ACTIVE_META[s].label)}<span class="counter">${g.total}</span></div>
      <div class="qcol-body">${cards || '<div class="qempty">None</div>'}${more}</div>
    </div>`;
  }).join(''));

  const updatedEl = $('#queueUpdated');
  if (updatedEl) updatedEl.textContent = 'Updated at  ' + fmtTime(new Date().toISOString());

  const recentEl = $('#queueRecent');
  if (recentEl) {
    const items = (recent.data && recent.data.items) || [];
    patchHtml(recentEl, items.length ? runsTableMiniHtml(items) : '<div class="table-empty">No runs yet</div>');
  }
}

function queueCardHtml(r, nodes) {
  const running = nodes.filter(n => n.status === 'running');
  const pending = nodes.filter(n => n.status === 'pending');
  const current = running[0] || pending[0] || null;
  const doneCount = nodes.filter(n => ['success', 'failed', 'skipped', 'cancelled', 'timeout'].includes(n.status)).length;
  const pct = nodes.length ? Math.round(doneCount / nodes.length * 100) : 0;
  const taskLabel = `${r.task_id}@${r.task_version}`;
  return `<div class="qcard" data-open-run="${esc(r.run_id)}">
    <div class="qcard-title">
      ${badge(r.status)}
      <span class="task-name" title="${esc(taskLabel)}">${esc(taskLabel)}</span>
    </div>
    <div class="qcard-meta">
      <span class="mono" title="${esc(r.run_id)}">${esc(runIdShort(r.run_id))}</span>
      ${triggerBadge(r.trigger_source)}
      <span>${esc(durBetween(r.started_at || r.created_at, null))}</span>
    </div>
    ${current ? `<div class="qcard-node">${current.status === 'running' ? '<span class="spinner"></span>' : '<span class="faint">|</span>'}<span class="node-name" title="${esc(current.scope_key || '')}">${esc(current.node_id)}</span><span>${esc(current.status === 'running' ? 'Running' : 'pending')}${current.attempt > 1 ? ' | # ' + current.attempt + '  attempts' : ''}</span></div>` : ''}
    ${nodes.length ? `<div class="progress" title="${doneCount}/${nodes.length} nodes completed"><div class="progress-bar" style="width:${pct}%"></div></div>` : ''}
    <div class="row between mt-8">
      <span class="small faint">${nodes.length ? `${doneCount}/${nodes.length} nodes` : 'No node records yet'}</span>
      <button class="btn ghost sm" data-cancel-run="${esc(r.run_id)}" type="button">Cancel</button>
    </div>
  </div>`;
}

function bindCopyButtons(root) {
  // copy buttons are handled through global data-copy-text delegation
  void root;
}

/* ================================================================== */
/* Runs list                                                           */
/* ================================================================== */
function viewRuns(root) {
  if (!state.connected) { renderNotConnected(root, 'Runs', 'Query history Run, view node execution details and event logs, and cancel or resume runs.'); return; }
  const f = state.runsFilter;
  root.innerHTML = `
    <div class="page-head">
      <div>
        <h1 class="page-title">Runs</h1>
        <p class="page-sub">Filter runs; click a row to inspect node executions, event logs, input/output, cancel, or resume.</p>
      </div>
      <div class="page-actions">
        <span id="runsUpdated" class="small muted mono"></span>
        <button class="btn warn" id="batchCancelBtn" type="button" title="Cancel the selected active Runs (POST /api/v1/runs/batch-cancel)">Cancel Selected</button>
        ${autoRefreshSelectHtml()}
        <button class="btn" id="runsRefresh" type="button">${icon('refresh', 14)} Refresh</button>
      </div>
    </div>
    <div class="card">
      <div class="card-body">
        <form id="runsFilterForm" class="filters">
          <div class="field narrow">
            <label>Status</label>
            <select class="select" id="fStatus">
              <option value="">All statuses</option>
              ${ALL_RUN_STATUSES.map(s => `<option value="${s}" ${f.status === s ? 'selected' : ''}>${STATUS_LABELS[s] || s} (${s})</option>`).join('')}
            </select>
          </div>
          <div class="field narrow">
            <label>Trigger</label>
            <select class="select" id="fTrigger">
              <option value="">All sources</option>
              ${['api', 'webhook', 'schedule', 'subflow'].map(s => `<option value="${s}" ${f.trigger_source === s ? 'selected' : ''}>${TRIGGER_LABELS[s] || s}</option>`).join('')}
            </select>
          </div>
          <div class="field">
            <label>Task ID</label>
            <input class="input" id="fTask" placeholder="e.g.  simple_echo" value="${esc(f.task_id)}">
          </div>
          <div class="field">
            <label>Run ID</label>
            <input class="input" id="fRun" placeholder="exact match run_..." value="${esc(f.run_id)}">
          </div>
          <div class="field narrow">
            <label>Per page</label>
            <select class="select" id="fPageSize">
              ${[10, 20, 50, 100].map(n => `<option value="${n}" ${Number(f.page_size) === n ? 'selected' : ''}>${n}</option>`).join('')}
            </select>
          </div>
          <button class="btn primary" type="submit">${icon('search', 14)} Query</button>
          <button class="btn ghost" id="runsReset" type="button">Reset</button>
        </form>
      </div>
      <div class="card-body tight">
        <div id="runsTable"><div class="table-empty">Loading...</div></div>
        <div id="runsPager"></div>
      </div>
    </div>`;
  bindAutoRefreshSelect(root);
  if (!state.runsSelected) state.runsSelected = new Set();
  $('#batchCancelBtn', root).addEventListener('click', handleBatchCancel);
  $('#runsFilterForm', root).addEventListener('submit', (e) => {
    e.preventDefault();
    state.runsSelected = new Set();
    collectRunsFilter(root);
    f.page = 1;
    loadRuns(false);
  });
  $('#runsReset', root).addEventListener('click', () => {
    state.runsSelected = new Set();
    state.runsFilter = { status: '', task_id: '', trigger_source: '', run_id: '', page: 1, page_size: 20 };
    renderView('runs');
  });
  $('#runsRefresh', root).addEventListener('click', () => loadRuns(false));
  const tableWrap = $('#runsTable', root);
  bindRunOpenDelegation(tableWrap);
  tableWrap.addEventListener('change', (e) => {
    const cb = e.target.closest('[data-batch-run]');
    if (!cb) return;
    e.stopPropagation();
    if (!state.runsSelected) state.runsSelected = new Set();
    const rid = cb.getAttribute('data-batch-run');
    if (cb.checked) state.runsSelected.add(rid); else state.runsSelected.delete(rid);
  });
  tableWrap.addEventListener('click', (e) => {
    if (e.target.closest('[data-copy-text]')) return;
    if (e.target.closest('[data-batch-run]')) { e.stopPropagation(); return; }
    const cancelBtn = e.target.closest('[data-cancel-run]');
    if (cancelBtn) { e.stopPropagation(); handleCancelRun(cancelBtn.getAttribute('data-cancel-run')); return; }
    const resumeBtn = e.target.closest('[data-resume-run]');
    if (resumeBtn) { e.stopPropagation(); openResumeDialog(resumeBtn.getAttribute('data-resume-run')); return; }
    const rerunBtn = e.target.closest('[data-rerun-run]');
    if (rerunBtn) { e.stopPropagation(); handleRerunRun(rerunBtn.getAttribute('data-rerun-run')); return; }
    const signalBtn = e.target.closest('[data-signal-run]');
    if (signalBtn) { e.stopPropagation(); openSignalDialog(signalBtn.getAttribute('data-signal-run')); return; }
  });
  const pager = $('#runsPager', root);
  pager.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-page]');
    if (!btn || btn.disabled) return;
    f.page = Number(btn.getAttribute('data-page')) || 1;
    loadRuns(false);
  });
  state.currentRefresh = () => loadRuns(true);
  loadRuns(false);
}

function collectRunsFilter(root) {
  const f = state.runsFilter;
  f.status = $('#fStatus', root).value;
  f.trigger_source = $('#fTrigger', root).value;
  f.task_id = $('#fTask', root).value.trim();
  f.run_id = $('#fRun', root).value.trim();
  f.page_size = Number($('#fPageSize', root).value) || 20;
}

async function loadRuns(silent) {
  if (state.view !== 'runs' || !state.connected) return;
  const root = $('#view');
  const tableEl = $('#runsTable', root);
  const pagerEl = $('#runsPager', root);
  if (!tableEl) return;
  const f = state.runsFilter;
  const params = new URLSearchParams();
  params.set('page', String(f.page));
  params.set('page_size', String(f.page_size));
  if (f.status) params.set('status', f.status);
  if (f.task_id) params.set('task_id', f.task_id);
  if (f.trigger_source) params.set('trigger_source', f.trigger_source);
  if (f.run_id) params.set('run_id', f.run_id);
  const res = await request('GET', '/runs?' + params.toString(), { log: !silent });
  if (state.view !== 'runs') return;
  if (res.network) {
    if (patchHtml(tableEl, `<div class="card-body">${connectedBannerHtml()}</div>`)) {
      $$('.copy-btn', tableEl).forEach(b => b.addEventListener('click', () => copyText(b.getAttribute('data-copy-text'))));
    }
    if (pagerEl) patchHtml(pagerEl, '');
    return;
  }
  if (!res.ok) {
    patchHtml(tableEl, `<div class="table-empty">Failed to load: ${esc((errorOf(res) || {}).message || '')}</div>`);
    if (pagerEl) patchHtml(pagerEl, '');
    return;
  }
  const data = res.data || { total: 0, items: [] };
  const items = data.items || [];
  const total = Number(data.total || 0);
  const updatedEl = $('#runsUpdated');
  if (updatedEl) updatedEl.textContent = 'Updated at  ' + fmtTime(new Date().toISOString());
  if (!items.length) {
    patchHtml(tableEl, '<div class="table-empty">No runs match the filter</div>');
  } else {
    patchHtml(tableEl, `<div class="table-wrap"><table class="table">
      <thead><tr>
        <th title="Select active Runs for batch cancel">Select</th><th>Run</th><th>Task</th><th>Status</th><th>Trigger</th><th>Created</th><th>Duration</th><th>Idempotency key</th><th>Response</th><th>Actions</th>
      </tr></thead>
      <tbody>${items.map(r => {
        const active = ACTIVE_STATUSES.includes(r.status);
        const selected = state.runsSelected && state.runsSelected.has(r.run_id);
        const idem = r.idempotency_key ? `<span class="chip mono" title="${esc(r.idempotency_key)}">${esc(r.idempotency_scope || '')}:${esc(shortId(r.idempotency_key, 18))}</span>` : '<span class="faint">-</span>';
        const resp = r.response_committed ? `${esc(r.response_source || '')} | ${esc(String(r.response_status_code))}` : '<span class="faint">-</span>';
        return `<tr tabindex="0" class="clickable" data-open-run="${esc(r.run_id)}">
          <td class="nowrap">${active ? `<input type="checkbox" data-batch-run="${esc(r.run_id)}" ${selected ? 'checked' : ''} title="Select for batch cancel">` : '<span class="faint">-</span>'}</td>
          <td class="id-cell"><span class="mono">${esc(runIdShort(r.run_id))}</span>
            <button class="btn ghost sm icon-btn" data-copy-text="${esc(r.run_id)}" title="Copy full Run ID" type="button">${icon('copy', 12)}</button></td>
          <td><span class="strong">${esc(r.task_id)}</span> <span class="muted">@${esc(r.task_version)}</span></td>
          <td>${badge(r.status)}${r.status === 'interrupted' && r.error && r.error.code ? `<div class="small" style="color:var(--red);margin-top:2px">${esc(r.error.code)}</div>` : ''}</td>
          <td>${triggerBadge(r.trigger_source)}${r.trigger_ref ? `<div class="small faint mono" title="${esc(r.trigger_ref)}">${esc(shortId(r.trigger_ref, 14))}</div>` : ''}</td>
          <td class="nowrap muted" title="${esc(fmtDate(r.created_at))}">${esc(fmtShortTime(r.created_at))}</td>
          <td class="nowrap muted">${esc(durBetween(r.started_at || r.created_at, r.finished_at))}</td>
          <td>${idem}</td>
          <td class="nowrap small">${resp}</td>
          <td class="actions-cell"><div class="row-actions">
            <button class="btn ghost sm" data-open-run="${esc(r.run_id)}" type="button">Details</button>
            ${active ? `<button class="btn warn sm" data-cancel-run="${esc(r.run_id)}" type="button">Cancel</button>` : ''}
            ${r.status === 'interrupted' ? `<button class="btn sm" data-resume-run="${esc(r.run_id)}" type="button">Resume</button>` : ''}
            ${r.status === 'waiting' ? `<button class="btn sm" data-signal-run="${esc(r.run_id)}" type="button">Check signals</button>` : ''}
            ${!active ? `<button class="btn ghost sm" data-rerun-run="${esc(r.run_id)}" type="button">Rerun</button>` : ''}
          </div></td>
        </tr>`;
      }).join('')}</tbody></table></div>`);
  }
  if (pagerEl) {
    const pages = Math.max(1, Math.ceil(total / f.page_size));
    patchHtml(pagerEl, `<div class="pager">
      <span>Total ${total} items | # ${f.page} / ${pages} pages</span>
      <button class="btn ghost sm" data-page="${f.page - 1}" ${f.page <= 1 ? 'disabled' : ''} type="button">Previous</button>
      <button class="btn ghost sm" data-page="${f.page + 1}" ${f.page >= pages ? 'disabled' : ''} type="button">Next</button>
    </div>`);
  }
}

async function handleQueueToggle() {
  const paused = !!state.queuePaused;
  const action = paused ? 'resume' : 'pause';
  const ok = await confirmModal({
    title: paused ? 'Resume Execution Queue' : 'Pause Execution Queue',
    message: paused ? 'Resume processing new execution jobs?' : 'Pause processing of new execution jobs?',
    confirmText: paused ? 'Resume' : 'Pause', danger: false,
    detailHtml: '<div class="hint-box">Calls <code>POST /api/v1/queue/' + action + '</code>. Paused workers stop claiming new jobs; already running jobs are not cancelled; each control write is audited.</div>'
  });
  if (!ok) return;
  const res = await api('POST', `/api/v1/queue/${action}`, { body: {} });
  if (res.ok) {
    toast(paused ? 'Queue resumed' : 'Queue paused', 'success');
    refreshRunViews(null);
  } else {
    showErrorModal(res, { title: paused ? 'Failed to resume queue' : 'Failed to pause queue' });
  }
}

async function handleRerunRun(runId) {
  const ok = await confirmModal({
    title: 'Rerun Run', confirmText: 'Rerun', danger: false,
    message: `Create a new Run from ${runId}?`,
    detailHtml: '<div class="hint-box">Calls <code>POST /api/v1/runs/{run_id}/rerun</code> with <code>{}</code>: reuses the original input, creates a new production Run with <code>trigger_ref=rerun:{run_id}</code>. Only terminal runs (success / failed / cancelled / interrupted) can be rerun.</div>'
  });
  if (!ok) return;
  const res = await api('POST', `/runs/${encodeURIComponent(runId)}/rerun`, { body: {} });
  if (!res.ok) { showErrorModal(res, { title: 'Rerun failed' }); return; }
  const d = res.data || {};
  const run = d.run || {};
  toast(d.duplicate ? `Idempotent replay: existing Run ${run.run_id || ''}` : `Rerun created: ${run.run_id || ''} (${run.status || 'pending'})`, 'success');
  refreshRunViews(null);
}

function liveSignals(run) {
  if (run.status !== 'waiting' || (run.run_timeout_at && Date.parse(run.run_timeout_at) <= Date.now())) return [];
  return (run.waiting_for || []).filter(w => w.kind === 'signal' &&
    w.signal_name && Date.parse(w.deadline_at) > Date.now());
}

async function openSignalDialog(runId) {
  const current = await api('GET', `/api/v1/runs/${encodeURIComponent(runId)}`);
  if (!current.ok) return toast(errorOf(current).message, 'error');
  const options = liveSignals(current.data);
  if (!options.length) {
    refreshRunViews(runId);
    return toast('No active signal wait. Check deadlines and Run status.', 'warn');
  }
  showModal({
    title: 'Send Signal', subtitle: `${runId} (POST /api/v1/runs/{run_id}/signals)`, size: 'md',
    body: `
      <div class="form-grid">
        <div class="field full">
          <label>signal_name (required, e.g. approval)</label>
          <select class="select" id="sigName">
            ${[...new Set(options.map(w => w.signal_name))].map(name =>
              `<option value="${esc(name)}">${esc(name)}</option>`).join('')}
          </select>
        </div>
        <div class="field full">
          <label>payload JSON (must be an object)</label>
          <textarea class="textarea" id="sigPayload" rows="5" spellcheck="false">{}</textarea>
        </div>
        <div class="field full">
          <label>signal_id (optional, leave empty to auto-generate)</label>
          <input class="input mono" id="sigId" placeholder="Unique signal identifier for idempotency" spellcheck="false">
        </div>
      </div>
      <div class="hint-box mt-8">Delivers a signal to a waiting <code>core.wait_for_signal</code> node. If the Run is not waiting for this signal, the API returns a signal validation error.</div>
      <div id="sigMsg" class="editor-msg"></div>
      <div id="sigResult" class="mt-12"></div>
      <div class="modal-actions">
        <button class="btn ghost" data-cancel type="button">Cancel</button>
        <button class="btn primary" id="sigSendBtn" type="button">${icon('send', 13)} Send Signal</button>
      </div>`,
    onMount(body, close) {
      $('[data-cancel]', body).addEventListener('click', close);
      const btn = $('#sigSendBtn', body);
      btn.addEventListener('click', async () => {
        const msgEl = $('#sigMsg', body);
        msgEl.innerHTML = '';
        const name = $('#sigName', body).value.trim();
        if (!name) {
          msgEl.innerHTML = '<div class="validation-box error"><div class="v-title">signal_name is required</div></div>';
          return;
        }
        let payload = {};
        const raw = $('#sigPayload', body).value.trim();
        if (raw) {
          try { payload = JSON.parse(raw); } catch (e) {
            msgEl.innerHTML = `<div class="validation-box error"><div class="v-title">Payload JSON parse failed</div><div>${esc(e.message)}</div></div>`;
            return;
          }
        }
        if (!payload || typeof payload !== 'object' || Array.isArray(payload)) {
          msgEl.innerHTML = '<div class="validation-box error"><div class="v-title">Invalid payload</div><div>payload must be a JSON object</div></div>';
          return;
        }
        const payloadBody = { signal_name: name, payload };
        const idField = $('#sigId', body);
        if (!idField.value.trim() && globalThis.crypto?.randomUUID) {
          idField.value = globalThis.crypto.randomUUID();
        }
        if (idField.value.trim()) payloadBody.signal_id = idField.value.trim();
        btn.disabled = true;
        btn.innerHTML = '<span class="spinner"></span> Sending...';
        const res = await api('POST', `/api/v1/runs/${encodeURIComponent(runId)}/signals`, { body: payloadBody });
        btn.disabled = res.ok;
        btn.innerHTML = `${icon('send', 13)} Send Signal`;
        if (!res.ok) { msgEl.innerHTML = errorBoxHtml(errorOf(res), 'Signal delivery failed'); return; }
        toast(res.data.duplicate ? 'Signal already delivered' : 'Signal delivered', 'success');
        $('#sigResult', body).innerHTML = jsonBlock(res.data, 'short');
        refreshRunViews(runId);
      });
    }
  });
}

async function handleBatchCancel() {
  const ids = Array.from(state.runsSelected || []);
  if (!ids.length) { toast('Select at least one active Run first', 'warn'); return; }
  const ok = await confirmModal({
    title: 'Batch Cancel Runs', confirmText: `Cancel ${ids.length} Run(s)`, danger: true,
    message: `Request cancellation for ${ids.length} Run(s)?`,
    detailHtml: `<div class="hint-box">Calls <code>POST /api/v1/runs/batch-cancel</code> with ${ids.length} run ID(s). Runs that are already terminal are reported as failed entries without stopping the batch.</div>`
  });
  if (!ok) return;
  const res = await api('POST', '/runs/batch-cancel', { body: { run_ids: ids } });
  if (!res.ok) { showErrorModal(res, { title: 'Batch cancel failed' }); return; }
  const results = (res.data && res.data.results) || [];
  const okCount = results.filter(r => r.success).length;
  toast(`Batch cancel finished: ${okCount}/${results.length} accepted`, okCount ? 'success' : 'warn');
  state.runsSelected = new Set();
  if (state.view === 'runs') loadRuns(true);
  if (state.view === 'queue') loadQueue(true);
}

async function handleCancelRun(runId) {
  const ok = await confirmModal({
    title: 'Cancel Run', confirmText: 'Request Cancel', danger: true,
    message: `Cancel Run ${runId} ?`,
    detailHtml: '<div class="hint-box">Cancellation is cooperative: runs in pending / Execute / waiting Run  states move to cancelling or cancelled; running methods exit cooperatively via context checkpoints; child subflow Run  runs are cancelled recursively.</div>'
  });
  if (!ok) return;
  const res = await api('POST', `/runs/${encodeURIComponent(runId)}/cancel`, { body: {} });
  if (res.ok) {
    toast(`Cancellation requested: ${res.data && res.data.status ? res.data.status : 'ok'}`, 'success');
    refreshRunViews(runId);
  } else {
    showErrorModal(res, { title: 'Cancel Run Failed' });
  }
}

async function openResumeDialog(runId) {
  showModal({
    title: 'Resume Run', subtitle: runId, size: 'md',
    body: `<p style="margin-top:0">Only <code>interrupted</code>  state Run can be resumed. Resumption continues unfinished nodes from checkpoints and bumps the lease version for the resumed Job .</p>
      <label class="check-label" style="margin-top:10px"><input type="checkbox" id="resumeConfirmSideEffect"> I confirm the external side effect should be retried (confirm_side_effect=true)</label>
      <div class="hint-box mt-8">If the interruption reason is <code>SIDE_EFFECT_UNCONFIRMED</code> (side effect unconfirmed), this box must be checked; otherwise the server returns 409 <code>RUN_NOT_RESUMABLE</code>. If the interruption reason is <code>FROZEN_PROVIDER_UNAVAILABLE</code>, re-enable the plugin version first.</div>
      <div id="resumeMsg" class="editor-msg"></div>
      <div class="modal-actions">
        <button class="btn ghost" data-cancel type="button">Cancel</button>
        <button class="btn primary" data-ok type="button">Resume Run</button>
      </div>`,
    onMount(body, close) {
      $('[data-cancel]', body).addEventListener('click', close);
      const okBtn = $('[data-ok]', body);
      okBtn.addEventListener('click', async () => {
        const confirmSideEffect = $('#resumeConfirmSideEffect', body).checked;
        okBtn.disabled = true;
        okBtn.innerHTML = '<span class="spinner"></span> Resuming...';
        const res = await api('POST', `/runs/${encodeURIComponent(runId)}/resume`, { body: { confirm_side_effect: confirmSideEffect } });
        if (res.ok) {
          toast('Run Run resumed', 'success');
          close();
          refreshRunViews(runId);
        } else {
          okBtn.disabled = false;
          okBtn.textContent = 'Resume Run';
          const err = errorOf(res);
          const msgEl = $('#resumeMsg', body);
          msgEl.innerHTML = `<div class="validation-box error"><div class="v-title">Resume failed: ${esc(err.code || 'ERROR')}</div><div>${esc(err.message || '')}</div>${err.details && err.details.length ? jsonBlock(err.details, 'short') : ''}</div>`;
        }
      });
    }
  });
}

function refreshRunViews(runId) {
  if (state.currentRefresh) { try { state.currentRefresh(); } catch (e) { /* ignore */ } }
  if (state.drawer && state.drawer.type === 'run' && state.drawer.runId === runId) {
    loadRunDrawer(false);
  }
}

/* ================================================================== */
/* Run detail drawer                                                   */
/* ================================================================== */
async function fetchAllPages(urlPath,pageSize=100,maxPages=Infinity){
  const records=new Map(),seen=new Set();
  let total=0,res,partial=false;
  for(let page=1;page<=maxPages;page++){
    res=await request('GET',urlPath+(urlPath.includes('?')?'&':'?')+'page='+page+'&page_size='+pageSize,{log:false});
    if(!res.ok){partial=true;break;}
    const chunk=res.data?.items||[];
    total=Number(res.data?.total??0);
    const signature=JSON.stringify(chunk);
    if(seen.has(signature)){partial=true;break;}
    seen.add(signature);
    for(const x of chunk){
      const id=urlPath.endsWith('/nodes')?x.execution_id:urlPath.endsWith('/events')?x.id:undefined;
      records.set(id??records.size,x);
    }
    if((total&&records.size>=total)||chunk.length<pageSize||page===maxPages){partial=total>records.size;break;}
  }
  const items=Array.from(records.values());
  if(urlPath.endsWith('/events'))items.sort((a,b)=>a.id-b.id);
  return {items,total:total||items.length,res,partial};
}

function mountRun(runId){
  const panel=$('#view');bindRunOpenDelegation(panel);
  panel.innerHTML=`<div class="row wrap gap-6"><h2>Run details</h2><span id="drawerHeadBadge"></span><code>${esc(runId)}</code><button class="btn sm" id="compareRun">Compare Run</button></div><div role="status" id="runWarning"></div><div id="runDrawerBody">Loading…</div>`;
  $('#compareRun').onclick=()=>{const other=prompt('Second Run ID');if(other)openTab('compare',['run',runId,other],{label:'Run comparison'});};
  state.drawer = {
    type: 'run', runId, tab: 'nodes', evFilter: '', openNodes: new Set(),
    lastSig: '', data: null, timer: null, loading: false, auto: state.autoRefreshMs > 0
  };
  panel.addEventListener('click', (e) => {
    const d = state.drawer;
    if (!d || d.type !== 'run') return;
    if(e.target.closest('[data-event-node]')){selectExecution(e.target.closest('[data-event-node]').dataset.eventNode);return;}
    const tabBtn = e.target.closest('[data-run-tab]');
    if (tabBtn) { d.tab = tabBtn.getAttribute('data-run-tab'); renderRunDrawer(); return; }
    const actionBtn = e.target.closest('[data-run-action]');
    if (actionBtn) {
      const act = actionBtn.getAttribute('data-run-action');
      if (act === 'cancel') { handleCancelRun(d.runId); }
      else if (act === 'resume') { openResumeDialog(d.runId); }
      else if (act === 'rerun') { handleRerunRun(d.runId); }
      else if (act === 'signal') { openSignalDialog(d.runId); }
      else if (act === 'refresh') { loadRunDrawer(false); }
      else if (act === 'copy-json') {
        const payload = d.data ? { run: d.data.run, nodes: d.data.nodes, events: d.data.events } : {};
        copyText(JSON.stringify(payload, null, 2), 'Run full JSON copied');
      }
      return;
    }
    const toggle = e.target.closest('[data-node-toggle]');
    if (toggle) {
      const card = toggle.closest('.node-card');
      const execId = card ? card.getAttribute('data-exec-id') : null;
      if (!execId) return;
      selectExecution(execId);
      if (d.openNodes.has(execId)) { d.openNodes.delete(execId); card.classList.remove('open'); }
      else { d.openNodes.add(execId); card.classList.add('open'); }
      return;
    }
    const openTaskBtn = e.target.closest('[data-open-task]');
    if (openTaskBtn) {
      e.preventDefault();
      openTaskVersion(openTaskBtn.getAttribute('data-open-task'), openTaskBtn.getAttribute('data-task-version'));
      return;
    }
    const copyBtn = e.target.closest('[data-copy-text]');
    if (copyBtn) e.stopPropagation();
  });
  panel.addEventListener('change', (e) => {
    const d = state.drawer;
    if (!d || d.type !== 'run') return;
    if (e.target && e.target.id === 'runAuto') {
      d.auto = e.target.checked;
      if(d.auto&&!state.autoRefreshMs){state.autoRefreshMs=2000;savePrefs();}
    }
  });
  panel.addEventListener('input', (e) => {
    const d = state.drawer;
    if (!d || d.type !== 'run') return;
    if (e.target && e.target.id === 'evFilter') {
      d.evFilter = e.target.value;
      renderRunDrawer(false);
    }
  });
  loadRunDrawer(false);
  state.currentRefresh=()=>{
    const d=state.drawer;
    if(d?.auto&&(!d.data||d.partial||!TERMINAL_STATUSES.includes(d.data.run.status)))return loadRunDrawer(true);
  };
}

async function loadRunDrawer(silent) {
  const d = state.drawer;
  if (!d || d.type !== 'run' || d.loading) return;
  d.loading = true;
  try {
    const runRes = await request('GET', `/runs/${encodeURIComponent(d.runId)}`, { log: false });
    if (!state.drawer || state.drawer !== d) return;
    if (!runRes.ok) {
      const bodyEl = $('#runDrawerBody');
      if (bodyEl) {
        const err = errorOf(runRes);
        if(d.data){$('#runWarning').textContent='Stale · last updated '+d.lastGood+' · Refresh to retry';return;}
        bodyEl.innerHTML = `<div class="alert error"><div><div class="alert-title">${esc(err.code || 'Load failed')}</div><div>${esc(err.message || '')}</div></div></div>`;
      }
      return;
    }
    const [nodesRes, eventsRes] = await Promise.all([
      fetchAllPages(`/runs/${encodeURIComponent(d.runId)}/nodes`),
      fetchAllPages(`/runs/${encodeURIComponent(d.runId)}/events`)
    ]);
    if (!state.drawer || state.drawer !== d) return;
    const run=runRes.data;
    if(!d.definition && run.task_id && run.task_version){
      const def=await request('GET',taskPath([run.task_id,run.task_version]),{log:false});
      if(def.ok){
        const hash=def.data.definition_hash;
        const expected=run.definition_hash||run.dependency_snapshot?.definition_hash;
        const mismatch=hash&&expected&&hash!==expected;
        d.mapping=mismatch?'Version mismatch':hash&&expected?'':'Unverified mapping';
        d.definition=mismatch?null:def.data.definition;
      }
    }
    d.partial=nodesRes.partial||eventsRes.partial;
    if(!d.partial)d.lastGood=new Date().toLocaleTimeString();
    $('#runWarning').textContent=d.partial?'Partial · Refresh to retry · last complete '+(d.lastGood||'never'):'';
    if(d.partial&&d.data&&!d.data.partial)return;
    d.data = {
      run: runRes.data,partial:d.partial,
      nodes: { items: nodesRes.items, total: nodesRes.total },
      events: { items: eventsRes.items, total: eventsRes.total }
    };
    renderRunDrawer(true, silent);
  } finally {
    d.loading = false;
  }
}

function renderRunDrawer(fromFetch = false, silent = false) {
  const d = state.drawer;
  if (!d || d.type !== 'run' || !d.data) return;
  const bodyEl = $('#runDrawerBody');
  const headBadge = $('#drawerHeadBadge');
  if (!bodyEl) return;
  const run = d.data.run;
  if (headBadge) patchHtml(headBadge, badge(run.status));
  const sig = JSON.stringify([run,d.mapping, d.data.nodes.items, d.data.events.items, d.tab, d.evFilter, Array.from(d.openNodes)]);
  if (fromFetch && silent && sig === d.lastSig) return;
  d.lastSig = sig;
  /* patchHtml keeps the drawer's scroll offset, focused filter input, caret position,
     and scroll offsets of nested JSON blocks across live refreshes. */
  patchHtml(bodyEl, runDrawerHtml(d.data, d));
  if(d.tab==='graph'&&d.definition&&$('#runGraph'))drawGraph($('#runGraph'),d.definition,d.data.nodes.items,d);
  renderNetDock();
}

function runSummaryCell(label, valueHtml, mono = false) {
  return `<div class="kv-item"><div class="kv-label">${esc(label)}</div><div class="kv-value ${mono ? 'mono' : ''}">${valueHtml}</div></div>`;
}

function runDrawerHtml(data, d) {
  const run = data.run;
  const nodes = data.nodes.items;
  const events = data.events.items;
  const active = ACTIVE_STATUSES.includes(run.status);
  const err = run.error;
  const totalNodes = nodes.length;
  const doneNodes = nodes.filter(n => ['success', 'failed', 'skipped', 'cancelled', 'timeout'].includes(n.status)).length;
  const tabs = [
    ['graph','Graph',null],
    ['nodes', `Attempts`, nodes.length],
    ['events', `Events`, events.length],
    ['io', 'Input / Output', null],
    ['deps', 'Dependency Snapshot', null],
    ['raw', 'Raw JSON', null]
  ];
  const tabsHtml = `<div class="tabs">${tabs.map(([k, label, count]) => `<button class="tab ${d.tab === k ? 'active' : ''}" data-run-tab="${k}" type="button">${esc(label)}${count !== null ? ` <span class="counter">${count}</span>` : ''}</button>`).join('')}</div>`;

  let tabHtml = '';
  if(d.tab==='graph'){
    tabHtml=`<p>${esc(d.mapping??'Definition unavailable')}</p><div id="runGraph"></div>`;
  }else if (d.tab === 'nodes') {
    if (!nodes.length) {
      tabHtml = `<div class="empty-state" style="padding:26px 10px"><h4>No node execution records yet</h4><p>Node records are created when nodes are scheduled; if the Run is still pending or waiting, refresh later.</p></div>`;
    } else {
      tabHtml = nodes.map(n => {
        const openCls = d.openNodes.has(n.execution_id) ? ' open' : '';
        const statusCls = n.status === 'running' ? ' running' : (n.status === 'failed' ? ' failed' : '');
        const hasBody = n.input !== null || n.output !== null || n.error !== null;
        return `<div class="node-card${statusCls}${openCls}" data-exec-id="${esc(n.execution_id)}">
          <div class="node-card-head" data-node-toggle>
            <span class="chevron">${icon('chevron', 13)}</span>
            <span class="node-card-id">${esc(n.node_id)}</span>
            <span class="chip">${esc(NODE_TYPE_LABELS[n.node_type] || n.node_type)}</span>
            ${badge(n.status)}
            ${n.node_type?.startsWith('condition.') && n.output?.port ? '<span class="chip">Branch ' + esc(n.output.port) + '</span>' : ''}
            ${n.node_type === 'loop' ? '<span class="chip">' + esc(
              (n.output?.exit_reason || n.progress?.phase || n.status) + ' · ' +
              (n.output?.count ?? n.progress?.count ?? '–') + ' / ' +
              (n.input?.max_iterations ?? n.progress?.limit ?? '–')) + '</span>' : ''}
            ${n.scope_key && n.scope_key !== 'root' ? `<span class="chip mono" title="scope_key">${esc(n.scope_key)}</span>` : ''}
            <div class="node-card-meta">
              <span>Attempt #${esc(String(n.attempt || 0))}</span>
              <span>${esc(durBetween(n.started_at || n.created_at, n.completed_at))}</span>
              <span class="faint mono" title="${esc(n.execution_id)}">${esc(shortId(n.execution_id, 14))}</span>
            </div>
          </div>
          <div class="node-card-body">
            <div class="kv-list">
              ${runSummaryCell('Execution ID', esc(n.execution_id), true)}
              ${runSummaryCell('Token ID', esc(n.token_id || '-'), true)}
              ${runSummaryCell('Created', esc(fmtDate(n.created_at)))}
              ${runSummaryCell('Started', esc(n.started_at ? fmtDate(n.started_at) : '-'))}
              ${runSummaryCell('Completed', esc(n.completed_at ? fmtDate(n.completed_at) : '-'))}
            </div>
            ${n.input !== null ? `<div class="drawer-section"><div class="section-title">Input</div>${jsonBlock(n.input, 'short')}</div>` : ''}
            ${n.output !== null ? `<div class="drawer-section"><div class="section-title">Output</div>${jsonBlock(n.output, 'short')}</div>` : ''}
            ${n.error !== null ? `<div class="drawer-section"><div class="section-title">Error</div>${jsonBlock(n.error, 'short')}</div>` : ''}
            ${!hasBody ? '<div class="small muted" style="padding:8px 0">This node has no input / Output / error data</div>' : ''}
          </div>
        </div>`;
      }).join('');
    }
  } else if (d.tab === 'events') {
    const q = (d.evFilter || '').trim().toLowerCase();
    const filtered = !q ? events : events.filter(ev => {
      const s = `${ev.id} ${ev.event_type || ''} ${ev.node_id || ''} ${JSON.stringify(ev.data || '')}`.toLowerCase();
      return s.includes(q);
    });
    tabHtml = `<div class="events-toolbar">
        <input class="input sm" id="evFilter" placeholder="Filter event type / nodes / content..." value="${esc(d.evFilter)}" style="max-width:280px">
        <span class="small muted">Show ${filtered.length} / ${events.length} items | chronological</span>
        <span class="spacer"></span>
        <button class="btn ghost sm" data-run-action="copy-json" type="button">Copy full JSON</button>
      </div>
      ${filtered.length ? `<div class="event-list">${filtered.map((ev, idx) => {
        const type = String(ev.event_type || 'EVENT');
        let cls = 't-run';
        if (/FAILED|ERROR|LOST|CONFLICT|TIMEOUT|INTERRUPTED/.test(type)) cls = 't-fail';
        else if (/SUCCEEDED|COMPLETED|COMMITTED|RECOVERED|RESUMED/.test(type)) cls = 't-ok';
        else if (/RETRY|SCHEDULED|RECOVER/.test(type)) cls = 't-warn';
        else if (/CANCEL/.test(type)) cls = 't-cancel';
        let summary = '';
        if (ev.data !== null && ev.data !== undefined) {
          try {
            const s = typeof ev.data === 'string' ? ev.data : JSON.stringify(ev.data);
            summary = s.length > 140 ? s.slice(0, 140) + '...' : s;
          } catch (e) { summary = ''; }
        }
        return `<details class="ev-row">
          <summary>
            <span class="ev-index">#${esc(String(idx + 1))}</span>
            <span class="ev-time">${esc(fmtTime(ev.created_at))}</span>
            <span class="ev-type ${cls}">${esc(type)}</span>
            ${ev.node_id ? `<button class="btn sm ev-node" data-event-node="${esc(ev.execution_id||ev.node_id)}">${esc(ev.node_id)}</button>` : ''}
            <span class="ev-summary">${esc(summary)}</span>
          </summary>
          <div class="ev-body">
            <div class="small muted mono" style="margin-bottom:6px">event #${esc(String(ev.id))} | ${esc(fmtDate(ev.created_at))}${ev.node_id ? ' | node=' + esc(ev.node_id) : ''}</div>
            ${ev.data !== null && ev.data !== undefined ? jsonBlock(ev.data, 'short') : '<div class="small muted">(no data)</div>'}
          </div>
        </details>`;
      }).join('')}</div>` : '<div class="empty-state" style="padding:26px 10px"><h4>No event records</h4><p>Run Events are recorded during creation and execution for state changes, node completion, retries, recovery, and more.</p></div>'}`;
  } else if (d.tab === 'io') {
    tabHtml = `
      <div class="drawer-section"><div class="section-title">Input input</div>${jsonBlock(run.input, 'short')}</div>
      <div class="drawer-section"><div class="section-title">Output output(End nodes output_mapping  results)</div>${run.output === null || run.output === undefined ? '<div class="muted small">(no output yet)</div>' : jsonBlock(run.output, 'short')}</div>
      <div class="drawer-section"><div class="section-title">Error error</div>${run.error ? jsonBlock(run.error, 'short') : '<div class="muted small">(no error)</div>'}</div>
      <div class="drawer-section"><div class="section-title">Response Commit</div>
        <div class="detail-panel">
          <div class="kv-list">
            ${runSummaryCell('Committed', run.response_committed ? badge('success', 'Submitted') : '<span class="muted small">Not submitted</span>')}
            ${runSummaryCell('Mode',esc(run.response_body_mode || 'json'))}
            ${run.stream ? runSummaryCell('Stream',esc(run.stream.state+' / '+run.stream.byte_count+' bytes / '+run.stream.event_count+' events')) : ''}
            ${runSummaryCell('Origin', esc(run.response_source || '-'))}
            ${runSummaryCell('HTTP Status code', esc(run.response_status_code !== null && run.response_status_code !== undefined ? String(run.response_status_code) : '-'))}
            ${runSummaryCell('Committed at', esc(run.response_committed_at ? fmtDate(run.response_committed_at) : '-'))}
          </div>
          ${run.response_headers ? `<div class="drawer-section"><div class="section-title">Response Headers</div>${jsonBlock(run.response_headers, 'short')}</div>` : ''}
          ${run.response_body !== null && run.response_body !== undefined ? `<div class="drawer-section"><div class="section-title">Response Body</div>${jsonBlock(run.response_body, 'short')}</div>` : ''}
        </div>
      </div>`;
  } else if (d.tab === 'deps') {
    const snap = run.dependency_snapshot || {};
    const methods = snap.methods || [];
    tabHtml = `
      <div class="detail-panel">
        <div class="kv-list">
          ${runSummaryCell('definition_hash', esc(snap.definition_hash || run.definition_hash || '-'), true)}
          ${runSummaryCell('engine_api_version', esc(snap.engine_api_version || '-'), true)}
          ${runSummaryCell('task', esc((snap.task_id || run.task_id || '') + '@' + (snap.task_version || run.task_version || '')))}
        </div>
      </div>
      <div class="drawer-section"><div class="section-title">Frozen method dependencies (${methods.length})</div>
        ${methods.length ? `<div class="table-wrap card"><table class="table">
          <thead><tr><th>method_id</th><th>version</th><th>provider_type</th><th>provider</th><th>provider_version</th></tr></thead>
          <tbody>${methods.map(m => `<tr>
            <td class="mono">${esc(m.method_id)}</td><td class="mono">${esc(m.method_version)}</td>
            <td>${esc(m.provider_type)}</td><td class="mono">${esc(m.provider_id)}</td><td class="mono">${esc(m.provider_version)}</td>
          </tr>`).join('')}</tbody></table></div>` : '<div class="muted small">No methods referenced</div>'}
      </div>
      <div class="drawer-section"><div class="section-title">Full snapshot JSON</div>${jsonBlock(snap, 'short')}</div>`;
  } else {
    tabHtml = `
      <div class="drawer-section"><div class="section-title">Run Raw JSON</div>${jsonBlock(run, 'short')}</div>
      <div class="drawer-section"><div class="section-title">Raw node executions JSON (${nodes.length})</div>${jsonBlock(nodes, 'short')}</div>
      <div class="drawer-section"><div class="section-title">Raw events JSON (${events.length})</div>${jsonBlock(events, 'short')}</div>`;
  }

  const errorSummary = err && (err.code || err.message)
    ? `<div class="alert ${run.status === 'failed' || run.status === 'interrupted' ? 'error' : 'warn'}"><div><div class="alert-title">${esc(err.code || 'ERROR')}${err.message ? ' | ' + esc(err.message) : ''}</div>${err.details && err.details.length ? jsonBlock(err.details, 'short') : ''}</div></div>`
    : '';

  return `
    ${(run.waiting_for || []).map(w => `<div class="hint-box">Waiting · ${esc(w.node_id || '')}
      · ${esc(w.signal_name || w.kind)} · ${w.deadline_at ? esc(fmtDate(w.deadline_at)) : 'No deadline'}
      ${Date.parse(w.deadline_at) <= Date.now() ? ' · Expired, awaiting recovery' : ''}</div>`).join('')}
    <div class="run-actions">
      ${active ? `<button class="btn warn sm" data-run-action="cancel" type="button">Cancel Run</button>` : ''}
      ${run.status === 'interrupted' ? `<button class="btn primary sm" data-run-action="resume" type="button">Resume Run</button>` : ''}
      ${liveSignals(run).length ? `<button class="btn primary sm" data-run-action="signal" type="button">Send Signal</button>` : ''}
      ${!active ? `<button class="btn sm" data-run-action="rerun" type="button">Rerun</button>` : ''}
      <button class="btn ghost sm" data-run-action="refresh" type="button">${icon('refresh', 13)} Refresh</button>
      <button class="btn ghost sm" data-run-action="copy-json" type="button">${icon('copy', 13)} Copy JSON</button>
      <span class="spacer"></span>
      <label class="check-label small muted"><input type="checkbox" id="runAuto" ${d.auto ? 'checked' : ''}> Live refresh</label>
      ${run.task_id && run.task_version ? `<button class="btn ghost sm" data-open-task="${esc(run.task_id)}" data-task-version="${esc(run.task_version)}" type="button">View Task definition</button>` : ''}
    </div>
    <div class="detail-panel">
      <div class="kv-list">
        ${runSummaryCell('Status', badge(run.status) + (run.error && run.error.code ? ` <span class="error-code">${esc(run.error.code)}</span>` : ''))}
        ${runSummaryCell('Task', `<span class="strong">${esc(run.task_id)}</span> <span class="muted">@${esc(run.task_version)}</span>`)}
        ${runSummaryCell('Trigger', triggerBadge(run.trigger_source) + (run.trigger_ref ? ` <span class="mono small muted">${esc(run.trigger_ref)}</span>` : ''))}
        ${runSummaryCell('Parent Run', run.parent_run_id ? `<button class="link-btn mono" data-open-run="${esc(run.parent_run_id)}" type="button">${esc(run.parent_run_id)}</button>` : '-')}
        ${runSummaryCell('Create / Started', `${esc(fmtDate(run.created_at))}${run.started_at ? '<br>' + esc(fmtDate(run.started_at)) : ''}`)}
        ${runSummaryCell('Completed', run.finished_at ? esc(fmtDate(run.finished_at)) : '<span class="muted">Running / not finished</span>')}
        ${runSummaryCell('Duration', `<strong>${esc(durBetween(run.started_at || run.created_at, run.finished_at))}</strong>`)}
        ${runSummaryCell('Run Timeout at', run.run_timeout_at ? `${esc(fmtDate(run.run_timeout_at))} <span class="muted small">(${esc(relTime(run.run_timeout_at))})</span>` : '-')}
        ${runSummaryCell('Idempotency', run.idempotency_key ? `<span class="chip mono">${esc(run.idempotency_scope || '')} : ${esc(run.idempotency_key)}</span>` : '<span class="muted">Not used</span>')}
        ${runSummaryCell('Node progress', `<strong>${doneNodes} / ${totalNodes}</strong> <span class="muted small">completed</span>`)}
        ${runSummaryCell('Response Commit', run.response_committed ? `${badge('success', 'Submitted')} <span class="small muted">${esc(run.response_source || '')} | ${esc(String(run.response_status_code))}</span>` : '<span class="muted small">Not submitted</span>')}
        ${runSummaryCell('definition_hash', `<span class="mono small">${esc(shortId(run.definition_hash || '-', 30))}</span>`)}
      </div>
    </div>
    ${errorSummary}
    <div class="drawer-section">${tabsHtml}${tabHtml}</div>`;
}
