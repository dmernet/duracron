/* DuraCron Console — shared state, API client, tiny UI kit */
'use strict';

const STORE_KEY = 'duracron_console_v1';

const state = {
  baseUrl: '',
  token: '',
  remember: false,
  theme: 'light',
  autoRefresh: true,
  connected: false,
  ready: false,
  view: 'runs',
  lastPath: '',
  version: ''
};

/* ---------------------------------- utils --------------------------------- */
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
const esc = (v) => (v === null || v === undefined ? '' : String(v))
  .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  .replace(/"/g, '&quot;').replace(/'/g, '&#39;');

const ICONS = {
  runs: '<path d="M3 12h4l2.4-6 4.2 12 2.4-6H21"/>',
  tasks: '<rect x="4" y="4" width="16" height="16" rx="3"/><path d="M8.5 12.3l2.4 2.4 4.6-5.2"/>',
  more: '<circle cx="5.5" cy="12" r="1.3"/><circle cx="12" cy="12" r="1.3"/><circle cx="18.5" cy="12" r="1.3"/>',
  play: '<path d="M8 5.3v13.4L19 12z"/>',
  edit: '<path d="M4 20h4L19.2 8.8l-4-4L4 16v4z"/><path d="M13.6 6.4l4 4"/>',
  close: '<path d="M6 6l12 12M18 6L6 18"/>',
  chevron: '<path d="M9 6l6 6-6 6"/>',
  chevDown: '<path d="M6 9l6 6 6-6"/>',
  refresh: '<path d="M20 11a8 8 0 0 0-14.3-4.9L4 8M4 4v4h4M4 13a8 8 0 0 0 14.3 4.9L20 16M20 20v-4h-4"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="M20 20l-4-4"/>',
  copy: '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h10"/>',
  external: '<path d="M14 5h5v5M19 5l-8 8M10 5H6a2 2 0 0 0-2 2v11a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2v-4"/>',
  settings: '<path d="M4 7h9M17 7h3M4 17h3M11 17h9"/><circle cx="15" cy="7" r="2"/><circle cx="9" cy="17" r="2"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2.5v2M12 19.5v2M2.5 12h2M19.5 12h2M5.3 5.3l1.4 1.4M17.3 17.3l1.4 1.4M18.7 5.3l-1.4 1.4M6.7 17.3l-1.4 1.4"/>',
  moon: '<path d="M20.5 14.5A8.5 8.5 0 0 1 9.5 3.5a8.5 8.5 0 1 0 11 11z"/>',
  check: '<path d="M5 12.6l4.2 4.2L19 7.2"/>',
  alert: '<path d="M12 4l9 15.5H3L12 4z"/><path d="M12 10v4.2M12 17.2v.1"/>',
  clock: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 1.8"/>',
  back: '<path d="M19 12H5M11 6l-6 6 6 6"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  route: '<circle cx="6" cy="18.5" r="2"/><circle cx="18" cy="5.5" r="2"/><path d="M8.2 18.5H14a3.8 3.8 0 0 0 0-7.6h-4a3.8 3.8 0 0 1 0-7.6h5.8"/>',
  calendar: '<rect x="4" y="5" width="16" height="15" rx="2.5"/><path d="M4 10h16M8 3v4M16 3v4"/>',
  plugin: '<path d="M12 3l9 5-9 5-9-5 9-5z"/><path d="M3 12l9 5 9-5M3 16l9 5 9-5"/>',
  method: '<path d="M8 4H6a1 1 0 0 0-1 1v5l-2 2 2 2v5a1 1 0 0 0 1 1h2M16 4h2a1 1 0 0 1 1 1v5l2 2-2 2v5a1 1 0 0 1-1 1h-2"/>',
  terminal: '<path d="M5 7l5 5-5 5M13 17h6"/>',
  arrowRight: '<path d="M5 12h14M13 6l6 6-6 6"/>',
  grid: '<rect x="4" y="4" width="7" height="7" rx="1.5"/><rect x="13" y="4" width="7" height="7" rx="1.5"/><rect x="4" y="13" width="7" height="7" rx="1.5"/><rect x="13" y="13" width="7" height="7" rx="1.5"/>',
  list: '<path d="M8 6h12M8 12h12M8 18h12"/><circle cx="4" cy="6" r="1"/><circle cx="4" cy="12" r="1"/><circle cx="4" cy="18" r="1"/>',
  pulse: '<path d="M3 12h4l2.5-7 4 14 2.5-7H21"/>',
  chart: '<path d="M4 20V10M10 20V4M16 20v-7M22 20H2"/>',
  book: '<path d="M5 4h10a4 4 0 0 1 4 4v12H9a4 4 0 0 1-4-4V4z"/><path d="M5 16a4 4 0 0 1 4-4h10"/>',
  code: '<path d="M8 7l-5 5 5 5M16 7l5 5-5 5M13.5 4l-3 16"/>',
  download: '<path d="M12 4v11M7.5 11.5L12 16l4.5-4.5M4 19.5h16"/>',
  box: '<path d="M4 8l8-4 8 4v8l-8 4-8-4V8z"/><path d="M4 8l8 4 8-4M12 12v8"/>',
  lock: '<rect x="5" y="10" width="14" height="10" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3"/>',
  file: '<path d="M6 3h8l4 4v14H6V3z"/><path d="M14 3v4h4"/>',
  bell: '<path d="M6 17V11a6 6 0 0 1 12 0v6l2 2H4l2-2z"/><path d="M10 21h4"/>',
  db: '<ellipse cx="12" cy="6" rx="7" ry="3"/><path d="M5 6v6c0 1.7 3.1 3 7 3s7-1.3 7-3V6M5 12v6c0 1.7 3.1 3 7 3s7-1.3 7-3v-6"/>',
  webhook: '<path d="M9 15a4 4 0 1 1 4-4l4 6"/><circle cx="6" cy="18" r="2.2"/><circle cx="18" cy="18" r="2.2"/><path d="M8 17l3-5"/>',
  mcp: '<circle cx="6" cy="6" r="2.4"/><circle cx="18" cy="6" r="2.4"/><circle cx="12" cy="18" r="2.4"/><path d="M7.8 7.9l2.8 7.7M16.2 7.9l-2.8 7.7M8.4 6h7.2"/>',
  wrench: '<path d="M14.5 6.5a4 4 0 0 0-5.2 5.2L4 17v3h3l5.3-5.3a4 4 0 0 0 5.2-5.2l-2.4 2.4-2.6-2.6 2-2.8z"/>'
};

function icon(name, size = 16) {
  const body = ICONS[name] || ICONS.more;
  return `<svg viewBox="0 0 24 24" width="${size}" height="${size}" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${body}</svg>`;
}

function helpTip(text, right = false) {
  return `<span class="tip" tabindex="0" aria-label="Help">?<span class="tip-pop${right ? ' right' : ''}">${esc(text)}</span></span>`;
}

// Keep the interface English while respecting regional date order and clock preferences.
const region = new Intl.Locale(navigator.language).maximize().region || 'US';
const dateLocale = 'en-' + region;
const shortOptions = {month:'short', day:'numeric', hour:'numeric', minute:'2-digit'};
const shortStamp = new Intl.DateTimeFormat(dateLocale, shortOptions);
const yearStamp = new Intl.DateTimeFormat(dateLocale, {...shortOptions, year:'numeric'});
const fullStamp = new Intl.DateTimeFormat(dateLocale, {...shortOptions, year:'numeric', second:'2-digit', timeZoneName:'shortOffset'});

function fmtDate(iso, compact = false) {
  if (!iso) return '-';
  const d = new Date(iso);
  if (isNaN(d.getTime())) return String(iso);
  if (!compact) return fullStamp.format(d);
  return (d.getFullYear() === new Date().getFullYear() ? shortStamp : yearStamp).format(d);
}

function fmtShort(iso) {
  return fmtDate(iso, true);
}

function relTime(iso) {
  if (!iso) return '-';
  const t = new Date(iso).getTime();
  if (isNaN(t)) return String(iso);
  const s = Math.max(0, Math.floor((Date.now() - t) / 1000));
  if (s < 5) return 'just now';
  if (s < 60) return `${s} s ago`;
  if (s < 3600) return `${Math.floor(s / 60)} m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return `${Math.floor(s / 86400)} d ago`;
}

function fmtDur(ms) {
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
  return fmtDur(Math.max(0, b - a));
}

function shortId(id, n = 12) {
  if (!id) return '-';
  const s = String(id);
  return s.length > n ? s.slice(0, n) + '…' : s;
}

const RUN_STATUS = {
  pending: { label: 'Pending', cls: 'wait' },
  running: { label: 'Running', cls: 'run' },
  waiting: { label: 'Waiting', cls: 'wait' },
  cancelling: { label: 'Cancelling', cls: 'wait' },
  success: { label: 'Succeeded', cls: 'ok' },
  failed: { label: 'Failed', cls: 'bad' },
  cancelled: { label: 'Cancelled', cls: 'gray' },
  interrupted: { label: 'Interrupted', cls: 'bad' }
};
const ACTIVE_STATUSES = ['pending', 'running', 'waiting', 'cancelling'];
const TERMINAL_STATUSES = ['success', 'failed', 'cancelled', 'interrupted'];
const VERSION_STATUS = {
  draft: { label: 'Draft', cls: 'gray' },
  published: { label: 'Published', cls: 'ok' },
  deprecated: { label: 'Deprecated', cls: 'gray' }
};
const TRIGGER = { api: 'API', webhook: 'Webhook', schedule: 'Schedule', subflow: 'Subflow' };
const NODE_TYPE = {
  start: 'Start', end: 'End', method: 'Method', response: 'Response', loop: 'Loop', parallel: 'Parallel',
  'parallel.join': 'Join', subflow: 'Subflow', 'condition.if': 'If', 'condition.case': 'Case'
};

function statusDot(status, extra = '') {
  const meta = RUN_STATUS[status] || { label: status || 'Unknown', cls: 'gray' };
  const pulse = status === 'running' || status === 'cancelling' || status === 'pending' ? ' pulse' : '';
  return `<span class="st ${meta.cls}"><i class="${pulse}${extra}"></i>${esc(meta.label)}</span>`;
}

function versionStatus(status) {
  const meta = VERSION_STATUS[status] || { label: status || '-', cls: 'gray' };
  return `<span class="st ${meta.cls}"><i></i>${esc(meta.label)}</span>`;
}

function parseJson(text) {
  try { return { ok: true, value: JSON.parse(text), error: '' }; }
  catch (e) { return { ok: false, value: null, error: e && e.message ? e.message : 'JSON parse error' }; }
}

function jsonBlock(value) {
  let raw;
  if (typeof value === 'string') raw = value;
  else raw = JSON.stringify(value === undefined ? null : value, null, 2);
  return `<pre class="code">${esc(raw)}</pre>`;
}

/* ------------------------------- persistence ------------------------------ */
function loadPrefs() {
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem(STORE_KEY) || '{}') || {}; } catch (e) { saved = {}; }
  const served = (typeof location !== 'undefined' && /^https?:$/.test(location.protocol)) ? location.origin : 'http://localhost:8000';
  state.baseUrl = typeof saved.baseUrl === 'string' && saved.baseUrl ? saved.baseUrl : served;
  state.token = saved.remember && typeof saved.token === 'string' ? saved.token : '';
  state.remember = saved.remember === true;
  state.theme = saved.theme === 'dark' || saved.theme === 'light'
    ? saved.theme
    : (window.matchMedia && matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
  state.autoRefresh = saved.autoRefresh !== false;
}

function savePrefs() {
  const data = { baseUrl: state.baseUrl, remember: state.remember, token: state.remember ? state.token : '', theme: state.theme, autoRefresh: state.autoRefresh };
  try { localStorage.setItem(STORE_KEY, JSON.stringify(data)); } catch (e) { /* storage unavailable */ }
}

function applyTheme() {
  document.documentElement.setAttribute('data-theme', state.theme);
  const btn = $('#themeBtn');
  if (btn) btn.innerHTML = icon(state.theme === 'dark' ? 'sun' : 'moon', 16);
}

/* --------------------------------- network -------------------------------- */
async function request(method, path, opts = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), opts.timeout || 20000);
  
  const base = opts.baseUrl !== undefined ? opts.baseUrl : state.baseUrl;
  const token = opts.token !== undefined ? opts.token : state.token;
  const headers = {};
  if (opts.body !== undefined) headers['Content-Type'] = 'application/json';
  if (opts.auth !== false && token) headers['Authorization'] = 'Bearer ' + token;
  try {
    const resp = await fetch(base + path, {
      method, headers,
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
      signal: controller.signal, cache: 'no-store'
    });
    const text = await resp.text();
    let json = null;
    if (text) { try { json = JSON.parse(text); } catch (e) { json = null; } }
    const out = { ok: resp.ok, status: resp.status, network: false, data: null, error: null };
    if (json && typeof json === 'object' && !Array.isArray(json) && typeof json.success === 'boolean' && 'data' in json && 'error' in json) {
      out.data = json.data;
      if (json.success === false || !resp.ok) {
        out.ok = false;
        out.error = json.error || { code: 'HTTP_' + resp.status, message: 'Request failed', details: [] };
      }
    } else {
      out.data = json !== null ? json : text;
      if (!resp.ok) out.error = { code: 'HTTP_' + resp.status, message: (json && json.detail) || (text || 'Request failed').slice(0, 300), details: [] };
    }
    return out;
  } catch (e) {
    const aborted = e && e.name === 'AbortError';
    return { ok: false, status: 0, network: true, data: null, error: { code: aborted ? 'TIMEOUT' : 'NETWORK', message: aborted ? 'Request timed out' : 'Cannot reach the instance', details: [{ hint: e && e.message }] } };
  } finally {
    clearTimeout(timer);
  }
}

async function fetchAll(path, maxPages = 12) {
  const items = [];
  let page = 1;
  let total = Infinity;
  const sep = path.includes('?') ? '&' : '?';
  while (items.length < total && page <= maxPages) {
    const res = await request('GET', `${path}${sep}page=${page}&page_size=100`);
    if (!res.ok) return { ok: false, error: res.error, items };
    const data = res.data || {};
    const batch = Array.isArray(data.items) ? data.items : [];
    total = Number(data.total || batch.length);
    items.push(...batch);
    if (!batch.length) break;
    page += 1;
  }
  return { ok: true, items };
}

function errText(resOrErr) {
  const err = (resOrErr && resOrErr.error) ? resOrErr.error : (resOrErr || {});
  return { code: err.code || 'ERROR', message: err.message || 'Request failed', details: Array.isArray(err.details) ? err.details : [] };
}

function errorBox(resOrErr, title) {
  const err = errText(resOrErr);
  const details = err.details.length
    ? `<ul>${err.details.slice(0, 8).map(d => `<li>${esc(typeof d === 'string' ? d : (d.message || d.code || JSON.stringify(d)))}${d && d.code && d.message ? ` <code>${esc(d.code)}</code>` : ''}</li>`).join('')}</ul>`
    : '';
  return `<div class="err-box"><b>${esc(title || 'Operation failed')} · ${esc(err.code)}</b>${esc(err.message)}${details}</div>`;
}

/* --------------------------------- feedback ------------------------------- */
function toast(message, kind = '') {
  const root = $('#toasts');
  if (!root) return;
  const el = document.createElement('div');
  el.className = 'toast' + (kind ? ' ' + kind : '');
  el.textContent = message;
  root.appendChild(el);
  setTimeout(() => el.remove(), 3200);
}

async function copyText(text, okMessage = 'Copied') {
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(String(text));
      toast(okMessage);
      return;
    }
  } catch (e) { /* fall through */ }
  try {
    const ta = document.createElement('textarea');
    ta.value = String(text);
    ta.style.cssText = 'position:fixed;opacity:0';
    document.body.appendChild(ta);
    ta.select();
    document.execCommand('copy');
    ta.remove();
    toast(okMessage);
  } catch (e) {
    toast('Copy failed. Copy the text manually.', 'bad');
  }
}

/* ---------------------------------- modal --------------------------------- */
function openModal(opts) {
  const root = $('#modalRoot');
  const close = () => {
    root.innerHTML = '';
    document.removeEventListener('keydown', onKey);
    if (opts.onClose) opts.onClose();
  };
  const onKey = (e) => { if (e.key === 'Escape') { e.stopPropagation(); close(); } };
  root.innerHTML = `<div class="modal-backdrop" data-backdrop>
    <div class="modal${opts.wide ? ' wide' : ''}" role="dialog" aria-modal="true" aria-label="${esc(opts.title)}">
      <div class="modal-head"><div class="modal-title">${esc(opts.title)}</div><button class="icon-btn" data-close type="button" aria-label="Close">${icon('close', 15)}</button></div>
      <div class="modal-body">${opts.body || ''}</div>
      ${opts.footer ? `<div class="modal-foot">${opts.footer}</div>` : ''}
    </div></div>`;
  root.querySelector('[data-close]').addEventListener('click', close);
  root.querySelector('[data-backdrop]').addEventListener('click', (e) => { if (e.target === e.currentTarget) close(); });
  document.addEventListener('keydown', onKey);
  if (opts.onMount) opts.onMount(root, close);
  return close;
}

function confirmDialog({ title, message, confirmText = 'Confirm', danger = false }) {
  return new Promise((resolve) => {
    let settled = false;
    const done = (v) => { if (!settled) { settled = true; resolve(v); } };
    openModal({
      title,
      body: `<p>${esc(message)}</p>`,
      footer: `<button class="btn" data-cancel type="button">Cancel</button><button class="btn ${danger ? 'danger' : 'primary'}" data-ok type="button">${esc(confirmText)}</button>`,
      onClose: () => done(false),
      onMount(root, close) {
        root.querySelector('[data-cancel]').addEventListener('click', () => { done(false); close(); });
        root.querySelector('[data-ok]').addEventListener('click', () => { done(true); close(); });
      }
    });
  });
}

/* ------------------------------- version math ------------------------------ */
function parseVer(v) {
  const m = /^(\d+)\.(\d+)\.(\d+)/.exec(String(v || ''));
  return m ? { major: Number(m[1]), minor: Number(m[2]), patch: Number(m[3]) } : null;
}
function cmpVer(a, b) {
  const pa = parseVer(a) || { major: 0, minor: 0, patch: 0 };
  const pb = parseVer(b) || { major: 0, minor: 0, patch: 0 };
  return pa.major - pb.major || pa.minor - pb.minor || pa.patch - pb.patch;
}
function pickCurrentVersion(versions) {
  const list = Array.isArray(versions) ? versions.slice() : [];
  if (!list.length) return null;
  const published = list.filter(v => v.status === 'published');
  if (published.length) {
    published.sort((a, b) => (Date.parse(b.published_at || 0) - Date.parse(a.published_at || 0)) || cmpVer(b.version, a.version));
    return published[0];
  }
  list.sort((a, b) => cmpVer(b.version, a.version));
  return list[0];
}
function nextPatchVersion(versions, baseVersion) {
  const existing = new Set((versions || []).map(v => (typeof v === 'string' ? v : v.version)));
  const known = (versions || []).map(v => (typeof v === 'string' ? v : v.version)).sort(cmpVer);
  const base = parseVer(baseVersion) || parseVer(known[known.length - 1]) || { major: 1, minor: 0, patch: 0 };
  let patch = base.patch + 1;
  let v = `${base.major}.${base.minor}.${patch}`;
  while (existing.has(v)) { patch += 1; v = `${base.major}.${base.minor}.${patch}`; }
  return v;
}

/* sample value from a JSON schema (for Run input defaults) */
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
    Object.keys(props).forEach(k => { if (required.has(k) || Object.keys(props).length <= 6) obj[k] = sampleFromSchema(props[k], depth + 1); });
    return obj;
  }
  if (type === 'array') return [];
  if (type === 'string') return schema.format === 'date-time' ? new Date().toISOString() : 'example';
  if (type === 'integer') return 1;
  if (type === 'number') return 1;
  if (type === 'boolean') return true;
  if (type === 'null') return null;
  return {};
}
