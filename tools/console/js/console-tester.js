/* DuraCron Console — native Request tester (merged Webhook + API tester, Postman style) */
'use strict';

const TESTER_STORE = 'duracron_console_tester_v1';
const TESTER_METHODS = ['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'];
const API_QUICK = [
  ['GET', '/healthz'], ['GET', '/readyz'], ['GET', '/tasks?page=1&page_size=20'],
  ['GET', '/runs?page=1&page_size=20'], ['GET', '/methods?page=1&page_size=50'],
  ['GET', '/plugins'], ['GET', '/routes'], ['GET', '/schedules'], ['GET', '/openapi.json']
];
const HEADER_PRESETS = [
  ['Authorization', 'Bearer '],
  ['Content-Type', 'application/json'],
  ['Idempotency-Key', '']
];

const tester = {
  req: null,
  history: [],
  routes: [],
  routesOk: null,
  route: null,
  tab: 'params',
  respTab: 'body',
  resp: null
};

function testerLoad() {
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem(TESTER_STORE) || '{}') || {}; } catch (e) { saved = {}; }
  const r = saved.req || {};
  tester.req = {
    method: TESTER_METHODS.includes(r.method) ? r.method : 'GET',
    url: typeof r.url === 'string' && r.url ? r.url : '/healthz',
    params: testerRows(r.params),
    headers: testerRows(r.headers),
    bodyMode: ['none', 'json', 'raw'].includes(r.bodyMode) ? r.bodyMode : 'none',
    body: typeof r.body === 'string' ? r.body : ''
  };
  tester.history = Array.isArray(saved.history) ? saved.history.slice(0, 50) : [];
}

function testerRows(v) {
  const rows = Array.isArray(v) ? v.filter(x => x && typeof x === 'object')
    .map(x => ({ key: String(x.key || ''), value: String(x.value || ''), on: x.on !== false })) : [];
  return rows.length ? rows : [{ key: '', value: '', on: true }];
}

function testerSave() {
  try {
    localStorage.setItem(TESTER_STORE, JSON.stringify({ req: tester.req, history: tester.history.slice(0, 50) }));
  } catch (e) { /* storage unavailable */ }
}

function parseUrlQuery(url) {
  const i = url.indexOf('?');
  if (i < 0) return { path: url, query: '' };
  return { path: url.slice(0, i), query: url.slice(i + 1) };
}

function queryToRows(query) {
  const rows = [];
  query.split('&').forEach(pair => {
    if (!pair) return;
    const j = pair.indexOf('=');
    const k = j < 0 ? pair : pair.slice(0, j);
    let v = j < 0 ? '' : pair.slice(j + 1);
    const dec = s => { try { return decodeURIComponent(s.replace(/\+/g, ' ')); } catch (e) { return s; } };
    rows.push({ key: dec(k), value: dec(v), on: true });
  });
  return rows.length ? rows : [{ key: '', value: '', on: true }];
}

function rowsToQuery(rows) {
  const enc = s => encodeURIComponent(String(s)).replace(/%20/g, '+');
  return rows.filter(r => r.on !== false && r.key.trim() !== '')
    .map(r => enc(r.key.trim()) + '=' + enc(r.value)).join('&');
}

function testerKvRows(container, list, onChange) {
  const render = () => {
    container.innerHTML = list.map((row, i) => `
      <div class="t-kv-row">
        <input type="checkbox" class="t-kv-on" data-i="${i}" ${row.on !== false ? 'checked' : ''} title="Enable">
        <input class="input mono t-kv-key" data-i="${i}" value="${esc(row.key)}" placeholder="Key" spellcheck="false" autocomplete="off">
        <input class="input mono t-kv-val" data-i="${i}" value="${esc(row.value)}" placeholder="Value" spellcheck="false" autocomplete="off">
        <button class="icon-btn t-kv-del" data-i="${i}" type="button" title="Remove" aria-label="Remove">${icon('close', 13)}</button>
      </div>`).join('');
  };
  const syncInput = (el) => {
    const row = list[Number(el.getAttribute('data-i'))];
    if (!row) return;
    if (el.classList.contains('t-kv-key')) row.key = el.value;
    else if (el.classList.contains('t-kv-val')) row.value = el.value;
  };
  container.oninput = (e) => {
    const el = e.target;
    if (el.classList.contains('t-kv-key') || el.classList.contains('t-kv-val')) { syncInput(el); onChange(); }
  };
  container.onchange = (e) => {
    const el = e.target;
    if (el.classList.contains('t-kv-on')) {
      const row = list[Number(el.getAttribute('data-i'))];
      if (row) row.on = el.checked;
      onChange();
    }
  };
  container.onclick = (e) => {
    const del = e.target.closest('.t-kv-del');
    if (del) { list.splice(Number(del.getAttribute('data-i')), 1); if (!list.length) list.push({ key: '', value: '', on: true }); render(); onChange(); }
  };
  render();
  return render;
}

function testerDefaultBody(path) {
  if (/inventory\/orders/i.test(path)) return JSON.stringify({ sku: 'SKU-001', delta: -1 }, null, 2);
  return '';
}

function testerStatusBadge(status, network) {
  if (network) return '<span class="t-badge t-err">NETWORK ERROR</span>';
  const s = Number(status || 0);
  const cls = s >= 200 && s < 300 ? 't-ok' : (s >= 400 && s < 500 ? 't-warn' : 't-err');
  return `<span class="t-badge ${cls}">HTTP ${esc(String(s))}</span>`;
}

function testerMethodTag(method) {
  const cls = METHOD_CLS[method] || 'head';
  return `<span class="t-method ${cls}">${esc(method)}</span>`;
}

const METHOD_CLS = { GET: 'get', POST: 'post', PUT: 'put', PATCH: 'patch', DELETE: 'del', HEAD: 'head', OPTIONS: 'head' };

function renderTesterView(root, key, route) {
  testerLoad();
  let prefilled = false;
  /* prefill from other pages (e.g. Routes "Test") */
  try {
    const prefill = JSON.parse(sessionStorage.getItem('duracron_tester_prefill') || 'null');
    if (prefill && typeof prefill === 'object') {
      prefilled = true;
      tester.resp = tester.route = null;
      if (prefill.method && TESTER_METHODS.includes(prefill.method)) tester.req.method = prefill.method;
      if (typeof prefill.url === 'string' && prefill.url) tester.req.url = prefill.url;
      if (typeof prefill.body === 'string') { tester.req.body = prefill.body; tester.req.bodyMode = prefill.bodyMode || 'json'; }
      sessionStorage.removeItem('duracron_tester_prefill');
    }
  } catch (e) { /* ignore */ }
  root.innerHTML = `<div class="page-head">
    <h1>Request tester</h1>
    <select class="select mono t-quick" id="tQuick" aria-label="Load an API preset">
      <option value="">API presets</option>
      ${API_QUICK.map(([m, p], i) => `<option value="${i}">${m} ${esc(p)}</option>`).join('')}
    </select>
  </div><div class="t-wrap">
    <aside class="t-side panel">
      <div class="t-side-tabs"><div class="seg t-side-seg">
        <button type="button" data-side="history" class="on">History</button>
        <button type="button" data-side="routes">Routes</button>
      </div></div>
      <div class="t-side-body" id="tSideBody"></div>
    </aside>
    <div class="t-main">
      <div class="panel t-request">
        <div class="t-urlbar">
          <select class="select t-method-sel" id="tMethod" aria-label="HTTP method">${TESTER_METHODS.map(m => `<option value="${m}">${m}</option>`).join('')}</select>
          <input class="input mono t-url" id="tUrl" aria-label="Request URL" value="${esc(tester.req.url)}" spellcheck="false" autocomplete="off" placeholder="/tasks?page=1 or /webhooks/orders">
          <button class="btn primary t-send" id="tSend" type="button">Send</button>
        </div>
        <div class="t-tabs">
          <button class="t-tab on" data-tab="params" type="button">Params</button>
          <button class="t-tab" data-tab="headers" type="button">Headers</button>
          <button class="t-tab" data-tab="body" type="button">Body</button>
        </div>
        <div class="t-tab-body" id="tTabBody"></div>
      </div>
      <div class="panel t-response"><div class="t-response-title">Response</div><div id="tRespPanel"></div></div>
    </div>
  </div>`;

  const methodSel = $('#tMethod', root);
  const urlInput = $('#tUrl', root);
  const tabBody = $('#tTabBody', root);
  const respPanel = $('#tRespPanel', root);
  const sideBody = $('#tSideBody', root);
  methodSel.value = tester.req.method;

  /* -------------------------------- sidebar -------------------------------- */
  let sideMode = 'history';
  function renderSide() {
    $$('.t-side-seg button', root).forEach(b => b.classList.toggle('on', b.getAttribute('data-side') === sideMode));
    if (sideMode === 'routes') return renderRoutesSide();
    const items = tester.history;
    if (!items.length) {
      sideBody.innerHTML = '<div class="t-empty"><b>No requests yet</b>Send a request to save it here.</div>';
      return;
    }
    sideBody.innerHTML = items.map((h, i) => `
      <button class="t-side-item" data-hist="${i}" type="button">
        <div class="t-side-line">${testerMethodTag(h.method)}<span class="t-side-url">${esc(h.url)}</span></div>
        <div class="t-side-sub">${h.network ? '<span class="t-mini t-err">ERR</span>' : `<span class="t-mini ${h.status >= 200 && h.status < 300 ? 't-ok' : h.status >= 400 ? 't-warn' : 't-err'}">${esc(String(h.status))}</span>`}
          <span>${esc(fmtDur(h.duration))}</span><span>${esc(relTime(new Date(h.ts).toISOString()))}</span></div>
      </button>`).join('');
  }
  function renderRoutesSide() {
    if (tester.routesOk === null) {
      sideBody.innerHTML = '<div class="t-empty">Loading routes…</div>';
      return;
    }
    if (!tester.routesOk) {
      sideBody.innerHTML = '<div class="t-empty">Failed to load routes.<br><button class="btn sm" id="tRetryRoutes" type="button">Retry</button></div>';
      const r = $('#tRetryRoutes', sideBody);
      if (r) r.onclick = loadRoutes;
      return;
    }
    if (!tester.routes.length) {
      sideBody.innerHTML = '<div class="t-empty">No webhook routes configured. Create one under Workflows → Routes, or type a path manually.</div>';
      return;
    }
    sideBody.innerHTML = tester.routes.map((r, i) => `
      <button class="t-side-item${tester.route && tester.route.route_id === r.route_id ? ' sel' : ''}${r.enabled ? '' : ' off'}" data-route="${i}" type="button">
        <div class="t-side-line">${testerMethodTag(r.http_method || 'POST')}<span class="t-side-url">${esc(r.webhook_path || '/webhooks/' + r.path)}</span></div>
        <div class="t-side-sub"><span class="t-route-name">${esc(r.name || r.route_id)}</span><span>${esc(r.task_id + '@' + r.task_version)}</span>${r.enabled ? '' : '<span class="t-mini t-warn">OFF</span>'}</div>
      </button>`).join('');
  }
  sideBody.onclick = (e) => {
    const hist = e.target.closest('[data-hist]');
    if (hist) {
      const h = tester.history[Number(hist.getAttribute('data-hist'))];
      if (!h || !h.req) return;
      Object.assign(tester.req, JSON.parse(JSON.stringify(h.req)));
      tester.route = null;
      tester.resp = null;
      methodSel.value = tester.req.method;
      urlInput.value = tester.req.url;
      renderTabs(false);
      testerSave();
      renderResponse();
      return;
    }
    const item = e.target.closest('[data-route]');
    if (item) applyRoute(tester.routes[Number(item.getAttribute('data-route'))]);
  };
  $$('.t-side-seg button', root).forEach(b => b.onclick = () => { sideMode = b.getAttribute('data-side'); renderSide(); });

  function applyRoute(r) {
    if (!r) return;
    tester.route = r;
    tester.req.method = r.http_method || 'POST';
    tester.req.url = r.webhook_path || ('/webhooks/' + r.path);
    if (tester.req.bodyMode !== 'none') tester.req.body = testerDefaultBody(tester.req.url);
    methodSel.value = tester.req.method;
    urlInput.value = tester.req.url;
    renderTabs(true);
    testerSave();
    renderSide();
    toast('Route loaded: ' + (r.name || r.route_id));
  }

  async function loadRoutes(silent) {
    if (!silent) { tester.routesOk = null; if (sideMode === 'routes') renderSide(); }
    const res = await fetchAll('/routes', 5);
    if (!root.isConnected) return;
    tester.routesOk = res.ok;
    tester.routes = res.ok ? res.items : [];
    renderSide();
  }

  /* --------------------------------- tabs ---------------------------------- */
  function renderTabs(force) {
    $$('.t-tab', root).forEach(b => b.classList.toggle('on', b.getAttribute('data-tab') === tester.tab));
    if (force) tester.req.params = queryToRows(parseUrlQuery(urlInput.value).query);
    if (tester.tab === 'params' || tester.tab === 'headers') {
      const params = tester.tab === 'params';
      const rows = tester.req[tester.tab];
      tabBody.innerHTML = `<div id="tRows"></div>
        <div class="t-kv-head">
          <button class="btn sm" id="${params ? 'tAddParam' : 'tAddHeader'}" type="button">${icon('plus', 12)} Add ${params ? 'parameter' : 'header'}</button>
          ${params ? '' : HEADER_PRESETS.map(([k], i) => `<button class="btn ghost sm mono" data-preset="${i}" type="button">${esc(k)}</button>`).join('')}
        </div>`;
      const container = $('#tRows', tabBody);
      const rerender = testerKvRows(container, rows, params ? syncParamsToUrl : testerSave);
      function addRow(key = '', value = '') {
        let index = key ? rows.findIndex(row => !row.key && !row.value) : -1;
        if (index < 0) index = rows.length;
        rows[index] = { key, value, on: true };
        rerender();
        testerSave();
        $$(key ? '.t-kv-val' : '.t-kv-key', container)[index].focus();
      }
      $('.t-kv-head button', tabBody).onclick = () => addRow();
      $$('[data-preset]', tabBody).forEach(b => b.onclick = () => addRow(...HEADER_PRESETS[Number(b.dataset.preset)]));
      return;
    }
    /* body tab */
    const bm = tester.req.bodyMode;
    let bodyArea;
    if (bm === 'none') {
      bodyArea = '<div class="t-empty t-body-empty">No request body.</div>';
    } else {
      const ph = bm === 'json' ? '{"input": {"message": "hello"}}' : 'raw payload';
      bodyArea = '<textarea class="textarea t-body" id="tBody" rows="' + (bm === 'json' ? 8 : 6) + '" spellcheck="false" placeholder="' + esc(ph) + '">' + esc(tester.req.body) + '</textarea>' +
        (bm === 'json' ? '<div class="t-hint" id="tJsonHint"></div>' : '');
    }
    tabBody.innerHTML = `<div class="t-body-head">
        <div class="seg">
          ${['none', 'json', 'raw'].map(m => `<button type="button" data-bm="${m}" class="${bm === m ? 'on' : ''}">${m === 'none' ? 'None' : m === 'json' ? 'JSON' : 'Raw'}</button>`).join('')}
        </div>
        ${bm !== 'none' ? '<button class="btn ghost sm" id="tBeautify" type="button"' + (bm === 'raw' ? ' hidden' : '') + '>Beautify</button>' : ''}
      </div>
      ${bodyArea}`;
    $$('.t-tab-body [data-bm]', root).forEach(b => b.onclick = () => {
      tester.req.bodyMode = b.getAttribute('data-bm');
      if (tester.req.bodyMode !== 'none' && !tester.req.body) tester.req.body = testerDefaultBody(urlInput.value);
      testerSave();
      renderTabs(false);
    });
    const bodyEl = $('#tBody', root);
    if (bodyEl) bodyEl.oninput = () => {
      tester.req.body = bodyEl.value;
      const hint = $('#tJsonHint', root);
      if (hint) {
        const p = parseJson(bodyEl.value);
        hint.textContent = bodyEl.value.trim() ? (p.ok ? 'Valid JSON' : 'Invalid JSON: ' + p.error) : '';
        hint.className = 't-hint' + (bodyEl.value.trim() && !p.ok ? ' bad' : '');
      }
      testerSave();
    };
    const beaut = $('#tBeautify', root);
    if (beaut) beaut.onclick = () => {
      const p = parseJson(tester.req.body);
      if (p.ok) { tester.req.body = JSON.stringify(p.value, null, 2); bodyEl.value = tester.req.body; testerSave(); }
      else toast('Not valid JSON: ' + p.error, 'bad');
    };
  }

  function syncParamsToUrl() {
    const { path } = parseUrlQuery(urlInput.value);
    const q = rowsToQuery(tester.req.params);
    urlInput.value = q ? path + '?' + q : path;
    tester.req.url = urlInput.value;
    testerSave();
  }

  $$('.t-tab', root).forEach(b => b.onclick = () => {
    if (tester.tab === 'params' && b.getAttribute('data-tab') !== 'params') tester.req.url = urlInput.value;
    tester.tab = b.getAttribute('data-tab');
    renderTabs(false);
    testerSave();
  });
  urlInput.oninput = () => {
    tester.req.url = urlInput.value;
    if (tester.route) { tester.route = null; renderSide(); }
    tester.req.params = queryToRows(parseUrlQuery(urlInput.value).query);
    if (tester.tab === 'params') renderTabs(false);
    testerSave();
  };
  urlInput.onkeydown = (e) => { if (e.key === 'Enter') { e.preventDefault(); send(); } };
  methodSel.onchange = () => { tester.req.method = methodSel.value; testerSave(); };
  const quick = $('#tQuick', root);
  quick.onchange = () => {
    if (!quick.value) return;
    const [m, path] = API_QUICK[Number(quick.value)];
    quick.value = '';
    tester.req.method = m;
    tester.req.url = path;
    methodSel.value = m;
    urlInput.value = tester.req.url;
    tester.route = null;
    renderTabs(true);
    renderSide();
    testerSave();
    urlInput.focus();
  };
  $('#tSend', root).onclick = send;

  /* ------------------------------- response -------------------------------- */
  function renderResponse() {
    const r = tester.resp;
    if (!r) {
      respPanel.innerHTML = `<div class="t-empty t-resp-empty">Send a request to see its status, headers and body.</div>`;
      return;
    }
    if (r.network) {
      respPanel.innerHTML = `<div class="t-resp-strip">${testerStatusBadge(0, true)}<span class="small muted">${esc(fmtDur(r.duration))}</span></div>
        <div class="t-callout"><b>${esc((r.error && r.error.message) || 'Network request failed')}</b>${esc((r.error && r.error.code) || 'NETWORK_ERROR')}</div>`;
      return;
    }
    const envelopeErr = r.json && typeof r.json === 'object' && r.json.success === false && r.json.error ? r.json.error : null;
    const isJson = r.json !== null && r.json !== undefined;
    let bodyHtml;
    if (!r.text) bodyHtml = '<div class="t-empty">(empty response body)</div>';
    else bodyHtml = `<pre class="code t-code">${esc(r.raw ? r.text : (isJson ? JSON.stringify(r.json, null, 2) : r.text))}</pre>`;
    const headersHtml = `<table class="t-hdr"><tbody>${Object.keys(r.headers || {}).map(k => `
      <tr><td class="mono">${esc(k)}</td><td class="mono">${esc(String(r.headers[k]))}</td></tr>`).join('') || '<tr><td class="muted">-</td></tr>'}</tbody></table>`;
    respPanel.innerHTML = `
      <div class="t-resp-strip">
        ${testerStatusBadge(r.status, false)}
        <span class="t-stat">${esc(fmtDur(r.duration))}</span>
        <span class="t-stat">${esc(String(r.size || new Blob([r.text || '']).size))} B</span>
        <span class="small muted">${esc(new Date(r.ts).toLocaleTimeString())}</span>
        ${r.headers && r.headers['content-type'] ? `<span class="chip mono">${esc(r.headers['content-type'])}</span>` : ''}
        <span class="spacer"></span>
        <div class="seg t-resp-tabs">
          <button type="button" data-rt="body" class="${tester.respTab === 'body' ? 'on' : ''}">Body</button>
          <button type="button" data-rt="headers" class="${tester.respTab === 'headers' ? 'on' : ''}">Headers</button>
        </div>
      </div>
      ${envelopeErr ? `<div class="t-callout"><b>${esc(envelopeErr.code || 'ERROR')} · ${esc(envelopeErr.message || '')}</b></div>` : ''}
      ${r.linkedRunId ? `<div class="t-linked">
        <span>Linked Run</span><span class="mono">${esc(shortId(r.linkedRunId, 20))}</span>
        ${r.linkedRunStatus ? statusDot(r.linkedRunStatus) : ''}
        <span class="spacer"></span>
        <button class="btn sm primary" data-open-run="${esc(r.linkedRunId)}" type="button">Open run</button>
      </div>` : ''}
      <div class="t-resp-body">${tester.respTab === 'headers' ? headersHtml : `<div class="t-pretty-seg">${isJson ? `<div class="seg"><button type="button" data-raw="0" class="${!r.raw ? 'on' : ''}">Pretty</button><button type="button" data-raw="1" class="${r.raw ? 'on' : ''}">Raw</button></div>` : ''}</div>${bodyHtml}`}</div>`;
    $$('.t-resp-tabs button', respPanel).forEach(b => b.onclick = () => { tester.respTab = b.getAttribute('data-rt'); renderResponse(); });
    $$('[data-raw]', respPanel).forEach(b => b.onclick = () => { r.raw = b.getAttribute('data-raw') === '1'; renderResponse(); });
    const open = respPanel.querySelector('[data-open-run]');
    if (open) open.onclick = () => openRunDrawer(open.getAttribute('data-open-run'));
  }

  /* --------------------------------- send ---------------------------------- */
  let sending = false;
  async function send() {
    if (sending) return;
    const url = tester.req.url = urlInput.value.trim();
    const method = tester.req.method;
    if (!url) { toast('Enter a request URL', 'bad'); return; }
    const sentRequest = JSON.parse(JSON.stringify(tester.req));
    const headers = {};
    tester.req.headers.forEach(h => {
      if (h.on !== false && h.key.trim()) headers[h.key.trim()] = h.value;
    });
    let bodyText;
    if (tester.req.bodyMode !== 'none' && tester.req.body.trim()) {
      bodyText = tester.req.body;
      if (!Object.keys(headers).some(k => k.toLowerCase() === 'content-type')) {
        headers['Content-Type'] = tester.req.bodyMode === 'json' ? 'application/json' : 'text/plain';
      }
    }
    /* Convenience: attach the profile token to management API paths unless the
       request sets its own Authorization header or targets a webhook. */
    const pathOnly = url.split('?')[0];
    if (state.token && !Object.keys(headers).some(k => k.toLowerCase() === 'authorization') && !pathOnly.startsWith('/webhooks/')) {
      headers['Authorization'] = 'Bearer ' + state.token;
    }
    const target = /^https?:\/\//i.test(url) ? url : state.baseUrl + (url.startsWith('/') ? url : '/' + url);
    const started = Date.now();
    const t0 = performance.now();
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 65000);
    const sendBtn = $('#tSend', root);
    sending = true;
    sendBtn.disabled = true;
    sendBtn.textContent = 'Sending…';
    let r;
    try {
      const resp = await fetch(target, {
        method,
        headers,
        body: bodyText !== undefined && !['GET', 'HEAD'].includes(method) ? bodyText : undefined,
        signal: ctrl.signal,
        cache: 'no-store'
      });
      const duration = performance.now() - t0;
      const text = await resp.text();
      const respHeaders = {};
      resp.headers.forEach((v, k) => { respHeaders[k] = v; });
      let json = null;
      if (text) { try { json = JSON.parse(text); } catch (e) { json = null; } }
      r = { status: resp.status, ok: resp.ok, network: false, duration, headers: respHeaders, text, json, size: new Blob([text]).size, ts: Date.now() };
    } catch (e) {
      const aborted = e && e.name === 'AbortError';
      r = { status: 0, ok: false, network: true, duration: performance.now() - t0, headers: {}, text: '', json: null, size: 0, ts: Date.now(), error: { code: aborted ? 'TIMEOUT' : 'NETWORK_ERROR', message: aborted ? 'Request timed out after 65 s' : 'Request failed (network error or CORS)' } };
    } finally {
      clearTimeout(timer);
      sending = false;
      sendBtn.disabled = false;
      sendBtn.textContent = 'Send';
    }
    if (!root.isConnected) return;

    /* linked run lookup for webhook requests (best effort) */
    if (r.ok && r.status >= 200 && r.status < 300 && pathOnly.startsWith('/webhooks/')) {
      try {
        const runsRes = await request('GET', '/runs?trigger_source=webhook&page=1&page_size=10');
        const items = runsRes.ok && runsRes.data && Array.isArray(runsRes.data.items) ? runsRes.data.items : [];
        const candidates = items.filter(x => new Date(x.created_at).getTime() >= started - 2000);
        let match = tester.route ? (candidates.find(x => x.trigger_ref === tester.route.route_id) || null) : null;
        if (!match && candidates.length) match = candidates[0];
        if (match) { r.linkedRunId = match.run_id; r.linkedRunStatus = match.status; }
      } catch (e) { /* ignore lookup errors */ }
    }

    tester.resp = r;
    tester.history.unshift({ ts: r.ts, method, url, status: r.status, network: r.network, duration: r.duration, size: r.size, req: sentRequest });
    if (tester.history.length > 50) tester.history.pop();
    testerSave();
    if (sideMode === 'history') renderSide();
    renderResponse();
    if (r.network) toast('Request failed: ' + ((r.error && r.error.message) || 'network error'), 'bad');
    else toast('HTTP ' + r.status + ' · ' + fmtDur(r.duration), r.ok ? 'ok' : '');
  }

  const initialParams = queryToRows(parseUrlQuery(tester.req.url).query);
  if (prefilled || rowsToQuery(tester.req.params) !== rowsToQuery(initialParams)) tester.req.params = initialParams;
  renderTabs(false);
  renderSide();
  renderResponse();
  loadRoutes(true);
}
