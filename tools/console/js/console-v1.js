/* DuraCron Console — native More pages, part 1: shared helpers + secrets, artifacts,
 * audit, events, subscriptions, stats, bundles, tests. */
'use strict';

/* ------------------------------ shared helpers ----------------------------- */
const ST_CHIP_CLS = {
  available: 'ok', enabled: 'ok', ready: 'ok', success: 'ok', passed: 'ok', published: 'ok',
  running: 'run', pending: 'wait', uploaded: 'wait', waiting: 'wait', disabled: 'gray',
  draft: 'gray', deprecated: 'gray', uninstalled: 'gray', cancelled: 'gray', skipped: 'gray',
  failed: 'bad', error: 'bad', interrupted: 'bad'
};

function stChip(status, label) {
  const s = String(status || '').toLowerCase();
  const cls = ST_CHIP_CLS[s] || 'gray';
  return `<span class="st ${cls}"><i></i>${esc(label || status || '-')}</span>`;
}

function ctTableHtml({ columns, rows, actions = [], empty = 'No data yet' }) {
  if (!rows || !rows.length) return `<div class="empty"><b>${esc(empty)}</b></div>`;
  const head = columns.map(c => `<th>${esc(c.label)}</th>`).join('') + (actions.length ? '<th></th>' : '');
  const body = rows.map((r, i) => {
    const cells = columns.map(c => {
      const v = typeof c.value === 'function' ? c.value(r, i) : r[c.key];
      if (c.render) return `<td>${c.render(v, r, i)}</td>`;
      return `<td>${v === null || v === undefined || v === '' ? '<span class="muted">-</span>' : esc(v)}</td>`;
    }).join('');
    const acts = actions.map(a => {
      if (a.hidden && a.hidden(r)) return '';
      return `<button class="btn sm${a.danger ? ' danger' : ' ghost'}" data-act="${esc(a.key)}" data-idx="${i}" type="button">${esc(typeof a.label === 'function' ? a.label(r) : a.label)}</button>`;
    }).join('');
    return `<tr>${cells}${acts ? `<td class="nowrap">${acts}</td>` : ''}</tr>`;
  }).join('');
  return `<div class="tbl-wrap"><table class="tbl"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>`;
}

function bindCtActions(el, rows, actions = []) {
  el.querySelectorAll('[data-act]').forEach(btn => {
    const a = actions.find(x => x.key === btn.getAttribute('data-act'));
    const r = rows[Number(btn.getAttribute('data-idx'))];
    if (a && r) btn.addEventListener('click', () => a.run(r, btn));
  });
}

/* raw multipart / binary fetch helpers (console request() is JSON-only) */
async function requestForm(method, path, formData, opts = {}) {
  const headers = {};
  if (state.token) headers.Authorization = 'Bearer ' + state.token;
  try {
    const resp = await fetch(state.baseUrl + path, { method, headers, body: formData, signal: AbortSignal.timeout(opts.timeout || 120000) });
    const text = await resp.text();
    let json = null;
    try { json = text ? JSON.parse(text) : null; } catch (e) { json = null; }
    const out = { ok: resp.ok, status: resp.status, data: json || text, error: null };
    if (!resp.ok) out.error = (json && json.error) || { code: 'HTTP_' + resp.status, message: (text || 'Request failed').slice(0, 300), details: [] };
    return out;
  } catch (e) {
    return { ok: false, status: 0, data: null, error: { code: 'NETWORK', message: (e && e.message) || 'Upload failed', details: [] } };
  }
}

async function fetchBlob(path) {
  const headers = {};
  if (state.token) headers.Authorization = 'Bearer ' + state.token;
  try {
    const resp = await fetch(state.baseUrl + path, { headers });
    if (!resp.ok) {
      let msg = 'HTTP ' + resp.status;
      try { const j = await resp.json(); if (j && j.error) msg = j.error.message || msg; } catch (e) { /* plain */ }
      return { ok: false, error: { code: 'HTTP_' + resp.status, message: msg, details: [] } };
    }
    return { ok: true, blob: await resp.blob() };
  } catch (e) {
    return { ok: false, error: { code: 'NETWORK', message: (e && e.message) || 'Download failed', details: [] } };
  }
}

function downloadBlob(filename, blob) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url; a.download = filename;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1500);
}

function webhookUrlOf(item) {
  const base = String(state.baseUrl || location.origin).replace(/\/+$/, '');
  return `${base}/webhooks/${String(item.path || '').replace(/^\/+/, '')}`;
}

function modalErrHtml(res, title) { return `<div class="errors">${errorBox(res, title)}</div>`; }

/* ================================================================== */
/* Secrets                                                             */
/* ================================================================== */
const secretsUI = { items: [], loaded: false };

async function renderSecretsView(root) {
  root.innerHTML = `<div class="page">
    <div class="page-head"><div><h1>Secrets ${helpTip('Write-only encrypted values. The API never returns the stored value.')}</h1></div>
      <div class="head-actions"><button class="btn primary" id="secNew" type="button">${icon('plus', 13)} New Secret</button></div></div>
    <div id="secBody"><div class="empty">Loading…</div></div></div>`;
  $('#secNew', root).addEventListener('click', () => openSecretModal(null, root));
  await loadSecrets(root, false);
}

async function loadSecrets(root, silent) {
  const body = $('#secBody', root);
  if (!body) return;
  if (!silent && !secretsUI.loaded) body.innerHTML = '<div class="empty">Loading…</div>';
  const res = await request('GET', '/api/v1/secrets?page_size=500');
  if (!$('#secBody', root)) return;
  if (!res.ok) { body.innerHTML = modalErrHtml(res, 'Could not load secrets'); return; }
  secretsUI.items = (res.data && res.data.items) || [];
  secretsUI.loaded = true;
  body.innerHTML = ctTableHtml({
    columns: [
      { label: 'Name', value: r => r.name, render: v => `<span class="mono">${esc(v)}</span>` },
      { label: 'Description', value: r => r.description },
      { label: 'Revision', key: 'revision' },
      { label: 'Updated', value: r => r.updated_at, render: v => esc(fmtShort(v)) },
      { label: 'Last used', value: r => r.last_used_at, render: v => v ? esc(fmtShort(v)) : '-' },
    ],
    rows: secretsUI.items,
    actions: [
      { key: 'edit', label: 'Edit', run: r => openSecretModal(r, root) },
      { key: 'delete', label: 'Delete', danger: true, run: async r => {
        const ok = await confirmDialog({ title: 'Delete secret', message: `Delete secret "${r.name}"? Deleting a secret still referenced by a task, route or subscription is rejected.`, confirmText: 'Delete', danger: true });
        if (!ok) return;
        const d = await request('DELETE', `/api/v1/secrets/${encodeURIComponent(r.name)}`);
        if (!d.ok) { openModal({ title: 'Delete failed', body: modalErrHtml(d, 'Delete failed') }); return; }
        toast(`Deleted secret ${r.name}`);
        loadSecrets(root, true);
      } },
    ],
    empty: 'No secrets yet. Create one to store encrypted values.',
  });
  bindCtActions(body, secretsUI.items, [
    { key: 'edit' }, { key: 'delete' },
  ]);
  state.refresh = () => loadSecrets(root, true);
}

function openSecretModal(existing, root) {
  const isEdit = !!existing;
  openModal({
    title: isEdit ? 'Update secret' : 'New secret',
    body: `
      ${isEdit ? `<div class="run-meta-line"><span class="mono">${esc(existing.name)}</span><span class="chip">rev ${esc(existing.revision)}</span></div>` : ''}
      ${isEdit ? '' : `<div class="field"><label>Name</label><input class="input mono" id="secName" placeholder="api_token" autocomplete="off" spellcheck="false"></div>`}
      <div class="field"><label>Value (write-only, never displayed again)</label><input class="input mono" id="secValue" type="password" autocomplete="new-password"></div>
      <div class="field"><label>Description (optional)</label><input class="input" id="secDesc" value="${esc(isEdit ? (existing.description || '') : '')}"></div>
      <div class="field-hint">Values are encrypted at rest. The API only returns metadata.</div>
      <div id="secErr"></div>`,
    footer: `<button class="btn" data-cancel type="button">Cancel</button><button class="btn primary" data-save type="button">${isEdit ? 'Update' : 'Create'}</button>`,
    onMount(rootEl, close) {
      rootEl.querySelector('[data-cancel]').addEventListener('click', close);
      rootEl.querySelector('[data-save]').addEventListener('click', async () => {
        const errEl = rootEl.querySelector('#secErr');
        errEl.innerHTML = '';
        const value = rootEl.querySelector('#secValue').value;
        if (!value) { errEl.innerHTML = errorBox({ error: { code: 'INVALID', message: 'The secret value must not be empty.' } }, 'Value required'); return; }
        const desc = rootEl.querySelector('#secDesc').value.trim();
        let res;
        if (isEdit) {
          res = await request('PUT', `/api/v1/secrets/${encodeURIComponent(existing.name)}`, { body: { value, description: desc || null } });
        } else {
          const name = rootEl.querySelector('#secName').value.trim();
          if (!name) { errEl.innerHTML = errorBox({ error: { code: 'INVALID', message: 'Name is required.' } }, 'Name required'); return; }
          const payload = { name, value };
          if (desc) payload.description = desc;
          res = await request('POST', '/api/v1/secrets', { body: payload });
        }
        if (!res.ok) { errEl.innerHTML = errorBox(res, 'Save failed'); return; }
        close();
        toast(isEdit ? 'Secret updated' : 'Secret created');
        const pageRoot = $('#view');
        if (pageRoot && state.view === 'secrets') loadSecrets(pageRoot, true);
      });
    }
  });
}

/* ================================================================== */
/* Artifacts                                                           */
/* ================================================================== */
async function renderArtifactsView(root) {
  root.innerHTML = `<div class="page">
    <div class="page-head"><div><h1>Artifacts ${helpTip('Binary content stored outside SQLite.')}</h1></div>
      <div class="head-actions"><button class="btn primary" id="artUp" type="button">${icon('download', 13)} Upload</button></div></div>
    <div id="artBody"><div class="empty">Loading…</div></div></div>`;
  $('#artUp', root).addEventListener('click', openArtifactUploadModal);
  await loadArtifacts(root, false);
}

async function loadArtifacts(root, silent) {
  const body = $('#artBody', root);
  if (!body) return;
  if (!silent && !body.dataset.loaded) body.innerHTML = '<div class="empty">Loading…</div>';
  const res = await request('GET', '/api/v1/artifacts?page_size=500');
  if (!$('#artBody', root)) return;
  if (!res.ok) { body.innerHTML = modalErrHtml(res, 'Could not load artifacts'); return; }
  const items = (res.data && res.data.items) || [];
  body.dataset.loaded = '1';
  body.innerHTML = ctTableHtml({
    columns: [
      { label: 'ID', value: r => r.artifact_id, render: v => `<span class="mono" title="${esc(v)}">${esc(shortId(v, 18))}</span>` },
      { label: 'Name', key: 'name' },
      { label: 'Content type', value: r => r.content_type, render: v => v ? `<span class="mono small">${esc(v)}</span>` : '-' },
      { label: 'Size', key: 'size_bytes' },
      { label: 'Expires', value: r => r.expires_at, render: v => esc(fmtShort(v)) },
    ],
    rows: items,
    actions: [
      { key: 'dl', label: 'Download', run: async r => {
        const resp = await fetchBlob(`/api/v1/artifacts/${encodeURIComponent(r.artifact_id)}/content`);
        if (!resp.ok) { openModal({ title: 'Download failed', body: modalErrHtml(resp, 'Download failed') }); return; }
        downloadBlob(r.name || r.artifact_id || 'artifact', resp.blob);
      } },
      { key: 'delete', label: 'Delete', danger: true, run: async r => {
        const ok = await confirmDialog({ title: 'Delete artifact', message: `Delete ${r.artifact_id}?`, confirmText: 'Delete', danger: true });
        if (!ok) return;
        const d = await request('DELETE', `/api/v1/artifacts/${encodeURIComponent(r.artifact_id)}`);
        if (!d.ok) { openModal({ title: 'Delete failed', body: modalErrHtml(d, 'Delete failed') }); return; }
        loadArtifacts(root, true);
      } },
    ],
    empty: 'No artifacts yet.',
  });
  bindCtActions(body, items, [{ key: 'dl' }, { key: 'delete' }]);
  state.refresh = () => loadArtifacts(root, true);
}

function openArtifactUploadModal() {
  openModal({
    title: 'Upload artifact',
    body: `
      <div class="field"><label>File</label><input class="input" id="artFile" type="file"></div>
      <div class="field"><label>Name (optional)</label><input class="input mono" id="artName" placeholder="Defaults to the file name" spellcheck="false"></div>
      <div class="field"><label>TTL seconds (optional)</label><input class="input" id="artTtl" type="number" min="1"></div>
      <div class="field"><label>Run ID (optional)</label><input class="input mono" id="artRunId" placeholder="Attach to an existing run" spellcheck="false"></div>
      <div id="artErr"></div>`,
    footer: `<button class="btn" data-cancel type="button">Cancel</button><button class="btn primary" data-go type="button">Upload</button>`,
    onMount(rootEl, close) {
      rootEl.querySelector('[data-cancel]').addEventListener('click', close);
      const btn = rootEl.querySelector('[data-go]');
      btn.addEventListener('click', async () => {
        const errEl = rootEl.querySelector('#artErr');
        errEl.innerHTML = '';
        const file = rootEl.querySelector('#artFile').files && rootEl.querySelector('#artFile').files[0];
        if (!file) { errEl.innerHTML = errorBox({ error: { code: 'INVALID', message: 'Choose a file first.' } }, 'File required'); return; }
        const qs = new URLSearchParams();
        const name = rootEl.querySelector('#artName').value.trim();
        const ttl = rootEl.querySelector('#artTtl').value.trim();
        const runId = rootEl.querySelector('#artRunId').value.trim();
        if (name) qs.set('name', name);
        if (ttl) qs.set('ttl_seconds', ttl);
        if (runId) qs.set('run_id', runId);
        const fd = new FormData();
        fd.append('file', file, file.name);
        btn.disabled = true;
        const res = await requestForm('POST', '/api/v1/artifacts' + (qs.toString() ? '?' + qs : ''), fd);
        btn.disabled = false;
        if (!res.ok) { errEl.innerHTML = errorBox(res, 'Upload failed'); return; }
        close();
        toast(`Artifact uploaded${res.data && res.data.size_bytes !== undefined ? ` (${res.data.size_bytes} bytes)` : ''}`);
        const pageRoot = $('#view');
        if (pageRoot && state.view === 'artifacts') loadArtifacts(pageRoot, true);
      });
    }
  });
}

/* ================================================================== */
/* Audit                                                               */
/* ================================================================== */
async function renderAuditView(root) {
  root.innerHTML = `<div class="page">
    <div class="page-head"><div><h1>Audit ${helpTip('Management mutation history (read-only).')}</h1></div>
      <div class="head-actions"><button class="btn ghost" id="audRef" type="button">${icon('refresh', 13)} Refresh</button></div></div>
    <div id="audBody"><div class="empty">Loading…</div></div></div>`;
  $('#audRef', root).addEventListener('click', () => loadAudit(root, true));
  await loadAudit(root, false);
}

async function loadAudit(root, silent) {
  const body = $('#audBody', root);
  if (!body) return;
  if (!silent && !body.dataset.loaded) body.innerHTML = '<div class="empty">Loading…</div>';
  const res = await request('GET', '/api/v1/audit?limit=200');
  if (!$('#audBody', root)) return;
  if (!res.ok) { body.innerHTML = modalErrHtml(res, 'Could not load audit trail'); return; }
  const items = (res.data && res.data.items) || [];
  body.dataset.loaded = '1';
  body.innerHTML = ctTableHtml({
    columns: [
      { label: 'Action', key: 'action' },
      { label: 'Actor', key: 'actor' },
      { label: 'Resource', key: 'resource_type' },
      { label: 'ID', value: r => r.resource_id, render: v => v ? `<span class="mono" title="${esc(v)}">${esc(shortId(v, 24))}</span>` : '-' },
      { label: 'At', value: r => r.created_at, render: v => esc(fmtShort(v)) },
    ],
    rows: items,
    empty: 'No audit entries yet.',
  });
  state.refresh = () => loadAudit(root, true);
}

/* ================================================================== */
/* Events                                                              */
/* ================================================================== */
async function renderEventsView(root) {
  root.innerHTML = `<div class="page">
    <div class="page-head"><div><h1>Events ${helpTip('Global run / execution event stream.')}</h1></div>
      <div class="head-actions"><button class="btn ghost" id="evRef" type="button">${icon('refresh', 13)} Refresh</button></div></div>
    <div id="evBody"><div class="empty">Loading…</div></div></div>`;
  $('#evRef', root).addEventListener('click', () => loadEvents(root, true));
  await loadEvents(root, false);
}

async function loadEvents(root, silent) {
  const body = $('#evBody', root);
  if (!body) return;
  if (!silent && !body.dataset.loaded) body.innerHTML = '<div class="empty">Loading…</div>';
  const res = await request('GET', '/api/v1/events?limit=200');
  if (!$('#evBody', root)) return;
  if (!res.ok) { body.innerHTML = modalErrHtml(res, 'Could not load events'); return; }
  const items = (res.data && res.data.items) || [];
  body.dataset.loaded = '1';
  body.innerHTML = ctTableHtml({
    columns: [
      { label: 'Type', key: 'event_type' },
      { label: 'Run', value: r => r.run_id, render: v => v ? `<span class="mono" title="${esc(v)}">${esc(shortId(v, 14))}</span>` : '-' },
      { label: 'Task', key: 'task_id' },
      { label: 'Node', key: 'node_id' },
      { label: 'At', value: r => r.created_at, render: v => esc(fmtShort(v)) },
    ],
    rows: items,
    empty: 'No events yet.',
  });
  state.refresh = () => loadEvents(root, true);
}

/* ================================================================== */
/* Subscriptions                                                       */
/* ================================================================== */
const SUB_EVENT_TYPES = ['RUN_SUCCEEDED', 'RUN_FAILED', 'RUN_CANCELLED', 'RUN_INTERRUPTED'];

async function renderSubscriptionsView(root) {
  root.innerHTML = `<div class="page">
    <div class="page-head"><div><h1>Subscriptions ${helpTip('Outbound webhooks on run outcomes (failure / cancellation etc.).')}</h1></div>
      <div class="head-actions"><button class="btn primary" id="subNew" type="button">${icon('plus', 13)} New Subscription</button></div></div>
    <div id="subBody"><div class="empty">Loading…</div></div></div>`;
  $('#subNew', root).addEventListener('click', () => openSubscriptionModal(null, root));
  await loadSubscriptions(root, false);
}

async function loadSubscriptions(root, silent) {
  const body = $('#subBody', root);
  if (!body) return;
  if (!silent && !body.dataset.loaded) body.innerHTML = '<div class="empty">Loading…</div>';
  const res = await request('GET', '/api/v1/event-subscriptions?page_size=500');
  if (!$('#subBody', root)) return;
  if (!res.ok) { body.innerHTML = modalErrHtml(res, 'Could not load subscriptions'); return; }
  const items = (res.data && res.data.items) || [];
  body.dataset.loaded = '1';
  body.innerHTML = ctTableHtml({
    columns: [
      { label: 'Name', key: 'name' },
      { label: 'URL', value: r => r.url, render: v => `<span class="mono small" title="${esc(v)}">${esc(shortId(v, 40))}</span>` },
      { label: 'Events', value: r => r.event_types, render: v => (v || []).join(', ') || '-' },
      { label: 'Secret', value: r => r.secret_name, render: v => v ? `<span class="mono small">${esc(v)}</span>` : '-' },
      { label: 'Enabled', value: r => r.enabled, render: v => stChip(v ? 'enabled' : 'disabled', v ? 'Yes' : 'No') },
    ],
    rows: items,
    actions: [
      { key: 'dlv', label: 'Deliveries', run: r => openDeliveriesModal(r) },
      { key: 'edit', label: 'Edit', run: r => openSubscriptionModal(r, root) },
      { key: 'delete', label: 'Delete', danger: true, run: async r => {
        const ok = await confirmDialog({ title: 'Delete subscription', message: `Delete subscription "${r.name}"?`, confirmText: 'Delete', danger: true });
        if (!ok) return;
        const d = await request('DELETE', `/api/v1/event-subscriptions/${encodeURIComponent(r.subscription_id)}`);
        if (!d.ok) { openModal({ title: 'Delete failed', body: modalErrHtml(d, 'Delete failed') }); return; }
        toast('Subscription deleted');
        loadSubscriptions(root, true);
      } },
    ],
    empty: 'No subscriptions yet.',
  });
  bindCtActions(body, items, [{ key: 'dlv' }, { key: 'edit' }, { key: 'delete' }]);
  state.refresh = () => loadSubscriptions(root, true);
}

function openDeliveriesModal(sub) {
  openModal({
    title: `Deliveries — ${sub.name || sub.subscription_id}`,
    wide: true,
    body: '<div class="empty">Loading…</div>',
    onMount: async (rootEl) => {
      const d = await request('GET', `/api/v1/event-subscriptions/${encodeURIComponent(sub.subscription_id)}/deliveries?limit=100`);
      const box = rootEl.querySelector('.modal-body');
      if (box) box.innerHTML = d.ok ? jsonBlock(d.data) : modalErrHtml(d, 'Could not load deliveries');
    }
  });
}

function openSubscriptionModal(existing, pageRoot) {
  const isEdit = !!existing;
  const cur = isEdit && Array.isArray(existing.event_types) ? existing.event_types : [];
  openModal({
    title: isEdit ? 'Edit subscription' : 'New subscription',
    body: `
      <div class="field"><label>Name</label><input class="input" id="subName" value="${esc(isEdit ? (existing.name || '') : '')}" placeholder="Ops failure webhook"></div>
      <div class="field"><label>URL (absolute http/https)</label><input class="input mono" id="subUrl" value="${esc(isEdit ? (existing.url || '') : '')}" placeholder="https://example.com/hooks/duracron" spellcheck="false"></div>
      <div class="field"><label>Secret name (optional, signs deliveries)</label><input class="input mono" id="subSecret" value="${esc(isEdit ? (existing.secret_name || '') : '')}" spellcheck="false"></div>
      <div class="field"><label>Event types</label><div class="inline-group" style="gap:10px">
        ${SUB_EVENT_TYPES.map(t => `<label class="st" style="cursor:pointer"><input type="checkbox" data-sub-event="${esc(t)}" ${cur.includes(t) ? 'checked' : ''}> <span class="mono small">${esc(t)}</span></label>`).join('')}
      </div></div>
      <div class="field"><label class="st" style="cursor:pointer"><input type="checkbox" id="subEnabled" ${(!isEdit || existing.enabled) ? 'checked' : ''}> Enabled</label></div>
      <div id="subErr"></div>`,
    footer: `<button class="btn" data-cancel type="button">Cancel</button><button class="btn primary" data-save type="button">${isEdit ? 'Save changes' : 'Create'}</button>`,
    onMount(rootEl, close) {
      rootEl.querySelector('[data-cancel]').addEventListener('click', close);
      rootEl.querySelector('[data-save]').addEventListener('click', async () => {
        const errEl = rootEl.querySelector('#subErr');
        errEl.innerHTML = '';
        const eventTypes = $$('[data-sub-event]', rootEl).filter(c => c.checked).map(c => c.getAttribute('data-sub-event'));
        const payload = {
          name: rootEl.querySelector('#subName').value.trim(),
          url: rootEl.querySelector('#subUrl').value.trim(),
          secret_name: rootEl.querySelector('#subSecret').value.trim() || null,
          event_types: eventTypes,
          enabled: rootEl.querySelector('#subEnabled').checked
        };
        const res = isEdit
          ? await request('PUT', `/api/v1/event-subscriptions/${encodeURIComponent(existing.subscription_id)}`, { body: payload })
          : await request('POST', '/api/v1/event-subscriptions', { body: payload });
        if (!res.ok) { errEl.innerHTML = errorBox(res, 'Save failed'); return; }
        close();
        toast(isEdit ? 'Subscription updated' : 'Subscription created');
        const pr = $('#view');
        if (pr && state.view === 'subscriptions') loadSubscriptions(pr, true);
      });
    }
  });
}

/* ================================================================== */
/* Stats / metrics                                                     */
/* ================================================================== */
async function renderStatsView(root) {
  root.innerHTML = `<div class="page">
    <div class="page-head"><div><h1>Metrics</h1></div>
      <div class="head-actions"><button class="btn ghost" id="statMetrics" type="button">${icon('pulse', 13)} /metrics</button></div></div>
    <div id="statBody"><div class="empty">Loading…</div></div></div>`;
  $('#statMetrics', root).addEventListener('click', async () => {
    openModal({ title: 'Prometheus /metrics', wide: true, body: '<div class="empty">Loading…</div>',
      onMount: async (rootEl) => {
        const m = await request('GET', '/metrics');
        const box = rootEl.querySelector('.modal-body');
        if (box) box.innerHTML = m.ok ? `<pre class="code">${esc(m.data || m.text || '')}</pre>` : modalErrHtml(m, 'Could not load metrics');
      } });
  });
  await loadStats(root, false);
}

async function loadStats(root, silent) {
  const body = $('#statBody', root);
  if (!body) return;
  if (!silent && !body.dataset.loaded) body.innerHTML = '<div class="empty">Loading…</div>';
  const res = await request('GET', '/api/v1/stats');
  if (!$('#statBody', root)) return;
  if (!res.ok) { body.innerHTML = modalErrHtml(res, 'Could not load statistics'); return; }
  const d = res.data || {};
  body.dataset.loaded = '1';
  const cards = [
    { label: 'Runs (total)', value: d.runs ? d.runs.total : '-' },
    { label: 'Tasks', value: d.tasks ? d.tasks.total : '-' },
    { label: 'Methods available', value: d.methods ? d.methods.available : '-' },
    { label: 'Artifact bytes', value: d.artifacts ? d.artifacts.bytes : '-' },
  ];
  body.innerHTML = `<div class="stat-grid">${cards.map(c =>
    `<div class="stat-card"><div class="stat-label">${esc(c.label)}</div><div class="stat-value">${esc(c.value)}</div></div>`).join('')}</div>
    <div class="panel"><div class="section-head"><div class="sub-title">Full statistics</div></div>${jsonBlock(d)}</div>`;
  state.refresh = () => loadStats(root, true);
}

/* ================================================================== */
/* Bundles                                                             */
/* ================================================================== */
async function renderBundlesView(root) {
  root.innerHTML = `<div class="page">
    <div class="page-head"><div><h1>Bundles ${helpTip('Resources declared by plugin manifests: preview the plan, then apply the import. Never executes plugin code; imported tasks start as drafts and routes/schedules start disabled.')}</h1></div>
      <div class="head-actions"><button class="btn ghost" id="bunRef" type="button">${icon('refresh', 13)} Refresh</button></div></div>
    <div id="bunBody"><div class="empty">Loading…</div></div></div>`;
  $('#bunRef', root).addEventListener('click', () => loadBundles(root, true));
  await loadBundles(root, false);
}

async function loadBundles(root, silent) {
  const body = $('#bunBody', root);
  if (!body) return;
  if (!silent && !body.dataset.loaded) body.innerHTML = '<div class="empty">Loading…</div>';
  const res = await request('GET', '/plugins?page_size=500');
  if (!$('#bunBody', root)) return;
  if (!res.ok) { body.innerHTML = modalErrHtml(res, 'Could not load plugins'); return; }
  const items = (res.data && res.data.items) || [];
  body.dataset.loaded = '1';
  body.innerHTML = ctTableHtml({
    columns: [
      { label: 'Plugin', key: 'plugin_id' },
      { label: 'Version', key: 'version' },
      { label: 'Status', value: r => r.status, render: v => stChip(v) },
    ],
    rows: items,
    actions: [{ key: 'res', label: 'Resources / Apply', run: r => openBundleModal(r, root) }],
    empty: 'No plugins installed.',
  });
  bindCtActions(body, items, [{ key: 'res' }]);
  state.refresh = () => loadBundles(root, true);
}

function bundlePreviewHtml(data) {
  if (!data) return '';
  const s = data.summary || {};
  const items = data.items || [];
  const summary = (data.target ? `<div class="field-hint mono">Target ${esc(data.target)} · plan expires ${esc(new Date(data.expires_at * 1000).toISOString())}</div>` : '')
    + `<div class="inline-group" style="gap:6px">${['create', 'update', 'unchanged', 'conflict', 'orphan'].map(k => `<span class="chip">${esc(k)}: ${esc(String(s[k] !== undefined ? s[k] : 0))}</span>`).join('')}</div>`;
  if (!items.length) return `${summary}<div class="empty"><b>No declared resources; nothing to import.</b></div>`;
  const rows = items.map(it => `<tr>
      <td><span class="chip">${esc(it.kind)}</span></td>
      <td><span class="mono">${esc(it.key)}</span>${it.version ? `<div class="muted small">v${esc(it.version)}</div>` : ''}</td>
      <td>${stChip(it.action === 'conflict' ? 'failed' : (it.action === 'create' || it.action === 'update' ? 'available' : 'disabled'), it.action)}${it.reason ? `<div class="muted small">${esc(it.reason)}</div>` : ''}</td>
      <td class="small">${esc([it.resource_type, it.resource_id, it.counts ? JSON.stringify(it.counts) : '', (it.indexes || []).map(x => x.name).join(', ')].filter(Boolean).join(' | ') || '-')}</td>
    </tr>`).join('');
  return `${summary}<div class="tbl-wrap"><table class="tbl"><thead><tr><th>Kind</th><th>Key</th><th>Action</th><th>Resource</th></tr></thead><tbody>${rows}</tbody></table></div>`;
}

function openBundleModal(pluginRow, pageRoot) {
  const pluginId = pluginRow.plugin_id;
  const version = pluginRow.version;
  let lastPreview = null;
  openModal({
    title: `Bundle — ${pluginId}@${version}`,
    wide: true,
    body: `
      <div class="inline-group" style="gap:10px;align-items:center">
        <div id="resSelection" class="inline-group" style="gap:10px"></div>
        <label class="st" style="cursor:pointer"><input type="checkbox" id="bundlePrune"> prune orphans</label>
        <span class="spacer"></span>
        <button class="btn" id="bundlePreviewBtn" type="button">${icon('refresh', 13)} Preview</button>
        <button class="btn primary" id="bundleApplyBtn" type="button" disabled>Apply import</button>
      </div>
      <div class="field-hint">Apply requires zero conflicts. Preview never writes anything.</div>
      <div id="bundleMsg"></div>
      <div id="bundleDeclared" style="margin-top:12px"><div class="empty">Loading declared resources…</div></div>
      <div id="bundlePreview" style="margin-top:12px"></div>`,
    onMount(rootEl, close) {
      const msgEl = rootEl.querySelector('#bundleMsg');
      const declaredEl = rootEl.querySelector('#bundleDeclared');
      const previewEl = rootEl.querySelector('#bundlePreview');
      const selections = rootEl.querySelector('#resSelection');
      const pruneCb = rootEl.querySelector('#bundlePrune');
      const previewBtn = rootEl.querySelector('#bundlePreviewBtn');
      const applyBtn = rootEl.querySelector('#bundleApplyBtn');
      let ticket = 0;
      const options = () => ({ prune: pruneCb.checked, ...(selections.children.length ? { include: Object.fromEntries($$('input', selections).map(c => [c.value, c.checked])) } : {}) });
      const invalidate = () => { ticket++; lastPreview = null; applyBtn.disabled = true; };
      selections.onchange = invalidate;

      async function loadDeclared() {
        const d = await request('GET', `/api/v1/plugins/${encodeURIComponent(pluginId)}/versions/${encodeURIComponent(version)}/resources`);
        if (!d.ok) { declaredEl.innerHTML = errorBox(d, 'Failed to load declared resources'); return; }
        const data = d.data || {};
        const declared = data.declared || {};
        if (['schemas', 'seeds', 'samples', 'migrations'].some(k => declared[k])) {
          selections.innerHTML = ['schemas', 'seeds', 'samples', 'tasks', 'routes', 'schedules'].map(k =>
            `<label class="st" style="cursor:pointer"><input type="checkbox" value="${k}" ${k === 'samples' ? '' : 'checked'}> ${k}</label>`).join('');
        }
        const counts = data.counts || {};
        declaredEl.innerHTML = `<div class="sub-title">Declared resources (tasks ${counts.tasks || 0} · routes ${counts.routes || 0} · schedules ${counts.schedules || 0} · total ${counts.total || 0})</div>${jsonBlock(declared)}`;
      }

      async function doPreview() {
        const seq = ++ticket;
        lastPreview = null; applyBtn.disabled = true;
        msgEl.innerHTML = '';
        previewBtn.disabled = true;
        const res = await request('POST', `/api/v1/plugins/${encodeURIComponent(pluginId)}/versions/${encodeURIComponent(version)}/resources/preview`, { body: options() });
        previewBtn.disabled = false;
        if (seq !== ticket) return;
        if (!res.ok) { previewEl.innerHTML = ''; msgEl.innerHTML = errorBox(res, 'Preview failed'); return; }
        lastPreview = res.data || {};
        previewEl.innerHTML = bundlePreviewHtml(lastPreview);
        const conflicts = Number((lastPreview.summary || {}).conflict || 0);
        applyBtn.disabled = conflicts > 0;
        if (conflicts > 0) msgEl.innerHTML = errorBox({ error: { code: 'CONFLICTS', message: 'Resolve the conflict items before applying. Nothing is written while conflicts remain.' } }, 'Conflicts detected');
      }

      previewBtn.addEventListener('click', doPreview);
      pruneCb.addEventListener('change', doPreview);
      applyBtn.addEventListener('click', async () => {
        if (!lastPreview) return;
        const reviewed = lastPreview;
        const s = lastPreview.summary || {};
        const ok = await confirmDialog({ title: 'Apply bundle import', message: `Apply ${pluginId}@${version}? create ${s.create || 0} · update ${s.update || 0} · unchanged ${s.unchanged || 0} · conflict ${s.conflict || 0} · orphan ${s.orphan || 0}${pruneCb.checked ? ' · prune on' : ''}`, confirmText: 'Apply' });
        if (!ok || reviewed !== lastPreview) return;
        msgEl.innerHTML = '';
        applyBtn.disabled = true;
        applyBtn.textContent = 'Applying…';
        const res = await request('POST', `/api/v1/plugins/${encodeURIComponent(pluginId)}/versions/${encodeURIComponent(version)}/resources/apply`, { body: { ...options(), plan_id: reviewed.plan_id } });
        applyBtn.textContent = 'Apply import';
        if (!res.ok) {
          applyBtn.disabled = !lastPreview || Number((lastPreview.summary || {}).conflict || 0) > 0;
          msgEl.innerHTML = errorBox(res, 'Apply failed');
          return;
        }
        const result = res.data || {};
        lastPreview = result;
        previewEl.innerHTML = bundlePreviewHtml(result);
        const rs = result.summary || {};
        applyBtn.disabled = true;
        toast(`Bundle applied: +${rs.create || 0} create, ${rs.update || 0} update, ${rs.conflict || 0} conflict`);
        const pr = $('#view');
        if (pr && state.view === 'bundles') loadBundles(pr, true);
      });

      loadDeclared().then(() => doPreview());
    }
  });
}

/* ================================================================== */
/* Tests (test runner)                                                 */
/* ================================================================== */
async function renderTestsView(root) {
  root.innerHTML = `<div class="page">
    <div class="page-head"><div><h1>Tests ${helpTip('Discover tests registered by plugins and run them individually.')}</h1></div>
      <div class="head-actions"><button class="btn ghost" id="tstRef" type="button">${icon('refresh', 13)} Refresh</button></div></div>
    <div id="tstBody"><div class="empty">Discovering tests…</div></div></div>`;
  $('#tstRef', root).addEventListener('click', () => loadTests(root, true));
  await loadTests(root, false);
}

async function loadTests(root, silent) {
  const body = $('#tstBody', root);
  if (!body) return;
  if (!silent && !body.dataset.loaded) body.innerHTML = '<div class="empty">Discovering tests…</div>';
  const res = await request('GET', '/api/v1/testing/tests');
  if (!$('#tstBody', root)) return;
  if (!res.ok) { body.innerHTML = modalErrHtml(res, 'Could not discover tests'); return; }
  const items = (res.data && res.data.items) || [];
  body.dataset.loaded = '1';
  body.innerHTML = ctTableHtml({
    columns: [
      { label: 'Test', value: r => r.test_id, render: v => `<span class="mono">${esc(v)}</span>` },
      { label: 'Name', key: 'test_name' },
      { label: 'Last', value: r => r.last_status, render: v => v ? stChip(v) : '<span class="muted">never</span>' },
    ],
    rows: items,
    actions: [
      { key: 'run', label: 'Run', run: async (r, btn) => {
        btn.disabled = true; btn.textContent = 'Running…';
        const d = await request('POST', '/api/v1/testing/run', { body: { test_id: r.test_id }, timeout: 320000 });
        btn.disabled = false; btn.textContent = 'Run';
        if (!d.ok) { openModal({ title: 'Test failed', body: modalErrHtml(d, 'Test run failed') }); return; }
        toast(`Test ${d.data.status}: ${r.test_name}`);
        loadTests(root, true);
      } },
      { key: 'hist', label: 'History', run: r => openTestHistoryModal(r) },
    ],
    empty: 'No tests discovered on this instance.',
  });
  bindCtActions(body, items, [{ key: 'run' }, { key: 'hist' }]);
  state.refresh = () => loadTests(root, true);
}

function openTestHistoryModal(test) {
  openModal({
    title: `History — ${test.test_id}`,
    wide: true,
    body: '<div class="empty">Loading…</div>',
    onMount: async (rootEl) => {
      const d = await request('GET', `/api/v1/testing/runs?test_id=${encodeURIComponent(test.test_id)}&limit=20`);
      const box = rootEl.querySelector('.modal-body');
      if (!box) return;
      if (!d.ok) { box.innerHTML = modalErrHtml(d, 'Could not load history'); return; }
      const items = d.data.items || [];
      box.innerHTML = items.length ? items.map(h => `
        <div class="vrow" style="align-items:flex-start">
          <div style="min-width:0">${stChip(h.status)} <span class="mono small">${esc(h.run_id || '')}</span>
            <div class="muted small">${esc(fmtShort(h.started_at))} · ${esc(fmtDur(h.duration_ms))}</div>
            ${h.output ? `<pre class="code" style="margin-top:6px">${esc(h.output)}</pre>` : ''}</div>
        </div>`).join('') : '<div class="empty"><b>No runs yet</b></div>';
    }
  });
}
