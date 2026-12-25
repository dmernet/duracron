/* DuraCron Debug Console - V1 feature views (secrets, artifacts, audit, events, subscriptions, stats, bundles, tests) */
'use strict';

/* All V1 views are polled by the global auto-refresh loop. They must therefore:
   - never flash a "Loading..." placeholder on silent (polling) refreshes;
   - render through patchHtml() so unchanged data does not rebuild the DOM;
   - ignore responses that arrive after the user navigated to another view. */

/* ------------------------------------------------------------------ */
/* Generic table view helpers                                          */
/* ------------------------------------------------------------------ */
function v1TableView(root, { title, subtitle, columns, rows, actions = [], emptyText, onRefresh, viewKey, toolbar = '', onMount = null }) {
  const head = `<div class="view-head"><div><h2>${esc(title)}</h2>${subtitle ? `<div class="muted small">${esc(subtitle)}</div>` : ''}</div>
      <div class="row gap-6 wrap">${toolbar}${onRefresh ? `<button class="btn ghost" data-refresh type="button">${icon('refresh', 15)} Refresh</button>` : ''}</div></div>`;
  if (!rows || !rows.length) {
    const changed = patchHtml(root, `${head}<div class="table-empty">${esc(emptyText || 'No data yet')}</div>`);
    if (!changed) return;
    if (onRefresh) root.querySelector('[data-refresh]').addEventListener('click', onRefresh);
    if (onMount) onMount(root);
    return;
  }
  const thead = columns.map(c => `<th>${esc(c.label)}</th>`).join('');
  const tbody = rows.map((r, i) => {
    const cells = columns.map(c => {
      const v = typeof c.value === 'function' ? c.value(r, i) : r[c.key];
      if (c.render) return `<td>${c.render(v, r, i)}</td>`;
      if (v === null || v === undefined) return '<td class="muted">-</td>';
      return `<td>${esc(v)}</td>`;
    }).join('');
    const acts = (actions || []).map(a => {
      if (a.hidden && a.hidden(r)) return '';
      const label = typeof a.label === 'function' ? a.label(r) : a.label;
      return `<button class="btn sm ghost" data-act="${esc(a.key)}" data-idx="${i}" type="button">${esc(label)}</button>`;
    }).join('');
    return `<tr>${cells}${acts ? `<td class="actions">${acts}</td>` : ''}</tr>`;
  }).join('');
  const html = `${head}<div class="table-wrap"><table class="table"><thead><tr>${thead}${actions.length ? '<th></th>' : ''}</tr></thead><tbody>${tbody}</tbody></table></div>`;
  if (!patchHtml(root, html)) return;
  if (onRefresh) root.querySelector('[data-refresh]').addEventListener('click', onRefresh);
  (actions || []).forEach(a => {
    root.querySelectorAll(`[data-act="${a.key}"]`).forEach(btn => {
      btn.addEventListener('click', () => a.run(rows[Number(btn.getAttribute('data-idx'))], btn));
    });
  });
  if (onMount) onMount(root);
  void viewKey;
}

/* ------------------------------------------------------------------ */
/* Secrets                                                             */
/* ------------------------------------------------------------------ */
function openSecretModal(existing) {
  const isEdit = !!existing;
  showModal({
    title: isEdit ? 'Update Secret' : 'New Secret',
    subtitle: isEdit ? `${existing.name} (revision ${existing.revision})` : 'Secret values are write-only and never returned by the API',
    size: 'md',
    body: `
      <div class="form-grid">
        <div class="field full">
          <label>Name</label>
          ${isEdit
            ? `<input class="input mono" value="${esc(existing.name)}" readonly aria-readonly="true">`
            : '<input class="input mono" id="secretName" placeholder="e.g. api_token (letters, digits, . _ -)" autocomplete="off" spellcheck="false">'}
        </div>
        <div class="field full">
          <label>Value (write-only, never displayed again)</label>
          <input class="input mono" id="secretValue" type="password" autocomplete="new-password" placeholder="${isEdit ? 'Enter a new value to replace the current value' : 'Secret value'}">
        </div>
        <div class="field full">
          <label>Description (optional)</label>
          <input class="input" id="secretDesc" value="${esc(isEdit ? (existing.description || '') : '')}" placeholder="What this secret is used for">
        </div>
      </div>
      <div class="hint-box mt-12">Values are encrypted at rest. The API only returns metadata (name, description, revision, timestamps).</div>
      <div id="secretModalMsg" class="editor-msg"></div>
      <div class="modal-actions">
        <button class="btn ghost" data-cancel type="button">Cancel</button>
        <button class="btn primary" id="secretSaveBtn" type="button">${isEdit ? 'Update Secret' : 'Create Secret'}</button>
      </div>`,
    onMount(body, close) {
      $('[data-cancel]', body).addEventListener('click', close);
      const saveBtn = $('#secretSaveBtn', body);
      saveBtn.addEventListener('click', async () => {
        const msgEl = $('#secretModalMsg', body);
        msgEl.innerHTML = '';
        const value = $('#secretValue', body).value;
        if (!value) {
          msgEl.innerHTML = '<div class="validation-box error"><div class="v-title">Value is required</div><div>The secret value must not be empty.</div></div>';
          return;
        }
        let res;
        if (isEdit) {
          const payload = { value };
          const desc = $('#secretDesc', body).value.trim();
          payload.description = desc || null;
          res = await api('PUT', `/api/v1/secrets/${encodeURIComponent(existing.name)}`, { body: payload });
        } else {
          const name = $('#secretName', body).value.trim();
          const desc = $('#secretDesc', body).value.trim();
          const payload = { name, value };
          if (desc) payload.description = desc;
          res = await api('POST', '/api/v1/secrets', { body: payload });
        }
        if (res.ok) {
          toast(isEdit ? 'Secret updated' : 'Secret created', 'success');
          close();
          viewSecrets($('#view'), true);
        } else {
          msgEl.innerHTML = errorBoxHtml(errorOf(res), 'Save failed');
        }
      });
    }
  });
}

async function viewSecrets(root, silent = false) {
  if (state.view !== 'secrets') return;
  if (!silent) patchHtml(root, '<div class="loading">Loading secrets…</div>');
  const res = await api('GET', '/api/v1/secrets?page_size=500', { log: !silent });
  if (state.view !== 'secrets') return;
  if (res.error) { if (!silent) showErrorModal(res); return; }
  const items = (res.data && res.data.items) || [];
  v1TableView(root, {
    viewKey: 'secrets',
    title: 'Secrets', subtitle: 'Write-only encrypted values (never returned by the API)',
    toolbar: `<button class="btn primary sm" id="newSecretBtn" type="button">${icon('plus', 13)} New Secret</button>`,
    columns: [
      { key: 'name', label: 'Name', render: v => `<span class="mono">${esc(v)}</span>` },
      { key: 'description', label: 'Description', render: v => v ? esc(v) : '<span class="muted">-</span>' },
      { key: 'revision', label: 'Revision' },
      { key: 'updated_at', label: 'Updated', render: v => fmtDate(v) },
      { key: 'last_used_at', label: 'Last used', render: v => v ? fmtDate(v) : '-' },
    ],
    rows: items,
    actions: [
      { key: 'edit', label: 'Edit', run: async (r) => openSecretModal(r) },
      { key: 'delete', label: 'Delete', run: async (r) => {
        if (!await confirmModal({ title: 'Delete secret', message: `Delete secret "${r.name}"?`, detailHtml: '<div class="hint-box">Deleting a Secret that is still referenced by a Task, Route or Event Subscription is rejected with 409 <code>SECRET_IN_USE</code>.</div>' })) return;
        const d = await api('DELETE', `/api/v1/secrets/${encodeURIComponent(r.name)}`);
        if (d.error) { showErrorModal(d); return; }
        toast(`Deleted secret ${r.name}`, 'success'); viewSecrets(root, true);
      }},
    ],
    onMount: (r) => {
      const btn = $('#newSecretBtn', r);
      if (btn) btn.addEventListener('click', () => openSecretModal(null));
    },
    onRefresh: () => viewSecrets(root, true),
  });
  state.currentRefresh = () => viewSecrets(root, true);
}

/* ------------------------------------------------------------------ */
/* Artifacts                                                           */
/* ------------------------------------------------------------------ */
function openArtifactUploadModal() {
  showModal({
    title: 'Upload Artifact',
    subtitle: 'Store binary content outside SQLite (POST /api/v1/artifacts)',
    size: 'md',
    body: `
      <div class="form-grid">
        <div class="field full">
          <label>File</label>
          <input class="input" id="artifactFile" type="file">
        </div>
        <div class="field">
          <label>Name (name, optional)</label>
          <input class="input mono" id="artifactName" placeholder="Defaults to the uploaded file name" spellcheck="false">
        </div>
        <div class="field">
          <label>TTL seconds (ttl_seconds, optional)</label>
          <input class="input" id="artifactTtl" type="number" min="1" placeholder="DuraCron default">
        </div>
        <div class="field full">
          <label>Run ID (run_id, optional)</label>
          <input class="input mono" id="artifactRunId" placeholder="Attach the artifact to an existing run" spellcheck="false">
        </div>
      </div>
      <div id="artifactModalMsg" class="editor-msg"></div>
      <div class="modal-actions">
        <button class="btn ghost" data-cancel type="button">Cancel</button>
        <button class="btn primary" id="artifactUploadBtn" type="button">${icon('upload', 14)} Upload</button>
      </div>`,
    onMount(body, close) {
      $('[data-cancel]', body).addEventListener('click', close);
      const saveBtn = $('#artifactUploadBtn', body);
      saveBtn.addEventListener('click', async () => {
        const msgEl = $('#artifactModalMsg', body);
        msgEl.innerHTML = '';
        const fileInput = $('#artifactFile', body);
        const file = fileInput.files && fileInput.files[0];
        if (!file) {
          msgEl.innerHTML = '<div class="validation-box error"><div class="v-title">File is required</div></div>';
          return;
        }
        const qs = new URLSearchParams();
        const name = $('#artifactName', body).value.trim();
        const ttl = $('#artifactTtl', body).value.trim();
        const runId = $('#artifactRunId', body).value.trim();
        if (name) qs.set('name', name);
        if (ttl) qs.set('ttl_seconds', ttl);
        if (runId) qs.set('run_id', runId);
        const fd = new FormData();
        fd.append('file', file, file.name);
        saveBtn.disabled = true;
        saveBtn.innerHTML = '<span class="spinner"></span> Uploading...';
        const res = await api('POST', '/api/v1/artifacts' + (qs.toString() ? '?' + qs.toString() : ''), { formData: fd, timeout: 120000 });
        saveBtn.disabled = false;
        saveBtn.innerHTML = `${icon('upload', 14)} Upload`;
        if (res.ok) {
          const a = res.data || {};
          toast(`Artifact uploaded: ${a.artifact_id || ''} (${a.size_bytes !== undefined ? a.size_bytes + ' bytes' : 'ok'})`, 'success');
          close();
          viewArtifacts($('#view'), true);
        } else {
          msgEl.innerHTML = errorBoxHtml(errorOf(res), 'Upload failed');
        }
      });
    }
  });
}

async function downloadArtifactContent(artifact) {
  try {
    const resp=await request('GET',`/api/v1/artifacts/${encodeURIComponent(artifact.artifact_id)}/content`,{binary:true});
    if(!resp.ok){showErrorModal(resp,{title:'Artifact download failed'});return;}
    const blob=resp.blob;
    const objectUrl = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = objectUrl;
    a.download = artifact.name || artifact.artifact_id || 'artifact';
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
  } catch (e) {
    showErrorModal({ code: 'NETWORK_ERROR', message: (e && e.message) || 'Download failed', details: [] }, { title: 'Artifact download failed' });
  }
}

async function viewArtifacts(root, silent = false) {
  if (state.view !== 'artifacts') return;
  if (!silent) patchHtml(root, '<div class="loading">Loading artifacts…</div>');
  const res = await api('GET', '/api/v1/artifacts?page_size=500', { log: !silent });
  if (state.view !== 'artifacts') return;
  if (res.error) { if (!silent) showErrorModal(res); return; }
  const items = (res.data && res.data.items) || [];
  v1TableView(root, {
    viewKey: 'artifacts',
    title: 'Artifacts', subtitle: 'Binary content stored outside SQLite',
    toolbar: `<button class="btn primary sm" id="uploadArtifactBtn" type="button">${icon('upload', 13)} Upload Artifact</button>`,
    columns: [
      { key: 'artifact_id', label: 'Artifact ID', render: v => shortId(v, 18) },
      { key: 'name', label: 'Name' },
      { key: 'content_type', label: 'Content type', render: v => v ? `<span class="mono small">${esc(v)}</span>` : '-' },
      { key: 'size_bytes', label: 'Size' },
      { key: 'expires_at', label: 'Expires', render: v => fmtDate(v) },
    ],
    rows: items,
    actions: [
      { key: 'content', label: 'Download', run: (r) => downloadArtifactContent(r) },
      { key: 'delete', label: 'Delete', run: async (r) => {
        if (!await confirmModal({ title: 'Delete artifact', message: `Delete ${r.artifact_id}?` })) return;
        const d = await api('DELETE', `/api/v1/artifacts/${encodeURIComponent(r.artifact_id)}`);
        if (d.error) { showErrorModal(d); return; }
        viewArtifacts(root, true);
      }},
    ],
    onMount: (r) => {
      const btn = $('#uploadArtifactBtn', r);
      if (btn) btn.addEventListener('click', () => openArtifactUploadModal());
    },
    onRefresh: () => viewArtifacts(root, true),
  });
  state.currentRefresh = () => viewArtifacts(root, true);
}

/* ------------------------------------------------------------------ */
/* Audit                                                               */
/* ------------------------------------------------------------------ */
async function viewAudit(root, silent = false) {
  if (state.view !== 'audit') return;
  if (!silent) patchHtml(root, '<div class="loading">Loading audit trail…</div>');
  const res = await api('GET', '/api/v1/audit?limit=200', { log: !silent });
  if (state.view !== 'audit') return;
  if (res.error) { if (!silent) showErrorModal(res); return; }
  const items = (res.data && res.data.items) || [];
  v1TableView(root, {
    viewKey: 'audit',
    title: 'Audit Trail', subtitle: 'Management mutation history (read-only)',
    columns: [
      { key: 'action', label: 'Action' },
      { key: 'actor', label: 'Actor' },
      { key: 'resource_type', label: 'Resource' },
      { key: 'resource_id', label: 'ID', render: v => v ? shortId(v, 24) : '-' },
      { key: 'created_at', label: 'At', render: v => fmtDate(v) },
    ],
    rows: items,
    onRefresh: () => viewAudit(root, true),
  });
  state.currentRefresh = () => viewAudit(root, true);
}

/* ------------------------------------------------------------------ */
/* Events (global feed)                                                */
/* ------------------------------------------------------------------ */
async function viewEvents(root, silent = false) {
  if (state.view !== 'events') return;
  if (!silent) patchHtml(root, '<div class="loading">Loading events…</div>');
  const res = await api('GET', '/api/v1/events?limit=200', { log: !silent });
  if (state.view !== 'events') return;
  if (res.error) { if (!silent) showErrorModal(res); return; }
  const items = (res.data && res.data.items) || [];
  v1TableView(root, {
    viewKey: 'events',
    title: 'Event Feed', subtitle: 'Global run/execution event stream',
    columns: [
      { key: 'event_type', label: 'Type' },
      { key: 'run_id', label: 'Run', render: v => v ? shortId(v, 14) : '-' },
      { key: 'task_id', label: 'Task' },
      { key: 'node_id', label: 'Node' },
      { key: 'created_at', label: 'At', render: v => fmtDate(v) },
    ],
    rows: items,
    onRefresh: () => viewEvents(root, true),
  });
  state.currentRefresh = () => viewEvents(root, true);
}

/* ------------------------------------------------------------------ */
/* Subscriptions                                                       */
/* ------------------------------------------------------------------ */
const SUB_EVENT_TYPES = ['RUN_SUCCEEDED', 'RUN_FAILED', 'RUN_CANCELLED', 'RUN_INTERRUPTED'];

function openSubscriptionModal(existing) {
  const isEdit = !!existing;
  const curTypes = isEdit && Array.isArray(existing.event_types) ? existing.event_types : [];
  showModal({
    title: isEdit ? 'Edit Event Subscription' : 'New Event Subscription',
    subtitle: isEdit ? existing.subscription_id : 'Failure / outcome webhook delivery',
    size: 'md',
    body: `
      <div class="form-grid">
        <div class="field full">
          <label>Name</label>
          <input class="input" id="subName" placeholder="e.g. Ops failure webhook" value="${esc(isEdit ? (existing.name || '') : '')}">
        </div>
        <div class="field full">
          <label>URL (absolute http/https)</label>
          <input class="input mono" id="subUrl" placeholder="https://example.com/hooks/duracron" value="${esc(isEdit ? (existing.url || '') : '')}" spellcheck="false">
        </div>
        <div class="field full">
          <label>Secret name (secret_name, optional)</label>
          <input class="input mono" id="subSecret" placeholder="Existing Secret used to sign deliveries" value="${esc(isEdit ? (existing.secret_name || '') : '')}" spellcheck="false">
        </div>
        <div class="field full">
          <label>Event types (event_types)</label>
          <div class="row wrap gap-8">
            ${SUB_EVENT_TYPES.map(t => `<label class="check-label"><input type="checkbox" data-sub-event="${esc(t)}" ${curTypes.includes(t) ? 'checked' : ''}> <span class="mono small">${esc(t)}</span></label>`).join('')}
          </div>
        </div>
        <div class="field full">
          <label class="check-label"><input type="checkbox" id="subEnabled" ${(!isEdit || existing.enabled) ? 'checked' : ''}> Enabled</label>
        </div>
      </div>
      <div id="subModalMsg" class="editor-msg"></div>
      <div class="modal-actions">
        <button class="btn ghost" data-cancel type="button">Cancel</button>
        <button class="btn primary" id="subSaveBtn" type="button">${isEdit ? 'Save Changes' : 'Create Subscription'}</button>
      </div>`,
    onMount(body, close) {
      $('[data-cancel]', body).addEventListener('click', close);
      const saveBtn = $('#subSaveBtn', body);
      saveBtn.addEventListener('click', async () => {
        const msgEl = $('#subModalMsg', body);
        msgEl.innerHTML = '';
        const eventTypes = $$('[data-sub-event]', body).filter(c => c.checked).map(c => c.getAttribute('data-sub-event'));
        const payload = {
          name: $('#subName', body).value.trim(),
          url: $('#subUrl', body).value.trim(),
          secret_name: $('#subSecret', body).value.trim() || null,
          event_types: eventTypes,
          enabled: $('#subEnabled', body).checked
        };
        saveBtn.disabled = true;
        saveBtn.innerHTML = '<span class="spinner"></span> Saving...';
        const res = isEdit
          ? await api('PUT', `/api/v1/event-subscriptions/${encodeURIComponent(existing.subscription_id)}`, { body: payload })
          : await api('POST', '/api/v1/event-subscriptions', { body: payload });
        saveBtn.disabled = false;
        saveBtn.textContent = isEdit ? 'Save Changes' : 'Create Subscription';
        if (res.ok) {
          toast(isEdit ? 'Subscription updated' : 'Subscription created', 'success');
          close();
          viewSubscriptions($('#view'), true);
        } else {
          msgEl.innerHTML = errorBoxHtml(errorOf(res), 'Save failed');
        }
      });
    }
  });
}

async function viewSubscriptions(root, silent = false) {
  if (state.view !== 'subscriptions') return;
  if (!silent) patchHtml(root, '<div class="loading">Loading subscriptions…</div>');
  const res = await api('GET', '/api/v1/event-subscriptions?page_size=500', { log: !silent });
  if (state.view !== 'subscriptions') return;
  if (res.error) { if (!silent) showErrorModal(res); return; }
  const items = (res.data && res.data.items) || [];
  v1TableView(root, {
    viewKey: 'subscriptions',
    title: 'Event Subscriptions', subtitle: 'Failure/outcome webhook delivery',
    toolbar: `<button class="btn primary sm" id="newSubBtn" type="button">${icon('plus', 13)} New Subscription</button>`,
    columns: [
      { key: 'name', label: 'Name' },
      { key: 'url', label: 'URL', render: v => shortId(v, 40) },
      { key: 'event_types', label: 'Events', render: v => (v || []).join(', ') },
      { key: 'secret_name', label: 'Secret', render: v => v ? `<span class="mono small">${esc(v)}</span>` : '<span class="muted">-</span>' },
      { key: 'enabled', label: 'Enabled', render: v => badge(v, v ? 'Yes' : 'No') },
    ],
    rows: items,
    actions: [
      { key: 'deliveries', label: 'Deliveries', run: (r) => {
        showModal({ title: `Deliveries — ${r.name}`, size: 'lg', body: '<div class="loading">Loading…</div>',
          onMount: async (body) => {
            const d = await api('GET', `/api/v1/event-subscriptions/${encodeURIComponent(r.subscription_id)}/deliveries?limit=100`);
            body.innerHTML = d.error ? jsonBlock(d.error) : jsonBlock(d.data);
          }});
      }},
      { key: 'edit', label: 'Edit', run: (r) => openSubscriptionModal(r) },
      { key: 'delete', label: 'Delete', run: async (r) => {
        if (!await confirmModal({ title: 'Delete Event Subscription', message: `Delete subscription "${r.name}"?`, confirmText: 'Delete', danger: true })) return;
        const d = await api('DELETE', `/api/v1/event-subscriptions/${encodeURIComponent(r.subscription_id)}`);
        if (d.error) { showErrorModal(d); return; }
        toast('Subscription deleted', 'success');
        viewSubscriptions(root, true);
      }},
    ],
    onMount: (r) => {
      const btn = $('#newSubBtn', r);
      if (btn) btn.addEventListener('click', () => openSubscriptionModal(null));
    },
    onRefresh: () => viewSubscriptions(root, true),
  });
  state.currentRefresh = () => viewSubscriptions(root, true);
}

/* ------------------------------------------------------------------ */
/* Stats / metrics                                                     */
/* ------------------------------------------------------------------ */
async function viewStats(root, silent = false) {
  if (state.view !== 'stats') return;
  if (!silent) patchHtml(root, '<div class="loading">Loading statistics…</div>');
  const res = await api('GET', '/api/v1/stats', { log: !silent });
  if (state.view !== 'stats') return;
  if (res.error) { if (!silent) showErrorModal(res); return; }
  const d = res.data || {};
  const cards = [
    { label: 'Runs (total)', value: d.runs ? d.runs.total : '-' },
    { label: 'Tasks', value: d.tasks ? d.tasks.total : '-' },
    { label: 'Methods available', value: d.methods ? d.methods.available : '-' },
    { label: 'Artifact bytes', value: d.artifacts ? d.artifacts.bytes : '-' },
  ];
  const html = `<div class="view-head"><div><h2>Statistics</h2><div class="muted small">Runtime counters and metrics</div></div>
    <button class="btn ghost" id="statMetrics" type="button">${icon('refresh', 15)} View /metrics</button></div>
    <div class="card-grid">${cards.map(c => `
      <div class="stat-card"><div class="stat-label">${esc(c.label)}</div><div class="stat-value">${esc(c.value)}</div></div>`).join('')}</div>
    <div class="mt-12"><div class="section-title">Full statistics</div>${jsonBlock(d)}</div>`;
  if (patchHtml(root, html)) {
    root.querySelector('#statMetrics').addEventListener('click', async () => {
      const m = await api('GET', '/metrics');
      showModal({ title: 'Prometheus /metrics', size: 'lg', body: m.error ? jsonBlock(m.error) : `<pre class="json">${esc(m.text)}</pre>` });
    });
  }
  state.currentRefresh = () => viewStats(root, true);
}

/* ------------------------------------------------------------------ */
/* Bundles                                                             */
/* ------------------------------------------------------------------ */
function bundlePreviewHtml(data) {
  if (!data) return '';
  const s = data.summary || {};
  const items = data.items || [];
  const summary = `${data.target?`<div class="hint-box mono">Target ${esc(data.target)}<br>Plan expires ${esc(new Date(data.expires_at*1000).toISOString())}</div>`:''}<div class="row wrap gap-6">
    ${['create', 'update', 'unchanged', 'conflict', 'orphan'].map(k => `<span class="chip mono">${esc(k)}: ${esc(String(s[k] !== undefined ? s[k] : 0))}</span>`).join('')}
  </div>`;
  if (!items.length) return `${summary}<div class="table-empty mt-8">Declared resources: none; no owned resources found.</div>`;
  const rows = items.map(it => {
    const actionCls = it.action === 'conflict' ? 'error' : (it.action === 'create' || it.action === 'update' ? 'ok' : '');
    const resource = [it.from_revision===undefined?'':('Revision '+it.from_revision+' to '+it.to_revision),it.counts?JSON.stringify(it.counts):'',it.indexes?.map(i=>i.name).join(', '),it.resource_type, it.resource_id].filter(Boolean).map(esc).join(' | ') + (it.current_revision !== null && it.current_revision !== undefined ? ` (rev ${esc(String(it.current_revision))})` : '');
    const details = it.details ? `<div class="small">${it.details.map(d => esc(JSON.stringify(d))).join('<br>')}</div>` : '';
    return `<tr>
      <td><span class="chip">${esc(it.kind)}</span></td>
      <td><span class="mono">${esc(it.key)}</span>${it.version ? `<div class="small muted">v${esc(it.version)}</div>` : ''}</td>
      <td><span class="chip">${esc(it.action)}</span>${it.reason ? `<div class="small muted">${esc(it.reason)}</div>` : ''}</td>
      <td class="small">${resource || '<span class="faint">-</span>'}${it.resource_path ? `<div class="mono faint">${esc(it.resource_path)}</div>` : ''}${details}</td>
    </tr>`;
  }).join('');
  return `${summary}<div class="table-wrap mt-8"><table class="table">
    <thead><tr><th>Kind</th><th>Key</th><th>Action / Reason</th><th>Resource / Details</th></tr></thead>
    <tbody>${rows}</tbody></table></div>`;
}

function openBundleModal(pluginRow) {
  const pluginId = pluginRow.plugin_id;
  const version = pluginRow.version;
  let lastPreview = null;
  showModal({
    title: `Capability Bundle — ${pluginId}@${version}`,
    subtitle: 'Plugin resources: declared manifest entries, preview, and apply import',
    size: 'lg',
    body: `
      <div class="row wrap gap-8" style="align-items:center">
        <div id="resourceSelection" class="row wrap gap-6"></div>
        <label class="check-label"><input type="checkbox" id="bundlePrune"> prune (remove unmodified owned orphans; protected orphans are skipped)</label>
        <span class="spacer"></span>
        <button class="btn" id="bundlePreviewBtn" type="button">${icon('refresh', 14)} Preview</button>
        <button class="btn primary" id="bundleApplyBtn" type="button" disabled>Apply Import</button>
      </div>
      <div class="hint-box mt-8">Preview and apply never execute plugin code, never publish Tasks, and never enable Routes or Schedules. Imported Tasks start as <code>draft</code>; Routes and Schedules start disabled. Apply requires zero conflicts.</div>
      <div id="bundleMsg" class="editor-msg"></div>
      <div id="bundleDeclared" class="mt-12"><div class="loading">Loading declared resources…</div></div>
      <div id="bundlePreview" class="mt-12"></div>`,
    onMount(body, close) {
      const msgEl = $('#bundleMsg', body);
      const declaredEl = $('#bundleDeclared', body);
      const previewEl = $('#bundlePreview', body);
      const selections=$('#resourceSelection',body);
      let ticket=0;
      const options=()=>({prune:pruneCb.checked,...(selections.children.length?{include:Object.fromEntries($$('input',selections).map(c=>[c.value,c.checked]))}:{})});
      const invalidate=()=>{ticket++;lastPreview=null;applyBtn.disabled=true;previewEl.textContent='Selection changed. Preview again.';};
      selections.onchange=invalidate;
      const pruneCb = $('#bundlePrune', body);
      const previewBtn = $('#bundlePreviewBtn', body);
      const applyBtn = $('#bundleApplyBtn', body);

      async function loadDeclared() {
        const d = await api('GET', `/api/v1/plugins/${encodeURIComponent(pluginId)}/versions/${encodeURIComponent(version)}/resources`);
        if (d.error) {
          declaredEl.innerHTML = errorBoxHtml(errorOf(d), 'Failed to load declared resources');
          return;
        }
        const data = d.data || {};
        const declared = data.declared || {};
        if(['schemas','seeds','samples','migrations'].some(k=>declared[k])){
          selections.innerHTML=['schemas','seeds','samples','tasks','routes','schedules'].map(k=>`<label class="check-label"><input type="checkbox" value="${k}" ${k==='samples'?'':'checked'}> ${k}</label>`).join('');
        }
        const counts = data.counts || {};
        declaredEl.innerHTML = `<div class="section-title">Declared resources (tasks: ${esc(String(counts.tasks || 0))}, routes: ${esc(String(counts.routes || 0))}, schedules: ${esc(String(counts.schedules || 0))}, total: ${esc(String(counts.total || 0))})</div>
          ${jsonBlock(declared)}`;
      }

      async function doPreview() {
        const seq=++ticket;
        lastPreview=null;applyBtn.disabled=true;
        msgEl.innerHTML = '';
        previewBtn.disabled = true;
        previewBtn.innerHTML = '<span class="spinner"></span> Previewing...';
        const res = await api('POST', `/api/v1/plugins/${encodeURIComponent(pluginId)}/versions/${encodeURIComponent(version)}/resources/preview`, { body: options() });
        previewBtn.disabled = false;
        previewBtn.innerHTML = `${icon('refresh', 14)} Preview`;
        if (!res.ok) {
          lastPreview = null;
          applyBtn.disabled = true;
          previewEl.innerHTML = '';
          msgEl.innerHTML = errorBoxHtml(errorOf(res), 'Preview failed');
          return;
        }
        if(seq!==ticket)return;
        lastPreview = res.data || {};
        previewEl.innerHTML = bundlePreviewHtml(lastPreview);
        const conflicts = Number((lastPreview.summary || {}).conflict || 0);
        applyBtn.disabled = conflicts > 0;
        if (conflicts > 0) msgEl.innerHTML = '<div class="validation-box error"><div class="v-title">Conflicts detected</div><div>Resolve the conflict items below before applying. Nothing will be written while conflicts remain.</div></div>';
      }

      previewBtn.addEventListener('click', doPreview);
      pruneCb.addEventListener('change', doPreview);
      applyBtn.addEventListener('click', async () => {
        if (!lastPreview) return;
        const reviewed=lastPreview;
        const s = lastPreview.summary || {};
        const ok = await confirmModal({
          title: 'Apply Bundle Import',
          message: `Apply ${pluginId}@${version} ?`,
          confirmText: 'Apply',
          danger: false,
          detailHtml: `<div class="hint-box">create: ${esc(String(s.create || 0))} | update: ${esc(String(s.update || 0))} | unchanged: ${esc(String(s.unchanged || 0))} | conflict: ${esc(String(s.conflict || 0))} | orphan: ${esc(String(s.orphan || 0))}${pruneCb.checked ? ' | prune enabled' : ''}</div>`
        });
        if (!ok||reviewed!==lastPreview) return;
        msgEl.innerHTML = '';
        applyBtn.disabled = true;
        applyBtn.innerHTML = '<span class="spinner"></span> Applying...';
        const res = await api('POST', `/api/v1/plugins/${encodeURIComponent(pluginId)}/versions/${encodeURIComponent(version)}/resources/apply`, { body: {...options(),plan_id:reviewed.plan_id} });
        applyBtn.innerHTML = 'Apply Import';
        if (!res.ok) {
          applyBtn.disabled = !lastPreview || Number((lastPreview.summary || {}).conflict || 0) > 0;
          msgEl.innerHTML = errorBoxHtml(errorOf(res), 'Apply failed');
          if (res.error && res.error.code === 'BUNDLE_IMPORT_CONFLICT') showErrorModal(res, { title: 'Bundle import conflict' });
          return;
        }
        const result = res.data || {};
        lastPreview = result;
        previewEl.innerHTML = bundlePreviewHtml(result);
        const rs = result.summary || {};
        toast(`Bundle applied: create ${rs.create || 0}, update ${rs.update || 0}, unchanged ${rs.unchanged || 0}, conflict ${rs.conflict || 0}, orphan ${rs.orphan || 0}`, 'success');
        applyBtn.disabled = true;
        viewBundles($('#view'), true);
      });

      loadDeclared().then(() => doPreview());
    }
  });
}

async function viewBundles(root, silent = false) {
  if (state.view !== 'bundles') return;
  if (!silent) patchHtml(root, '<div class="loading">Loading plugins…</div>');
  const res = await api('GET', '/plugins?page_size=500', { log: !silent });
  if (state.view !== 'bundles') return;
  if (res.error) { if (!silent) showErrorModal(res); return; }
  const items = (res.data && res.data.items) || [];
  v1TableView(root, {
    viewKey: 'bundles',
    title: 'Capability Bundles', subtitle: 'Plugin resources (declared / preview / apply). Bundles are optional resources declared in a plugin manifest.',
    columns: [
      { key: 'plugin_id', label: 'Plugin' },
      { key: 'version', label: 'Version' },
      { key: 'status', label: 'Status', render: v => badge(v) },
    ],
    rows: items,
    actions: [
      { key: 'resources', label: 'Resources / Apply', run: (r) => openBundleModal(r) },
    ],
    onRefresh: () => viewBundles(root, true),
  });
  state.currentRefresh = () => viewBundles(root, true);
}

/* ------------------------------------------------------------------ */
/* Tests (test runner)                                                 */
/* ------------------------------------------------------------------ */
function renderTestsTable(root, items) {
  v1TableView(root, {
    viewKey: 'tests',
    title: 'Automated Tests', subtitle: `${items.length} tests discovered — run individually and view history`,
    columns: [
      { key: 'test_id', label: 'Test', render: v => `<span class="mono">${esc(v)}</span>` },
      { key: 'test_name', label: 'Name' },
      { key: 'last_status', label: 'Last', render: v => v ? badge(v) : '<span class="muted">never</span>' },
    ],
    rows: items,
    actions: [
      { key: 'run', label: 'Run', run: async (r, btn) => {
        btn.disabled = true; btn.textContent = 'Running…';
        const d = await api('POST', '/api/v1/testing/run', { body: { test_id: r.test_id }, timeout: 320000 });
        btn.disabled = false; btn.textContent = 'Run';
        if (d.error) { showErrorModal(d); return; }
        toast(`Test ${d.data.status}: ${r.test_name}`, d.data.status === 'passed' ? 'success' : 'error');
        viewTests(root, true);
      }},
      { key: 'history', label: 'History', run: async (r) => {
        showModal({ title: `History — ${r.test_id}`, size: 'lg', body: '<div class="loading">Loading…</div>',
          onMount: async (body) => {
            const d = await api('GET', `/api/v1/testing/runs?test_id=${encodeURIComponent(r.test_id)}&limit=20`);
            if (d.error) { body.innerHTML = jsonBlock(d.error); return; }
            body.innerHTML = (d.data.items || []).map(h => `
              <div class="history-row">
                <div>${badge(h.status)} <span class="mono small">${esc(h.run_id)}</span></div>
                <div class="muted small">${esc(fmtDate(h.started_at))} · ${esc(fmtDuration(h.duration_ms))}</div>
                ${h.output ? `<pre class="json short">${esc(h.output)}</pre>` : ''}
              </div>`).join('') || '<div class="table-empty">No runs yet</div>';
          }});
      }},
    ],
    onRefresh: () => viewTests(root, true),
  });
}

async function viewTests(root, refresh = false) {
  if (state.view !== 'tests') return;
  if (!refresh && Array.isArray(state.testsCache)) {
    renderTestsTable(root, state.testsCache, state.testsError || null);
    return;
  }
  if (!Array.isArray(state.testsCache)) patchHtml(root, '<div class="loading">Discovering tests…</div>');
  const res = await api('GET', '/api/v1/testing/tests', { log: true });
  if (state.view !== 'tests') return;
  if (res.error) { showErrorModal(res); return; }
  const items = (res.data && res.data.items) || [];
  state.testsCache = items;
  state.testsError = (res.data && res.data.error) || null;
  renderTestsTable(root, items, state.testsError);
}

