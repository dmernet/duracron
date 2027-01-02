/* DuraCron Tools — Plugin Builder (standalone page at /plugin-builder/)
 *
 * Browser-side plugin authoring per docs/DuraCron-Agent-and-Plugin-Development.md §4:
 * identity -> exports -> contracts -> implementation -> review -> package -> verify.
 * Generates a ZIP locally (store method, no compression) or uploads it; enabling a
 * version stays a separate step under Console -> Resources -> Plugins.
 *
 * Self-contained: shares only console.css tokens and the duracron_console_v1
 * browser prefs (base URL, admin token, theme) with the Console.
 */
'use strict';

/* ------------------------------ prefs & state ----------------------------- */
const PB_STORE_KEY = 'duracron_console_v1';

const pbState = {
  baseUrl: '',
  token: '',
  remember: false,
  theme: 'light',
  saved: {},
};

function pbLocationOrigin() {
  return (typeof location !== 'undefined' && /^https?:$/.test(location.protocol)) ? location.origin : 'http://localhost:8080';
}

function pbLoadPrefs() {
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem(PB_STORE_KEY) || '{}') || {}; } catch (e) { saved = {}; }
  pbState.saved = saved;
  pbState.baseUrl = typeof saved.baseUrl === 'string' && saved.baseUrl ? saved.baseUrl : pbLocationOrigin();
  pbState.remember = saved.remember === true;
  pbState.token = pbState.remember && typeof saved.token === 'string' ? saved.token : '';
  pbState.theme = saved.theme === 'dark' || saved.theme === 'light'
    ? saved.theme
    : (window.matchMedia && matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
}

function pbSavePrefs() {
  const data = Object.assign({}, pbState.saved, {
    baseUrl: pbState.baseUrl,
    remember: pbState.remember,
    token: pbState.remember ? pbState.token : '',
    theme: pbState.theme,
  });
  pbState.saved = data;
  try { localStorage.setItem(PB_STORE_KEY, JSON.stringify(data)); } catch (e) { /* storage unavailable */ }
}

/* --------------------------------- helpers -------------------------------- */
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
const esc = (v) => (v === null || v === undefined ? '' : String(v))
  .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  .replace(/"/g, '&quot;').replace(/'/g, '&#39;');

const PB_ICONS = {
  box: '<path d="M4 8l8-4 8 4v8l-8 4-8-4V8z"/><path d="M4 8l8 4 8-4M12 12v8"/>',
  download: '<path d="M12 4v11M7.5 11.5L12 16l4.5-4.5M4 19.5h16"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  close: '<path d="M6 6l12 12M18 6L6 18"/>',
  external: '<path d="M14 5h5v5M19 5l-8 8M10 5H6a2 2 0 0 0-2 2v11a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2v-4"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2.5v2M12 19.5v2M2.5 12h2M19.5 12h2M5.3 5.3l1.4 1.4M17.3 17.3l1.4 1.4M18.7 5.3l-1.4 1.4M6.7 17.3l-1.4 1.4"/>',
  moon: '<path d="M20 14.5A8.5 8.5 0 1 1 9.5 4a6.5 6.5 0 0 0 10.5 10.5z"/>',
  wrench: '<path d="M14.5 6.5a4 4 0 0 0-5.2 5.2L4 17v3h3l5.3-5.3a4 4 0 0 0 5.2-5.2l-2.4 2.4-2.6-2.6 2-2.8z"/>',
};

function icon(name, size = 16) {
  const body = PB_ICONS[name] || PB_ICONS.wrench;
  return `<svg viewBox="0 0 24 24" width="${size}" height="${size}" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${body}</svg>`;
}

function helpTip(text, right = false) {
  return `<span class="tip" tabindex="0" aria-label="Help">?<span class="tip-pop${right ? ' right' : ''}">${esc(text)}</span></span>`;
}

function applyTheme() {
  document.documentElement.setAttribute('data-theme', pbState.theme);
  const btn = $('#themeBtn');
  if (btn) btn.innerHTML = icon(pbState.theme === 'dark' ? 'sun' : 'moon', 16);
}

function toast(message, kind = '') {
  const root = $('#toasts');
  if (!root) return;
  const el = document.createElement('div');
  el.className = 'toast' + (kind ? ' ' + kind : '');
  el.textContent = message;
  root.appendChild(el);
  setTimeout(() => el.remove(), 3200);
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
      },
    });
  });
}

/* --------------------------------- network -------------------------------- */
async function pbFetch(method, path, opts = {}) {
  const headers = {};
  if (opts.body !== undefined) headers['Content-Type'] = 'application/json';
  if (opts.auth !== false && pbState.token) headers.Authorization = 'Bearer ' + pbState.token;
  try {
    const resp = await fetch(pbState.baseUrl + path, {
      method, headers,
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
      cache: 'no-store',
    });
    const text = await resp.text();
    let json = null;
    if (text) { try { json = JSON.parse(text); } catch (e) { json = null; } }
    return { ok: resp.ok, status: resp.status, data: json !== null ? json : text, error: resp.ok ? null : { code: 'HTTP_' + resp.status, message: (json && (json.detail || json.error && json.error.message)) || (text || 'Request failed').slice(0, 300), details: [] } };
  } catch (e) {
    return { ok: false, status: 0, data: null, error: { code: 'NETWORK', message: 'Cannot reach the instance', details: [] } };
  }
}

async function requestForm(method, path, formData, opts = {}) {
  const headers = {};
  if (pbState.token) headers.Authorization = 'Bearer ' + pbState.token;
  try {
    const resp = await fetch(pbState.baseUrl + path, { method, headers, body: formData, signal: AbortSignal.timeout(opts.timeout || 120000) });
    const text = await resp.text();
    let json = null;
    try { json = text ? JSON.parse(text) : null; } catch (e) { json = null; }
    const out = { ok: resp.ok, status: resp.status, data: json || text, error: null };
    if (!resp.ok) {
      out.error = (json && json.error) || { code: 'HTTP_' + resp.status, message: (json && json.detail) || (text || 'Request failed').slice(0, 300), details: [] };
    }
    return out;
  } catch (e) {
    return { ok: false, status: 0, data: null, error: { code: 'NETWORK', message: (e && e.message) || 'Upload failed', details: [] } };
  }
}

function errorBox(resOrErr, title) {
  const err = (resOrErr && resOrErr.error) ? resOrErr.error : (resOrErr || {});
  const code = err.code || 'ERROR';
  const message = err.message || 'Request failed';
  const details = Array.isArray(err.details) ? err.details : [];
  const list = details.length
    ? `<ul>${details.slice(0, 8).map(d => `<li>${esc(typeof d === 'string' ? d : (d.message || d.code || JSON.stringify(d)))}${d && d.code && d.message ? ` <code>${esc(d.code)}</code>` : ''}</li>`).join('')}</ul>`
    : '';
  return `<div class="err-box"><b>${esc(title || 'Operation failed')} · ${esc(code)}</b>${esc(message)}${list}</div>`;
}

function modalErrHtml(res, title) { return `<div class="errors">${errorBox(res, title)}</div>`; }

/* ------------------------------- connection ------------------------------- */
async function pbCheckHealth() {
  const btn = $('#connBtn');
  const label = $('#connLabel');
  const set = (cls, text) => {
    if (btn) { btn.classList.remove('online', 'offline'); if (cls) btn.classList.add(cls); }
    if (label) label.textContent = text;
  };
  set('', 'Checking…');
  const res = await pbFetch('GET', '/healthz', { auth: false });
  if (!res.ok) { set('offline', 'Unreachable'); return; }
  set('online', pbState.token ? 'Connected' : 'No token');
}

function pbOpenConnModal() {
  openModal({
    title: 'Instance connection',
    body: `<p class="small muted" style="margin-bottom:12px">Shared with the Console through the same browser storage. The default base URL is this origin; its API proxy forwards to the engine.</p>
      <div class="field"><label>Base URL</label><input class="input" id="pbConnBase" placeholder="${esc(pbLocationOrigin())}" value="${esc(pbState.baseUrl)}"></div>
      <div class="field"><label>Admin token <span class="muted" style="font-weight:400;margin-left:6px">leave empty if the engine has no auth</span></label><input class="input" id="pbConnToken" type="password" autocomplete="off" placeholder="Bearer token" value="${esc(pbState.token)}"></div>
      <div class="field" style="flex-direction:row;align-items:center;gap:8px;margin-bottom:4px"><input type="checkbox" id="pbConnRemember" ${pbState.remember ? 'checked' : ''}><label for="pbConnRemember" style="margin:0">Remember on this browser</label></div>`,
    footer: `<button class="btn" data-cancel type="button">Cancel</button><button class="btn primary" data-save type="button">Save &amp; test</button>`,
    onMount(root, close) {
      root.querySelector('[data-cancel]').addEventListener('click', close);
      root.querySelector('[data-save]').addEventListener('click', async () => {
        pbState.baseUrl = (root.querySelector('#pbConnBase').value.trim() || pbLocationOrigin()).replace(/\/+$/, '');
        pbState.token = root.querySelector('#pbConnToken').value.trim();
        pbState.remember = root.querySelector('#pbConnRemember').checked;
        pbSavePrefs();
        close();
        await pbCheckHealth();
        toast('Connection saved');
      });
    },
  });
}

/* ------------------------------ builder model ----------------------------- */
const PB_DEFAULT_SOURCE = `"""__MODULE__ — __METHOD_NAME__."""
from __future__ import annotations

from typing import Any


def execute(context: Any, inputs: dict) -> dict:
    context.log("__METHOD_ID__", inputs=inputs)
    # TODO: implement the method; return a JSON-serializable dict matching output_schema
    return {}
`;

const PB_DEFAULT_INPUT = `{
  "type": "object",
  "properties": {
    "example": { "type": "string", "description": "Replace with the method input fields." }
  },
  "required": ["example"],
  "additionalProperties": false
}`;

const PB_DEFAULT_OUTPUT = `{
  "type": "object",
  "properties": {
    "result": { "type": "string" }
  }
}`;

function pbNewMethod(existing) {
  const n = (existing || 0) + 1;
  return {
    method_id: '',
    name: '',
    version: '1.0.0',
    description: '',
    module: n === 1 ? 'query' : `method_${n}`,
    side_effect: false,
    idempotency: 'execution_id',
    timeout: 10,
    max_attempts: 1,
    delay_seconds: 0,
    input_schema: PB_DEFAULT_INPUT,
    output_schema: PB_DEFAULT_OUTPUT,
    source: PB_DEFAULT_SOURCE,
  };
}

const pbUI = {
  identity: {
    plugin_id: '',
    name: '',
    version: '1.0.0',
    description: '',
    engine_api_version: '^1.0',
    requirements: '',
  },
  methods: [pbNewMethod(0)],
  defs: [],
  selected: 0,
  active: 0,
  previewFile: '',
  uploaded: null,
  origin: null,
};

const PB_SEMVER = /^(\d+)\.(\d+)\.(\d+)$/;
const PB_PLUGIN_RE = /^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$/;
const PB_METHOD_RE = /^[A-Za-z0-9_][A-Za-z0-9_.-]{0,254}$/;
const PB_MODULE_RE = /^[A-Za-z_][A-Za-z0-9_]*$/;

function pbApiCompatible(expr, current) {
  const cur = String(current || '1.0').split('.').map(Number);
  while (cur.length < 3) cur.push(0);
  if (!expr || !String(expr).trim()) return false;
  return String(expr).trim().split(/\s+/).every(tok => {
    if (tok === '*') return true;
    const m = /^(\^|~|>=|<=|>|<|=)?(\d+)(?:\.(\d+))?(?:\.(\d+))?$/.exec(tok);
    if (!m) return false;
    const op = m[1] || '';
    const base = [Number(m[2]), Number(m[3] || 0), Number(m[4] || 0)];
    const cmp = (a, b) => (a[0] - b[0]) || (a[1] - b[1]) || (a[2] - b[2]);
    if (op === '^') return cur[0] === base[0] && cmp(cur, base) >= 0;
    if (op === '~') return cur[0] === base[0] && cur[1] === base[1] && cmp(cur, base) >= 0;
    if (op === '>=') return cmp(cur, base) >= 0;
    if (op === '>') return cmp(cur, base) > 0;
    if (op === '<=') return cmp(cur, base) <= 0;
    if (op === '<') return cmp(cur, base) < 0;
    if (op === '=') return cmp(cur, base) === 0;
    if (m[3] !== undefined && m[4] === undefined) return cur[0] === base[0] && cur[1] === base[1];
    return cmp(cur, base) === 0;
  });
}

function pbParseSchema(text) {
  if (!String(text || '').trim()) return { ok: true, schema: {} };
  try {
    const value = JSON.parse(text);
    if (!value || typeof value !== 'object' || Array.isArray(value)) {
      return { ok: false, error: 'schema must be a JSON object' };
    }
    return { ok: true, schema: value };
  } catch (e) {
    return { ok: false, error: e.message };
  }
}

function pbManifest() {
  const id = pbUI.identity;
  const methods = pbUI.methods.map((m) => {
    const input = pbParseSchema(m.input_schema);
    const output = pbParseSchema(m.output_schema);
    return {
      method_id: m.method_id.trim(),
      name: (m.name || m.method_id).trim(),
      version: m.version.trim(),
      description: m.description || '',
      entrypoint: `methods.${m.module.trim()}:${m.handler || 'execute'}`,
      input_schema: input.ok ? input.schema : {},
      output_schema: output.ok ? output.schema : {},
      timeout: Number(m.timeout) || 10,
      retry_policy: {
        max_attempts: Number(m.max_attempts) || 1,
        delay_seconds: Number(m.delay_seconds) || 0,
      },
      idempotency: m.idempotency || 'none',
      side_effect: !!m.side_effect,
    };
  });
  return {
    plugin_id: id.plugin_id.trim(),
    name: id.name.trim(),
    version: id.version.trim(),
    description: id.description || '',
    engine_api_version: id.engine_api_version.trim() || '^1.0',
    entrypoint: '__init__.py',
    methods,
    ...pbExports(),
  };
}

function pbFiles() {
  const sourceFiles = {};
  const moduleSeen = new Set();
  for (const m of pbUI.methods) {
    const module = m.module.trim();
    if (!module || moduleSeen.has(module)) continue;
    moduleSeen.add(module);
    const source = m.imported ? m.source : m.source
      .replace(/__MODULE__/g, module)
      .replace(/__METHOD_NAME__/g, m.name || m.method_id || module)
      .replace(/__METHOD_ID__/g, m.method_id || module);
    sourceFiles[`methods/${module}.py`] = source.replace(/\n*$/, '\n');
  }
  const files = {
    'manifest.json': JSON.stringify(pbManifest(), null, 2) + '\n',
    '__init__.py': '"""Plugin package entrypoint (the engine loads manifest.json)."""\n',
    'methods/__init__.py': '"""Method modules for the plugin."""\n',
  };
  const req = String(pbUI.identity.requirements || '').trim();
  if (req) files['requirements.txt'] = req + '\n';
  Object.assign(files, pbUI.origin?.extras);
  pbExports(files);
  return Object.assign(files, sourceFiles);
}

function pbValidate() {
  const errors = [];
  const warnings = [];
  const errorTargets = [], warningTargets = [];
  const error = (field, message, method = null) => {
    errors.push(message);
    errorTargets.push({field, method});
  };
  const warn = (field, message, method) => {
    warnings.push(message);
    warningTargets.push({field, method});
  };
  const id = pbUI.identity;
  if (!PB_PLUGIN_RE.test(id.plugin_id.trim())) error('PluginId', 'Enter a plugin ID of up to 128 letters, numbers, underscores, dots or hyphens. Start with a letter, number or underscore.');
  if (!id.name.trim()) error('Name', 'Plugin name is required');
  if (!PB_SEMVER.test(id.version.trim())) error('Version', 'Plugin version must look like 1.0.0');
  if (!pbApiCompatible(id.engine_api_version.trim(), '1.0')) error('Engine', `engine_api_version "${id.engine_api_version}" is not compatible with engine API 1.0`);
  if (!pbUI.methods.length) error('AddMethod', 'Add at least one method');
  if (pbUI.origin?.id === id.plugin_id.trim() && pbUI.origin.version === id.version.trim()) {
    error('Version','Choose a different version from the source package.');
  }
  const declared = new Set();
  const modules = new Map();
  pbUI.methods.forEach((m, i) => {
    const tag = `Method ${i + 1}${m.method_id ? ` (${m.method_id})` : ''}`;
    if (!PB_METHOD_RE.test(m.method_id.trim())) error('MId', `${tag}: method_id is required and must be a valid identifier`, i);
    if (!PB_SEMVER.test(m.version.trim())) error('MVer', `${tag}: version must look like 1.0.0`, i);
    const key = `${m.method_id.trim()}@${m.version.trim()}`;
    if (declared.has(key)) error('MId', `${tag}: duplicate declaration ${key}`, i);
    declared.add(key);
    if (m.module.trim() === "__init__" || !PB_MODULE_RE.test(m.module.trim())) error('MMod', `${tag}: use a Python module name such as query, excluding __init__`, i);
    else {
      const prev = modules.get(m.module.trim());
      if (Object.hasOwn(pbUI.origin?.extras || {}, 'methods/'+m.module.trim()+'.py')) error('MMod', tag+': module conflicts with a supporting file.', i);
      if (prev && !(prev.imported && m.imported && prev.source === m.source)) error('MMod', `${tag}: module "${m.module.trim()}" is already used by another method`, i);
      modules.set(m.module.trim(), m);
    }
    const input = pbParseSchema(m.input_schema);
    const output = pbParseSchema(m.output_schema);
    if (!input.ok) error('MInput', `${tag}: input_schema is not valid JSON (${input.error})`, i);
    if (!output.ok) error('MOutput', `${tag}: output_schema is not valid JSON (${output.error})`, i);
    const handler = m.handler || 'execute';
    if (!new RegExp('^def\\s+'+handler+'\\s*\\(','m').test(m.source)) error('MSource', `${tag}: source must define ${handler}(context, inputs)`, i);
    if (!(Number(m.timeout) > 0)) error('MTimeout', `${tag}: timeout must be a positive number`, i);
    if (!Number.isInteger(m.max_attempts) || m.max_attempts < 1) error('MAttempts', `${tag}: max_attempts must be a positive integer`, i);
    if (Number(m.delay_seconds) < 0) error('MDelay', `${tag}: delay_seconds must be >= 0`, i);
    if (!m.description.trim()) warn('MDesc', `${tag}: no description; agents rely on it to choose methods`, i);
    if (m.side_effect && m.idempotency === 'none') warn('MIdem', `${tag}: side effects with idempotency "none" can repeat on retries`, i);
    if (!m.side_effect && m.idempotency === 'none') warn('MIdem', `${tag}: read-only methods usually use idempotency "execution_id"`, i);
    if (input.ok && !Array.isArray(input.schema.required) && !warnings.some(w => w.startsWith(tag) && w.includes('required'))) {
      warn('MInput', `${tag}: input_schema has no required fields`, i);
    }
  });
  if (pbUI.methods.some(m => m.side_effect)) {
    warn('MSide', 'Package declares side effects. Review source and test on a disposable instance before enabling.', pbUI.methods.findIndex(m => m.side_effect));
  }
  pbCheckDefinitions((message, definition) => {
    errors.push(message);
    errorTargets.push({definition});
  });
  return { errors, warnings, targets: [...errorTargets, ...warningTargets] };
}

/* ------------------------------ ZIP (store) ------------------------------ */
const PB_CRC_TABLE = (() => {
  const table = new Uint32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = (c & 1) ? (0xedb88320 ^ (c >>> 1)) : (c >>> 1);
    table[n] = c >>> 0;
  }
  return table;
})();

function pbCrc32(bytes) {
  let crc = 0xffffffff;
  for (let i = 0; i < bytes.length; i++) crc = PB_CRC_TABLE[(crc ^ bytes[i]) & 0xff] ^ (crc >>> 8);
  return (crc ^ 0xffffffff) >>> 0;
}

function pbZip(files) {
  const enc = new TextEncoder();
  const now = new Date();
  const dosTime = ((now.getHours() & 31) << 11) | ((now.getMinutes() & 63) << 5) | (Math.floor(now.getSeconds() / 2) & 31);
  const dosDate = (((now.getFullYear() - 1980) & 127) << 9) | (((now.getMonth() + 1) & 15) << 5) | (now.getDate() & 31);
  const chunks = [];
  const central = [];
  let offset = 0;
  Object.keys(files).sort().forEach((name) => {
    const nameBytes = enc.encode(name);
    const data = enc.encode(files[name]);
    const crc = pbCrc32(data);
    const local = new Uint8Array(30 + nameBytes.length);
    const lv = new DataView(local.buffer);
    lv.setUint32(0, 0x04034b50, true);
    lv.setUint16(4, 20, true);
    lv.setUint16(6, 0x800, true);
    lv.setUint16(8, 0, true);
    lv.setUint16(10, dosTime, true);
    lv.setUint16(12, dosDate, true);
    lv.setUint32(14, crc, true);
    lv.setUint32(18, data.length, true);
    lv.setUint32(22, data.length, true);
    lv.setUint16(26, nameBytes.length, true);
    lv.setUint16(28, 0, true);
    local.set(nameBytes, 30);
    chunks.push(local, data);
    const cd = new Uint8Array(46 + nameBytes.length);
    const cv = new DataView(cd.buffer);
    cv.setUint32(0, 0x02014b50, true);
    cv.setUint16(4, 20, true);
    cv.setUint16(6, 20, true);
    cv.setUint16(8, 0x800, true);
    cv.setUint16(10, 0, true);
    cv.setUint16(12, dosTime, true);
    cv.setUint16(14, dosDate, true);
    cv.setUint32(16, crc, true);
    cv.setUint32(20, data.length, true);
    cv.setUint32(24, data.length, true);
    cv.setUint16(28, nameBytes.length, true);
    cv.setUint16(30, 0, true);
    cv.setUint16(32, 0, true);
    cv.setUint16(34, 0, true);
    cv.setUint16(36, 0, true);
    cv.setUint32(38, 0, true);
    cv.setUint32(42, offset, true);
    cd.set(nameBytes, 46);
    central.push(cd);
    offset += local.length + data.length;
  });
  const cdSize = central.reduce((n, c) => n + c.length, 0);
  const eocd = new Uint8Array(22);
  const ev = new DataView(eocd.buffer);
  ev.setUint32(0, 0x06054b50, true);
  ev.setUint16(4, 0, true);
  ev.setUint16(6, 0, true);
  ev.setUint16(8, Object.keys(files).length, true);
  ev.setUint16(10, Object.keys(files).length, true);
  ev.setUint32(12, cdSize, true);
  ev.setUint32(16, offset, true);
  ev.setUint16(20, 0, true);
  return new Blob([...chunks, ...central, eocd], { type: 'application/zip' });
}

/* --------------------------------- UI ----------------------------------- */
function pbZipName() {
  const id = pbUI.identity.plugin_id.trim() || 'plugin';
  const ver = pbUI.identity.version.trim() || '1.0.0';
  return `${id}-${ver}.zip`;
}

function pbSetField(path, value) {
  if (path === 'identity.plugin_id') pbUI.identity.plugin_id = value;
  else if (path === 'identity.name') pbUI.identity.name = value;
  else if (path === 'identity.version') pbUI.identity.version = value;
  else if (path === 'identity.description') pbUI.identity.description = value;
  else if (path === 'identity.engine_api_version') pbUI.identity.engine_api_version = value;
  else if (path === 'identity.requirements') pbUI.identity.requirements = value;
  else if (path.startsWith('method.')) {
    const key = path.slice(7);
    const method = pbUI.methods[pbUI.active];
    if (!method) return;
    if (key === 'side_effect') method.side_effect = !!value;
    else if (key === 'timeout' || key === 'max_attempts' || key === 'delay_seconds') method[key] = Number(value);
    else method[key] = value;
    if (key === 'source' && method.imported) {
      for (const other of pbUI.methods) {
        if (other.imported && other.module.trim() === method.module.trim()) other.source = value;
      }
    }
  }
}

let pbUploading = false;
/* Optional exports and importable bundle resources. Keep raw edits, even invalid JSON. */
const PB_KINDS = {
  tasks:'Task', routes:'Webhook', schedules:'Schedule', functions:'Function',
  schemas:'Table schema', seeds:'Seed data', samples:'Sample data', migrations:'Migration'
};
const pbJson = value => JSON.stringify(value, null, 2);
const pbObject = value => value !== null && typeof value === 'object' && !Array.isArray(value);
function pbDefinition(item) {
  try {
    const value = JSON.parse(item.raw);
    return pbObject(value) ? value : null;
  } catch { return null; }
}
function pbEntries(kind) {
  return pbUI.defs.filter(d=>d.kind===kind).map(pbDefinition).filter(Boolean);
}
function pbNewDefinition(kind) {
  let n = 1;
  while (pbUI.defs.some(d=>d.kind===kind && d.slot===n)) n++;
  const plugin = pbUI.identity.plugin_id.trim() || 'my_plugin';
  const version = pbUI.identity.version.trim() || '1.0.0';
  const method = pbUI.methods[pbUI.active];
  const task = pbEntries('tasks')[0];
  const target = {task_id:task?.task_id || plugin+'.task_1',task_version:task?.version || version};
  const schema = pbEntries('schemas')[0]?.key || 'records_1';
  const key = kind+'_'+n;
  const name = PB_KINDS[kind]+' '+n;
  let doc, source;
  switch (kind) {
    case 'tasks': {
      const props = pbParseSchema(method.input_schema).schema?.properties || {};
      const inputs = Object.fromEntries(Object.entries(props).map(([k,v])=>[k,v?.default ?? ({string:'Example',integer:1,number:1,boolean:true,array:[],object:{}}[v?.type] ?? null)]));
      doc = {task_id:plugin+'.task_'+n,name,version,entry_node_id:'start',trigger_types:['api','webhook','schedule'],
        nodes:[{node_id:'start',node_type:'start',config:{}},
          {node_id:'call',node_type:'method',config:{method_id:method.method_id.trim(),method_version:method.version.trim(),inputs}},
          {node_id:'end',node_type:'end',config:{}}],
        edges:[{source:'start',target:'call'},{source:'call',target:'end'}]};
      break;
    }
    case 'routes': doc={key,name,path:plugin+'/hook_'+n,http_method:'POST',...target,config:{}}; break;
    case 'schedules': doc={key,name,cron_expression:'0 9 * * *',timezone:'UTC',...target,input:{},misfire_policy:'skip',overlap_policy:'skip'}; break;
    case 'functions': {
      const ns = plugin.replace(/\W/g,'_').replace(/^(\d)/,'_$1');
      doc={function_id:ns+'.trim_'+n,version,description:'Remove surrounding whitespace.',
        entrypoint:'functions.fn_'+n+':transform',parameters:[{name:'value',schema:{type:'string'}}],
        return_schema:{type:'string'},errors:[],examples:[{args:[' hello '],result:'hello'}]};
      source='def transform(value):\n    return value.strip()\n';
      break;
    }
    case 'schemas': doc={key:'records_'+n,table:'records_'+n,revision:1,columns:[{name:'id',type:'integer',primary:true}]}; break;
    case 'migrations': doc={key,schema,from:1,to:2,operations:[{op:'add_column',column:{name:'label',type:'text'}}]}; break;
    default: doc={key,schema,match:['id'],rows:[{id:kind==='samples'?2:1}]};
  }
  return {kind,slot:n,raw:pbJson(doc),source};
}

function pbResourcePath(d) {
  return 'resources/'+d.kind+'/'+d.slot+'.json';
}

function pbExports(files) {
  const resources = {}, functions = [];
  for (const d of pbUI.defs) {
    const obj = pbDefinition(d);
    if (d.kind==='functions') {
      if (obj) functions.push(obj);
      if (files) {
        files['functions/__init__.py']='\n';
        files['functions/fn_'+d.slot+'.py']=d.source;
      }
    } else {
      const path = pbResourcePath(d);
      (resources[d.kind] ||= []).push(path);
      if (files) files[path]=d.raw.trim()+'\n';
    }
  }
  return {...(functions.length ? {manifest_version:2,functions} : {}),
    ...(Object.keys(resources).length ? {resources} : {})};
}

function pbCheckDefinitions(report) {
  const seen = new Set(), paths = new Set(), counts = {};
  const tasks = pbEntries('tasks');
  const prefix = pbUI.identity.plugin_id.trim();
  let bytes = 0, total = 0;
  pbUI.defs.forEach((item,index)=>{
    const {kind,slot} = item;
    const d = pbDefinition(item);
    const bad = message => report(PB_KINDS[kind]+' '+slot+': '+message,index);
    if (!d) return bad('Enter a JSON object.');
    const id = kind==='functions'?d.function_id:kind==='tasks'?d.task_id:d.key;
    const key = JSON.stringify([kind,id,['functions','tasks'].includes(kind)?d.version:null]);
    if (seen.has(key)) bad('Duplicate ID or key.');
    seen.add(key);
    if (typeof id!=='string' || !id.trim()) return bad('Missing ID or key.');
    if (['tasks','functions'].includes(kind) && !PB_SEMVER.test(d.version)) bad('Use a version such as 1.0.0.');
    if (kind==='functions') {
      const reserved = 'JSON Math array base64 convert core date decimal html input loop nodes now object parallel regex run string subflow url value'.split(' ');
      if (!/^[A-Za-z_]\w*\.[A-Za-z_]\w*$/.test(id) || reserved.includes(id.split('.')[0])) bad('Use a non-reserved namespace and function name, e.g. tools.trim.');
      const fn = String(d.entrypoint).split(':')[1];
      if (!/^[A-Za-z_]\w*$/.test(fn || '') || d.entrypoint!=='functions.fn_'+slot+':'+fn ||
          !new RegExp('^def\\s+'+fn+'\\s*\\(','m').test(item.source)) bad('Match the entrypoint and a synchronous Python function in functions.fn_'+slot+'.');
      if (!Array.isArray(d.parameters) || d.parameters.some(p=>!p?.name || !pbObject(p.schema)) ||
          !pbObject(d.return_schema) || !Array.isArray(d.errors) || !Array.isArray(d.examples) || !d.examples.length ||
          d.examples.some(e=>!Array.isArray(e?.args) || !('result' in e))) bad('Check parameters, return_schema, errors and examples.');
      return;
    }
    bytes += new TextEncoder().encode(item.raw.trim()+'\n').length;
    counts[kind]=(counts[kind]||0)+1;
    if (new TextEncoder().encode(item.raw.trim()+'\n').length>262144 || bytes>2097152) bad('Resource exceeds the file or bundle size limit.');
    if (++total>100 || (['tasks','routes','schedules'].includes(kind) && counts[kind]>50)) bad('Too many bundle resources.');
    if (kind==='tasks') {
      if (!id.startsWith(prefix+'.') || !PB_PLUGIN_RE.test(id)) bad('Task ID must start with '+prefix+'.');
      if (!d.name || !Array.isArray(d.nodes) || !d.nodes.some(node=>node?.node_id===d.entry_node_id) || !Array.isArray(d.edges)) bad('Check task name, entry node, nodes and edges.');
      else for (const node of d.nodes) {
        const ref = node?.config;
        if (node?.node_type==='method' && (!ref?.method_id || (String(ref.method_id).startsWith(prefix+'.') &&
            !pbUI.methods.some(m=>m.method_id.trim()===ref.method_id && m.version.trim()===ref.method_version)))) bad('Check method reference on '+node.node_id+'.');
      }
    } else if (kind==='routes' || kind==='schedules') {
      if (!/^[\w.-]{1,64}$/.test(id)) bad('Use a key with 1–64 letters, digits, underscores, dots or hyphens.');
      if (!d.task_id || !PB_SEMVER.test(d.task_version)) bad('Choose a target task and version.');
      const task=tasks.find(t=>t.task_id===d.task_id && t.version===d.task_version);
      if (!task && String(d.task_id).startsWith(prefix+'.')) bad('Add the referenced task or select another version.');
      if (task && !task.trigger_types?.includes?.(kind==='routes'?'webhook':'schedule')) bad('Enable this trigger type in the task definition.');
      if (kind==='routes') {
        if (typeof d.path!=='string' || !d.path.startsWith(prefix+'/') || !d.path.slice(prefix.length+1) || !/^(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)$/.test(d.http_method)) bad('Check HTTP method and path prefix '+prefix+'/.');
        const route=d.http_method+' '+d.path;
        if (paths.has(route)) bad('Duplicate method and path.');
        paths.add(route);
        if (d.config!==undefined && !pbObject(d.config)) bad('Config must be an object.');
      } else {
        if (!d.name || typeof d.cron_expression!=='string' || d.cron_expression.trim().split(/\s+/).length!==5) bad('Enter a schedule name and five cron fields.');
        try { new Intl.DateTimeFormat('en',{timeZone:d.timezone || 'UTC'}); } catch { bad('Invalid time zone.'); }
        if (!['skip','run_once'].includes(d.misfire_policy ?? 'skip') || !['allow','skip'].includes(d.overlap_policy ?? 'skip') || !pbObject(d.input ?? {})) bad('Check input and scheduling policies.');
      }
    } else if (kind==='schemas') {
      if (!d.table || !Number.isInteger(d.revision) || d.revision<1 || !Array.isArray(d.columns) || d.columns.filter(c=>c?.primary).length!==1) bad('Define a table, revision and a single primary key.');
    } else if (!d.schema || (kind==='migrations' ? !Number.isInteger(d.from) || d.to!==d.from+1 || !Array.isArray(d.operations) || !d.operations.length :
        !Array.isArray(d.match) || !d.match.length || !Array.isArray(d.rows) || d.rows.length>1000)) bad('Check schema and resource fields.');
  });
}

function pbRenderDefs() {
  const root = $('#pbDefs');
  const items = pbUI.defs;
  const item = items[pbUI.selected];
  const labels = {task_id:'Task ID',task_version:'Task version',function_id:'Function ID',version:'Version',key:'Key',name:'Name',description:'Description',path:'Path after /webhooks/',http_method:'HTTP method',cron_expression:'Cron expression',timezone:'Time zone',misfire_policy:'Missed runs',overlap_policy:'Overlapping runs',table:'Table',schema:'Schema key'};
  const options = {http_method:['POST','GET','PUT','PATCH','DELETE','HEAD','OPTIONS'],misfire_policy:['skip','run_once'],overlap_policy:['skip','allow']};
  const title = d => {
    const obj = pbDefinition(d);
    return PB_KINDS[d.kind]+' · '+(obj?.function_id || obj?.key || obj?.task_id || d.slot);
  };
  root.innerHTML = `<p>Include reusable functions or definitions for import through <a href="/console/bundles">Bundles</a>. All are optional.</p>
    <div class="pb-tools">${Object.keys(PB_KINDS).slice(0,4).map(k=>`<button class="btn" data-add="${k}">+ ${PB_KINDS[k]}</button>`).join('')}
    <select class="select" id="pbDataKind" aria-label="Add data resource"><option value="">+ Data…</option>
    ${Object.keys(PB_KINDS).slice(4).map(k=>`<option value="${k}">${PB_KINDS[k]}</option>`).join('')}</select></div>
    ${!item ? '<p>Start with a task to call the selected method. Then point a webhook or schedule at the task.</p>' :
    `<div class="pb-row pb-picker"><select id="pbCurrentDef" class="select" aria-label="Current definition">
    ${items.map((d,i)=>`<option value="${i}" ${d===item?'selected':''}>${esc(title(d))}</option>`).join('')}</select>
    <button class="btn danger" id="pbDeleteDef">Remove</button></div>
    <div id="pbDefFields"></div>
    <div class="field"><label for="pbRaw">${item.kind==='functions'?'Function descriptor':esc(pbResourcePath(item))}</label>
    <textarea id="pbRaw" class="textarea" rows="12" spellcheck="false">${esc(item.raw)}</textarea></div>
    <div class="pb-row"><span id="pbDefHint"></span><button class="btn sm" id="pbFormatDef">Format JSON</button></div>
    ${item.kind==='functions'?`<div class="field"><label for="pbFunction">functions/fn_${item.slot}.py</label>
    <textarea class="textarea" id="pbFunction" rows="7" spellcheck="false">${esc(item.source)}</textarea></div><p>Use a synchronous, side-effect-free function matching the declared parameters.</p>`:''}`}`;
  const select = i => {
    pbUI.selected=i;
    pbRenderDefs();
    pbRefresh();
    pbSave();
  };
  const add = kind => {
    if (!kind) return;
    items.push(pbNewDefinition(kind));
    select(items.length-1);
  };
  $$('[data-add]',root).forEach(b=>b.onclick=()=>add(b.dataset.add));
  $('#pbDataKind').onchange=e=>add(e.target.value);
  if (!item) return;
  const picker = $('#pbCurrentDef'), raw = $('#pbRaw'), fields = $('#pbDefFields');
  picker.onchange=()=>select(Number(picker.value));
  $('#pbDeleteDef').onclick=async()=>{
    if (!await confirmDialog({title:'Remove definition?',message:title(item),confirmText:'Remove',danger:true})) return;
    items.splice(pbUI.selected,1);
    select(Math.max(0,Math.min(pbUI.selected,items.length-1)));
  };
  function update() {
    item.raw=raw.value;
    picker.selectedOptions[0].textContent=title(item);
    const errors=[];
    pbCheckDefinitions((msg,i)=>{if (i===pbUI.selected) errors.push(msg);});
    $('#pbDefHint').textContent=errors[0] || 'Valid JSON';
    $('#pbDefHint').className=errors.length?'invalid':'ready';
    pbSave();
    pbRefresh();
  }
  function form() {
    const doc=pbDefinition(item);
    fields.innerHTML='';
    if (!doc) return;
    const linked = ['routes','schedules'].includes(item.kind);
    const tasks=pbEntries('tasks');
    const keys = {tasks:['task_id','version','name'],functions:['function_id','version','description'],
      routes:['key','name','http_method','path','task_id','task_version'],
      schedules:['key','name','cron_expression','timezone','task_id','task_version','misfire_policy','overlap_policy'],
      schemas:['key','table']}[item.kind] || ['key','schema'];
    fields.innerHTML=`${linked && tasks.length?`<div class="field"><label for="pbBindTask">Link packaged task</label><select class="select" id="pbBindTask">
      <option value="">Select task to fill ID and version</option>${tasks.map((t,i)=>`<option value="${i}">${esc(t.task_id)} @ ${esc(t.version)}</option>`).join('')}</select></div>`:''}
      <div class="pb-grid">${keys.map(k=>`<div class="field"><label for="def_${k}">${labels[k]}</label>
        ${options[k]?`<select class="select" data-key="${k}" id="def_${k}">${options[k].map(v=>`<option ${doc[k]===v?'selected':''}>${v}</option>`).join('')}</select>`:
        `<input class="input" data-key="${k}" id="def_${k}" value="${esc(doc[k])}">`}</div>`).join('')}</div>`;
    if (item.kind==='tasks') fields.insertAdjacentHTML('beforeend','<p>New tasks use the selected method with example inputs. Edit nodes, inputs and edges in the JSON below.</p>');
    if ($('#pbBindTask')) $('#pbBindTask').onchange=e=>{
      if (e.target.value==='') return;
      const t=tasks[Number(e.target.value)];
      doc.task_id=t.task_id; doc.task_version=t.version;
      raw.value=pbJson(doc); form(); update();
    };
    fields.oninput=e=>{
      if (!e.target.dataset.key) return;
      doc[e.target.dataset.key]=e.target.value;
      raw.value=pbJson(doc);
      update();
    };
  }
  raw.oninput=()=>{form();update();};
  $('#pbFormatDef').onclick=()=>{
    const doc=pbDefinition(item);
    if (doc) { raw.value=pbJson(doc);update(); }
    raw.focus();
  };
  if ($('#pbFunction')) $('#pbFunction').oninput=e=>{item.source=e.target.value;update();};
  form();update();
}

const PB_DRAFT = 'duracron_builder_tab_v1';
const pbBlank = JSON.stringify(pbUI);

function pbRestore() {
  try {
    const draft = JSON.parse(sessionStorage.getItem(PB_DRAFT));
    if (draft?.identity && draft.methods?.[draft.active]) {
      Object.assign(pbUI, draft);
    }
  } catch { /* Editing still works without browser storage. */ }
}

function pbSave() {
  const {identity, methods, active, step, tab, defs, selected, origin} = pbUI;
  const label = $('#pbSaved');
  try {
    sessionStorage.setItem(PB_DRAFT, JSON.stringify({identity, methods, active, step, tab, defs, selected, origin}));
    label.textContent = 'Draft saved in this tab';
  } catch { label.textContent = 'Draft not saved · storage unavailable'; }
}

function pbStarter() {
  const draft = JSON.parse(pbBlank);
  Object.assign(draft.identity, {plugin_id:'text_tools', name:'Text tools', description:'Simple text transformations.'});
  Object.assign(draft.methods[0], {
    method_id:'text_tools.uppercase', module:'uppercase', name:'Uppercase',
    description:'Convert the supplied text to uppercase.',
    input_schema:JSON.stringify({type:'object', properties:{text:{type:'string'}}, required:['text'], additionalProperties:false}, null, 2),
    source:'def execute(context, inputs):\n    return {"result": inputs["text"].upper()}\n'
  });
  return draft;
}

function pbStep(step) {
  pbUI.step = step;
  if (step === 'definitions') pbRenderDefs();
  $$('[data-stage]').forEach(el => el.hidden = el.dataset.stage !== step);
  $$('[data-step]').forEach(el => el.setAttribute('aria-current', el.dataset.step === step ? 'step' : 'false'));
  pbRefresh();
  pbSave();
  window.scrollTo(0, 0);
}

function pbField(id, label, key, hint='', type='text') {
  const method = id.startsWith('pbM');
  const value = esc((method ? pbUI.methods[pbUI.active] : pbUI.identity)[key]);
  const attrs = `id="${id}" data-path="${method?'method':'identity'}.${key}" placeholder="${esc(hint)}"`;
  const control = type === 'area'
    ? `<textarea class="textarea" ${attrs} rows="3" spellcheck="false">${value}</textarea>`
    : `<input class="input" ${attrs} type="${type}" value="${value}" ${type==='number'?'min="'+(key==='delay_seconds'?0:1)+'"':''}>`;
  return `<div class="field"><label for="${id}">${label}</label>${control}</div>`;
}

function renderPluginBuilderView(root) {
  const f = pbField;
  const blank = JSON.parse(pbBlank);
  root.innerHTML = `<div class="page-head">
    <div><h1>Plugin Builder</h1><div class="page-sub" id="pbSaved"></div></div>
    <div class="head-actions"><button class="btn ghost" id="pbNew">New plugin</button>
      <button class="btn" id="pbSample">Load example</button>
      <input type="file" id="pbArchive" accept=".zip,application/zip" hidden>
      <button class="btn" id="pbImport" type="button">New from ZIP</button></div>
  </div>
  <div class="pb-layout">
    <aside class="pb-rail">
      <nav aria-label="Build steps">
        <button data-step="plugin"><i>1</i>Plugin</button>
        <button data-step="methods"><i>2</i>Methods<span id="pbCount"></span></button>
        <button data-step="definitions"><i>3</i>Definitions<span id="pbDefCount"></span></button>
        <button data-step="review"><i>4</i>Review & ZIP</button>
      </nav>
      <div class="pb-summary">${icon('box',18)}<b id="pbPackage"></b><span id="pbStatus"></span></div>
    </aside>
    <div class="pb-work">
      <section data-stage="plugin" class="panel pb-card">
        ${pbUI.origin ? `<p class="pb-origin">Based on ${esc(pbUI.origin.id)} @ ${esc(pbUI.origin.version)} · New draft</p>` : ''}
        <h2>Plugin details</h2><p>Choose a unique ID and a display name. You can change both before packaging.</p>
        <div class="pb-grid">
          ${f('pbPluginId','Plugin ID *','plugin_id','my_plugin')}
          ${f('pbName','Display name *','name','My plugin')}
          ${f('pbVersion','Version','version','1.0.0')}
          ${f('pbEngine','Engine API','engine_api_version','^1.0')}
        </div>
        ${f('pbDesc','Description','description','What does this plugin do?')}
        <details><summary>Python dependencies <span>Optional</span></summary>
          ${f('pbReqs','requirements.txt','requirements','requests>=2.31','area')}
          <p>List one package per line. Dependencies must already exist in the engine image.</p></details>
        <footer><span>* Required</span><button class="btn primary" data-next="methods">Edit methods →</button></footer>
      </section>
      <section data-stage="methods" class="panel pb-card" hidden>
        <div class="pb-row"><h2>Methods</h2><button class="btn" id="pbAddMethod">${icon('plus',14)} Add method</button></div>
        <div id="pbMethodPanel"></div>
        <footer><button class="btn ghost" data-next="plugin">← Plugin</button><button class="btn primary" data-next="definitions">Definitions →</button></footer>
      </section>
      <section data-stage="definitions" class="panel pb-card" hidden>
        <h2>Definitions</h2>
        <div id="pbDefs"></div>
        <footer><button class="btn ghost" data-next="methods">← Methods</button><button class="btn primary" data-next="review">Review package →</button></footer>
      </section>
      <section data-stage="review" class="panel pb-card" hidden>
        <div class="pb-row"><h2>Review package</h2><span id="pbFileMeta"></span></div>
        <div id="pbReview"></div>
        <div class="pb-row"><select class="select mono" aria-label="Preview file" id="pbFilesTabs"></select>
          <button class="btn sm" id="pbCopy">Copy file</button></div>
        <pre class="code" id="pbFilePreview"></pre>
        <div id="pbOut">Uploading stores the ZIP. Preview and import resources in <a href="/console/bundles">Bundles</a>. Tasks start as drafts. Webhooks and schedules start disabled. Review and enable it separately in <a href="/console/plugins">Plugins</a>.</div>
        <footer><button class="btn ghost" data-next="definitions">← Definitions</button>
          <div class="head-actions"><button class="btn" id="pbUpload">Upload to instance</button>
          <button class="btn primary" id="pbDownload">${icon('download',15)} Download ZIP</button></div></footer>
      </section>
    </div>
  </div>`;

  pbBindImport(root);
  for (const id of ['pbNew','pbSample']) {
    $('#'+id).onclick = async () => {
      const example = id === 'pbSample';
      if (JSON.stringify([pbUI.identity,pbUI.methods,pbUI.defs]) !== JSON.stringify([blank.identity,blank.methods,blank.defs]) &&
          !await confirmDialog({title:'Replace this draft?',message:'Your current plugin and all its methods will be replaced.',confirmText:example?'Load example':'New plugin',danger:true})) return;
      Object.assign(pbUI, example ? pbStarter() : JSON.parse(pbBlank), {step:'plugin',tab:'settings'});
      renderPluginBuilderView(root);
    };
  }
  $$('[data-step],[data-next]').forEach(b => b.onclick = () => pbStep(b.dataset.step || b.dataset.next));
  root.oninput = e => {
    const el = e.target;
    if (!el.dataset.path) return;
    pbSetField(el.dataset.path, el.type === 'checkbox' ? el.checked : el.value);
    pbRefresh();
    pbSave();
  };
  $('#pbAddMethod').onclick = () => {
    const m = pbNewMethod(pbUI.methods.length);
    let n = pbUI.methods.length + 1;
    while (pbUI.methods.some(other => other.module.trim() === m.module)) m.module = 'method_' + (++n);
    pbUI.active = pbUI.methods.push(m) - 1;
    pbUI.tab = 'settings';
    pbRenderMethodEditor();
    $('#pbMId').focus();
  };
  $('#pbFilesTabs').onchange = e => {
    pbUI.previewFile = e.target.value;
    $('#pbFilePreview').textContent = pbFiles()[pbUI.previewFile];
    $('#pbFilePreview').scrollTop = 0;
  };
  $('#pbCopy').onclick = async () => {
    try { await navigator.clipboard.writeText($('#pbFilePreview').textContent); toast('File copied'); }
    catch { toast('Select the preview and copy manually.', 'bad'); }
  };
  $('#pbDownload', root).addEventListener('click', () => {
    const review = pbValidate();
    if (review.errors.length) { toast('Fix validation errors before packaging', 'bad'); pbRefresh(root); return; }
    const blob = pbZip(pbFiles());
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = pbZipName();
    document.body.appendChild(a);
    a.click();
    setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
    toast(`Packaged ${pbZipName()}`);
  });
  $('#pbUpload', root).addEventListener('click', async () => {
    const review = pbValidate();
    if (review.errors.length) { toast('Fix validation errors before uploading', 'bad'); pbRefresh(root); return; }
    const ok = await confirmDialog({
      title: 'Upload plugin package',
      message: `Upload ${pbZipName()} to the connected instance? The version is stored but NOT enabled; review and enable it separately under Console → Plugins.`,
      confirmText: 'Upload',
    });
    if (!ok) return;
    const fd = new FormData();
    fd.append('file', pbZip(pbFiles()), pbZipName());
    pbUploading = true;
    $('#pbUpload').disabled = true;
    $('#pbUpload').textContent = 'Uploading…';
    const res = await requestForm('POST', '/plugins/upload', fd);
    pbUploading = false;
    $('#pbUpload').disabled = !!pbValidate().errors.length;
    $('#pbUpload').textContent = 'Upload to instance';
    const out = $('#pbOut', root);
    if (!res.ok) {
      out.innerHTML = modalErrHtml(res, 'Upload failed');
      return;
    }
    const p = res.data || {};
    pbUI.uploaded = p;
    out.innerHTML = `<div class="panel" style="border-color:var(--ok);padding:12px 14px">
      <b>Uploaded</b> <span class="mono">${esc(p.plugin_id || '')}@${esc(p.version || '')}</span> · status <span class="mono">${esc(p.status || 'uploaded')}</span>
      <div class="small muted" style="margin-top:6px"><a href="/console/bundles">Preview bundle resources</a>. Next: review the version under Console → Plugins, enable it in an isolated test instance, then verify with a test task. <a href="/console/tasks" style="color:var(--link)">Go to Tasks</a> · <a href="/console/plugins" style="color:var(--link)">Go to Plugins</a></div>
    </div>`;
    toast(`Uploaded ${p.plugin_id || 'plugin'}@${p.version || ''} (not enabled)`);
  });

  pbRenderMethodEditor();
  pbStep(pbUI.step || 'plugin');
}

function pbSelectTab(tab) {
  pbUI.tab = tab;
  $$('[data-tab]').forEach(b => b.setAttribute('aria-pressed', String(tab === b.dataset.tab)));
  $$('[data-pane]').forEach(p => p.hidden = p.dataset.pane !== tab);
  pbSave();
}

function pbRenderMethodEditor() {
  const m = pbUI.methods[pbUI.active];
  const f = pbField;
  $('#pbMethodPanel').innerHTML = `
    <div class="pb-row pb-picker">
      <select class="select mono" aria-label="Current method" id="pbMethodTabs">
        ${pbUI.methods.map((item,i)=>`<option value="${i}" ${pbUI.active===i?'selected':''}>${esc(item.method_id || 'Method '+(i+1))}</option>`).join('')}
      </select>
      <button class="btn ghost" id="pbDuplicate">Duplicate</button>
      <button class="btn danger" id="pbRemove" ${pbUI.methods.length<2?'disabled':''}>Remove</button>
    </div>
    <div class="pb-tabs"><button data-tab="settings">Settings</button><button data-tab="schema">Input & output</button><button data-tab="code">Python</button></div>
    <div data-pane="settings">
      <div class="pb-grid">
        ${f('pbMId','Method ID *','method_id',(pbUI.identity.plugin_id || 'my_plugin')+'.'+m.module)}
        ${f('pbMName','Display name','name','Query records')}
        ${f('pbMMod','Python module','module','query')}
        ${f('pbMVer','Version','version','1.0.0')}
      </div>
      ${f('pbMDesc','Description','description','When should this method be used?')}
      <label class="pb-check"><input type="checkbox" data-path="method.side_effect" id="pbMSide" ${m.side_effect?'checked':''}>This method changes state or calls an external system</label>
      <details id="pbRuntime"><summary>Timeout, retries & idempotency</summary><div class="pb-grid">
        ${f('pbMTimeout','Timeout (s)','timeout','','number')}
        ${f('pbMAttempts','Max attempts','max_attempts','','number')}
        ${f('pbMDelay','Retry delay (s)','delay_seconds','','number')}
        <div class="field"><label for="pbMIdem">Idempotency</label><select class="select" id="pbMIdem" data-path="method.idempotency">
        ${['none','client_key','execution_id'].map(v=>`<option ${m.idempotency===v?'selected':''}>${v}</option>`).join('')}</select></div>
      </div></details>
    </div>
    <div data-pane="schema">
      <div class="pb-grid pb-schemas">
      ${['Input','Output'].map(label=>`<div>${f('pbM'+label,label+' schema',label.toLowerCase()+'_schema','','area')}
        <div class="pb-row"><span id="pb${label}Hint"></span><button class="btn sm" data-format="pbM${label}">Format JSON</button></div></div>`).join('')}
      </div>
    </div>
    <div data-pane="code">
      ${f('pbMSource','Python source','source','','area')}
      ${m.imported && pbUI.methods.some(other=>other!==m && other.module===m.module)?'<p>Shared module. Code changes apply to every method in this module.</p>':''}
      <p>Define <code>${esc(m.handler || 'execute')}(context, inputs)</code> and return a dictionary matching the output schema.</p>
    </div>`;
  $('#pbMethodTabs').onchange = e => {
    pbUI.active = Number(e.target.value);
    pbRenderMethodEditor();
  };
  $('#pbDuplicate').onclick = () => {
    let n=2;
    const copy = {...m};
    do {
      copy.module = m.module.trim()+'_'+n;
      copy.method_id = m.method_id.trim() ? m.method_id.trim()+'_'+n : '';
      n++;
    } while (pbUI.methods.some(x=>x.module.trim()===copy.module || (copy.method_id && x.method_id.trim()===copy.method_id)));
    pbUI.active = pbUI.methods.push(copy)-1;
    pbUI.tab = 'settings';
    pbRenderMethodEditor();
    $('#pbMId').select();
  };
  $('#pbRemove').onclick = async () => {
    if (pbUI.methods.length<2 || !await confirmDialog({title:'Remove method?',message:'Delete '+(m.method_id || m.module)+' and its code from this draft?',confirmText:'Remove',danger:true})) return;
    pbUI.methods.splice(pbUI.active,1);
    pbUI.active = Math.min(pbUI.active,pbUI.methods.length-1);
    pbRenderMethodEditor();
  };
  $$('[data-tab]').forEach(b=>b.onclick=()=>pbSelectTab(b.dataset.tab));
  $$('[data-format]').forEach(b=>b.onclick=()=>{
    const el = $('#'+b.dataset.format);
    const parsed = pbParseSchema(el.value);
    if (!parsed.ok) { el.focus(); return; }
    el.value = JSON.stringify(parsed.schema,null,2);
    el.dispatchEvent(new Event('input',{bubbles:true}));
  });
  pbSelectTab(pbUI.tab || 'settings');
  pbRefresh();
}

function pbRefresh() {
  const {errors,warnings,targets} = pbValidate();
  $('#pbDefCount').textContent = pbUI.defs.length;
  $('#pbCount').textContent = pbUI.methods.length;
  $('#pbPackage').textContent = pbZipName();
  $('#pbStatus').textContent = errors.length ? 'In progress' : 'Ready to package';
  $('#pbStatus').classList.toggle('ready', !errors.length);
  const m = pbUI.methods[pbUI.active];
  $('#pbMethodTabs').selectedOptions[0].textContent = m.method_id || 'Method '+(pbUI.active+1);
  $('#pbMId').placeholder = (pbUI.identity.plugin_id || 'my_plugin')+'.'+m.module;
  $('label[for="pbMSource"]').textContent = 'methods/'+m.module+'.py';
  for (const label of ['Input','Output']) {
    const parsed = pbParseSchema(m[label.toLowerCase()+'_schema']);
    const hint = $('#pb'+label+'Hint');
    hint.textContent = parsed.ok ? 'Valid JSON' : parsed.error;
    hint.className = parsed.ok ? 'ready' : 'invalid';
    $('#pbM'+label).setAttribute('aria-invalid',String(!parsed.ok));
  }
  if (pbUI.step !== 'review') return;
  const issues = [...errors,...warnings];
  $('#pbReview').innerHTML = `<b class="${errors.length?'invalid':'ready'}">${errors.length?errors.length+(errors.length===1?' issue to fix':' issues to fix'):'Ready to package'}</b>
    ${issues.map((msg,i)=>`<button data-issue="${i}" class="${i<errors.length?'invalid':''}">${i<errors.length?'':'Tip · '}${esc(msg)} →</button>`).join('')}`;
  $$('[data-issue]').forEach(b=>b.onclick=()=>{
    const {field, method, definition} = targets[b.dataset.issue];
    if (definition !== undefined) {
      pbUI.selected = definition;
      pbStep('definitions');
      $('#pbRaw').focus();
      return;
    }
    if (method !== null) {
      pbUI.active = method;
      pbUI.tab = ['MInput','MOutput'].includes(field) ? 'schema' : field === 'MSource' ? 'code' : 'settings';
      pbRenderMethodEditor();
    }
    pbStep(method !== null || field === 'AddMethod' ? 'methods' : 'plugin');
    const el = $('#pb'+field);
    if (el.closest('details')) el.closest('details').open=true;
    el.focus();
  });
  $('#pbDownload').disabled = !!errors.length;
  $('#pbUpload').disabled = !!errors.length || pbUploading;
  const files = pbFiles();
  const names = Object.keys(files);
  if (!names.includes(pbUI.previewFile)) pbUI.previewFile = 'manifest.json';
  $('#pbFilesTabs').innerHTML = names.map(n=>`<option ${n===pbUI.previewFile?'selected':''}>${esc(n)}</option>`).join('');
  $('#pbFilePreview').textContent = files[pbUI.previewFile];
  $('#pbFileMeta').textContent = names.length+' files · '+pbZipName();
}

/* ---------------------------------- init ---------------------------------- */
function pbInit() {
  pbLoadPrefs();
  pbRestore();
  applyTheme();
  const themeBtn = $('#themeBtn');
  if (themeBtn) themeBtn.addEventListener('click', () => {
    pbState.theme = pbState.theme === 'dark' ? 'light' : 'dark';
    applyTheme();
    pbSavePrefs();
  });
  const connBtn = $('#connBtn');
  if (connBtn) connBtn.addEventListener('click', pbOpenConnModal);
  const root = $('#pbRoot');
  if (root) renderPluginBuilderView(root);
  pbCheckHealth();
}

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', pbInit);
else pbInit();
