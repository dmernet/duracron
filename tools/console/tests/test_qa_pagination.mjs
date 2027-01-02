/* DuraCron Console — simulated regression for QA issue 03 (pagination insert + refresh visibility).
   Stubs window.request with fake paged data; does not touch the real instance.
   Usage: node test_qa_pagination.mjs (CDP_PORT, CONSOLE_URL env). */
'use strict';

import { Cdp, sleep } from './cdp_audit_lib.mjs';

const DEBUG_PORT = process.env.CDP_PORT || '9333';
const BASE = process.env.CONSOLE_URL || 'http://localhost:8080';

async function main() {
  const list = await fetch(`http://localhost:${DEBUG_PORT}/json`).then(r => r.json());
  const target = list.find(t => t.type === 'page');
  if (!target) throw new Error('no page target');
  const cdp = await Cdp.connect(target.webSocketDebuggerUrl);
  await cdp.send('Page.enable');
  await cdp.send('Runtime.enable');
  await cdp.send('Network.enable');
  await cdp.send('Network.setCacheDisabled', { cacheDisabled: true });
  const evalJs = async (expr) => {
    const r = await cdp.send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
    if (r.exceptionDetails) throw new Error('eval: ' + ((r.exceptionDetails.exception || {}).description || r.exceptionDetails.text));
    return r.result.value;
  };
  await cdp.send('Page.navigate', { url: BASE + '/console/runs' });
  await sleep(600);
  await cdp.send('Page.reload', { ignoreCache: true });
  await sleep(600);
  await evalJs(`new Promise(res => { const t0 = Date.now(); const tick = () => { const el = document.querySelector('#app'); if (el && !el.hidden) return res(true); if (Date.now() - t0 > 8000) return res(false); setTimeout(tick, 100); }; tick(); })`);
  await sleep(400);

  const out = await evalJs(`(async () => {
    const mk = (i, status) => ({ run_id: 'run_' + String(i).padStart(16, '0'), task_id: 'sim_task', task_version: '1.0.0', status, trigger_source: 'api', created_at: new Date(Date.parse('2027-01-01T00:00:00Z') + i * 1000).toISOString() });
    const N = 61;
    let db = [];
    for (let i = N; i >= 1; i--) db.push(mk(i, 'success'));
    const origRequest = window.request;
    const okRes = (data) => ({ ok: true, status: 200, network: false, data, error: null });
    window.request = async (method, path) => {
      const u = new URL('http://x' + path);
      const page = Number(u.searchParams.get('page') || 1);
      const size = Number(u.searchParams.get('page_size') || 30);
      const items = db.slice((page - 1) * size, page * size);
      return okRes({ items, total: db.length, page, page_size: size });
    };
    const get = () => ({ rows: runsUI.rows.map(r => r.run_id), first: runsUI.rows[0] ? runsUI.rows[0].run_id : '', statuses: {} });
    const log = [];
    try {
      runsUI.filter = 'all'; runsUI.q = ''; runsUI.page = 1; runsUI.rows = []; runsUI.total = 0; runsUI.loadedFilter = null;
      await loadRuns(true);            /* initial replace load */
      log.push({ step: 'page1', count: runsUI.rows.length, first: runsUI.rows[0] && runsUI.rows[0].run_id, page: runsUI.page, lf: runsUI.loadedFilter });
      runsUI.page += 1;
      await loadRuns(false, true);     /* load more -> page 2 */
      log.push({ step: 'loadmore', count: runsUI.rows.length, last: runsUI.rows[runsUI.rows.length - 1].run_id });
      /* simulate: a new run appears and an old one finishes as failed */
      const changed = runsUI.rows[runsUI.rows.length - 1].run_id;
      db = db.map(r => r.run_id === changed ? Object.assign({}, r, { status: 'failed' }) : r);
      db.unshift(mk(N + 1, 'success'));
      await loadRuns(true);            /* polling refresh -> replace from page 1 with full loaded size */
      const after = get();
      const changedRow = runsUI.rows.find(r => r.run_id === changed);
      log.push({ step: 'refresh', count: after.rows.length, first: after.first, changed: changed, changedRow: changedRow ? changedRow.status : 'MISSING', size: Math.max(30, 60) });
      return { log, firstIsNew: after.first === 'run_' + String(N + 1).padStart(16, '0'), changedNowFailed: !!changedRow && changedRow.status === 'failed', rowsKept: after.rows.length >= 61 };
    } finally {
      window.request = origRequest;
    }
  })()`);

  console.log('log:', JSON.stringify(out.log));
  const ok = out.firstIsNew && out.changedNowFailed && out.rowsKept;
  console.log(ok ? 'PASS 03 new run visible on refresh, terminal state updated, loaded rows kept'
                 : 'FAIL 03 ' + JSON.stringify(out));
  await cdp.close();
  if (!ok) process.exitCode = 1;
}

main().catch(e => { console.error('FATAL', e); process.exit(1); });
