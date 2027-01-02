/* DuraCron Console — Runs list and Run detail drawer */
'use strict';

const runsUI = { filter: 'all', q: '', rows: [], total: 0, page: 1, loading: false, queue: null, timeRange: 'all', loadedFilter: null };


const TIME_RANGES = { all: Infinity, '15m': 15 * 60 * 1000, '1h': 60 * 60 * 1000, '24h': 24 * 60 * 60 * 1000 };

function runInTimeRange(r) {
  const ms = TIME_RANGES[runsUI.timeRange] || Infinity;
  if (ms === Infinity) return true;
  const t = Date.parse(r.started_at || r.created_at || 0);
  if (isNaN(t)) return false;
  return Date.now() - t <= ms;
}

function runFilterUrl() {
  if (state.view!=='runs' || runDrawer.runId) return;
  const q = new URLSearchParams();
  if (runsUI.filter!=='all') q.set('status',runsUI.filter);
  if (runsUI.timeRange!=='all') q.set('time',runsUI.timeRange);
  if (runsUI.q) q.set('q',runsUI.q);
  replaceRoute('/console/runs'+(q.size ? '?'+q : ''));
}

function renderRunsView(root) {
  const params = new URLSearchParams(currentPath().split('?').slice(1).join('?'));
  runsUI.filter = ['active','failed','success'].includes(params.get('status')) ? params.get('status') : 'all';
  runsUI.timeRange = Object.hasOwn(TIME_RANGES,params.get('time')) ? params.get('time') : 'all';
  runsUI.q = params.get('q') || '';
  runsUI.page = 1; runsUI.rows = []; runsUI.total = 0; runsUI.loadedFilter = null;
  root.innerHTML = `<div class="page">
    <div class="page-head">
      <div>
        <h1>Runs ${helpTip('Open a run to inspect steps, inputs, outputs and errors. Active runs refresh every 2 seconds.')}</h1>
      </div>
      <div class="head-actions">
        <a href="/console/run-search" class="btn ghost">Advanced search</a>
        <span class="muted small" id="runsUpdated"></span>
        <label class="small muted" style="display:inline-flex;align-items:center;gap:6px;cursor:pointer">
          <input type="checkbox" id="runAuto" ${state.autoRefresh ? 'checked' : ''} style="accent-color:var(--ink);margin:0"> Auto-refresh
        </label>
        <button class="btn ghost" id="runsRefresh" type="button">${icon('refresh', 14)} Refresh</button>
      </div>
    </div>
    <div class="strip" id="runStrip"><span class="muted">Loading…</span></div>
    <div class="toolbar">
      <div class="seg" id="runSeg" role="group" aria-label="Filter by status">
        <button type="button" data-f="all" class="on">All</button>
        <button type="button" data-f="active">Active</button>
        <button type="button" data-f="failed">Failed</button>
        <button type="button" data-f="success">Succeeded</button>
      </div>
      <input class="input" id="runQ" type="search" aria-label="Filter runs by task or run ID" placeholder="Filter by task or run ID" autocomplete="off" spellcheck="false" value="${esc(runsUI.q)}">
      <select class="input" id="runTime" title="Time range for loaded records" style="width:auto">
        <option value="all"${runsUI.timeRange === 'all' ? ' selected' : ''}>All time</option>
        <option value="15m"${runsUI.timeRange === '15m' ? ' selected' : ''}>Last 15 minutes</option>
        <option value="1h"${runsUI.timeRange === '1h' ? ' selected' : ''}>Last hour</option>
        <option value="24h"${runsUI.timeRange === '24h' ? ' selected' : ''}>Last 24 hours</option>
      </select>
    </div>
    <div class="list" id="runList"><div class="empty">Loading…</div></div>
  </div>`;

  function syncStatus() {
    $$('#runSeg [data-f]', root).forEach(b => {
      const selected = b.dataset.f === runsUI.filter;
      b.classList.toggle('on', selected);
      b.setAttribute('aria-pressed', String(selected));
    });
  }
  syncStatus();
  $('#runQ').onkeydown = e => { if (e.key==='Enter' && /^run_[a-f0-9]{32}$/i.test(e.target.value.trim())) openRunDrawer(e.target.value.trim()); };
  $('#runSeg', root).addEventListener('click', (e) => {
    const btn = e.target.closest('[data-f]');
    if (!btn || btn.getAttribute('data-f') === runsUI.filter) return;
    runsUI.filter = btn.getAttribute('data-f');
    runFilterUrl();
    runsUI.page = 1;
    syncStatus();
    loadRuns(false);
  });
  $('#runQ', root).addEventListener('input', (e) => { runsUI.q = e.target.value; runFilterUrl(); renderRunRows(); });
  $('#runTime', root).addEventListener('change', (e) => { runsUI.timeRange = e.target.value; runFilterUrl(); renderRunRows(); });
  $('#runsRefresh', root).addEventListener('click', () => { loadRuns(true); loadQueueStrip(); });
  $('#runAuto', root).addEventListener('change', (e) => { state.autoRefresh = e.target.checked; savePrefs(); });
  $('#runList', root).addEventListener('click', (e) => {
    if (e.target.closest('[data-more-runs]')) { loadRuns(false, true); return; }
    const openQ = e.target.closest('[data-open-run-q]');
    if (openQ) { openRunDrawer((runsUI.q || '').trim()); return; }
    const row = e.target.closest('[data-run]');
    if (row) openRunDrawer(row.getAttribute('data-run'));
  });
  $('#runStrip', root).addEventListener('click', async (e) => {
    if (!e.target.closest('#queueToggle')) return;
    const paused = !!(runsUI.queue && runsUI.queue.queue_paused);
    const ok = await confirmDialog({
      title: paused ? 'Resume queue' : 'Pause queue',
      message: paused ? 'Resume processing new jobs?' : 'Pausing stops workers from picking up new jobs. Active runs will continue.',
      confirmText: paused ? 'Resume' : 'Pause',
      danger: !paused
    });
    if (!ok) return;
    const res = await request('POST', `/api/v1/queue/${paused ? 'resume' : 'pause'}`, { body: {} });
    if (!res.ok) { toast(errText(res).message, 'bad'); return; }
    toast(paused ? 'Queue resumed' : 'Queue paused');
    loadQueueStrip();
  });

  
  state.refresh = () => { loadRuns(true); loadQueueStrip(); };
  loadQueueStrip();
  loadRuns(false);
}

async function loadQueueStrip() {
  const strip = $('#runStrip');
  if (!strip) return;
  const res = await request('GET', '/api/v1/queue', { auth: state.token ? true : false });
  if (!$('#runStrip')) return;
  if (!res.ok) {
    strip.innerHTML = `<span class="strip-item"><span class="st bad"><i></i>Queue status unavailable</span></span>`;
    return;
  }
  const q = res.data || {};
  runsUI.queue = q;
  const active = Number(q.active_runs || 0);
  const limit = Number(q.active_runs_limit || 0);
  const stamp = new Date().toLocaleTimeString(dateLocale);
  strip.innerHTML = `
    <span class="strip-item"><span class="st ${q.queue_paused ? 'wait' : 'ok'}"><i></i>${q.queue_paused ? 'Queue paused' : 'Queue running'}</span></span>
    <span class="strip-item muted">Active ${active}${limit ? ' / ' + limit : ''}</span>
    <span class="strip-item"><span class="st ${q.scheduler_paused ? 'wait' : 'ok'}"><i></i>Scheduler${q.scheduler_paused ? 'paused' : 'running'}</span></span>
    <span class="strip-item muted small" id="queueUpdated">Queue updated ${esc(stamp)}</span>
    <span class="spacer"></span>
    <button class="linkbtn" id="queueToggle" type="button">${q.queue_paused ? 'Resume queue' : 'Pause queue'}</button>
    ${helpTip('Pausing the queue stops workers from picking up new jobs. Pausing the scheduler stops new scheduled runs.', true)}`;
}

function runMatchesQ(r) {
  const q = (runsUI.q || '').trim().toLowerCase();
  if (!q) return true;
  return `${r.task_id || ''} ${r.task_version || ''} ${r.run_id || ''}`.toLowerCase().includes(q);
}

function renderRunRows() {
  const el = $('#runList');
  if (!el) return;
  const q = (runsUI.q || '').trim();
  const timeFiltered = runsUI.timeRange !== 'all';
  const rows = runsUI.rows.filter(runInTimeRange).filter(runMatchesQ);
  const showMore = runsUI.filter !== 'active' && runsUI.rows.length < runsUI.total;
  const moreBtn = showMore ? `<div class="load-more"><button class="btn ghost sm" data-more-runs type="button">Load more</button></div>` : '';
  if (!runsUI.rows.length) {
    el.innerHTML = `<div class="empty"><b>No runs yet</b>${runsUI.filter === 'all' ? 'Start a task or wait for a route or schedule to trigger it.' : 'No runs match the current filter.'}</div>`;
    return;
  }
  if (!rows.length) {
    const looksLikeRunId = /^run_[0-9a-fA-F-]{8,}$/.test(q) || /^[0-9a-fA-F]{16,}$/.test(q);
    const scopeNote = `Filtering only the ${runsUI.rows.length} loaded records ( ${runsUI.total} total). ${timeFiltered ? 'Widen the time range or ' : ''}select Load more to search more records.`;
    el.innerHTML = `<div class="empty"><b>No matches in ${runsUI.rows.length} loaded records</b>${scopeNote}
      ${looksLikeRunId ? `<div style="margin-top:10px"><button class="btn sm" data-open-run-q type="button">Open by full ID   ${esc(shortId(q, 22))}</button></div>` : ''}</div>
      ${moreBtn}`;
    return;
  }
  const filterNote = (q || timeFiltered) && rows.length < runsUI.rows.length
    ? `<div class="load-more muted small">Of ${runsUI.rows.length} loaded records ( ${runsUI.total} total),  ${rows.length} match.${timeFiltered ? 'Time filters apply to loaded records only.' : ''}</div>`
    : '';
  el.innerHTML = `<div class="run-head"><span>Status</span><span>Task</span><span>Trigger</span><span>Started</span><span>Duration</span><span style="text-align:right">Run ID</span></div>`
    + rows.map(r => {
      const started = r.started_at || r.created_at;
      return `<button class="run-row" type="button" data-run="${esc(r.run_id)}">
        <span>${statusDot(r.status)}</span>
        <span class="r-task"><b>${esc(r.task_id || '-')}</b><span class="mobile-stamp">${esc(fmtShort(started))} · ${esc(r.run_id.slice(-6))}</span><span class="r-sub">v${esc(r.task_version || '-')}${r.trigger_ref ? ' · ' + esc(r.trigger_ref) : ''}</span></span>
        <span class="r-trigger">${esc(TRIGGER[r.trigger_source] || r.trigger_source || '-')}</span>
        <span class="r-time" title="${esc(fmtDate(started))}">${esc(relTime(started))}</span>
        <span class="r-dur">${esc(durBetween(started, r.finished_at))}</span>
        <span class="r-id" title="${esc(r.run_id)}">${esc(shortId(r.run_id, 14))}</span>
      </button>`;
    }).join('')
    + filterNote
    + moreBtn;
}

async function loadRuns(silent, more = false) {
  if (runsUI.loading) {
    if (!silent) runsUI.pending = more ? 'more' : 'reload';
    return;
  }
  const updating = $('#runsUpdated');
  if (!silent && $('#runList') && !runsUI.rows.length) $('#runList').innerHTML = '<div class="empty">Loading…</div>';
  runsUI.loading = true;
  try {
    let items = [];
    let total = 0;
    if (runsUI.filter === 'active') {
      
      const lists = await Promise.all(ACTIVE_STATUSES.map(s => fetchAll(`/runs?status=${s}`, Infinity)));
      if (!updating?.isConnected || runsUI.filter !== 'active') return;
      const bad = lists.find(r => !r.ok);
      if (bad) { renderRunsError(bad); return; }
      lists.forEach(r => items.push(...r.items));
      items = [...new Map(items.map(r=>[r.run_id,r])).values()];
      runsUI.total = items.length;
      items.sort((a, b) => Date.parse(b.created_at || b.started_at || 0) - Date.parse(a.created_at || a.started_at || 0));
      runsUI.rows = items;
      runsUI.loadedFilter = 'active';
      runsUI.page = 1;
    } else {
      const filter = runsUI.filter;
      const suffix = filter === 'all' ? '' : '&status=' + encodeURIComponent(filter);
      const keep = runsUI.loadedFilter === filter ? runsUI.rows.length : 0;
      const limit = Math.max(30, keep + (more ? 30 : 0));
      // Re-read a stable prefix. Never exceed the API limit or reset a page cursor on refresh.
      const size = Math.min(limit, 500);
      const seen = new Set();
      for (let page=1; page<=Math.ceil(limit / size); page++) {
        const res = await request('GET', `/runs?page=${page}&page_size=${size}${suffix}`);
        if (!updating?.isConnected || runsUI.filter !== filter) return;
        if (!res.ok) { renderRunsError(res); return; }
        const batch = res.data.items;
        total = Number(res.data.total ?? batch.length);
        for (const item of batch) {
          if (!seen.has(item.run_id)) items.push(item);
          seen.add(item.run_id);
        }
        if (batch.length < size || items.length >= total) break;
      }
      runsUI.rows = items.slice(0,limit);
      runsUI.total = total;
      runsUI.loadedFilter = filter;
    }
    if (updating) updating.textContent = 'Updated ' + new Date().toLocaleTimeString(dateLocale);
    renderRunRows();
  } finally {
    runsUI.loading = false;
    const pending = runsUI.pending;
    runsUI.pending = null;
    if (pending && $('#runList')) loadRuns(false,pending==='more');
  }
}

function renderRunsError(res) {
  const el = $('#runList');
  if (!el) return;
  const err = errText(res);
  el.innerHTML = `<div class="empty"><b>Could not load runs · ${esc(err.code)}</b>${esc(err.message)}</div>`;
}

/* --------------------------------- drawer --------------------------------- */
const runDrawer = { runId: null, data: null, open: new Set(), loading: false, sig: '', openedOnce: false,
  nodesPage: 1, nodesTotal: 0, eventsPage: 1, eventsTotal: 0 };

function closeRunDrawer(sync = true) {
  if (!runDrawer.runId) return;
  if (sync && currentPath().startsWith('/console/runs/')) {
    replaceRoute('/console/runs');
  }
  runDrawer.runId = null; runDrawer.data = null; runDrawer.sig = ''; runDrawer.openedOnce = false;
  runDrawer.nodesPage = 1; runDrawer.nodesTotal = 0; runDrawer.eventsPage = 1; runDrawer.eventsTotal = 0;
  $('#drawerRoot').innerHTML = '';
  if (sync) runFilterUrl();
}

function openRunDrawer(runId) {
  if (!runId) return;
  if (state.view === 'runs') {
    replaceRoute('/console/runs/'+encodeURIComponent(runId));
  }
  runDrawer.loading = false;
  runDrawer.runId = runId; runDrawer.data = null; runDrawer.open = new Set(); runDrawer.sig = ''; runDrawer.openedOnce = false;
  runDrawer.nodesPage = 1; runDrawer.nodesTotal = 0; runDrawer.eventsPage = 1; runDrawer.eventsTotal = 0;
  $('#drawerRoot').innerHTML = `<div class="backdrop" data-drawer-close></div>
    <aside class="drawer" role="dialog" aria-modal="true" aria-label="Run details">
      <div class="drawer-head" id="drawerHead"></div>
      <div class="drawer-body" id="drawerBody"><div class="muted" style="padding:20px 0">Loading…</div></div>
    </aside>`;
  const root = $('#drawerRoot');
  root.onclick = async (e) => {
    if (e.target.closest('[data-drawer-close]')) { closeRunDrawer(); return; }
    if (e.target.closest('[data-more-nodes]')) { loadMoreDrawer('nodes'); return; }
    if (e.target.closest('[data-more-events]')) { loadMoreDrawer('events'); return; }
    if (e.target.closest('[data-run-link]')) return copyText(new URL(routeUrl('/console/runs/' + encodeURIComponent(runId)), location.href).href,'Run link copied');
    const openLink = e.target.closest('[data-open-run]');
    if (openLink) { openRunDrawer(openLink.getAttribute('data-open-run')); return; }
    const head = e.target.closest('[data-node-toggle]');
    if (head) {
      const node = head.closest('.node');
      const id = node.getAttribute('data-exec');
      if (runDrawer.open.has(id)) runDrawer.open.delete(id); else runDrawer.open.add(id);
      node.classList.toggle('open');
      return;
    }
    const act = e.target.closest('[data-run-action]');
    if (act) runDrawerAction(act.getAttribute('data-run-action'), act);
  };
  loadRunDrawer(false);
}

async function loadMoreDrawer(kind) {
  const rid = runDrawer.runId;
  if (!rid || !runDrawer.data || runDrawer.loading) return;
  const enc = encodeURIComponent(rid);
  runDrawer.loading = true;
  try {
    if (kind === 'nodes') {
      const page = runDrawer.nodesPage + 1;
      const res = await request('GET', `/runs/${enc}/nodes?page=${page}&page_size=100`, { log: false });
      if (runDrawer.runId !== rid || !res.ok) return;
      const items = (res.data && res.data.items) || [];
      const seen = new Set(runDrawer.data.nodes.map(n => n.execution_id));
      runDrawer.data.nodes = runDrawer.data.nodes.concat(items.filter(n => !seen.has(n.execution_id)));
      runDrawer.nodesPage = page;
      runDrawer.nodesTotal = Number((res.data && res.data.total) || runDrawer.data.nodes.length);
    } else {
      const page = runDrawer.eventsPage + 1;
      const res = await request('GET', `/runs/${enc}/events?page=${page}&page_size=200`, { log: false });
      if (runDrawer.runId !== rid || !res.ok) return;
      const items = (res.data && res.data.items) || [];
      const seen = new Set(runDrawer.data.events.map(ev => ev.id));
      runDrawer.data.events = runDrawer.data.events.concat(items.filter(ev => !seen.has(ev.id)));
      runDrawer.eventsPage = page;
      runDrawer.eventsTotal = Number((res.data && res.data.total) || runDrawer.data.events.length);
    }
    renderRunDrawer();
  } catch (e) { /* keep current view */ }
  finally { if (runDrawer.runId===rid) runDrawer.loading=false; }
}

async function drawerPages(path,count,size,key) {
  const rows = new Map();
  let total = 0;
  for (let page=1;page<=count;page++) {
    const r = await request('GET',`${path}?page=${page}&page_size=${size}`,{log:false});
    if (!r.ok) return r;
    for (const item of r.data.items) rows.set(item[key],item);
    total = Number(r.data.total ?? rows.size);
    if (rows.size>=total || !r.data.items.length) break;
  }
  return {ok:true,data:{items:[...rows.values()],total}};
}

async function loadRunDrawer(silent) {
  const rid = runDrawer.runId;
  if (!rid || runDrawer.loading) return;
  runDrawer.loading = true;
  try {
    const enc = encodeURIComponent(rid);
    const [rr, nr, er, diag] = await Promise.all([
      request('GET', `/runs/${enc}`, { log: false }),
      drawerPages(`/runs/${enc}/nodes`,runDrawer.nodesPage,100,'execution_id'),
      drawerPages(`/runs/${enc}/events`,runDrawer.eventsPage,200,'id'),
      state.devTools ? request('GET',`/api/v1/developer-tools/runs/${enc}/diagnostics`) : null
    ]);
    if (runDrawer.runId !== rid) return;
    if (!rr.ok) {
      if (!runDrawer.data) {
        const body = $('#drawerBody');
        if (body) body.innerHTML = `<div class="errors">${errorBox(rr, 'Could not load run')}</div>`;
      }
      return;
    }
    const nodes = (nr.ok && nr.data && nr.data.items) || [];
    const events = (er.ok && er.data && er.data.items) || [];
    if (silent && runDrawer.data && (!nr.ok || !er.ok)) return;
    runDrawer.nodesTotal = nr.ok && nr.data ? Number(nr.data.total || nodes.length) : nodes.length;
    runDrawer.eventsTotal = er.ok && er.data ? Number(er.data.total || events.length) : events.length;
    const data = { run: rr.data, nodes, events, diag: diag?.data, partial: !nr.ok || !er.ok };
    const sig = JSON.stringify(data);
    if (silent && sig === runDrawer.sig) return;
    runDrawer.sig = sig;
    runDrawer.data = data;
    if (!runDrawer.openedOnce) {
      runDrawer.openedOnce = true;
      const failed = data.nodes.find(n => n.status === 'failed' || n.status === 'timeout');
      if (failed) runDrawer.open.add(failed.execution_id);
    }
    renderRunDrawer();
  } finally {
    if (runDrawer.runId === rid) runDrawer.loading = false;
  }
}

function eventTime(iso) {
  if (!iso) return '-';
  const d = new Date(iso);
  if (isNaN(d.getTime())) return '-';
  const p = (n) => String(n).padStart(2, '0');
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}.${String(d.getMilliseconds()).padStart(3, '0')}`;
}

function nodeIcon(status) {
  if (status === 'success') return icon('check', 14);
  if (status === 'failed' || status === 'timeout') return icon('close', 14);
  if (status === 'running') return '<span class="ring"></span>';
  return icon('clock', 13);
}

function nodeHtml(n) {
  const open = runDrawer.open.has(n.execution_id) ? ' open' : '';
  const cls = ['success', 'failed', 'timeout', 'running'].includes(n.status) ? ' ' + n.status : '';
  const attempt = Number(n.attempt || 0) > 1 ? `Attempt ${n.attempt}   · ` : '';
  const dur = durBetween(n.started_at || n.created_at, n.completed_at);
  const parts = [];
  if (n.input !== null && n.input !== undefined) parts.push(`<div class="io"><div class="io-label">Input</div>${jsonBlock(n.input)}</div>`);
  if (n.output !== null && n.output !== undefined) parts.push(`<div class="io"><div class="io-label">Output</div>${jsonBlock(n.output)}</div>`);
  if (n.error !== null && n.error !== undefined) parts.push(`<div class="io"><div class="io-label">Error</div>${jsonBlock(n.error)}</div>`);
  if (!parts.length) parts.push('<div class="muted small">No input, output or error was recorded.</div>');
  return `<div class="node${cls}${open}" data-exec="${esc(n.execution_id)}">
    <button class="node-head" type="button" data-node-toggle>
      <span class="node-icon">${nodeIcon(n.status)}</span>
      <span class="node-name">${esc(n.node_id)}</span>
      <span class="node-type">${esc(NODE_TYPE[n.node_type] || n.node_type || '')}</span>
      <span class="node-meta">${esc(attempt + dur)}</span>
      <span class="node-chev">${icon('chevron', 13)}</span>
    </button>
    <div class="node-body">
      <div class="sample-row"><span class="mono small">${esc(n.scope_key)} · ${esc(n.status)}</span></div>
      ${parts.join('')}</div>
  </div>`;
}

function errorText(err) {
  if (!err) return '';
  if (typeof err === 'string') return err;
  return err.message || JSON.stringify(err);
}

function renderRunDrawer() {
  const d = runDrawer.data;
  if (!d) return;
  const r = d.run;
  const head = $('#drawerHead');
  const body = $('#drawerBody');
  if (!head || !body) return;

  const onChange = async () => {
    if (!runDrawer.data) return;
    const res = await request('GET', `/runs/${encodeURIComponent(runDrawer.runId)}`, { log: false });
    if (res.ok) { runDrawer.sig = ''; loadRunDrawer(false); }
  };

  head.innerHTML = `<div class="drawer-titles">
      <div class="drawer-title">${statusDot(r.status)}<span class="mono">${esc(r.task_id || '-')}</span><span class="ver">v${esc(r.task_version || '-')}</span></div>
      <div class="drawer-sub">${esc(r.run_id)}</div>
    </div>
    <div class="drawer-actions">
      ${r.status === 'interrupted' ? '<button class="btn sm" data-run-action="resume" type="button">Resume</button>' : ''}
      ${ACTIVE_STATUSES.includes(r.status) ? '<button class="btn sm danger" data-run-action="cancel" type="button">Cancel</button>' : ''}
      ${TERMINAL_STATUSES.includes(r.status) ? `<button class="btn sm" data-run-action="rerun" type="button">${icon('refresh', 13)} Run again</button>` : ''}
      <button class="btn sm ghost icon" data-copy-btn="${esc(r.run_id)}" title="Copy Run ID" type="button">${icon('copy', 14)}</button>
      <button class="icon-btn" data-drawer-close type="button" aria-label="Close">${icon('close', 16)}</button>
    </div>`;
  const copyBtn = head.querySelector('[data-copy-btn]');
  if (copyBtn) copyBtn.addEventListener('click', () => copyText(r.run_id, 'Copied Run ID'));

  const started = r.started_at || r.created_at;
  const events = d.events.slice().sort((a, b) => (a.id || 0) - (b.id || 0));
  const inputs = (r.input !== null && r.input !== undefined) ? `<div class="io"><div class="io-label">Run input</div>${jsonBlock(r.input)}</div>` : '';
  const outputs = (r.output !== null && r.output !== undefined) ? `<div class="io"><div class="io-label">Run output</div>${jsonBlock(r.output)}</div>` : '';
  const evHtml = events.length
    ? events.map(ev => {
        const raw = ev.data === null || ev.data === undefined ? '' : (typeof ev.data === 'string' ? ev.data : JSON.stringify(ev.data));
        return `<div class="ev-row"><span class="ev-time">${esc(eventTime(ev.created_at))}</span>
          <div class="ev-main"><span class="ev-type">${esc(ev.event_type || '-')}</span>${ev.node_id ? `<span class="ev-node">${esc(ev.node_id)}</span>` : ''}<span class="ev-data" title="${esc(raw)}">${esc(raw)}</span></div></div>`;
      }).join('')
    : '<div class="muted small">No events recorded.</div>';

  const scroll = body.scrollTop;
  const trigRefHtml = (() => {
    const m = r.trigger_ref && /run_[0-9a-fA-F][0-9a-fA-F-]{7,}/.exec(String(r.trigger_ref));
    if (!m) return r.trigger_ref ? ` <span class="muted">· ${esc(r.trigger_ref)}</span>` : '';
    const ref = m[0];
    if (ref === r.run_id) return ` <span class="muted">· ${esc(r.trigger_ref)}</span>`;
    return ` <span class="muted">· ${esc(String(r.trigger_ref).replace(ref, ''))}<button class="linkbtn" data-open-run="${esc(ref)}" type="button" title="Original run">${esc(shortId(ref, 18))}</button></span>`;
  })();
  const nodesPartial = runDrawer.nodesTotal > d.nodes.length;
  const eventsPartial = runDrawer.eventsTotal > d.events.length;
  body.innerHTML = `
    <div class="sample-row"><button class="linkbtn" data-run-link>Copy run link</button>
      ${r.parent_run_id ? `<button class="linkbtn" data-open-run="${esc(r.parent_run_id)}">Parent run</button>` : ''}
      <a class="linkbtn" href="/console/tasks/edit/${encodeURIComponent(r.task_id)}/${encodeURIComponent(r.task_version)}">View task version</a></div>
    ${d.partial ? '<div class="callout bad">Some steps or events could not be loaded. Reopen this run.</div>' : ''}
    ${diagnosticSummary(r,d.diag)}
    <div class="meta-grid">
      <div><div class="meta-label">Trigger</div><div class="meta-val">${esc(TRIGGER[r.trigger_source] || r.trigger_source || '-')}${trigRefHtml}</div></div>
      <div><div class="meta-label">Started</div><div class="meta-val" title="${esc(fmtDate(started))}">${esc(fmtShort(started))}</div></div>
      <div><div class="meta-label">Duration</div><div class="meta-val">${esc(durBetween(started, r.finished_at))}</div></div>
      <div><div class="meta-label">Finished</div><div class="meta-val" title="${esc(fmtDate(r.finished_at))}">${r.finished_at ? esc(fmtShort(r.finished_at)) : '—'}</div></div>
    </div>
    ${r.error ? `<div class="callout bad"><div><b>${esc((r.error && r.error.code) || 'ERROR')}</b> ${esc(errorText(r.error))}</div></div>` : ''}
    <div class="section">
      <div class="section-head"><span class="section-title">Steps</span><span class="section-count">${d.nodes.length}${runDrawer.nodesTotal ? ' / ' + runDrawer.nodesTotal : ''}</span>${nodesPartial ? '<button class="linkbtn" data-more-nodes type="button">Load more steps</button>' : ''}${helpTip('Expand a step to see inputs, outputs and errors. Failed or timed-out steps open automatically.')}</div>
      ${d.nodes.length ? d.nodes.map(nodeHtml).join('') : `<div class="muted small">No steps recorded. This run may still be queued.${ACTIVE_STATUSES.includes(r.status) ? 'This view refreshes automatically.' : ''}</div>`}
    </div>
    <div class="section">
      <details class="raw"${events.length && events.some(ev => String(ev.event_type || '').includes('fail')) ? ' open' : ''}>
        <summary>Events <span class="muted">· ${d.events.length}${runDrawer.eventsTotal ? ' / ' + runDrawer.eventsTotal : ''}</span></summary>
        <div class="raw-body">${evHtml}</div>
      </details>
      ${eventsPartial ? '<div style="margin-top:6px"><button class="linkbtn" data-more-events type="button">Load more events</button></div>' : ''}
    </div>
    <div class="section">
      <details class="raw">
        <summary>Run input and output</summary>
        <div class="raw-body">${inputs || '<div class="muted small">No run input.</div>'}${outputs || '<div class="muted small" style="margin-top:8px">No run output.</div>'}</div>
      </details>
    </div>`;
  body.scrollTop = scroll;
}

async function runDrawerAction(action, btn) {
  const r = runDrawer.data && runDrawer.data.run;
  if (!r) return;
  if (action === 'cancel') {
    const ok = await confirmDialog({ title: 'Cancel run', message: `Cancel ${r.run_id}? Completed steps will not be rolled back.`, confirmText: 'Cancel run', danger: true });
    if (!ok) return;
    btn.disabled = true;
    const res = await request('POST', `/runs/${encodeURIComponent(r.run_id)}/cancel`, { body: {} });
    if (!res.ok) { toast(errText(res).message, 'bad'); btn.disabled = false; return; }
    toast('Cancellation requested');
    runDrawer.sig = '';
    loadRunDrawer(false);
    loadRuns(true);
    return;
  }
  if (action === 'rerun') {
    const inputBrief = r.input === null || r.input === undefined ? '' : JSON.stringify(r.input);
    const brief = inputBrief.length > 160 ? inputBrief.slice(0, 160) + '…' : inputBrief;
    
    let methodsNote = '';
    const defRes = await request('GET', `/tasks/${encodeURIComponent(r.task_id)}/versions/${encodeURIComponent(r.task_version)}`, { log: false });
    if (defRes.ok && defRes.data && Array.isArray(defRes.data.definition && defRes.data.definition.nodes)) {
      const mids = [...new Set(defRes.data.definition.nodes
        .filter(n => n.node_type === 'method' && n.config && n.config.method_id)
        .map(n => `${n.config.method_id} v${n.config.method_version || '?'}`))];
      if (mids.length) methodsNote = 'Methods: ' + mids.join(', ') + '.';
    }
    const ok = await confirmDialog({
      title: 'Run again from the first step?',
      message: `Restart task ${r.task_id} v${r.task_version} from the first step. Writes and notifications may be repeated.${methodsNote}${brief ? 'Input summary: ' + brief : ''}`,
      confirmText: 'Run again',
      danger: true
    });
    if (!ok) return;
    btn.disabled = true;
    const res = await request('POST', `/api/v1/runs/${encodeURIComponent(r.run_id)}/rerun`, { body: {} });
    btn.disabled = false;
    if (!res.ok) { toast(errText(res).message, 'bad'); return; }
    const d = res.data || {};
    const newRun = d.run || {};
    toast(d.duplicate ? 'Existing run returned (idempotent)' : 'New run started from the beginning');
    if (newRun.run_id) openRunDrawer(newRun.run_id);
    loadRuns(true);
    return;
  }
  if (action === 'resume') {
    const ok = await confirmDialog({ title: 'Resume run', message: 'Continue this interrupted run from its checkpoint? Methods with side effects may be retried.', confirmText: 'Resume' });
    if (!ok) return;
    btn.disabled = true;
    const res = await request('POST', `/runs/${encodeURIComponent(r.run_id)}/resume`, { body: { confirm_side_effect: true } });
    btn.disabled = false;
    if (!res.ok) { toast(errText(res).message, 'bad'); return; }
    toast('Run resumed');
    runDrawer.sig = '';
    loadRunDrawer(false);
    loadRuns(true);
  }
}

function runDrawerTick() {
  if (!runDrawer.runId) return;
  const r = runDrawer.data && runDrawer.data.run;
  if (!r || ACTIVE_STATUSES.includes(r.status)) loadRunDrawer(true);
}

function diagnosticSummary(run, diag) {
  const lines = [];
  if (run.response_committed) lines.push('HTTP ' + (run.response_status_code || '') + ' · ' + fmtShort(run.response_committed_at) + ' response sent. ' +
    (run.status === 'success' ? 'Background work completed' : run.status === 'failed' ? 'Background work failed' : 'Background status: ' + run.status));
  for (const w of diag?.waiting_for || run.waiting_for || []) {
    const reason = ({signal:'Waiting for signal',delay:'Waiting for timer',subflow:'Waiting for subflow'})[w.kind] || w.kind;
    lines.push([w.node_id, reason, w.signal_name, w.deadline_at && fmtDate(w.deadline_at)].filter(Boolean).join(' · '));
  }
  for (const n of diag?.active_nodes || []) {
    if (n.next_retry_at) lines.push(n.node_id+' · Next retry  '+fmtDate(n.next_retry_at));
    else if (n.status==='running') lines.push(n.node_id+' · Running · Attempt '+(n.attempt||1)+'  ');
  }
  if (diag?.first_failure) lines.push('First failure · ' + diag.first_failure.node_id);
  return lines.length ? '<div class="run-diagnostics">'+lines.map(s=>'<div>'+esc(s)+'</div>').join('')+'</div>' : '';
}
