/* Methods, Plugins, Routes, Schedules modules */
'use strict';

function parseMaybeJson(v) {
  if (typeof v === 'string') {
    const s = v.trim();
    if (!s) return v;
    try { return JSON.parse(s); } catch (e) { return v; }
  }
  return v;
}

function methodTime(v) {
  if (v === null || v === undefined || v === '') return '-';
  if (typeof v === 'number') {
    const d = new Date(v > 1e12 ? v : v * 1000);
    return isNaN(d.getTime()) ? String(v) : d.toISOString();
  }
  if (typeof v === 'string' && /^\d+(\.\d+)?$/.test(v)) {
    const n = Number(v);
    const d = new Date(n > 1e12 ? n : n * 1000);
    return isNaN(d.getTime()) ? v : d.toISOString();
  }
  return v;
}

function splitTaskVersionValue(v) {
  const s = String(v || '');
  const i = s.indexOf('@');
  if (i < 0) return { task_id: s, version: '' };
  return { task_id: s.slice(0, i), version: s.slice(i + 1) };
}

function buildTaskVersionSelectHtml(tasks, selectedTaskId, selectedVersion) {
  /* Only versions that can actually be bound to a new Route/Schedule are listed:
     a binding must be an online (published) Task version (server-side revalidation
     returns 409 TASK_VERSION_NOT_PUBLISHED for drafts and deprecated versions).
     Deprecated ("offline") versions are hidden; if the current binding of the record
     being edited is itself offline, it is still shown as the selected option (with
     its Deprecated status) so the record can be saved without silently rebinding it. */
  const opts = [];
  (tasks || []).forEach(t => (t.versions || []).forEach(v => {
    if (v.status === 'deprecated') return;
    opts.push({
      value: `${t.task_id}@${v.version}`,
      label: `${t.task_id}@${v.version} | ${STATUS_LABELS[v.status] || v.status}${t.name ? ' - ' + t.name : ''}`,
      weight: v.status === 'published' ? 0 : 1,
      status: v.status || ''
    });
  }));
  opts.sort((a, b) => a.weight - b.weight || a.label.localeCompare(b.label));
  const selected = selectedTaskId && selectedVersion ? `${selectedTaskId}@${selectedVersion}` : '';
  let current = null;
  if (selected && !opts.some(o => o.value === selected)) {
    current = {
      value: selected,
      label: `${selected} | Current binding (deprecated, cannot be bound to new records)`,
      weight: -1,
      status: 'deprecated'
    };
    opts.unshift(current);
  }
  if (!opts.length) {
    return { html: '<select class="select" id="modalTaskVersion" disabled><option value="">No bindable Task versions; create and publish a Task first</option></select>', empty: true };
  }
  return {
    html: `<select class="select" id="modalTaskVersion">${opts.map(o => `<option value="${esc(o.value)}" ${o.value === selected ? 'selected' : ''}>${esc(o.label)}</option>`).join('')}</select>${current ? '<div class="hint" style="margin-top:4px">The currently bound version is deprecated (offline). Hints: keep it only if you do not want to rebind; otherwise choose an online (published) version above.</div>' : ''}`,
    empty: false,
    currentDeprecated: !!current
  };
}

/* ================================================================== */
/* Methods                                                             */
/* ================================================================== */
function viewMethods(root) {
  if (!state.connected) { renderNotConnected(root, 'Methods', 'View the global Method Registry (built-in and plugin methods) with status, input/output schemas, and retry policies.'); return; }
  const f = state.methodsFilter || (state.methodsFilter = { method_id: '', provider_type: '', status: '', plugin_id: '', page: 1, page_size: 50 });
  root.innerHTML = `
    <div class="page-head">
      <div>
        <h1 class="page-title">Methods</h1>
        <p class="page-sub">Global Method Registry: built-in methods (provider <code>core@1.0.0</code>) and plugin methods. Disabling or uninstalling a plugin marks its methods <code>disabled</code>.</p>
      </div>
      <div class="page-actions">
        <button class="btn" id="functionsShow" type="button">Functions</button>
        <button class="btn" id="methodsRefresh" type="button">${icon('refresh', 14)} Refresh</button>
      </div>
    </div>
    <div class="card">
      <div class="card-body">
        <form id="methodsFilterForm" class="filters" style="margin-bottom:0">
          <div class="field">
            <label>Method ID</label>
            <input class="input" id="mfId" placeholder="e.g.  core.log" value="${esc(f.method_id)}">
          </div>
          <div class="field narrow">
            <label>Provider Type</label>
            <select class="select" id="mfType">
              <option value="">All</option>
              <option value="builtin" ${f.provider_type === 'builtin' ? 'selected' : ''}>builtin</option>
              <option value="plugin" ${f.provider_type === 'plugin' ? 'selected' : ''}>plugin</option>
            </select>
          </div>
          <div class="field narrow">
            <label>Status</label>
            <select class="select" id="mfStatus">
              <option value="">All</option>
              <option value="available" ${f.status === 'available' ? 'selected' : ''}>available</option>
              <option value="disabled" ${f.status === 'disabled' ? 'selected' : ''}>disabled</option>
            </select>
          </div>
          <div class="field">
            <label>Plugin ID</label>
            <input class="input" id="mfPlugin" placeholder="e.g.  inventory" value="${esc(f.plugin_id)}">
          </div>
          <button class="btn primary" type="submit">${icon('search', 14)} Query</button>
          <button class="btn ghost" id="methodsReset" type="button">Reset</button>
        </form>
      </div>
      <div class="card-body tight">
        <div id="methodsTable"><div class="table-empty">Loading...</div></div>
        <div id="methodsPager"></div>
      </div>
    </div>`;
  $('#methodsFilterForm', root).addEventListener('submit', (e) => {
    e.preventDefault();
    f.method_id = $('#mfId', root).value.trim();
    f.provider_type = $('#mfType', root).value;
    f.status = $('#mfStatus', root).value;
    f.plugin_id = $('#mfPlugin', root).value.trim();
    f.page = 1;
    loadMethods(false);
  });
  $('#methodsReset', root).addEventListener('click', () => {
    state.methodsFilter = { method_id: '', provider_type: '', status: '', plugin_id: '', page: 1, page_size: 50 };
    renderView('methods');
  });
  $('#functionsShow',root).onclick=async()=>{
    const items=[];
    for(let page=1;page<=100;page++){
      const response=await api('GET','/api/v1/functions?page_size=100&page='+page,{log:false});
      if(!response.ok){showErrorModal(response,{title:'Cannot load Functions'});return;}
      items.push(...response.data.items);
      if(items.length>=response.data.total)break;
    }
    mountDrawer(`<div class="drawer-head"><div class="drawer-title">Functions · dc1</div><button data-close-drawer class="icon-close">×</button></div>
    <div class="drawer-body"><input id="functionFilter" class="input" placeholder="Filter by function or provider">
    <p class="muted small">Use the dc1 expression language in Task settings. Arrays and strings expose .length as a property.</p>
    <details class="detail-panel mt-12"><summary>Preview built-in expressions</summary>
    <label>Expression<input class="input mono" id="dcExpr" value="&#36;{now().startOf('month').add(-1,'month').format('YYYY-MM-DD')}"></label>
    <label>Sample input JSON<textarea class="input mono" id="dcSample">{"count":3}</textarea></label>
    <label>Instant<input class="input" id="dcTime" value="2024-03-01T00:00:00+08:00"></label>
    <label>Time zone<input class="input" id="dcZone" value="Asia/Shanghai"></label>
    <button class="btn" id="dcTry" type="button">Evaluate sample</button><pre id="dcResult"></pre></details>
    ${items.map(f=>`<details class="detail-panel mt-12" data-fn><summary class="mono">${esc(f.function_id)} · ${esc(f.version)} · ${esc(f.provider_id)} · ${esc(f.status)}</summary>${jsonBlock(f)}</details>`).join('')}</div>`);
    $('#dcTry').onclick=async()=>{
      const out=$('#dcResult');
      try {
        const body={expression:$('#dcExpr').value,input:JSON.parse($('#dcSample').value),
          instant:$('#dcTime').value,timezone:$('#dcZone').value};
        const res=await api('POST','/api/v1/functions/preview',{body,log:false});
        out.textContent=JSON.stringify(mask(res.ok?res.data:res.error),null,2);
      } catch(e){out.textContent='Check the sample input.';}
    };
    const search=$('#functionFilter');
    if(search)search.oninput=()=>$$('[data-fn]').forEach(d=>d.hidden=!d.textContent.toLowerCase().includes(search.value.toLowerCase()));
  };
  $('#methodsRefresh', root).addEventListener('click', () => loadMethods(false));
  const tableEl = $('#methodsTable', root);
  tableEl.addEventListener('click', (e) => {
    const use = e.target.closest('[data-use-method]');
    if (use) {
      const method = builderMethodInfo(use.dataset.methodId, use.dataset.methodVersion);
      if (method) useMethodInBuilder(method);
      else toast('Refresh methods to load this version.', 'warn');
      return;
    }
    const btn = e.target.closest('[data-method-detail]');
    if (btn) openMethodDetail(btn.getAttribute('data-method-id'), btn.getAttribute('data-method-version'));
  });
  $('#methodsPager', root).addEventListener('click', (e) => {
    const btn = e.target.closest('[data-page]');
    if (!btn || btn.disabled) return;
    f.page = Number(btn.getAttribute('data-page')) || 1;
    loadMethods(false);
  });
  state.currentRefresh = () => loadMethods(true);
  loadMethods(false);
}

async function loadMethods(silent) {
  if (state.view !== 'methods' || !state.connected) return;
  const f = state.methodsFilter;
  const params = new URLSearchParams();
  params.set('page', String(f.page));
  params.set('page_size', String(f.page_size));
  ['method_id', 'provider_type', 'status', 'plugin_id'].forEach(k => { if (f[k]) params.set(k, f[k]); });
  const res = await request('GET', '/methods?' + params.toString(), { log: !silent });
  if (state.view !== 'methods') return;
  const tableEl = $('#methodsTable');
  const pagerEl = $('#methodsPager');
  if (!tableEl) return;
  if (res.network) {
    if (patchHtml(tableEl, `<div class="card-body">${connectedBannerHtml()}</div>`)) {
      $$('.copy-btn', tableEl).forEach(b => b.addEventListener('click', () => copyText(b.getAttribute('data-copy-text'))));
    }
    if (pagerEl) patchHtml(pagerEl, '');
    return;
  }
  if (!res.ok) {
    patchHtml(tableEl, errorBoxHtml(errorOf(res), 'Failed to load methods'));
    if (pagerEl) patchHtml(pagerEl, '');
    return;
  }
  const data = res.data || { total: 0, items: [] };
  const items = data.items || [];
  const total = Number(data.total || 0);
  if (!items.length) {
    patchHtml(tableEl, '<div class="table-empty">No methods match the filter</div>');
  } else {
    patchHtml(tableEl, `<div class="table-wrap"><table class="table">
      <thead><tr><th>Method</th><th>Version</th><th>Name</th><th>Provider</th><th>Side effect / Idempotency</th><th>Status</th><th>Timeout</th><th>Actions</th></tr></thead>
      <tbody>${items.map(m => {
        const side = m.side_effect ? '<span class="chip sep-effect">Side effect</span>' : '<span class="chip pure">No side effect</span>';
        const idem = `<span class="chip mono">${esc(m.idempotency || 'none')}</span>`;
        return `<tr>
          <td class="mono strong">${esc(m.method_id)}</td>
          <td class="mono">${esc(m.version)}</td>
          <td>${esc(m.name || '-')}${m.description ? `<div class="small muted" style="max-width:320px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(m.description)}">${esc(m.description)}</div>` : ''}</td>
          <td><span class="chip">${esc(m.provider_type)}</span> <span class="mono small">${esc(m.provider_id)}@${esc(m.provider_version)}</span></td>
          <td><div class="row gap-6 wrap">${side}${idem}</div></td>
          <td>${badge(m.status)}</td>
          <td class="nowrap muted">${esc(m.timeout !== null && m.timeout !== undefined ? String(m.timeout) + ' s' : '-')}</td>
          <td class="actions-cell"><button class="btn sm" type="button" data-use-method data-method-id="${esc(m.method_id)}" data-method-version="${esc(m.version)}">Use in Builder</button><button class="btn ghost sm" data-method-detail data-method-id="${esc(m.method_id)}" data-method-version="${esc(m.version)}" type="button">Details</button></td>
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

async function openMethodDetail(methodId, version, pin=false) {
  const res = await api('GET', `/methods/${encodeURIComponent(methodId)}/versions/${encodeURIComponent(version)}`);
  if (!res.ok) { showErrorModal(res, { title: 'Failed to read method details' }); return; }
  const m = res.data || {};
  const inputSchema = parseMaybeJson(m.input_schema_json !== undefined ? m.input_schema_json : m.input_schema);
  const outputSchema = parseMaybeJson(m.output_schema_json !== undefined ? m.output_schema_json : m.output_schema);
  const retry = parseMaybeJson(m.retry_policy_json !== undefined ? m.retry_policy_json : m.retry_policy);
  const html = `
    <div class="drawer-head">
      <div>
        <div class="drawer-title">Method details ${badge(m.status)}</div>
        <div class="drawer-sub">${esc(m.method_id)}@${esc(m.version)}</div>
      </div>
      <button class="icon-close" data-close-drawer type="button" aria-label="Close">×</button>
    </div>
    <div class="drawer-body">
      <div class="detail-panel">
        <div class="kv-list">
          <div class="kv-item"><div class="kv-label">Name</div><div class="kv-value">${esc(m.name || '-')}</div></div>
          <div class="kv-item"><div class="kv-label">Provider</div><div class="kv-value"><span class="chip">${esc(m.provider_type)}</span> <span class="mono">${esc(m.provider_id)}@${esc(m.provider_version)}</span></div></div>
          <div class="kv-item"><div class="kv-label">Side effect</div><div class="kv-value">${m.side_effect ? '<span class="chip sep-effect">Side effect</span>' : '<span class="chip pure">No side effect</span>'}</div></div>
          <div class="kv-item"><div class="kv-label">Idempotency</div><div class="kv-value mono">${esc(m.idempotency || 'none')}</div></div>
          <div class="kv-item"><div class="kv-label">Default timeout</div><div class="kv-value">${esc(m.timeout !== null && m.timeout !== undefined ? String(m.timeout) + ' s' : '-')}</div></div>
          <div class="kv-item"><div class="kv-label">Status</div><div class="kv-value">${badge(m.status)}</div></div>
          <div class="kv-item"><div class="kv-label">Created</div><div class="kv-value">${esc(fmtDate(methodTime(m.created_at)))}</div></div>
          <div class="kv-item"><div class="kv-label">Updated</div><div class="kv-value">${esc(fmtDate(methodTime(m.updated_at)))}</div></div>
        </div>
        ${m.description ? `<div class="drawer-section"><div class="section-title">Description</div><div>${esc(m.description)}</div></div>` : ''}
      </div>
      <div class="drawer-section"><div class="section-title">Input Schema (input_schema)</div>${jsonBlock(inputSchema, 'short')}</div>
      <div class="drawer-section"><div class="section-title">Output Schema (output_schema)</div>${jsonBlock(outputSchema, 'short')}</div>
      <div class="drawer-section"><div class="section-title">Default retry policy (retry_policy)</div>${jsonBlock(retry, 'short')}</div>
      <div class="drawer-section">
        <div class="row between"><div class="section-title" style="margin:0">Raw JSON</div><button class="btn ghost sm" id="copyMethodJson" type="button">Copy JSON</button></div>
        <div class="mt-8">${jsonBlock(m, 'tall')}</div>
      </div>
    </div>`;
  const owner=m.plugin_id||(m.provider_type==='plugin'&&m.provider_id);
  const ownerVersion=m.plugin_version||m.provider_version;
  detailPanel(html,'method',methodId,version,pin,'<button class="btn sm" id="useMethodBuilder">Use in Builder</button><button class="btn sm" id="testViaNode">Test via node</button>'+(owner&&ownerVersion?'<button class="btn sm" id="ownerPlugin">Plugin</button>':''));
  $('#useMethodBuilder').onclick=()=>useMethodInBuilder(m);
  if($('#ownerPlugin'))$('#ownerPlugin').onclick=()=>openPluginDetail(owner,ownerVersion);
  $('#testViaNode').onclick=()=>{
    const value=prompt('Task ID@version');
    const i=value?.lastIndexOf('@');
    if(i>0)openNodeTestDialog(value.slice(0,i),value.slice(i+1),m);
  };
  const btn = $('#copyMethodJson');
  if (btn) btn.addEventListener('click', () => copyText(JSON.stringify(m, null, 2), 'Method JSON copied'));
}

/* ================================================================== */
/* Plugins                                                             */
/* ================================================================== */
function viewPlugins(root) {
  if (!state.connected) { renderNotConnected(root, 'Plugins', 'Upload Python plugin ZIPs and manage the uploaded / enabled / disabled / failed / uninstalled lifecycle.'); return; }
  const f = state.pluginsFilter || (state.pluginsFilter = { status: '', plugin_id: '', page: 1, page_size: 50 });
  root.innerHTML = `
    <div class="page-head">
      <div>
        <h1 class="page-title">Plugins</h1>
        <p class="page-sub">Upload Python plugin ZIPs (including <code>manifest.json</code>, <code>__init__.py</code> and method modules). Uploaded plugins start as <code>uploaded</code>; click Enable to load and register methods. Disable, uninstall, and delete are protected by active Runs and published Task references.</p>
      </div>
      <div class="page-actions">
        <button class="btn" id="pluginsRefresh" type="button">${icon('refresh', 14)} Refresh</button>
      </div>
    </div>
    <div class="card">
      <div class="card-head"><div class="card-title">${icon('upload', 15)} Upload Plugin ZIP</div><span class="card-sub">Dependencies are not installed at runtime; packages in requirements.txt must already exist in the runtime environment</span></div>
      <div class="card-body">
        <div class="upload-zone" id="uploadZone">
          <div class="uz-icon">${icon('upload', 20)}</div>
          <div class="uz-text">
            <strong id="uzFileName">Drag a plugin ZIP here, or click to choose a file</strong>
            <span id="uzFileMeta">Download the example ZIP from the Examples page, or choose a local plugin ZIP</span>
          </div>
          <input type="file" id="pluginFile" accept=".zip,application/zip" class="hidden">
          <button class="btn" id="chooseZipBtn" type="button">Choose ZIP</button>
          <button class="btn primary" id="uploadPluginBtn" type="button" disabled>${icon('upload', 14)} Upload Plugin</button>
        </div>
        <div class="hint-box mt-12">
          ZIP safety checks: reject path traversal (<code>..</code>), absolute paths, symlinks, duplicate entries, encrypted entries, excessive entry count or uncompressed size. <code>manifest.json</code> may be at the ZIP root or inside a single top-level directory.
        </div>
      </div>
    </div>
    <div class="card section-gap">
      <div class="card-head">
        <div class="card-title">Plugin Versions <span id="pluginsCount" class="counter">0</span></div>
        <div class="row wrap gap-8">
          <select class="select sm" id="pfStatus" style="width:auto">
            <option value="">All statuses</option>
            ${PLUGIN_STATUSES.map(s => `<option value="${s}" ${f.status === s ? 'selected' : ''}>${STATUS_LABELS[s] || s} (${s})</option>`).join('')}
          </select>
          <input class="input sm" id="pfPluginId" placeholder="plugin_id Filter" value="${esc(f.plugin_id)}" style="width:180px">
          <button class="btn primary sm" id="pfApply" type="button">Filter</button>
        </div>
      </div>
      <div class="card-body tight">
        <div id="pluginsTable"><div class="table-empty">Loading...</div></div>
        <div id="pluginsPager"></div>
      </div>
    </div>`;
  let selectedFile = null;
  const zone = $('#uploadZone', root);
  const fileInput = $('#pluginFile', root);
  const fileNameEl = $('#uzFileName', root);
  const fileMetaEl = $('#uzFileMeta', root);
  const uploadBtn = $('#uploadPluginBtn', root);
  function setSelectedFile(file) {
    selectedFile = file || null;
    if (!selectedFile) {
      fileNameEl.textContent = 'Drag a plugin ZIP here, or click to choose a file';
      fileMetaEl.textContent = 'Download the example ZIP from the Examples page, or choose a local plugin ZIP';
      uploadBtn.disabled = true;
      return;
    }
    const kb = selectedFile.size / 1024;
    fileNameEl.textContent = selectedFile.name;
    fileMetaEl.textContent = kb > 1024 ? `${(kb / 1024).toFixed(2)} MB` : `${kb.toFixed(1)} KB`;
    uploadBtn.disabled = false;
  }
  $('#chooseZipBtn', root).addEventListener('click', () => fileInput.click());
  zone.addEventListener('click', (e) => { if (e.target === zone || e.target.closest('.uz-icon') || e.target.closest('.uz-text')) fileInput.click(); });
  fileInput.addEventListener('change', () => setSelectedFile(fileInput.files && fileInput.files[0]));
  ['dragenter', 'dragover'].forEach(ev => zone.addEventListener(ev, (e) => { e.preventDefault(); e.stopPropagation(); zone.classList.add('drag'); }));
  ['dragleave', 'drop'].forEach(ev => zone.addEventListener(ev, (e) => { e.preventDefault(); e.stopPropagation(); zone.classList.remove('drag'); }));
  zone.addEventListener('drop', (e) => {
    const files = e.dataTransfer && e.dataTransfer.files;
    if (files && files.length) {
      if (!/\.zip$/i.test(files[0].name)) { toast('Please choose a .zip  plugin package', 'warn'); return; }
      setSelectedFile(files[0]);
    }
  });
  uploadBtn.addEventListener('click', async () => {
    if (!selectedFile) return;
    if (!/\.zip$/i.test(selectedFile.name)) { toast('Please choose a .zip  plugin package', 'warn'); return; }
    const fd = new FormData();
    fd.append('file', selectedFile, selectedFile.name);
    uploadBtn.disabled = true;
    uploadBtn.innerHTML = '<span class="spinner"></span> Uploading...';
    const res = await api('POST', '/plugins/upload', { formData: fd, timeout: 120000 });
    uploadBtn.innerHTML = `${icon('upload', 14)} Upload Plugin`;
    uploadBtn.disabled = false;
    if (res.ok) {
      const p = res.data || {};
      toast(`Plugin uploaded: ${p.plugin_id || ''}@${p.version || ''}, status ${p.status || 'uploaded'}`, 'success');
      setSelectedFile(null);
      fileInput.value = '';
      loadPlugins(true);
      if (p.plugin_id && p.version) openPluginDetail(p.plugin_id, p.version);
    } else {
      showErrorModal(res, { title: 'Plugin upload failed' });
    }
  });
  $('#pfApply', root).addEventListener('click', () => {
    f.status = $('#pfStatus', root).value;
    f.plugin_id = $('#pfPluginId', root).value.trim();
    f.page = 1;
    loadPlugins(false);
  });
  $('#pfPluginId', root).addEventListener('keydown', (e) => { if (e.key === 'Enter') $('#pfApply', root).click(); });
  $('#pfStatus', root).addEventListener('change', () => $('#pfApply', root).click());
  $('#pluginsRefresh', root).addEventListener('click', () => loadPlugins(false));
  const tableEl = $('#pluginsTable', root);
  tableEl.addEventListener('click', (e) => {
    if (e.target.closest('[data-copy-text]')) return;
    const btn = e.target.closest('[data-plugin-action]');
    if (!btn) return;
    const action = btn.getAttribute('data-plugin-action');
    const pid = btn.getAttribute('data-plugin-id');
    const ver = btn.getAttribute('data-plugin-version');
    if (action === 'detail') openPluginDetail(pid, ver);
    else handlePluginAction(action, pid, ver);
  });
  $('#pluginsPager', root).addEventListener('click', (e) => {
    const btn = e.target.closest('[data-page]');
    if (!btn || btn.disabled) return;
    f.page = Number(btn.getAttribute('data-page')) || 1;
    loadPlugins(false);
  });
  state.currentRefresh = () => loadPlugins(true);
  loadPlugins(false);
}

async function loadPlugins(silent) {
  if (state.view !== 'plugins' || !state.connected) return;
  const f = state.pluginsFilter;
  const params = new URLSearchParams();
  params.set('page', String(f.page));
  params.set('page_size', String(f.page_size));
  if (f.status) params.set('status', f.status);
  if (f.plugin_id) params.set('plugin_id', f.plugin_id);
  const res = await request('GET', '/plugins?' + params.toString(), { log: !silent });
  if (state.view !== 'plugins') return;
  const tableEl = $('#pluginsTable');
  const pagerEl = $('#pluginsPager');
  if (!tableEl) return;
  if (res.network) {
    if (patchHtml(tableEl, `<div class="card-body">${connectedBannerHtml()}</div>`)) {
      $$('.copy-btn', tableEl).forEach(b => b.addEventListener('click', () => copyText(b.getAttribute('data-copy-text'))));
    }
    if (pagerEl) patchHtml(pagerEl, '');
    return;
  }
  if (!res.ok) {
    patchHtml(tableEl, errorBoxHtml(errorOf(res), 'Failed to load plugins'));
    if (pagerEl) patchHtml(pagerEl, '');
    return;
  }
  const data = res.data || { total: 0, items: [] };
  const items = data.items || [];
  const total = Number(data.total || 0);
  const countEl = $('#pluginsCount');
  if (countEl) countEl.textContent = String(total);
  if (!items.length) {
    patchHtml(tableEl, '<div class="table-empty">No plugin versions yet. Upload a ZIP  plugin package to get started.</div>');
  } else {
    patchHtml(tableEl, `<div class="table-wrap"><table class="table">
      <thead><tr><th>Plugin</th><th>Version</th><th>Status</th><th>Methods</th><th>Description / Last error</th><th>Updated</th><th>Actions</th></tr></thead>
      <tbody>${items.map(p => {
        const actions = [];
        actions.push(`<button class="btn ghost sm" data-plugin-action="detail" data-plugin-id="${esc(p.plugin_id)}" data-plugin-version="${esc(p.version)}" type="button">Details</button>`);
        if (['uploaded', 'disabled', 'failed'].includes(p.status)) actions.push(`<button class="btn primary sm" data-plugin-action="enable" data-plugin-id="${esc(p.plugin_id)}" data-plugin-version="${esc(p.version)}" type="button">Enable</button>`);
        if (p.status === 'enabled') actions.push(`<button class="btn sm" data-plugin-action="disable" data-plugin-id="${esc(p.plugin_id)}" data-plugin-version="${esc(p.version)}" type="button">Disable</button>`);
        if (['enabled', 'disabled'].includes(p.status)) actions.push(`<button class="btn warn sm" data-plugin-action="uninstall" data-plugin-id="${esc(p.plugin_id)}" data-plugin-version="${esc(p.version)}" type="button">uninstall</button>`);
        actions.push(`<button class="btn ghost sm" data-plugin-action="delete" data-plugin-id="${esc(p.plugin_id)}" data-plugin-version="${esc(p.version)}" type="button">Delete</button>`);
        return `<tr>
          <td><span class="strong mono">${esc(p.plugin_id)}</span>${p.name && p.name !== p.plugin_id ? `<div class="small muted">${esc(p.name)}</div>` : ''}</td>
          <td class="mono">${esc(p.version)}</td>
          <td>${badge(p.status)}</td>
          <td>${esc(String(p.method_count !== undefined ? p.method_count : '-'))}</td>
          <td style="max-width:340px">${p.last_error ? `<span class="last-error" title="${esc(p.last_error)}">${esc(p.last_error)}</span>` : `<span class="small muted">${esc(p.description || '-')}</span>`}</td>
          <td class="nowrap muted small">${esc(fmtShortTime(p.updated_at))}</td>
          <td class="actions-cell"><div class="row-actions">${actions.join('')}</div></td>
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

async function handlePluginAction(action, pluginId, version) {
  const label = `${pluginId}@${version}`;
  if (action === 'uninstall') {
    const ok = await confirmModal({
      title: 'Uninstall Plugin Version', confirmText: 'uninstall', danger: true,
      message: `Uninstall ${label} ?`,
      detailHtml: '<div class="hint-box">Uninstalling moves the installed files to the cold backup directory, sets status to <code>uninstalled</code> and marks methods as <code>disabled</code>; it can be enabled again later. If any active / resumable Run still uses this plugin, the server returns 409 <code>PLUGIN_DEPENDENCY_ACTIVE_RUN</code>. </div>'
    });
    if (!ok) return;
  }
  if (action === 'delete') {
    const ok = await confirmModal({
      title: 'Delete Plugin Version', confirmText: 'Delete permanently', danger: true,
      message: `Delete plugin ${label} ? This action cannot be undone.`,
      detailHtml: '<div class="hint-box">This removes database records, installed / cold backup files. If it is still referenced by an active / resumable Run  reference (<code>PLUGIN_DEPENDENCY_ACTIVE_RUN</code>) or a <code>published</code>/<code>deprecated</code> Task  version reference (<code>PLUGIN_DEPENDENCY_TASK_REF</code>), the server rejects the request and returns details.</div>'
    });
    if (!ok) return;
  }
  let res;
  if (action === 'enable') res = await api('POST', `/plugins/${encodeURIComponent(pluginId)}/versions/${encodeURIComponent(version)}/enable`, { body: {} });
  else if (action === 'disable') res = await api('POST', `/plugins/${encodeURIComponent(pluginId)}/versions/${encodeURIComponent(version)}/disable`, { body: {} });
  else if (action === 'uninstall') res = await api('POST', `/plugins/${encodeURIComponent(pluginId)}/versions/${encodeURIComponent(version)}/uninstall`, { body: {} });
  else if (action === 'delete') res = await api('DELETE', `/plugins/${encodeURIComponent(pluginId)}/versions/${encodeURIComponent(version)}`);
  if (res && res.ok) {
    const messages = { enable: 'Enabled', disable: 'Disabled', uninstall: 'Uninstalled', delete: 'Deleted' };
    toast(`${label} ${messages[action] || 'Operation succeeded'}`, 'success');
    if (action === 'uninstall' || action === 'delete') closeDrawer();
  } else if (res) {
    showErrorModal(res, { title: `Plugin${action === 'enable' ? 'Enable' : action === 'disable' ? 'Disable' : action === 'uninstall' ? 'uninstall' : 'Delete'}Failed` });
  }
  if (state.view === 'plugins') loadPlugins(true);
  updateTaskDatalist();
}

async function openPluginDetail(pluginId, version, pin=false) {
  const res = await api('GET', `/plugins/${encodeURIComponent(pluginId)}/versions/${encodeURIComponent(version)}`, { log: false });
  if (!res.ok) { showErrorModal(res, { title: 'Failed to read plugin details' }); return; }
  const p = res.data || {};
  const methods = p.methods || [];
  const html = `
    <div class="drawer-head">
      <div>
        <div class="drawer-title">Plugin details ${badge(p.status)}</div>
        <div class="drawer-sub">${esc(p.plugin_id)}@${esc(p.version)} | ${esc(p.name || '')}</div>
      </div>
      <button class="icon-close" data-close-drawer type="button" aria-label="Close">×</button>
    </div>
    <div class="drawer-body">
      ${Object.keys(p.public_assets||{}).length ? `<div class="section-title">Declared assets</div>${Object.entries(p.public_assets).map(([name,a])=>`<div class="mono small"><a target="_blank" rel="noopener noreferrer" href="${esc(baseUrl()+'/assets/'+encodeURIComponent(p.plugin_id)+'/'+encodeURIComponent(p.version)+'/'+name)}">${esc(name)}</a> · ${esc(a.size_bytes)} bytes</div>`).join('')}` : ''}
      ${p.last_error ? `<div class="alert error"><div><div class="alert-title">Last load / Operation failed</div><div class="mono small">${esc(p.last_error)}</div></div></div>` : ''}
      <div class="detail-panel mt-12">
        <div class="kv-list">
          <div class="kv-item"><div class="kv-label">Plugin ID</div><div class="kv-value mono">${esc(p.plugin_id)}</div></div>
          <div class="kv-item"><div class="kv-label">Version</div><div class="kv-value mono">${esc(p.version)}</div></div>
          <div class="kv-item"><div class="kv-label">Status</div><div class="kv-value">${badge(p.status)}</div></div>
          <div class="kv-item"><div class="kv-label">DuraCron API Version</div><div class="kv-value mono">${esc(p.engine_api_version || '-')}</div></div>
          <div class="kv-item"><div class="kv-label">Entrypoint</div><div class="kv-value mono">${esc(p.entrypoint || '-')}</div></div>
          <div class="kv-item"><div class="kv-label">Uploaded at</div><div class="kv-value">${esc(fmtDate(p.created_at))}</div></div>
          <div class="kv-item"><div class="kv-label">Updated</div><div class="kv-value">${esc(fmtDate(p.updated_at))}</div></div>
          <div class="kv-item"><div class="kv-label">Methods</div><div class="kv-value">${esc(String(methods.length))}</div></div>
          <div class="kv-item" style="grid-column:1/-1"><div class="kv-label">Install path install_path</div><div class="kv-value mono break">${esc(p.install_path || '-')}</div></div>
          <div class="kv-item" style="grid-column:1/-1"><div class="kv-label">Cold backup path cold_path</div><div class="kv-value mono break">${esc(p.cold_path || '-')}</div></div>
        </div>
        ${p.description ? `<div class="drawer-section"><div class="section-title">Description</div><div>${esc(p.description)}</div></div>` : ''}
      </div>
      <div class="drawer-section"><div class="section-title">Declared methods (${methods.length})</div>
        ${methods.length ? methods.map(m => `
          <div class="node-card open" style="cursor:default">
            <div class="node-card-head" style="cursor:default">
              <span class="node-card-id">${esc(m.method_id)}@${esc(m.version)}</span>
              ${m.side_effect ? '<span class="chip sep-effect">Side effect</span>' : '<span class="chip pure">No side effect</span>'}
              <span class="chip mono">${esc(m.idempotency || 'none')}</span>
              ${m.registry_status === 'available' ? badge('available') : badge('none', m.registry_status || 'Not registered')}
              <div class="node-card-meta"><span>Entrypoint <span class="mono">${esc(m.entrypoint)}</span></span></div>
            </div>
            <div class="node-card-body">
              ${m.name ? `<div class="small" style="margin-top:8px"><strong>${esc(m.name)}</strong>${m.description ? ' - ' + esc(m.description) : ''}</div>` : ''}
              <div class="drawer-section"><div class="section-title">Input Schema</div>${jsonBlock(m.input_schema || {}, 'short')}</div>
              <div class="drawer-section"><div class="section-title">Output Schema</div>${jsonBlock(m.output_schema || {}, 'short')}</div>
            </div>
          </div>`).join('') : '<div class="muted small">No methods declared in manifest</div>'}
      </div>
      <div class="drawer-section">
        <div class="row between"><div class="section-title" style="margin:0">Raw JSON</div><button class="btn ghost sm" id="copyPluginJson" type="button">Copy JSON</button></div>
        <div class="mt-8">${jsonBlock(p, 'tall')}</div>
      </div>
    </div>`;
  detailPanel(html,'plugin',pluginId,version,pin);
  const btn = $('#copyPluginJson');
  if (btn) btn.addEventListener('click', () => copyText(JSON.stringify(p, null, 2), 'Plugin JSON copied'));
}

/* ================================================================== */
/* Routes                                                              */
/* ================================================================== */
function viewRoutes(root) {
  if (!state.connected) { renderNotConnected(root, 'Routes', 'Manage webhook routes (HTTP method + path -> Task version) and test triggers.'); return; }
  const f = state.routesFilter || (state.routesFilter = { task_id: '', enabled: '' });
  root.innerHTML = `
    <div class="page-head">
      <div>
        <h1 class="page-title">Routes</h1>
        <p class="page-sub">Bind <code>HTTP method + /webhooks/{path}</code> to a published Task version that allows <code>webhook</code> triggers. Webhook endpoints do not require the admin token.</p>
      </div>
      <div class="page-actions">
        <button class="btn primary" id="newRouteBtn" type="button">${icon('plus', 14)} New Route</button>
        <button class="btn" id="routesRefresh" type="button">${icon('refresh', 14)} Refresh</button>
      </div>
    </div>
    <div class="card">
      <div class="card-head">
        <div class="card-title">Route List <span id="routesCount" class="counter">0</span></div>
        <div class="row wrap gap-8">
          <input class="input sm" id="rfTask" placeholder="By task_id filter" value="${esc(f.task_id)}" style="width:170px">
          <select class="select sm" id="rfEnabled" style="width:auto">
            <option value="">All</option>
            <option value="true" ${f.enabled === 'true' ? 'selected' : ''}>Enabled only</option>
            <option value="false" ${f.enabled === 'false' ? 'selected' : ''}>Disabled only</option>
          </select>
          <button class="btn primary sm" id="rfApply" type="button">Filter</button>
        </div>
      </div>
      <div class="card-body tight"><div id="routesTable"><div class="table-empty">Loading...</div></div></div>
    </div>`;
  $('#newRouteBtn', root).addEventListener('click', () => openRouteModal(null));
  $('#routesRefresh', root).addEventListener('click', () => loadRoutes(false));
  $('#rfApply', root).addEventListener('click', () => {
    f.task_id = $('#rfTask', root).value.trim();
    f.enabled = $('#rfEnabled', root).value;
    loadRoutes(false);
  });
  $('#rfTask', root).addEventListener('keydown', (e) => { if (e.key === 'Enter') $('#rfApply', root).click(); });
  $('#rfEnabled', root).addEventListener('change', () => $('#rfApply', root).click());
  const tableEl = $('#routesTable', root);
  tableEl.addEventListener('click', (e) => {
    if (e.target.closest('[data-copy-text]')) return;
    const btn = e.target.closest('[data-route-action]');
    if (!btn) return;
    const action = btn.getAttribute('data-route-action');
    const rid = btn.getAttribute('data-route-id');
    const route = (state.routesCache || []).find(r => r.route_id === rid);
    if (action === 'edit') { if (route) openRouteModal(route); }
    else if (action === 'test') { state.webhookSelection = rid; setView('webhooks'); }
    else if (action === 'simulate') openRouteSimulateModal(route || { route_id: rid });
    else if (action === 'enable') handleRouteToggle(rid, true);
    else if (action === 'disable') handleRouteToggle(rid, false);
    else if (action === 'delete') handleRouteDelete(rid, route);
  });
  state.currentRefresh = () => loadRoutes(true);
  loadRoutes(false);
}

async function loadRoutes(silent) {
  if (state.view !== 'routes' || !state.connected) return;
  const f = state.routesFilter;
  let basePath = '/routes';
  const params = new URLSearchParams();
  if (f.task_id) params.set('task_id', f.task_id);
  if (f.enabled) params.set('enabled', f.enabled);
  if (params.toString()) basePath += '?' + params.toString();
  const result = await fetchAllPages(basePath, 200, 5);
  if (state.view !== 'routes') return;
  const tableEl = $('#routesTable');
  if (!tableEl) return;
  if (!result.res || result.res.network) {
    if (patchHtml(tableEl, `<div class="card-body">${connectedBannerHtml()}</div>`)) {
      $$('.copy-btn', tableEl).forEach(b => b.addEventListener('click', () => copyText(b.getAttribute('data-copy-text'))));
    }
    return;
  }
  if (!result.res.ok) {
    patchHtml(tableEl, errorBoxHtml(errorOf(result.res), 'Failed to load routes'));
    return;
  }
  const items = result.items;
  state.routesCache = items;
  const countEl = $('#routesCount');
  if (countEl) countEl.textContent = String(items.length);
  if (!items.length) {
    patchHtml(tableEl, '<div class="table-empty">No routes yet. Click New Route to create one, or run <code>scripts/seed_examples.py</code>  to create them.</div>');
    return;
  }
  patchHtml(tableEl, `<div class="table-wrap"><table class="table">
    <thead><tr><th>Name</th><th>Webhook URL</th><th>Binding Task</th><th>Status</th><th>Input mapping</th><th>Updated</th><th>Actions</th></tr></thead>
    <tbody>${items.map(r => {
      const url = fullWebhookUrl(r);
      const mapping = r.config && r.config.input_mapping && typeof r.config.input_mapping === 'object';
      const mappingCount = mapping ? Object.keys(r.config.input_mapping).length : 0;
      return `<tr>
        <td><span class="strong">${esc(r.name || '-')}</span><div class="small faint mono">${esc(r.route_id)}</div></td>
        <td>
          <div class="row gap-6 nowrap"><span class="chip">${esc(r.http_method)}</span><span class="mono">/webhooks/${esc(r.path)}</span></div>
          <div class="row gap-6 mt-8 wrap">
            <button class="btn ghost sm" data-copy-text="${esc(url)}" type="button">${icon('copy', 12)} Copy URL</button>
            <span class="small mono muted break">${esc(url)}</span>
          </div>
        </td>
        <td><button class="btn ghost sm" data-binding="${esc(r.task_id)}" data-version="${esc(r.task_version)}">${esc(r.task_id)}</button> <span class="muted">@${esc(r.task_version)}</span></td>
        <td>${badge(r.enabled ? 'enabled' : 'disabled', r.enabled ? 'Enabled' : 'Disabled')}</td>
        <td>${mappingCount ? `<span class="chip mono">${mappingCount} fields</span>` : '<span class="faint small">Default input</span>'}</td>
        <td class="nowrap muted small">${esc(fmtShortTime(r.updated_at))}</td>
        <td class="actions-cell"><div class="row-actions">
          <button class="btn primary sm" data-route-action="test" data-route-id="${esc(r.route_id)}" type="button">Test</button>
          <button class="btn ghost sm" data-route-action="simulate" data-route-id="${esc(r.route_id)}" type="button" title="Simulate input_mapping + schema validation without creating a Run (POST /api/v1/routes/{route_id}/test)">Simulate</button>
          <button class="btn ghost sm" data-route-action="edit" data-route-id="${esc(r.route_id)}" type="button">Edit</button>
          ${r.enabled
            ? `<button class="btn sm" data-route-action="disable" data-route-id="${esc(r.route_id)}" type="button">Disable</button>`
            : `<button class="btn sm" data-route-action="enable" data-route-id="${esc(r.route_id)}" type="button">Enable</button>`}
          <button class="btn ghost sm" data-route-action="delete" data-route-id="${esc(r.route_id)}" type="button">Delete</button>
        </div></td>
      </tr>`;
    }).join('')}</tbody></table></div>`);
}

function openRouteSimulateModal(route) {
  const routeId = route.route_id;
  showModal({
    title: 'Simulate Route Request',
    subtitle: `${routeId}${route.path ? ` | ${route.http_method || ''} /webhooks/${route.path}` : ''} (does not create a Run)`,
    size: 'lg',
    body: `
      <div class="form-grid">
        <div class="field full">
          <label>body JSON (optional)</label>
          <textarea class="textarea" id="simBody" rows="4" spellcheck="false" placeholder='{"message": "hello"}'></textarea>
        </div>
        <div class="field">
          <label>query JSON (optional)</label>
          <textarea class="textarea" id="simQuery" rows="3" spellcheck="false" placeholder='{}'></textarea>
        </div>
        <div class="field">
          <label>headers JSON (optional)</label>
          <textarea class="textarea" id="simHeaders" rows="3" spellcheck="false" placeholder='{}'></textarea>
        </div>
      </div>
      <div id="simMsg" class="editor-msg"></div>
      <div id="simResult" class="mt-12"></div>
      <div class="modal-actions">
        <button class="btn ghost" data-cancel type="button">Cancel</button>
        <button class="btn primary" id="simRunBtn" type="button">Simulate</button>
      </div>`,
    onMount(body, close) {
      $('[data-cancel]', body).addEventListener('click', close);
      const parseJsonField = (id, expectObject) => {
        const raw = $(id, body).value.trim();
        if (!raw) return { ok: true, value: expectObject ? {} : undefined };
        try {
          const v = JSON.parse(raw);
          if (expectObject && (!v || typeof v !== 'object' || Array.isArray(v))) return { ok: false, message: `${id} must be a JSON object` };
          return { ok: true, value: v };
        } catch (e) { return { ok: false, message: e.message }; }
      };
      const btn = $('#simRunBtn', body);
      btn.addEventListener('click', async () => {
        const msgEl = $('#simMsg', body);
        const resultEl = $('#simResult', body);
        msgEl.innerHTML = '';
        const b = parseJsonField('#simBody', false);
        const q = parseJsonField('#simQuery', true);
        const h = parseJsonField('#simHeaders', true);
        for (const [name, parsed] of [['body', b], ['query', q], ['headers', h]]) {
          if (!parsed.ok) {
            msgEl.innerHTML = `<div class="validation-box error"><div class="v-title">${esc(name)} JSON invalid</div><div>${esc(parsed.message)}</div></div>`;
            return;
          }
        }
        const payload = {};
        if (b.value !== undefined) payload.body = b.value;
        if (q.value !== undefined) payload.query = q.value;
        if (h.value !== undefined) payload.headers = h.value;
        btn.disabled = true;
        btn.innerHTML = '<span class="spinner"></span> Simulating...';
        const res = await api('POST', `/api/v1/routes/${encodeURIComponent(routeId)}/test`, { body: payload });
        btn.disabled = false;
        btn.textContent = 'Simulate';
        if (!res.ok) { msgEl.innerHTML = errorBoxHtml(errorOf(res), 'Simulation failed'); return; }
        const d = res.data || {};
        const accepted = !!d.would_accept;
        msgEl.innerHTML = `<div class="validation-box ${accepted ? 'success' : 'error'}"><div class="v-title">would_accept: ${accepted}</div><div class="small">${(d.errors || []).length ? esc((d.errors || []).map(e => `${e.field}: ${e.code} ${e.message || ''}`).join('; ')) : 'No validation errors'}</div></div>`;
        resultEl.innerHTML = jsonBlock(d, 'tall');
      });
    }
  });
}

async function handleRouteToggle(routeId, enable) {
  const res = await api('POST', `/routes/${encodeURIComponent(routeId)}/${enable ? 'enable' : 'disable'}`, { body: {} });
  if (res.ok) { toast(enable ? 'Route enabled' : 'Route disabled', 'success'); loadRoutes(true); }
  else showErrorModal(res, { title: enable ? 'Failed to enable route' : 'Failed to disable route' });
}

async function handleRouteDelete(routeId, route) {
  const ok = await confirmModal({
    title: 'Delete Route', confirmText: 'Delete', danger: true,
    message: `Delete route ${route && route.name ? route.name : routeId} ?`,
    detailHtml: route ? `<div class="hint-box">Webhook URL: <code>${esc(route.http_method)} /webhooks/${esc(route.path)}</code>. After deletion this URL returns 404 <code>ROUTE_NOT_FOUND</code>; existing Runs will not be affected.</div>` : ''
  });
  if (!ok) return;
  const res = await api('DELETE', `/routes/${encodeURIComponent(routeId)}`);
  if (res.ok) { toast('Route deleted', 'success'); loadRoutes(true); }
  else showErrorModal(res, { title: 'Failed to delete route' });
}

async function openRouteModal(route) {
  const isEdit = !!route;
  const tasksRes = await fetchAllPages('/tasks', 500, 4);
  const tasks = tasksRes.items || [];
  const taskSel = buildTaskVersionSelectHtml(tasks, isEdit ? route.task_id : null, isEdit ? route.task_version : null);
  const methods = ['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'];
  const curMethod = isEdit ? route.http_method : 'POST';
  const configText = isEdit ? JSON.stringify(route.config || {}, null, 2) : JSON.stringify({ input_mapping: {} }, null, 2);
  showModal({
    title: isEdit ? 'Edit Route' : 'New Route', subtitle: isEdit ? route.route_id : 'Binding HTTP Webhook URL to a published Task Version', size: 'lg',
    body: `
      ${taskSel.empty ? '<div class="alert warn"><div>No bindable Task versions. First create and publish a Task that allows <code>webhook</code> to trigger it. Deprecated (offline) versions are not listed.</div></div>' : ''}
      <div class="form-grid">
        <div class="field">
          <label>Name name</label>
          <input class="input" id="routeName" placeholder="e.g.  Inventory order webhook" value="${esc(isEdit ? (route.name || '') : '')}">
        </div>
        <div class="field">
          <label>HTTP Method</label>
          <select class="select" id="routeMethod">${methods.map(m => `<option value="${m}" ${m === curMethod ? 'selected' : ''}>${m}</option>`).join('')}</select>
        </div>
        <div class="field full">
          <label>Webhook Path path</label>
          <div class="prefix-input"><span>/webhooks/</span><input class="input" id="routePath" placeholder="inventory/orders" value="${esc(isEdit ? route.path : '')}" spellcheck="false"></div>
          <div class="hint">Auto-normalized: trims leading/trailing slashes; rejects <code>..</code>, backslashes,<code>?</code>, <code>#</code> and invalid characters. Full URL: <code>/webhooks/{path}</code></div>
        </div>
        <div class="field">
          <label>Binding Task version (must be  published and allow webhook  trigger)</label>
          ${taskSel.html}
        </div>
        <div class="field">
          <label>Enabled</label>
          <label class="check-label" style="height:32px"><input type="checkbox" id="routeEnabled" ${isEdit ? (route.enabled ? 'checked' : '') : 'checked'}> Enable this route</label>
        </div>
        <div class="field full">
          <label>config JSON (optional)</label>
          <textarea class="textarea" id="routeConfig" rows="7" spellcheck="false">${esc(configText)}</textarea>
          <div class="hint">Supports <code>config.input_mapping</code>, for example: <code>{"sku": {"$request": "body.sku"}, "delta": {"$request": "body.delta"}}</code>; you can also use <code>{"$ref": "$request.body.sku"}</code>. When omitted, the Webhook default input is <code>{body, query, headers, path_params, method, path, route}</code>.</div>
        </div>
      </div>
      <div id="routeModalMsg" class="editor-msg"></div>
      <div class="modal-actions">
        <button class="btn ghost" data-cancel type="button">Cancel</button>
        <button class="btn primary" id="routeSaveBtn" type="button" ${taskSel.empty ? 'disabled' : ''}>${isEdit ? 'Save Changes' : 'Create Route'}</button>
      </div>`,
    onMount(body, close) {
      $('[data-cancel]', body).addEventListener('click', close);
      const saveBtn = $('#routeSaveBtn', body);
      saveBtn.addEventListener('click', async () => {
        const msgEl = $('#routeModalMsg', body);
        msgEl.innerHTML = '';
        let config;
        const cfgRaw = $('#routeConfig', body).value.trim();
        if (cfgRaw) {
          try { config = JSON.parse(cfgRaw); } catch (e) {
            msgEl.innerHTML = `<div class="validation-box error"><div class="v-title">config JSON parse failed</div><div>${esc(e.message)}</div></div>`;
            return;
          }
          if (!config || typeof config !== 'object' || Array.isArray(config)) {
            msgEl.innerHTML = '<div class="validation-box error"><div class="v-title">config is invalid</div><div>config must be a JSON object</div></div>';
            return;
          }
        } else {
          config = {};
        }
        let rawPath = $('#routePath', body).value.trim();
        rawPath = rawPath.replace(/^https?:\/\/[^/]+\//i, '');
        rawPath = rawPath.replace(/^\/?webhooks\//i, '');
        rawPath = rawPath.replace(/^\/+|\/+$/g, '');
        const tv = splitTaskVersionValue($('#modalTaskVersion', body).value);
        const payload = {
          name: $('#routeName', body).value.trim(),
          path: rawPath,
          http_method: $('#routeMethod', body).value,
          task_id: tv.task_id,
          task_version: tv.version,
          enabled: $('#routeEnabled', body).checked,
          config
        };
        saveBtn.disabled = true;
        saveBtn.innerHTML = '<span class="spinner"></span> Saving...';
        const res = isEdit
          ? await api('PUT', `/routes/${encodeURIComponent(route.route_id)}`, { body: payload })
          : await api('POST', '/routes', { body: payload });
        saveBtn.disabled = false;
        saveBtn.textContent = isEdit ? 'Save Changes' : 'Create Route';
        if (res.ok) {
          toast(isEdit ? 'Route updated' : `Route created: ${payload.http_method} /webhooks/${res.data && res.data.path ? res.data.path : rawPath}`, 'success');
          close();
          loadRoutes(true);
        } else {
          msgEl.innerHTML = errorBoxHtml(errorOf(res), 'Save failed');
        }
      });
    }
  });
}

/* ================================================================== */
/* Schedules                                                           */
/* ================================================================== */
function viewSchedules(root) {
  if (!state.connected) { renderNotConnected(root, 'Schedules', 'Manage cron schedules that trigger published Tasks, with misfire / overlap policies and idempotent firing.'); return; }
  root.innerHTML = `
    <div class="page-head">
      <div>
        <h1 class="page-title"><i class="live-dot"></i> Schedules</h1>
        <p class="page-sub">Cron expressions trigger a Task in the configured timezone. Each firing uses the idempotency key <code>&lt;schedule_id&gt;:&lt;fire_ts&gt;</code> to avoid duplicate Runs and supports misfire (<code>skip</code> / <code>run_once</code>) and overlap (<code>skip</code> / <code>allow</code>) policies.</p>
      </div>
      <div class="page-actions">
        <span id="schedulerState" class="small muted mono"></span>
        <span id="schedulesUpdated" class="small muted mono"></span>
        ${autoRefreshSelectHtml()}
        <button class="btn ghost" id="pauseSchedulerBtn" type="button" title="Pause the global scheduler (POST /api/v1/schedules/pause-all)">Pause All</button>
        <button class="btn ghost" id="resumeSchedulerBtn" type="button" title="Resume the global scheduler (POST /api/v1/schedules/resume-all)">Resume All</button>
        <button class="btn primary" id="newScheduleBtn" type="button">${icon('plus', 14)} New Schedule</button>
        <button class="btn" id="schedulesRefresh" type="button">${icon('refresh', 14)} Refresh</button>
      </div>
    </div>
    <div class="card">
      <div class="card-head"><div class="card-title">Schedule List <span id="schedulesCount" class="counter">0</span></div></div>
      <div class="card-body tight"><div id="schedulesTable"><div class="table-empty">Loading...</div></div></div>
    </div>
    <div class="hint-box mt-12">
      Note: on each tick the scheduler checks due enabled schedules. If a scheduled time is earlier than now by more than the grace period (default 2 seconds), it is a misfire: <code>skip</code> skips it and records <code>skipped_reason=misfire_skip</code>, while <code>run_once</code> catches up only the latest missed firing. With <code>overlap_policy=skip</code>, the firing is skipped if the same schedule still has an active Run. When concurrency is full, the firing is deferred to the next tick. Use <strong>Run now</strong> on a row for a manual trigger (POST /api/v1/schedules/{schedule_id}/run) and <strong>Events</strong> to inspect scheduler_events.
    </div>`;
  bindAutoRefreshSelect(root);
  $('#newScheduleBtn', root).addEventListener('click', () => openScheduleModal(null));
  $('#schedulesRefresh', root).addEventListener('click', () => loadSchedules(false));
  $('#pauseSchedulerBtn', root).addEventListener('click', () => handleSchedulerPauseToggle(true));
  $('#resumeSchedulerBtn', root).addEventListener('click', () => handleSchedulerPauseToggle(false));
  const tableEl = $('#schedulesTable', root);
  tableEl.addEventListener('click', (e) => {
    if (e.target.closest('[data-copy-text]')) return;
    const btn = e.target.closest('[data-schedule-action]');
    if (!btn) return;
    const action = btn.getAttribute('data-schedule-action');
    const sid = btn.getAttribute('data-schedule-id');
    const schedule = (state.schedulesCache || []).find(s => s.schedule_id === sid);
    if (action === 'edit') { if (schedule) openScheduleModal(schedule); }
    else if (action === 'enable') handleScheduleToggle(sid, true);
    else if (action === 'disable') handleScheduleToggle(sid, false);
    else if (action === 'delete') handleScheduleDelete(sid, schedule);
    else if (action === 'run') handleScheduleRunNow(sid, schedule);
    else if (action === 'events') openScheduleEvents(sid, schedule);
    else if (action === 'runs') {
      state.runsFilter = { status: '', task_id: schedule ? schedule.task_id : '', trigger_source: 'schedule', run_id: '', page: 1, page_size: 20 };
      setView('runs');
    }
  });
  state.currentRefresh = () => loadSchedules(true);
  loadSchedules(false);
}

async function loadSchedules(silent) {
  if (state.view !== 'schedules' || !state.connected) return;
  const [result, qRes] = await Promise.all([
    fetchAllPages('/schedules', 200, 5),
    request('GET', '/api/v1/queue', { log: false })
  ]);
  if (state.view !== 'schedules') return;
  const stateEl = $('#schedulerState');
  if (stateEl && qRes && qRes.ok && qRes.data) {
    stateEl.textContent = qRes.data.scheduler_paused ? 'Scheduler: PAUSED' : 'Scheduler: running';
  }
  const tableEl = $('#schedulesTable');
  if (!tableEl) return;
  if (!result.res || result.res.network) {
    if (patchHtml(tableEl, `<div class="card-body">${connectedBannerHtml()}</div>`)) {
      $$('.copy-btn', tableEl).forEach(b => b.addEventListener('click', () => copyText(b.getAttribute('data-copy-text'))));
    }
    return;
  }
  if (!result.res.ok) {
    patchHtml(tableEl, errorBoxHtml(errorOf(result.res), 'Failed to load schedules'));
    return;
  }
  const items = result.items;
  state.schedulesCache = items;
  const countEl = $('#schedulesCount');
  if (countEl) countEl.textContent = String(items.length);
  const upd = $('#schedulesUpdated');
  if (upd) upd.textContent = 'Updated at  ' + fmtTime(new Date().toISOString());
  if (!items.length) {
    patchHtml(tableEl, '<div class="table-empty">No schedules yet. Click New Schedule to create one, or run <code>scripts/seed_examples.py</code>  to import example schedules.</div>');
    return;
  }
  patchHtml(tableEl, `<div class="table-wrap"><table class="table">
    <thead><tr><th>Name</th><th>Cron / timezone</th><th>Binding Task</th><th>Status</th><th>Next fire</th><th>Last fire</th><th>Policies</th><th>Actions</th></tr></thead>
    <tbody>${items.map(s => {
      const nextHtml = s.enabled && s.next_fire_at
        ? `<span title="${esc(fmtDate(s.next_fire_at))}">${esc(fmtShortTime(s.next_fire_at))}<div class="small muted">${esc(relTime(s.next_fire_at))}</div></span>`
        : '<span class="faint">-</span>';
      const lastHtml = s.last_fire_at ? `<span title="${esc(fmtDate(s.last_fire_at))}">${esc(fmtShortTime(s.last_fire_at))}<div class="small muted">${esc(relTime(s.last_fire_at))}</div></span>` : '<span class="faint">-</span>';
      return `<tr>
        <td><span class="strong">${esc(s.name || '-')}</span><div class="small faint mono">${esc(s.schedule_id)}</div></td>
        <td><span class="chip mono">${esc(s.cron_expression)}</span><div class="small muted">${esc(s.timezone)}</div></td>
        <td><button class="btn ghost sm" data-binding="${esc(s.task_id)}" data-version="${esc(s.task_version)}">${esc(s.task_id)}</button> <span class="muted">@${esc(s.task_version)}</span></td>
        <td>${badge(s.enabled ? 'enabled' : 'disabled', s.enabled ? 'Enabled' : 'Disabled')}</td>
        <td class="nowrap">${nextHtml}</td>
        <td class="nowrap">${lastHtml}</td>
        <td><div class="small"><span class="chip">misfire: ${esc(s.misfire_policy)}</span></div><div class="small" style="margin-top:3px"><span class="chip">overlap: ${esc(s.overlap_policy)}</span></div></td>
        <td class="actions-cell"><div class="row-actions">
          <button class="btn primary sm" data-schedule-action="run" data-schedule-id="${esc(s.schedule_id)}" type="button" title="Trigger a production Run now with the schedule's stored input">Run now</button>
          <button class="btn ghost sm" data-schedule-action="edit" data-schedule-id="${esc(s.schedule_id)}" type="button">Edit</button>
          ${s.enabled
            ? `<button class="btn sm" data-schedule-action="disable" data-schedule-id="${esc(s.schedule_id)}" type="button">Disable</button>`
            : `<button class="btn sm" data-schedule-action="enable" data-schedule-id="${esc(s.schedule_id)}" type="button">Enable</button>`}
          <button class="btn ghost sm" data-schedule-action="events" data-schedule-id="${esc(s.schedule_id)}" type="button">Events</button>
          <button class="btn ghost sm" data-schedule-action="runs" data-schedule-id="${esc(s.schedule_id)}" type="button">Runs</button>
          <button class="btn ghost sm" data-schedule-action="delete" data-schedule-id="${esc(s.schedule_id)}" type="button">Delete</button>
        </div></td>
      </tr>`;
    }).join('')}</tbody></table></div>`);
}

async function handleSchedulerPauseToggle(pause) {
  const res = await api('POST', `/api/v1/schedules/${pause ? 'pause-all' : 'resume-all'}`, { body: {} });
  if (res.ok) {
    toast(pause ? 'Scheduler paused (all schedules)' : 'Scheduler resumed', 'success');
    loadSchedules(true);
  } else {
    showErrorModal(res, { title: pause ? 'Failed to pause scheduler' : 'Failed to resume scheduler' });
  }
}

async function handleScheduleRunNow(scheduleId, schedule) {
  const ok = await confirmModal({
    title: 'Run Schedule Now', confirmText: 'Run now', danger: false,
    message: `Trigger a manual Run for ${schedule && schedule.name ? schedule.name : scheduleId}?`,
    detailHtml: schedule
      ? `<div class="hint-box">Calls <code>POST /api/v1/schedules/${esc(scheduleId)}/run</code> with <code>{}</code> (uses the schedule's stored input). The Run is created with <code>trigger_source=schedule</code> and <code>trigger_ref=${esc(scheduleId)}</code>.</div>`
      : ''
  });
  if (!ok) return;
  const res = await api('POST', `/api/v1/schedules/${encodeURIComponent(scheduleId)}/run`, { body: {} });
  if (!res.ok) { showErrorModal(res, { title: 'Manual schedule run failed' }); return; }
  const data = res.data || {};
  const run = data.run || {};
  toast(data.duplicate ? `Idempotent replay: existing Run ${run.run_id || ''}` : `Run created: ${run.run_id || ''} (${run.status || 'pending'})`, 'success');
  if (state.view === 'schedules') loadSchedules(true);
}

async function openScheduleEvents(scheduleId, schedule) {
  showModal({
    title: `Scheduler Events — ${schedule && schedule.name ? schedule.name : scheduleId}`,
    subtitle: 'GET /api/v1/schedules/{schedule_id}/events',
    size: 'lg',
    body: '<div class="loading">Loading events…</div>',
    onMount: async (body) => {
      const res = await api('GET', `/api/v1/schedules/${encodeURIComponent(scheduleId)}/events?limit=200`);
      if (!res.ok) { body.innerHTML = errorBoxHtml(errorOf(res), 'Failed to load scheduler events'); return; }
      const items = (res.data && res.data.items) || [];
      if (!items.length) { body.innerHTML = '<div class="table-empty">No scheduler events yet</div>'; return; }
      body.innerHTML = `<div class="table-wrap"><table class="table">
        <thead><tr><th>ID</th><th>Time</th><th>Event type</th><th>Detail</th></tr></thead>
        <tbody>${items.map(ev => `<tr>
          <td class="mono">${esc(String(ev.id))}</td>
          <td class="nowrap small">${esc(fmtDate(ev.created_at))}</td>
          <td><span class="chip">${esc(ev.event_type)}</span>
            ${ev.event_type === 'SCHEDULE_RETRY' && ev.detail?.retry_at ? `Retry: ${esc(fmtDate(new Date(ev.detail.retry_at * 1000).toISOString()))}` : ''}
            ${ev.event_type === 'SCHEDULE_DISABLED_ERROR' ? 'Fix configuration and enable schedule' : ''}</td>
          <td><div class="small mono">${ev.detail ? esc(JSON.stringify(ev.detail)) : '-'}</div></td>
        </tr>`).join('')}</tbody></table></div>`;
    }
  });
}

async function handleScheduleToggle(scheduleId, enable) {
  const res = await api('POST', `/schedules/${encodeURIComponent(scheduleId)}/${enable ? 'enable' : 'disable'}`, { body: {} });
  if (res.ok) { toast(enable ? 'Schedule enabled' : 'Schedule disabled', 'success'); loadSchedules(true); }
  else showErrorModal(res, { title: enable ? 'Failed to enable schedule' : 'Failed to disable schedule' });
}

async function handleScheduleDelete(scheduleId, schedule) {
  const ok = await confirmModal({
    title: 'Delete Schedule', confirmText: 'Delete', danger: true,
    message: `Delete schedule ${schedule && schedule.name ? schedule.name : scheduleId} ?`,
    detailHtml: schedule ? `<div class="hint-box">Cron: <code>${esc(schedule.cron_expression)}</code> (${esc(schedule.timezone)}), task <code>${esc(schedule.task_id)}@${esc(schedule.task_version)}</code>. No new Runs will be triggered after deletion; existing Runs will not be affected.</div>` : ''
  });
  if (!ok) return;
  const res = await api('DELETE', `/schedules/${encodeURIComponent(scheduleId)}`);
  if (res.ok) { toast('Schedule deleted', 'success'); loadSchedules(true); }
  else showErrorModal(res, { title: 'Failed to delete schedule' });
}

async function openScheduleModal(schedule) {
  const isEdit = !!schedule;
  const tasksRes = await fetchAllPages('/tasks', 500, 4);
  const tasks = tasksRes.items || [];
  const taskSel = buildTaskVersionSelectHtml(tasks, isEdit ? schedule.task_id : null, isEdit ? schedule.task_version : null);
  let browserTz = 'UTC';
  try { browserTz = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'; } catch (e) { /* ignore */ }
  const tzDefault = isEdit ? schedule.timezone : (browserTz || 'UTC');
  const inputText = isEdit ? JSON.stringify(schedule.input || {}, null, 2) : '{}';
  const tzList = ['UTC', 'Asia/Shanghai', 'Asia/Hong_Kong', 'Asia/Tokyo', 'Asia/Singapore', 'Europe/London', 'Europe/Berlin', 'America/New_York', 'America/Los_Angeles'];
  const cronPresets = [['Every minute', '*/1 * * * *'], ['Every 5 minutes', '*/5 * * * *'], ['Every 15 minutes', '*/15 * * * *'], ['Every hour', '0 * * * *'], ['Every day 09:00', '0 9 * * *']];
  showModal({
    title: isEdit ? 'Edit Schedule' : 'New Schedule', subtitle: isEdit ? schedule.schedule_id : 'Cron Schedule -> Published Task Version', size: 'lg',
    body: `
      ${taskSel.empty ? '<div class="alert warn"><div>No bindable Task versions. First create and publish a Task that allows <code>schedule</code> to trigger it. Deprecated (offline) versions are not listed.</div></div>' : ''}
      <div class="form-grid">
        <div class="field">
          <label>Name name</label>
          <input class="input" id="schedName" placeholder="e.g.  Scheduled report" value="${esc(isEdit ? (schedule.name || '') : '')}">
        </div>
        <div class="field">
          <label>Binding Task version (must be published and allow schedule  trigger)</label>
          ${taskSel.html}
        </div>
        <div class="field">
          <label>Cron expression cron_expression (5 fields: minute hour day month weekday)</label>
          <input class="input mono" id="schedCron" placeholder="*/5 * * * *" value="${esc(isEdit ? schedule.cron_expression : '*/5 * * * *')}" spellcheck="false">
          <div class="row wrap gap-6" style="margin-top:4px">${cronPresets.map(([label, expr]) => `<button class="btn ghost sm" data-cron-preset="${esc(expr)}" type="button">${esc(label)}</button>`).join('')}</div>
          <div class="row gap-6" style="margin-top:6px">
            <button class="btn ghost sm" id="schedPreviewBtn" type="button" title="POST /api/v1/cron/preview">Preview next 5 fires</button>
            <span id="schedPreviewMsg" class="small muted"></span>
          </div>
          <div id="schedPreviewOut" class="mt-6"></div>
        </div>
        <div class="field">
          <label>Timezone (IANA name)</label>
          <input class="input mono" id="schedTz" list="tzList" value="${esc(tzDefault)}" spellcheck="false">
          <datalist id="tzList">${tzList.map(t => `<option value="${esc(t)}"></option>`).join('')}</datalist>
          <div class="hint">Common: UTC, Asia/Shanghai, Asia/Hong_Kong; unknown timezone returns 422 <code>SCHEDULE_INVALID</code>.</div>
        </div>
        <div class="field">
          <label>misfire_policy</label>
          <select class="select" id="schedMisfire">
            <option value="skip" ${(!isEdit || schedule.misfire_policy === 'skip') ? 'selected' : ''}>skip - skip missed runs</option>
            <option value="run_once" ${isEdit && schedule.misfire_policy === 'run_once' ? 'selected' : ''}>run_once - only catch up on the latest run</option>
          </select>
        </div>
        <div class="field">
          <label>overlap_policy</label>
          <select class="select" id="schedOverlap">
            <option value="skip" ${(!isEdit || schedule.overlap_policy === 'skip') ? 'selected' : ''}>skip - skip while the previous run is still active</option>
            <option value="allow" ${isEdit && schedule.overlap_policy === 'allow' ? 'selected' : ''}>allow - allow concurrent runs</option>
          </select>
        </div>
        <div class="field full">
          <label>Input JSON(input, must match the Task  input_schema)</label>
          <textarea class="textarea" id="schedInput" rows="6" spellcheck="false">${esc(inputText)}</textarea>
        </div>
        <div class="field full">
          <label>Enabled</label>
          <label class="check-label"><input type="checkbox" id="schedEnabled" ${isEdit ? (schedule.enabled ? 'checked' : '') : 'checked'}> Enable this schedule (when disabled, next_fire_at is null)</label>
        </div>
      </div>
      <div id="scheduleModalMsg" class="editor-msg"></div>
      <div class="modal-actions">
        <button class="btn ghost" data-cancel type="button">Cancel</button>
        <button class="btn primary" id="schedSaveBtn" type="button" ${taskSel.empty ? 'disabled' : ''}>${isEdit ? 'Save Changes' : 'Create Schedule'}</button>
      </div>`,
    onMount(body, close) {
      $('[data-cancel]', body).addEventListener('click', close);
      $$('[data-cron-preset]', body).forEach(btn => btn.addEventListener('click', () => {
        $('#schedCron', body).value = btn.getAttribute('data-cron-preset');
      }));
      const previewBtn = $('#schedPreviewBtn', body);
      previewBtn.addEventListener('click', async () => {
        const msgEl = $('#schedPreviewMsg', body);
        const outEl = $('#schedPreviewOut', body);
        msgEl.textContent = '';
        outEl.innerHTML = '';
        previewBtn.disabled = true;
        const res = await api('POST', '/api/v1/cron/preview', {
          body: { cron_expression: $('#schedCron', body).value.trim(), timezone: $('#schedTz', body).value.trim() || 'UTC', count: 5 },
          log: false
        });
        previewBtn.disabled = false;
        if (!res.ok) {
          outEl.innerHTML = errorBoxHtml(errorOf(res), 'Cron preview failed');
          return;
        }
        const times = (res.data && res.data.next_fire_times) || [];
        msgEl.textContent = res.data && res.data.truncated ? 'Truncated at the 5-year horizon' : '';
        outEl.innerHTML = `<div class="chip-row">${times.map(t => `<span class="chip mono" title="${esc(t)}">${esc(fmtDate(t))}</span>`).join('')}</div>`;
      });
      const saveBtn = $('#schedSaveBtn', body);
      saveBtn.addEventListener('click', async () => {
        const msgEl = $('#scheduleModalMsg', body);
        msgEl.innerHTML = '';
        let input;
        const rawInput = $('#schedInput', body).value.trim();
        if (rawInput) {
          try { input = JSON.parse(rawInput); } catch (e) {
            msgEl.innerHTML = `<div class="validation-box error"><div class="v-title">input JSON parse failed</div><div>${esc(e.message)}</div></div>`;
            return;
          }
        } else {
          input = {};
        }
        if (!input || typeof input !== 'object' || Array.isArray(input)) {
          msgEl.innerHTML = '<div class="validation-box error"><div class="v-title">input is invalid</div><div>Schedule input must be a JSON object (matching the input_schema)</div></div>';
          return;
        }
        const tv = splitTaskVersionValue($('#modalTaskVersion', body).value);
        const payload = {
          name: $('#schedName', body).value.trim(),
          cron_expression: $('#schedCron', body).value.trim(),
          timezone: $('#schedTz', body).value.trim(),
          task_id: tv.task_id,
          task_version: tv.version,
          input,
          enabled: $('#schedEnabled', body).checked,
          misfire_policy: $('#schedMisfire', body).value,
          overlap_policy: $('#schedOverlap', body).value
        };
        saveBtn.disabled = true;
        saveBtn.innerHTML = '<span class="spinner"></span> Saving...';
        const res = isEdit
          ? await api('PUT', `/schedules/${encodeURIComponent(schedule.schedule_id)}`, { body: payload })
          : await api('POST', '/schedules', { body: payload });
        saveBtn.disabled = false;
        saveBtn.textContent = isEdit ? 'Save Changes' : 'Create Schedule';
        if (res.ok) {
          toast(isEdit ? 'Schedule updated' : 'Schedule created', 'success');
          close();
          loadSchedules(true);
        } else {
          msgEl.innerHTML = errorBoxHtml(errorOf(res), 'Save failed');
        }
      });
    }
  });
}

document.addEventListener('click',e=>{
  const b=e.target.closest('[data-binding]');
  if(b){if(b.dataset.version)openTaskVersion(b.dataset.binding,b.dataset.version);else setView('tasks');}
});
