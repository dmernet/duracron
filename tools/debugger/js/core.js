/* DuraCron Debug Console - core utilities, API client, logging, modals */
'use strict';

const STORAGE_KEY = 'duracron_debug_console';
const ACTIVE_STATUSES = ['pending', 'running', 'waiting', 'cancelling'];
const TERMINAL_STATUSES = ['success', 'failed', 'cancelled', 'interrupted'];
const ALL_RUN_STATUSES = ['pending', 'running', 'waiting', 'cancelling', 'success', 'failed', 'cancelled', 'interrupted'];
const PLUGIN_STATUSES = ['uploaded', 'enabled', 'disabled', 'failed', 'uninstalled'];

const STATUS_LABELS = {
  pending: 'Pending', running: 'Running', waiting: 'Waiting', cancelling: 'Cancelling',
  success: 'Success', failed: 'Failed', cancelled: 'Cancelled', interrupted: 'Interrupted',
  enabled: 'Enabled', disabled: 'Disabled', uploaded: 'Uploaded', uninstalled: 'Uninstalled',
  available: 'Available', published: 'Published', draft: 'Draft', deprecated: 'Deprecated',
  ready: 'Ready', ok: 'OK', true: 'Yes'
};
const TRIGGER_LABELS = { api: 'API', webhook: 'Webhook', schedule: 'Schedule', subflow: 'Subflow', parallel: 'Parallel' };
const NODE_TYPE_LABELS = {
  start: 'Start', end: 'End', method: 'Method', 'condition.if': 'IF', 'condition.case': 'CASE',
  loop: 'Loop', parallel: 'Parallel', 'parallel.join': 'Join', subflow: 'Subflow', response: 'Response'
};

const SERVED_DEFAULT_URL = (typeof location !== 'undefined' && /^https?:$/.test(location.protocol) && location.origin && location.origin !== 'null')
  ? location.origin
  : 'http://localhost:8000';

const state = {
  baseUrl: SERVED_DEFAULT_URL,
  token: '',
  rememberToken: false,
  connected: false,
  reachable: false,
  conn: { healthOk: false, readyOk: false, authOk: false, readyChecks: {}, version: null, latencyMs: null, lastError: null, testAt: null },
  view: 'overview',
  autoRefreshMs: 2000,
  reqLog: [],
  reqSeq: 0,
  netOpen: false,
  netExpanded: new Set(),
  currentRefresh: null,
  refreshing: false,
  polling: false,
  lastUpdated: null,
  drawer: null,
  runsFilter: { status: '', task_id: '', trigger_source: '', run_id: '', page: 1, page_size: 20 },
  tasksDatalist: null,
  webhookHistory: [],
  webhookSelection: null,
  testsCache: null,
  theme: 'light'
};

/* ------------------------------------------------------------------ */
/* Icons                                                               */
/* ------------------------------------------------------------------ */
const ICON_PATHS = {
  overview: '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
  queue: '<path d="M4 6h16M4 12h16M4 18h10"/><circle cx="19" cy="18" r="2.5"/>',
  runs: '<circle cx="12" cy="12" r="9"/><path d="M10 8l6 4-6 4V8z"/>',
  tasks: '<rect x="4" y="3" width="16" height="18" rx="2"/><path d="M8 8h8M8 12h8M8 16h5"/>',
  builder: '<path d="M4 20l4-1 10-10-3-3L5 16l-1 4z"/><path d="M14 6l4 4"/><path d="M5 19h4"/>',
  methods: '<path d="M8 3h8l4 4v14H4V3h4z"/><path d="M9 12h6M9 16h6M9 8h3"/>',
  plugins: '<path d="M9 3h6v4a2 2 0 1 0 4 0h2v6h-4a2 2 0 1 0 0 4v4H9v-4a2 2 0 1 0-4 0H3V7h6a2 2 0 0 0 0-4z"/>',
  routes: '<circle cx="6" cy="18" r="2.5"/><circle cx="18" cy="6" r="2.5"/><path d="M8.5 18H14a4 4 0 0 0 4-4V8.5"/>',
  schedules: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  webhooks: '<path d="M12 3v6M5.6 7.5l4.2 4.2M18.4 7.5l-4.2 4.2"/><circle cx="12" cy="16" r="4"/>',
  database: '<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v6c0 1.7 3.6 3 8 3s8-1.3 8-3V5M4 11v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6"/>',
  api: '<path d="M8 9l-3 3 3 3M16 9l3 3-3 3M13.5 5l-3 14"/>',
  copy: '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h10"/>',
  refresh: '<path d="M20 11a8 8 0 0 0-14.3-4.9L4 8M4 4v4h4M4 13a8 8 0 0 0 14.3 4.9L20 16M20 20v-4h-4"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  upload: '<path d="M12 16V4M7 9l5-5 5 5M4 20h16"/>',
  download: '<path d="M12 4v12M7 11l5 5 5-5M4 20h16"/>',
  play: '<path d="M7 4l13 8-13 8V4z"/>',
  trash: '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6M14 11v6"/>',
  close: '<path d="M6 6l12 12M18 6L6 18"/>',
  chevron: '<path d="M9 6l6 6-6 6"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="M20 20l-4-4"/>',
  send: '<path d="M22 2L11 13M22 2l-7 20-4-9-9-4 20-7z"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/>',
  lock: '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2.5v2M12 19.5v2M2.5 12h2M19.5 12h2M5.3 5.3l1.4 1.4M17.3 17.3l1.4 1.4M18.7 5.3l-1.4 1.4M6.7 17.3l-1.4 1.4"/>',
  moon: '<path d="M20 14.5A8.5 8.5 0 1 1 9.5 4a6.5 6.5 0 0 0 10.5 10.5z"/>'
};

function icon(name, size = 16) {
  const path = ICON_PATHS[name] || ICON_PATHS.info;
  return `<svg viewBox="0 0 24 24" width="${size}" height="${size}" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${path}</svg>`;
}

/* ------------------------------------------------------------------ */
/* DOM & format helpers                                                */
/* ------------------------------------------------------------------ */
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

function esc(v) {
  if (v === null || v === undefined) return '';
  return String(v)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function fmtJson(v) {
  if (v === undefined) return 'undefined';
  try { return JSON.stringify(v, null, 2); } catch (e) { return String(v); }
}

function jsonHtml(value) {
  let raw;
  if (typeof value === 'string') {
    raw = value;
    // Pretty print if the string itself is JSON
    try { raw = JSON.stringify(JSON.parse(value), null, 2); } catch (e) { /* keep raw */ }
  } else {
    raw = JSON.stringify(value === undefined ? null : value, null, 2);
    if (raw === undefined) raw = 'null';
  }
  const re = /("(?:\\u[a-fA-F0-9]{4}|\\[^u]|[^\\"])*"\s*:?|\btrue\b|\bfalse\b|\bnull\b|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)/g;
  let out = '';
  let last = 0;
  let m;
  while ((m = re.exec(raw)) !== null) {
    out += esc(raw.slice(last, m.index));
    const t = m[0];
    let cls = 'jn';
    if (t.charAt(0) === '"') cls = /:\s*$/.test(t) ? 'jk' : 'js';
    else if (t === 'true' || t === 'false' || t === 'null') cls = 'jb';
    out += `<span class="${cls}">${esc(t)}</span>`;
    last = m.index + t.length;
  }
  out += esc(raw.slice(last));
  return out;
}

function jsonBlock(value, cls = '') {
  return `<pre class="json ${cls}">${jsonHtml(value)}</pre>`;
}

function shortId(id, n = 12) {
  if (!id) return '-';
  const s = String(id);
  return s.length > n ? s.slice(0, n) + '...' : s;
}

function badge(status, label) {
  const s = String(status === undefined || status === null ? 'unknown' : status).toLowerCase();
  const text = label || STATUS_LABELS[s] || status || '-';
  return `<span class="badge st-${esc(s)}"><i class="dot"></i>${esc(text)}</span>`;
}

function chip(text, cls = '') {
  return `<span class="chip ${cls}">${esc(text)}</span>`;
}

function triggerBadge(source) {
  const s = String(source || '').toLowerCase();
  return `<span class="chip">${esc(TRIGGER_LABELS[s] || source || '-')}</span>`;
}

function fmtDate(iso) {
  if (!iso) return '-';
  const d = new Date(iso);
  if (isNaN(d.getTime())) return String(iso);
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

function fmtTime(iso) {
  if (!iso) return '-';
  const d = new Date(iso);
  if (isNaN(d.getTime())) return String(iso);
  const p = (n) => String(n).padStart(2, '0');
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

function fmtShortTime(iso) {
  if (!iso) return '-';
  const d = new Date(iso);
  if (isNaN(d.getTime())) return String(iso);
  const p = (n) => String(n).padStart(2, '0');
  const now = new Date();
  const sameDay = d.toDateString() === now.toDateString();
  return sameDay ? `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}` : `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

function fmtDuration(ms) {
  if (ms === null || ms === undefined || isNaN(ms)) return '-';
  if (ms < 1000) return `${Math.max(0, Math.round(ms))} ms`;
  if (ms < 60000) return `${(ms / 1000).toFixed(2)} s`;
  const m = Math.floor(ms / 60000);
  const s = Math.round((ms % 60000) / 1000);
  return `${m}m ${s}s`;
}

function durBetween(startIso, endIso) {
  if (!startIso) return '-';
  const a = new Date(startIso).getTime();
  if (isNaN(a)) return '-';
  const b = endIso ? new Date(endIso).getTime() : Date.now();
  if (isNaN(b)) return '-';
  return fmtDuration(Math.max(0, b - a));
}

function relTime(iso) {
  if (!iso) return '-';
  const t = new Date(iso).getTime();
  if (isNaN(t)) return String(iso);
  const diff = t - Date.now();
  const abs = Math.abs(diff);
  const future = diff > 0;
  let text;
  if (abs < 2000) return future ? 'soon' : 'just now';
  if (abs < 60000) text = `${Math.floor(abs / 1000)} seconds`;
  else if (abs < 3600000) text = `${Math.floor(abs / 60000)} minutes`;
  else if (abs < 86400000) text = `${Math.floor(abs / 3600000)} hours`;
  else text = `${Math.floor(abs / 86400000)} days`;
  return future ? `${text} from now` : `${text} ago`;
}

function escapeSelector(s) {
  return String(s).replace(/["\\]/g, '\\$&');
}

/* ------------------------------------------------------------------ */
/* Stable DOM patching (used by live auto-refresh)                     */
/* ------------------------------------------------------------------ */
/* Auto-refresh used to rebuild whole subtrees with innerHTML even when the
   rendered markup was unchanged. Replacing identical HTML still tears down the
   nodes, which resets scroll offsets, restarts CSS animations (spinners),
   drops hover/focus, and makes the page visibly jump on every poll tick.
   patchHtml() rewrites the subtree only when its markup actually changed and
   preserves scroll positions of scrollable descendants plus focus/selection.
   renderHtml() writes unconditionally and keeps the cached markup in sync. */
const _htmlCache = new WeakMap();

function _htmlScrollPaths(root) {
  const list = [];
  const all = root.querySelectorAll('*');
  for (let i = 0; i < all.length; i++) {
    const n = all[i];
    if (!n.scrollTop && !n.scrollLeft) continue;
    const path = [];
    let p = n;
    while (p && p !== root) {
      const parent = p.parentElement;
      if (!parent) break;
      path.push(Array.prototype.indexOf.call(parent.children, p));
      p = parent;
    }
    list.push({ path: path.reverse(), top: n.scrollTop, left: n.scrollLeft });
  }
  return list;
}

function _htmlNodeAtPath(root, path) {
  let cur = root;
  for (let i = 0; i < path.length; i++) {
    const kids = cur.children;
    if (!kids || path[i] < 0 || path[i] >= kids.length) return null;
    cur = kids[path[i]];
  }
  return cur;
}

function patchHtml(el, html, opts) {
  if (!el) return false;
  const force = !!(opts && opts.force);
  if (!force && _htmlCache.get(el) === html) return false;
  const active = document.activeElement;
  const keepFocus = (active && active !== el && el.contains(active) && active.id) ? {
    id: active.id,
    start: typeof active.selectionStart === 'number' ? active.selectionStart : null,
    end: typeof active.selectionEnd === 'number' ? active.selectionEnd : null
  } : null;
  const scrolls = _htmlScrollPaths(el);
  const selfTop = el.scrollTop;
  const selfLeft = el.scrollLeft;
  el.innerHTML = html;
  _htmlCache.set(el, html);
  if (selfTop) el.scrollTop = selfTop;
  if (selfLeft) el.scrollLeft = selfLeft;
  for (let i = 0; i < scrolls.length; i++) {
    const s = scrolls[i];
    const n = _htmlNodeAtPath(el, s.path);
    if (!n) continue;
    if (s.top) n.scrollTop = s.top;
    if (s.left) n.scrollLeft = s.left;
  }
  if (keepFocus) {
    const n = document.getElementById(keepFocus.id);
    if (n && el.contains(n)) {
      try {
        n.focus({ preventScroll: true });
        if (keepFocus.start !== null && n.setSelectionRange) {
          n.setSelectionRange(keepFocus.start, keepFocus.end === null ? keepFocus.start : keepFocus.end);
        }
      } catch (e) { /* ignore */ }
    }
  }
  return true;
}

function renderHtml(el, html) {
  if (!el) return;
  el.innerHTML = html;
  _htmlCache.set(el, html);
}

function clearHtmlCache(el) {
  if (el) _htmlCache.delete(el);
}

/* ------------------------------------------------------------------ */
/* Toast, clipboard, download                                          */
/* ------------------------------------------------------------------ */
function toast(message, type = 'info', timeout = 3400) {
  const root = $('#toasts');
  if (!root) return;
  const el = document.createElement('div');
  el.className = `toast ${type}`;
  const icons = { success: '✓', error: '!', warn: '!', info: 'i' };
  el.innerHTML = `<span class="strong">${esc(icons[type] || 'i')}</span><span class="toast-msg">${esc(message)}</span>`;
  root.appendChild(el);
  setTimeout(() => {
    el.style.transition = 'opacity .2s, transform .2s';
    el.style.opacity = '0';
    el.style.transform = 'translateY(-4px)';
    setTimeout(() => el.remove(), 220);
  }, timeout);
}

async function copyText(text, okMessage = 'Copied to clipboard') {
  const value = String(text);
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(value);
      toast(okMessage, 'success', 1800);
      return true;
    }
  } catch (e) { /* fallback below */ }
  try {
    const ta = document.createElement('textarea');
    ta.value = value;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand('copy');
    ta.remove();
    toast(ok ? okMessage : 'Copy failed; please select and copy manually', ok ? 'success' : 'warn', 1800);
    return ok;
  } catch (e) {
    toast('Copy failed; please select and copy manually', 'warn');
    return false;
  }
}

function downloadBlob(filename, blob) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1500);
}

function downloadJson(filename, obj) {
  downloadBlob(filename, new Blob([JSON.stringify(obj, null, 2)], { type: 'application/json' }));
}

/* ------------------------------------------------------------------ */
/* Preferences                                                         */
/* ------------------------------------------------------------------ */
function normalizeBaseUrl(raw) {
  let s = String(raw || '').trim();
  if (!s) return '';
  if (!/^https?:\/\//i.test(s)) s = 'http://' + s;
  return s.replace(/\/+$/, '');
}

function baseUrl() {
  return normalizeBaseUrl(state.baseUrl);
}

function fullWebhookUrl(route) {
  const p = route.webhook_path || ('/webhooks/' + route.path);
  return baseUrl() + p;
}

/* ------------------------------------------------------------------ */
/* HTTP client & request log                                           */
/* ------------------------------------------------------------------ */
function parseEnvelope(json) {
  if (json && typeof json === 'object' && !Array.isArray(json) && typeof json.success === 'boolean' && 'data' in json && 'error' in json) {
    return json;
  }
  return null;
}

function formatReqBodyForLog(body, headers) {
  if (body === undefined) return null;
  const ct = (headers['Content-Type'] || headers['content-type'] || '').toLowerCase();
  if (typeof body === 'string') {
    if (ct.includes('json')) {
      try { return JSON.stringify(JSON.parse(body), null, 2); } catch (e) { return body; }
    }
    return body;
  }
  return String(body);
}

async function transport(method, path, opts = {}) {
  const methodU = String(method || 'GET').toUpperCase();
  const hdrs = Object.assign({}, opts.headers || {});
  const useAuth = opts.auth !== false;
  if (useAuth && state.token) hdrs['Authorization'] = 'Bearer ' + state.token;
  let body;
  let logReqBody = null;
  if (opts.formData) {
    body = opts.formData;
    logReqBody = '[multipart/form-data upload]';
  } else if (opts.body !== undefined) {
    if (typeof opts.body === 'string' && opts.rawBody) {
      body = opts.body;
    } else {
      body = JSON.stringify(opts.body);
      if (!hdrs['Content-Type'] && !hdrs['content-type']) hdrs['Content-Type'] = 'application/json';
    }
    logReqBody = formatReqBodyForLog(body, hdrs);
  }
  let url;
  if (opts.absoluteUrl) url = opts.absoluteUrl;
  else url = baseUrl() + path;
  const logHdrs = Object.assign({}, hdrs);
  for (const key of Object.keys(logHdrs)) {
    if (key.toLowerCase() === 'x-duracron-resume-token') delete logHdrs[key];
  }
  if (logHdrs['Authorization']) logHdrs['Authorization'] = 'Bearer ***';
  if (logHdrs['authorization']) logHdrs['authorization'] = 'Bearer ***';

  const timeoutMs = opts.timeout || 20000;
  const controller = opts.controller;
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  const startedAt = performance.now();
  const res = {
    method: methodU, path, url, status: 0, ok: false, network: false,
    data: null, json: null, text: '', headers: {}, duration: 0,
    error: null, env: null, reqTime: Date.now()
  };

  try {
    const resp = await fetch(url, { method: methodU, headers: hdrs, body, signal: controller.signal, redirect:'error', mode: 'cors', cache: 'no-store' });
    res.duration = performance.now() - startedAt;
    res.status = resp.status;
    res.ok = resp.ok;
    const hdrsObj = {};
    resp.headers.forEach((v, k) => { hdrsObj[k.toLowerCase()] = v; });
    const capability=hdrsObj['x-duracron-resume-token'];
    delete hdrsObj['x-duracron-resume-token'];
    res.headers = hdrsObj;
    const mode=hdrsObj['x-duracron-stream-mode'] || (hdrsObj['content-type']?.startsWith('text/event-stream')?'sse':'');
    if(opts.live && resp.ok && resp.body && (mode || opts.live.mode!=='auto')){
      clearTimeout(timer);
      res.live=true;
      await opts.live.consume(resp,mode||opts.live.mode,capability,controller,res.duration);
      return res;
    }
    if(opts.live?.resume===true){clearTimeout(timer);return res;}
    if(opts.binary && resp.ok)res.blob=await resp.blob();
    const text = res.blob?'':await resp.text();
    res.text = text;
    let json = null;
    if (text) { try { json = JSON.parse(text); } catch (e) { json = null; } }
    res.json = json;
    const env = parseEnvelope(json);
    res.env = env;
    if (env) {
      res.data = env.data;
      if (env.success === false) {
        res.error = env.error || { code: 'HTTP_' + resp.status, message: 'Request failed', details: [] };
      }
    } else {
      res.data = json !== null ? json : text;
      if (!resp.ok) {
        res.error = { code: 'HTTP_' + resp.status, message: (text || resp.statusText || 'Request failed').slice(0, 400), details: [] };
      }
    }
  } catch (e) {
    clearTimeout(timer);
    res.duration = performance.now() - startedAt;
    res.network = true;
    res.error = {
      code: 'NETWORK_ERROR',
      message: e && e.name === 'AbortError' ? `Request timeout (${timeoutMs} ms)` : (e && e.message ? e.message : 'Network request failed'),
      details: [{ hint: 'Make sure the instance is running and the URL is correct. The Tools console on port 8080 proxies the API without CORS; a page opened from file:// needs ENGINE_CORS_ORIGINS configured' }]
    };
  }

  clearTimeout(timer);
  if(!opts.current())throw new ExpiredRequest();
  if(res.network)res.ok=false;
  if(path.startsWith('/methods?') && !path.includes('page_size=1&') && Array.isArray(res.data?.items))wb.methods=Array.from(new Map([...wb.methods,...res.data.items].map(m=>[JSON.stringify([m.method_id,m.version]),m])).values());
  {
    logRequest({background:opts.log===false,source:opts.source,custom:opts.custom||opts.absoluteUrl,
      method: methodU, path, url,
      status: res.status, ok: res.ok, network: res.network, duration: res.duration,
      error: res.error, reqBody: logReqBody, reqHeaders: logHdrs,
      resBody: res.text ? res.text : null, resHeaders: res.headers
    });
  }
  return res;
}

function api(method, path, opts = {}) {
  return request(method, path, Object.assign({}, opts, { log: opts.log !== undefined ? opts.log : true }));
}

function errorOf(res) {
  if (!res) return { code: 'UNKNOWN', message: 'Unknown error', details: [] };
  if (res.error) return res.error;
  if (!res.ok) return { code: 'HTTP_' + res.status, message: res.text ? String(res.text).slice(0, 300) : 'Request failed', details: [] };
  return null;
}

function logRequest(entry) {
  entry=cleanEntry(entry);
  const item = Object.assign({ id: ++state.reqSeq, ts: Date.now() }, entry);
  state.reqLog.push(item);
  item.size=JSON.stringify(item).length*2;
  while(state.reqLog.length>200||state.reqLog.reduce((s,x)=>s+x.size,0)>5000000)state.netExpanded.delete(state.reqLog.shift().id);
  renderNetDock();
}

function netEntryHtml(it) {
  const codeClass = it.network ? 'err' : (it.ok ? 'ok' : 'err');
  const codeText = it.network ? 'ERR' : (it.status || '-');
  const open = state.netExpanded.has(it.id) ? ' open' : '';
  const detail = state.netExpanded.has(it.id) ? `
    <tr class="net-detail-row"><td colspan="5"><div class="net-detail">
      <div class="small muted mono" style="margin-bottom:6px">${esc(it.source)} · ${esc(it.method)} ${esc(it.url)} <button class="btn sm" data-compose="${it.id}">Open in composer</button></div>
      <div class="json-inline-meta">${esc(fmtTime(new Date(it.ts).toISOString()))} | ${esc(fmtDuration(it.duration))}${it.error ? ' | ' + esc(it.error.code + ': ' + it.error.message) : ''}</div>
      ${it.reqHeaders ? `<div class="kv-label">Request headers</div>${jsonBlock(it.reqHeaders, 'short')}` : ''}
      ${it.reqBody !== null && it.reqBody !== undefined ? `<div class="kv-label" style="margin-top:8px">Request body</div>${jsonBlock(it.reqBody, 'short')}` : ''}
      <div class="kv-label" style="margin-top:8px">Response headers</div>${jsonBlock(it.resHeaders || {}, 'short')}
      <div class="kv-label" style="margin-top:8px">Response body</div>${it.resBody ? jsonBlock(it.resBody, 'short') : '<div class="muted small">(empty)</div>'}
    </div></td></tr>` : '';
  return `<tr class="net-entry net-row${open}" data-net-id="${it.id}">
    <td class="net-time">${esc(fmtTime(new Date(it.ts).toISOString()))}</td>
    <td class="net-method">${esc(it.method)}</td>
    <td class="net-code ${codeClass}">${esc(String(codeText))}</td>
    <td class="net-path">${esc(it.path)}</td>
    <td class="net-dur">${esc(fmtDuration(it.duration))}</td>
  </tr>${detail ? detail.replace('net-detail-row', 'net-detail-row' + open) : ''}`;
}

function renderNetDock() {
  const count = state.reqLog.length;
  const countEl = $('#netCount');
  if (countEl) countEl.textContent = String(count);
  const lastEl = $('#netLast');
  if (lastEl) {
    const last = state.reqLog[count - 1];
    if (!last) lastEl.textContent = 'No requests yet';
    else {
      const code = last.network ? 'ERR' : last.status;
      lastEl.textContent = `${last.method} ${last.path} -> ${code} | ${fmtDuration(last.duration)}`;
    }
  }
  const bodyEl = $('#netBody');
  if (!bodyEl) return;
  const q=$('#dockFilter').value.toLowerCase();
  const matches=x=>JSON.stringify(x).toLowerCase().includes(q);
  let html;
  if(wb.section==='Network'){
    const rows=state.reqLog.filter(x=>(!x.background||$('#background').checked)&&matches(x)).reverse().map(netEntryHtml).join('');
    html=rows?`<table class="net-table"><tbody>${rows}</tbody></table>`:'';
  }else if(wb.section==='Console')html=wb.logs.filter(matches).reverse().map(x=>`<p>${esc([x.time,x.level,x.source,x.message].join(' · '))}</p>`).join('');
  else if(wb.section==='Problems')html=wb.tabs.flatMap(t=>(t.problems||[]).filter(matches).map(p=>`<button class="btn" data-problem="${t.id}">${esc(t.label+' · '+p)}</button>`)).join('');
  else html=state.drawer?.data?.events.items.filter(matches).map(x=>`<button class="btn" data-execution="${esc(x.execution_id||x.node_id||'')}">${esc([x.id,x.event_type,x.node_id].join(' · '))}</button>`).join('')||'Open a Run to inspect events';
  patchHtml(bodyEl,html||'<div class="table-empty">No matching entries</div>');
}

function bindNetDock() {
  const dock = $('#netdock');
  const toggle = () => {
    state.netOpen = !state.netOpen;
    dock.classList.toggle('open', state.netOpen);sizePanels();persistWorkspace();
  };
  $('#netToggle').addEventListener('click', toggle);
  $('#netClear').addEventListener('click', () => {
    state.reqLog = [];wb.logs=[];
    state.netExpanded.clear();
    renderNetDock();
  });
  $('#netBody').addEventListener('click', (e) => {
    const entry = e.target.closest('.net-entry');
    if (!entry) return;
    const id = Number(entry.getAttribute('data-net-id'));
    if (state.netExpanded.has(id)) state.netExpanded.delete(id); else state.netExpanded.add(id);
    // Re-render just this entry to avoid losing others' state
    const item = state.reqLog.find(x => x.id === id);
    if (!item) return;
    const temp = document.createElement('tbody');
    temp.innerHTML = netEntryHtml(item);
    const newRow = temp.firstElementChild;
    const detailRow = temp.children[1];
    const oldDetail = entry.nextElementSibling && entry.nextElementSibling.classList.contains('net-detail-row') ? entry.nextElementSibling : null;
    entry.classList.toggle('open', state.netExpanded.has(id));
    if (state.netExpanded.has(id)) {
      if (!oldDetail && detailRow) entry.after(detailRow);
    } else if (oldDetail) oldDetail.remove();
    // Remove any stray detail rows
    $$('.net-detail-row').forEach(r => { if (!r.previousElementSibling || !r.previousElementSibling.classList.contains('open')) r.remove(); });
  });
}

/* ------------------------------------------------------------------ */
/* Modal / confirm / drawer                                            */
/* ------------------------------------------------------------------ */
let activeModalClose = null;
let modalKeyHandler = null;

function showModal({ title, subtitle = '', body = '', size = 'md', onMount = null, onClose = null, closable = true }) {
  if (activeModalClose) {
    try { activeModalClose(true); } catch (e) { /* ignore */ }
  }
  const root = $('#modalRoot');
  root.innerHTML = `
    <div class="modal-backdrop" data-modal-backdrop></div>
    <div class="modal ${esc(size)}" role="dialog" aria-modal="true">
      <div class="modal-head">
        <div>
          <div class="modal-title">${esc(title)}</div>
          ${subtitle ? `<div class="modal-sub">${esc(subtitle)}</div>` : ''}
        </div>
        <button class="icon-close" data-modal-close type="button" aria-label="Close">×</button>
      </div>
      <div class="modal-body">${body}</div>
    </div>`;
  const previous=document.activeElement;
  const panel = $('.modal', root);
  let dirty=false;
  panel.addEventListener('input',e=>{if(e.target.type!=='search')dirty=true;});
  panel.addEventListener('keydown',e=>{
    if(e.key!=='Tab')return;
    const buttons=$$('button,input,textarea,select,a[href]',panel).filter(x=>!x.disabled&&x.offsetWidth);
    if(e.shiftKey&&document.activeElement===buttons[0]){e.preventDefault();buttons.at(-1)?.focus();}
    else if(!e.shiftKey&&document.activeElement===buttons.at(-1)){e.preventDefault();buttons[0]?.focus();}
  });
  const backdrop = $('[data-modal-backdrop]', root);
  requestAnimationFrame(() => { backdrop.classList.add('open'); panel.classList.add('open'); });
  document.body.classList.add('modal-open');
  let closed = false;
  function close(fromOther = false) {
    if (closed) return;
    closed = true;
    if (activeModalClose === close) {
      activeModalClose = null;
      root.innerHTML = '';
      document.body.classList.remove('modal-open');
      if (modalKeyHandler) { document.removeEventListener('keydown', modalKeyHandler); modalKeyHandler = null; }
    }
    previous?.focus();
    if (!fromOther && onClose) onClose();
  }
  activeModalClose = close;
  if (closable) {
    $$('[data-modal-close]', root).forEach(el => el.addEventListener('click', () => {if(!dirty||confirm('Discard changes?'))close();}));
    backdrop.addEventListener('click', () => {if(!dirty||confirm('Discard changes?'))close();});
    modalKeyHandler = (e) => { if (e.key === 'Escape') { e.stopPropagation(); if(!dirty||confirm('Discard changes?'))close(); } };
    document.addEventListener('keydown', modalKeyHandler);
  }
  $('[data-modal-close]',panel).focus();
  if (onMount) onMount($('.modal-body', root), close, panel);
  return { close, body: $('.modal-body', root), panel };
}

function confirmModal({ title = 'Confirm action', message = '', detailHtml = '', confirmText = 'Confirm', cancelText = 'Cancel', danger = true }) {
  return new Promise((resolve) => {
    let decided = false;
    showModal({
      title, size: 'sm',
      body: `<div class="confirm-body">${message ? `<p>${esc(message)}</p>` : ''}${detailHtml || ''}</div>
        <div class="modal-actions">
          <button class="btn ghost" data-cancel type="button">${esc(cancelText)}</button>
          <button class="btn ${danger ? 'danger' : 'primary'}" data-ok type="button">${esc(confirmText)}</button>
        </div>`,
      onMount(body, close) {
        $('[data-cancel]', body).addEventListener('click', () => { decided = true; close(); resolve(false); });
        $('[data-ok]', body).addEventListener('click', () => { decided = true; close(); resolve(true); });
      },
      onClose() { if (!decided) resolve(false); }
    });
  });
}

function connectedBannerHtml() {
  return `<div class="alert error">
    <div>
      <div class="alert-title">Cannot connect to DuraCron instance (network error or CORS blocked)</div>
      <div>Make sure the instance is running locally, the URL is correct, and the browser is allowed to make cross-origin requests. With the Tools console, open <code>http://localhost:8080/</code> to use the same-origin proxy (no CORS setting needed). When this static page is opened directly, the browser sends <code>Origin: null</code> cross-origin requests, and DuraCron has CORS disabled by default. Set the environment variable <code>ENGINE_CORS_ORIGINS</code>:</div>
      <div class="mt-8">
        <div class="cmd">docker run -d --name duracron -p 8000:8000 -e ENGINE_CORS_ORIGINS='*' -v duracron_data:/app/data -v duracron_plugins:/app/plugins duracron<button class="btn ghost sm copy-btn" data-copy-text="docker run -d --name duracron -p 8000:8000 -e ENGINE_CORS_ORIGINS='*' -v duracron_data:/app/data -v duracron_plugins:/app/plugins duracron" type="button">Copy</button></div>
      </div>
      <div class="small muted mt-8">Stricter option: allow only the current page origin or <code>null</code>, for example <code>ENGINE_CORS_ORIGINS='null,http://localhost:5173'</code>. Restart DuraCron and refresh this page after changing it. If the browser asks for Local Network Access permission, allow it.</div>
    </div>
  </div>`;
}

function showErrorModal(resOrError, opts = {}) {
  const res = resOrError && resOrError.error !== undefined ? resOrError : null;
  const err = res ? errorOf(res) : (resOrError || { code: 'ERROR', message: 'Operation failed', details: [] });
  if (res && res.network) {
    showModal({
      title: opts.title || 'Connection failed', size: 'md',
      body: `<div class="alert error"><div><div class="alert-title">${esc(err.code)} | ${esc(err.message)}</div></div></div>
        ${connectedBannerHtml()}
        <div class="modal-actions"><button class="btn primary" data-modal-close2 type="button">Got it</button></div>`,
      onMount(body, close) {
        const btn = $('[data-modal-close2]', body);
        if (btn) btn.addEventListener('click', close);
        $$('.copy-btn', body).forEach(b => b.addEventListener('click', () => copyText(b.getAttribute('data-copy-text'))));
      }
    });
    return;
  }
  const details = err.details && (!Array.isArray(err.details) || err.details.length) ? err.details : null;
  const statusPart = res && res.status ? `HTTP ${res.status}` : '';
  const extra = res && res.status === 401
    ? '<div class="alert warn mt-12"><div>Management API returned 401. Enter the correct <code>ENGINE_ADMIN_TOKEN</code> at the top and test the connection again.</div></div>'
    : '';
  showModal({
    title: opts.title || 'Operation failed', size: 'md',
    subtitle: [statusPart, err.code].filter(Boolean).join(' | '),
    body: `<div class="alert error"><div><div class="alert-title">${esc(err.message || 'Request failed')}</div>
        ${err.code ? `<div class="small muted mt-8">Error code: <span class="error-code">${esc(err.code)}</span></div>` : ''}
      </div></div>
      ${extra}
      ${details ? `<div class="drawer-section"><div class="section-title">Error details</div>${jsonBlock(details, 'tall')}</div>` : ''}
      <div class="modal-actions">
        <button class="btn ghost" data-copy-err type="button">Copy error JSON</button>
        <button class="btn primary" data-close-err type="button">Close</button>
      </div>`,
    onMount(body, close) {
      $('[data-close-err]', body).addEventListener('click', close);
      $('[data-copy-err]', body).addEventListener('click', () => copyText(JSON.stringify({ status: res ? res.status : null, error: err }, null, 2), 'Error details copied'));
    }
  });
}

let activeDrawer = null;

function mountDrawer(html, opts = {}) {
  closeDrawer();
  const root = $('#drawerRoot');
  root.innerHTML = `<div class="drawer-backdrop" data-drawer-backdrop></div><aside class="drawer ${opts.className || ''}" role="dialog" aria-modal="true">${html}</aside>`;
  const backdrop = $('[data-drawer-backdrop]', root);
  const panel = $('.drawer', root);
  requestAnimationFrame(() => { backdrop.classList.add('open'); panel.classList.add('open'); });
  activeDrawer = { onClose: opts.onClose || null };
  backdrop.addEventListener('click', closeDrawer);
  $$('[data-close-drawer]', panel).forEach(el => el.addEventListener('click', closeDrawer));
  return panel;
}

function closeDrawer() {
  if (activeDrawer && activeDrawer.onClose) {
    const fn = activeDrawer.onClose;
    activeDrawer = null;
    try { fn(); } catch (e) { /* ignore */ }
  }
  const root = $('#drawerRoot');
  if (root) root.innerHTML = '';
}

/* ------------------------------------------------------------------ */
/* Connection testing & status UI                                      */
/* ------------------------------------------------------------------ */
function setConnPill(kind, text) {
  const pill = $('#connPill');
  const label = $('#connText');
  if (pill) pill.className = 'conn-pill ' + kind;
  if (label) label.textContent = text;
}

function updateConnUi() {
  const c = state.conn;
  if (!c.testAt) {
    setConnPill('disconnected', 'Disconnected');
    return;
  }
  if (!c.healthOk) { setConnPill('error', 'Connection failed'); return; }
  if (!c.readyOk) { setConnPill('warn', 'Instance not ready'); return; }
  if (!c.authOk) { setConnPill('warn', 'Token Invalid'); return; }
  setConnPill('ok', 'Connected');
}

function updateFootInfo() {
  const el = $('#footInfo');
  if (!el) return;
  const c = state.conn;
  if (state.connected) {
    el.className = 'foot-line live';
    el.textContent = `Connected | ${baseUrl().replace(/^https?:\/\//, '')}`;
  } else if (c.testAt && c.healthOk) {
    el.className = 'foot-line';
    el.textContent = 'Instance is reachable, but management API authentication failed';
  } else {
    el.className = 'foot-line';
    el.textContent = 'Not connected to an instance';
  }
}

async function testConnection(silent = false) {
  if(busy())return;
  let url;
  try{url=checkedUrl($('#baseUrl').value.trim());}catch{return toast('Use an absolute HTTP(S) URL without credentials, query or fragment','warn');}
  if(url!==profile().baseUrl){
    const name=prompt('New server — choose a unique profile name. Re-enter its token after switching.',new URL(url).host)?.trim();
    if(!name||name.length>64||wb.profiles.some(p=>p.name.toLowerCase()===name.toLowerCase()))return;
    const p=makeProfile(name,url);wb.profiles.push(p);
    if(!switchProfile(p.id)){wb.profiles.pop();return;}
  }
  const token=$('#adminToken').value.trim();
  if(state.connected||state.reachable){if(!switchProfile(wb.id))return;}
  state.token=$('#adminToken').value=token;
  savePrefs();wb.epoch++;wb.until=0;
  setConnPill('connecting','Connecting…');
  const health = await request('GET', '/healthz', { auth: false, probe:true, timeout: 6000, logLabel: 'GET /healthz' });
  const c = { healthOk: false, readyOk: false, authOk: false, readyChecks: {}, version: null, latencyMs: null, lastError: null, testAt: Date.now() };

  if (health.network || !health.ok) {
    c.lastError = errorOf(health);
    state.conn = c;
    state.reachable = false;
    state.connected = false;
    updateConnUi();
    updateFootInfo();
    if (!silent) {
      if (health.network) showErrorModal(health, { title: 'Connection failed' });
      else showErrorModal(health, { title: 'Connection failed' });
      toast('Cannot connect to instance', 'error');
    }
    if (state.view === 'overview') renderView('overview');
    return false;
  }
  c.healthOk = true;
  c.latencyMs = Math.round(health.duration);

  const ready = await request('GET', '/readyz', { auth: false, probe:true, timeout: 6000 });
  if (ready.ok && ready.data) {
    c.readyOk = true;
    c.readyChecks = ready.data.checks || {};
  } else {
    c.readyOk = false;
    c.lastError = errorOf(ready);
    if (ready.data && ready.data.checks) c.readyChecks = ready.data.checks;
  }

  const authProbe = await request('GET', '/tasks?page=1&page_size=1', { probe:true, timeout: 6000 });
  if (authProbe.ok) {
    c.authOk = true;
  } else if (authProbe.status === 401) {
    c.authOk = false;
    c.lastError = errorOf(authProbe);
  } else {
    c.authOk = false; c.lastError=errorOf(authProbe);
  }


  state.conn = c;
  state.reachable = true;
  state.connected = !!(c.healthOk && c.authOk);
  updateConnUi();
  updateFootInfo();

  if (!silent) {
    if (state.connected) toast(`Connected to | ${state.baseUrl}`, 'success');
    else if (!c.readyOk) toast('Instance is reachable but not ready; check /readyz', 'warn');
    else if (!c.authOk) toast('Instance is reachable, but management Token is invalid or missing (401)', 'warn');
  }
  paintProfiles();diagnostic(state.connected?'Info':'Error',state.connected?'Connected':'Connection failed');
  if(wb.active)renderView(wb.active.kind);
  return state.connected;
}

function disconnect(){switchProfile(wb.id);}

function bindCopyDelegation() {
  document.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-copy-text]');
    if (!btn) return;
    e.preventDefault();
    e.stopPropagation();
    copyText(btn.getAttribute('data-copy-text') || '');
  });
}

function bindTopbar() {
  $('#connectBtn').addEventListener('click', () => { testConnection(false); });
  $('#baseUrl').addEventListener('keydown', (e) => { if (e.key === 'Enter') testConnection(false); });
  $('#adminToken').addEventListener('keydown', (e) => { if (e.key === 'Enter') testConnection(false); });
  $('#toggleToken').addEventListener('click', () => {
    const input = $('#adminToken');
    input.type = input.type === 'password' ? 'text' : 'password';
  });
  $('#rememberToken').addEventListener('change', () => {
    if($('#rememberToken').checked&&!confirm('Store this token as plaintext in this browser?'))$('#rememberToken').checked=false;
    state.rememberToken = $('#rememberToken').checked;
    if(!state.rememberToken)writeStore(storageKey('token'));
    if (!state.rememberToken) {
      // Remove stored token immediately when unchecked
      savePrefs();
    } else {
      savePrefs();
    }
  });
  $('#themeBtn').addEventListener('click', () => {
    state.theme = state.theme === 'dark' ? 'light' : 'dark';
    applyTheme();
    savePrefs();
  });
}

function applyTheme() {
  const theme = state.theme === 'dark' ? 'dark' : 'light';
  document.documentElement.setAttribute('data-theme', theme);
  const btn = $('#themeBtn');
  if (btn) btn.innerHTML = icon(theme === 'dark' ? 'sun' : 'moon', 17);
}

function initCoreUi() {
  loadPrefs();
  $('#baseUrl').value = state.baseUrl;
  $('#adminToken').value = state.token || '';
  $('#rememberToken').checked = !!state.rememberToken;
  applyTheme();
  bindTopbar();
  bindNetDock();
  bindCopyDelegation();
  renderNetDock();
  updateConnUi();
  updateFootInfo();
}
