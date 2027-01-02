/* DuraCron Console — zero-dependency CDP audit driver (Node >= 22, built-in WebSocket) */
'use strict';

const DEBUG_PORT = process.env.CDP_PORT || '9333';
const BASE = process.env.CONSOLE_URL || 'http://localhost:8080';

class Cdp {
  constructor(ws) { this.ws = ws; this.id = 0; this.pending = new Map(); this.listeners = []; }
  static async connect(url) {
    const ws = new WebSocket(url);
    await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
    const cdp = new Cdp(ws);
    ws.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.id && cdp.pending.has(msg.id)) {
        const { resolve, reject } = cdp.pending.get(msg.id);
        cdp.pending.delete(msg.id);
        msg.error ? reject(new Error(msg.error.message)) : resolve(msg.result);
      } else if (msg.method) cdp.listeners.forEach(fn => fn(msg));
    };
    return cdp;
  }
  send(method, params = {}) {
    const id = ++this.id;
    this.ws.send(JSON.stringify({ id, method, params }));
    return new Promise((resolve, reject) => this.pending.set(id, { resolve, reject }));
  }
  on(fn) { this.listeners.push(fn); }
  close() { this.ws.close(); }
}

const sleep = (ms) => new Promise(r => setTimeout(r, ms));

async function main() {
  // find or create page target
  const list = await fetch(`http://localhost:${DEBUG_PORT}/json`).then(r => r.json());
  let target = list.find(t => t.type === 'page');
  if (!target) throw new Error('no page target');
  const cdp = await Cdp.connect(target.webSocketDebuggerUrl);
  await cdp.send('Page.enable');
  await cdp.send('Runtime.enable');
  await cdp.send('Log.enable');
  await cdp.send('Network.enable');
  await cdp.send('Network.setCacheDisabled', { cacheDisabled: true });
  await cdp.send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 900, deviceScaleFactor: 2, mobile: false });

  const consoleErrors = [];
  cdp.on(msg => {
    if (msg.method === 'Runtime.exceptionThrown') {
      const d = msg.params.exceptionDetails;
      consoleErrors.push((d.exception && (d.exception.description || d.exception.value)) || d.text);
    }
    if (msg.method === 'Log.entryAdded' && msg.params.entry.level === 'error' && !/favicon/.test(msg.params.entry.text)) {
      consoleErrors.push('[log] ' + msg.params.entry.text);
    }
  });

  async function evalJs(expr) {
    const r = await cdp.send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
    if (r.exceptionDetails) throw new Error('eval: ' + ((r.exceptionDetails.exception || {}).description || r.exceptionDetails.text));
    return r.result.value;
  }
  async function goto(path) {
    await cdp.send('Page.navigate', { url: BASE + path });
    await sleep(700);
    // wait for app visible
    await evalJs(`new Promise(res => { const t0 = Date.now(); const tick = () => { const el = document.querySelector('#app'); if (el && !el.hidden) return res(true); if (Date.now() - t0 > 8000) return res(false); setTimeout(tick, 100); }; tick(); })`);
    await sleep(400);
  }
  async function shot(name) {
    const r = await cdp.send('Page.captureScreenshot', { format: 'png' });
    const { writeFileSync } = await import('node:fs');
    writeFileSync(`/tmp/console-shot-${name}.png`, Buffer.from(r.data, 'base64'));
    return `/tmp/console-shot-${name}.png`;
  }

  const issues = [];
  const issue = (route, kind, detail) => { issues.push({ route, kind, detail }); console.log(`  [${kind}] ${route}: ${detail}`); };

  // scroll audit inside the page
  const SCROLL_AUDIT = `(() => {
    const out = [];
    const mark = (el, label) => {
      if (!el) return;
      const vOver = el.scrollHeight - el.clientHeight;
      const hOver = el.scrollWidth - el.clientWidth;
      const cs = getComputedStyle(el);
      const vScrollable = vOver > 2 && /(auto|scroll)/.test(cs.overflowY);
      const hScrollable = hOver > 2 && /(auto|scroll)/.test(cs.overflowX);
      if (vScrollable || hScrollable) out.push({ el: label, vOver, hOver, h: el.clientHeight });
    };
    mark(document.scrollingElement || document.documentElement, 'window');
    mark(document.body, 'body');
    document.querySelectorAll('.main, .view, .side, .nav, .drawer-body, .modal, .modal-body, .code, .code-editor, .textarea, .list').forEach((el, i) => {
      const cls = (el.className && String(el.className).slice(0, 40)) || el.tagName;
      mark(el, cls + '#' + i + (el.id ? '#' + el.id : ''));
    });
    // also flag: window scrolls while .main scrolls (true double scrollbar)
    const win = document.scrollingElement || document.documentElement;
    if (win.scrollHeight - win.clientHeight > 2) {
      const main = document.querySelector('.main');
      if (main && main.scrollHeight - main.clientHeight > 2) out.push({ el: 'DOUBLE: window + .main both scroll', vOver: win.scrollHeight - win.clientHeight, hOver: 0, h: win.clientHeight });
    }
    return out;
  })()`;

  const routes = ['/console/runs', '/console/tasks', '/console/overview', '/console/functions', '/console/methods', '/console/database', '/console/tester', '/console/tasks/new'];

  console.log('== route audit ==');
  for (const route of routes) {
    await goto(route);
    const found = await evalJs(SCROLL_AUDIT);
    for (const f of found) {
      // window scroll on long native pages is expected; only flag inner+outer combos and unexpected horizontals
      if (String(f.el).startsWith('DOUBLE') || f.hOver > 2 || (!String(f.el).startsWith('window') && f.vOver > 2 && !['.main#0', '.view#0'].includes(String(f.el).split(/#\d/)[0] + '#' + String(f.el).split('#').pop()))) {
        issue(route, 'scroll', JSON.stringify(f));
      } else {
        console.log(`  [info] ${route}: ${JSON.stringify(f)}`);
      }
    }
    await shot(route.replace(/[^a-z0-9]/gi, '_'));
  }

  // editor route: needs a real task — list tasks first via API in page context
  await goto('/console/tasks');
  const firstTask = await evalJs(`(async () => {
    const r = await fetch('/tasks?page=1&page_size=1'); const j = await r.json();
    const t = j && j.data && j.data.items && j.data.items[0];
    if (!t) return null;
    const cur = (t.versions || []).filter(v => v.status === 'published').sort((a,b)=>String(b.version).localeCompare(a.version))[0] || (t.versions||[])[0];
    return cur ? { id: t.task_id, ver: cur.version } : null;
  })()`);
  if (firstTask) {
    const editRoute = `/console/tasks/edit/${encodeURIComponent(firstTask.id)}/${encodeURIComponent(firstTask.ver)}`;
    await goto(editRoute);
    const found = await evalJs(SCROLL_AUDIT);
    for (const f of found) issue(editRoute, 'scroll/editor', JSON.stringify(f));
    await shot('editor');
    // long JSON: paste 300 lines and re-audit
    await evalJs(`(() => { const ta = document.querySelector('#edText'); const lines = []; for (let i=0;i<200;i++) lines.push('  "k'+i+'": "v",'); ta.value = '{\\n' + lines.join('\\n') + '\\n}'; ta.dispatchEvent(new Event('input')); return ta.scrollHeight; })()`);
    await sleep(200);
    const found2 = await evalJs(SCROLL_AUDIT);
    for (const f of found2) issue(editRoute + ' (long content)', 'scroll/editor-long', JSON.stringify(f));
    await shot('editor_long');
  } else {
    console.log('  (no tasks in instance; editor scroll test via /console/tasks/new only)');
  }

  // modal overflow: open run dialog if any published task
  await goto('/console/tasks');
  const modalCheck = await evalJs(`(async () => {
    const btn = document.querySelector('[data-run-task]:not([disabled])');
    if (!btn) return 'no runnable task';
    btn.click();
    await new Promise(r => setTimeout(r, 900));
    const m = document.querySelector('.modal');
    if (!m) return 'modal did not open';
    return { modalH: m.getBoundingClientRect().height, vh: innerHeight, overflows: m.getBoundingClientRect().height > innerHeight, backdropScroll: getComputedStyle(document.querySelector('.modal-backdrop')).overflowY };
  })()`);
  console.log('  modal:', JSON.stringify(modalCheck));
  if (modalCheck && modalCheck.overflows) issue('/console/tasks run dialog', 'modal', 'modal taller than viewport');

  // nav / sidebar overflow
  await goto('/console/runs');
  const navCheck = await evalJs(`(() => { const nav = document.querySelector('#nav'); const side = document.querySelector('.side'); return { navH: nav.scrollHeight, navCliH: nav.clientHeight, sideH: side.scrollHeight, sideCliH: side.clientHeight, navScrolls: nav.scrollHeight > nav.clientHeight + 2, sideClips: side.scrollHeight > side.clientHeight + 2 && getComputedStyle(side).overflowY === 'visible' }; })()`);
  console.log('  nav:', JSON.stringify(navCheck));

  // dark theme quick check
  await evalJs(`document.querySelector('#themeBtn').click()`);
  await sleep(200);
  await shot('dark_runs');
  await evalJs(`document.querySelector('#themeBtn').click()`);

  console.log('\\n== console errors ==');
  console.log(consoleErrors.length ? consoleErrors.map(e => '  ' + e.split('\\n')[0].slice(0, 160)).join('\\n') : '  (none)');

  console.log('\\n== summary ==');
  console.log('issues: ' + issues.length);
  await cdp.close();
}

main().catch(e => { console.error('FATAL', e); process.exit(1); });
