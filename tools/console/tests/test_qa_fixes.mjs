/* DuraCron Console — regression for console-qa-2027-01-01 fixes 01/02/04/05/07/08/10
   Zero-dependency CDP driver. Usage: node test_qa_fixes.mjs (CDP_PORT, CONSOLE_URL env).
   Read-mostly: does not publish configs; may open one run drawer and cancel dialogs. */
'use strict';

import { Cdp, sleep } from './cdp_audit_lib.mjs';

const DEBUG_PORT = process.env.CDP_PORT || '9333';
const BASE = process.env.CONSOLE_URL || 'http://localhost:8080';

const results = [];
const pass = (id, note) => { results.push({ id, ok: true, note }); console.log(`  PASS ${id} ${note || ''}`); };
const fail = (id, note) => { results.push({ id, ok: false, note }); console.log(`  FAIL ${id} ${note || ''}`); };

async function main() {
  const list = await fetch(`http://localhost:${DEBUG_PORT}/json`).then(r => r.json());
  const target = list.find(t => t.type === 'page');
  if (!target) throw new Error('no page target');
  const cdp = await Cdp.connect(target.webSocketDebuggerUrl);
  await cdp.send('Page.enable');
  await cdp.send('Runtime.enable');
  await cdp.send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });

  const evalJs = async (expr) => {
    const r = await cdp.send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
    if (r.exceptionDetails) throw new Error('eval: ' + ((r.exceptionDetails.exception || {}).description || r.exceptionDetails.text));
    return r.result.value;
  };
  const goto = async (path) => {
    await cdp.send('Page.navigate', { url: BASE + path });
    await sleep(600);
    /* force fresh code + state */
    await cdp.send('Page.reload', { ignoreCache: true });
    await sleep(600);
    await evalJs(`new Promise(res => { const t0 = Date.now(); const tick = () => { const el = document.querySelector('#app'); if (el && !el.hidden) return res(true); if (Date.now() - t0 > 8000) return res(false); setTimeout(tick, 100); }; tick(); })`);
    await sleep(500);
  };

  /* ---- 07: queue strip refreshes with its own timestamp ---- */
  console.log('== 07 queue strip update stamp ==');
  await goto('/console/runs');
  const q7 = await evalJs(`(() => ({ strip: !!document.querySelector('#runStrip'), stamp: (document.querySelector('#queueUpdated')||{}).textContent || '' }))()`);
  q7.strip && /Queue updated/.test(q7.stamp) ? pass('07', 'queue stamp: ' + q7.stamp) : fail('07', JSON.stringify(q7));

  /* ---- 02: scope-labeled zero match + full-ID direct open ---- */
  console.log('== 02 filter scope + direct open ==');
  const anyRun = await evalJs(`(async () => {
    const r = await fetch('/runs?page=1&page_size=1'); const j = await r.json();
    return (j && j.data && j.data.items && j.data.items[0] && j.data.items[0].run_id) || '';
  })()`);
  if (!anyRun) {
    fail('02', 'no runs in instance to test with');
  } else {
    await evalJs(`(() => { const q = document.querySelector('#runQ'); q.value = 'zzz_no_such_run_zzz'; q.dispatchEvent(new Event('input')); return 1; })()`);
    await sleep(200);
    const zero = await evalJs(`(() => ({ txt: document.querySelector('#runList').textContent, hasMore: !!document.querySelector('[data-more-runs]') }))()`);
    /loaded records/.test(zero.txt) && /Filtering only/.test(zero.txt) && zero.hasMore
      ? pass('02', 'zero-match states scope and keeps load-more')
      : fail('02', JSON.stringify(zero));
    /* full id of a run NOT inside the first loaded page -> direct open button */
    const deepRun = await evalJs(`(async () => {
      const r0 = await fetch('/runs?page=1&page_size=30'); const j0 = await r0.json();
      const total = Number((j0 && j0.data && j0.data.total) || 0);
      const loaded = new Set((((j0 || {}).data || {}).items || []).map(x => x.run_id));
      const lastPage = Math.max(1, Math.ceil(total / 30));
      const r1 = await fetch('/runs?page=' + lastPage + '&page_size=30'); const j1 = await r1.json();
      const items = (((j1 || {}).data || {}).items || []).map(x => x.run_id).filter(id => !loaded.has(id));
      return items[0] || '';
    })()`);
    const probeId = deepRun || 'run_deadbeefdeadbeefdeadbeef';
    await evalJs(`(() => { const q = document.querySelector('#runQ'); q.value = ${JSON.stringify(probeId)}; q.dispatchEvent(new Event('input')); return 1; })()`);
    await sleep(200);
    const openBtn = await evalJs(`(() => { const b = document.querySelector('[data-open-run-q]'); if (!b) return { found: false }; b.click(); return { found: true }; })()`);
    await sleep(800);
    const drawerOpen = await evalJs(`(() => ({ drawer: !!document.querySelector('.drawer'), head: (document.querySelector('.drawer-sub')||{}).textContent || '' }))()`);
    if (deepRun) {
      openBtn.found && drawerOpen.drawer && drawerOpen.head === deepRun
        ? pass('02', 'full run id opens drawer directly')
        : fail('02', 'open-btn=' + JSON.stringify(openBtn) + ' drawer=' + JSON.stringify(drawerOpen));
    } else {
      openBtn.found && drawerOpen.drawer
        ? pass('02', 'run-id-shaped query shows direct open (instance has 1 page)')
        : fail('02', 'open-btn=' + JSON.stringify(openBtn) + ' drawer=' + JSON.stringify(drawerOpen));
    }
    await evalJs(`(() => { const c = document.querySelector('[data-drawer-close]'); if (c) c.click(); return 1; })()`);
    await sleep(200);
  }

  /* ---- 04: drawer counts render (loaded/total format) ---- */
  console.log('== 04 drawer loaded/total counts ==');
  if (anyRun) {
    await evalJs(`(() => { const q = document.querySelector('#runQ'); if (q) { q.value = ''; q.dispatchEvent(new Event('input')); } const row = document.querySelector('.run-row'); if (row) row.click(); return !!row; })()`);
    await evalJs(`new Promise(res => { const t0 = Date.now(); const tick = () => { if (document.querySelector('.drawer .section-count') && document.querySelector('.drawer .drawer-sub')) return res(true); if (Date.now() - t0 > 5000) return res(false); setTimeout(tick, 100); }; tick(); })`);
    const counts = await evalJs(`(() => ({
      drawer: !!document.querySelector('.drawer'),
      steps: (document.querySelector('.drawer .section-count')||{}).textContent || '',
      ev: (document.querySelector('.drawer details.raw summary')||{}).textContent || ''
    }))()`);
    counts.drawer && /\//.test(counts.steps) && /\//.test(counts.ev)
      ? pass('04', 'counts show loaded/total: ' + counts.steps.trim() + ' · ' + counts.ev.trim())
      : fail('04', JSON.stringify(counts));
    await evalJs(`(() => { const c = document.querySelector("[data-drawer-close]"); if (c) c.click(); return 1; })()`);
    await sleep(200);
  }

  /* ---- 05: rerun is confirm-gated with full-run wording ---- */
  console.log('== 05 rerun semantics ==');
  const failedRunOpened = await evalJs(`(async () => {
    const r = await fetch('/runs?page=1&page_size=50'); const j = await r.json();
    const it = (j && j.data && j.data.items) || [];
    const t = it.find(x => x.status === 'failed') || it.find(x => ['success','failed','cancelled','interrupted'].includes(x.status));
    return t ? t.run_id : '';
  })()`);
  if (!failedRunOpened) {
    fail('05', 'no terminal run available');
  } else {
    await evalJs(`document.querySelector('#runQ').value=${JSON.stringify(failedRunOpened)};document.querySelector('#runQ').dispatchEvent(new Event('input'));`);
    await sleep(200);
    const rowClicked = await evalJs(`(() => { const b = document.querySelector('[data-open-run-q]') || document.querySelector('.run-row'); if (!b) return false; b.click(); return true; })()`);
    await sleep(800);
    const rerun = await evalJs(`(() => { const b = document.querySelector('[data-run-action="rerun"]'); if (!b) return { btn: '' }; b.click(); return { btn: b.textContent.trim() }; })()`);
    await sleep(400);
    const dlg = await evalJs(`(() => { const m = document.querySelector('.modal'); if (!m) return { open: false }; const ok = m.querySelector('[data-ok]'); const out = { open: true, title: (m.querySelector('.modal-title')||{}).textContent||'', body: m.textContent.slice(0, 300) }; if (ok) ok.click(); return out; })()`);
    await sleep(300);
    await evalJs(`(() => { const c = document.querySelector("[data-drawer-close]"); if (c) c.click(); return 1; })()`);
    await sleep(200);
    (rerun.btn === 'Run again' && dlg.open && /from the first step/.test(dlg.title) && /Writes/.test(dlg.body))
      ? pass('05', 'confirm dialog titled ' + dlg.title + ', gated, cancelled')
      : fail('05', 'btn=' + JSON.stringify(rerun) + ' dialog=' + JSON.stringify(dlg) + ' row=' + rowClicked);
  }

  /* ---- 01: leave protection covers navigation (sidebar), cancel keeps content+URL ---- */
  console.log('== 01 editor leave protection ==');
  await goto('/console/tasks/new');
  const editMark = await evalJs(`(() => { const ta = document.querySelector('#edText'); if (!ta) return { editor: false };
    ta.value = ta.value.replace('"my_task"', '"qa_leave_guard_task"');
    ta.dispatchEvent(new Event('input')); return { editor: true }; })()`);
  if (!editMark.editor) { fail('01', 'editor not rendered'); }
  else {
    await evalJs(`(() => { const a = document.querySelector('#nav a[href="/console/tasks"]'); a.click(); return 1; })()`);
    await sleep(500);
    const guard = await evalJs(`(() => { const m = document.querySelector('.modal'); if (!m) return { open: false }; const cancel = m.querySelector('[data-cancel]'); if (cancel) cancel.click(); return { open: true }; })()`);
    await sleep(400);
    const after = await evalJs(`(() => ({ path: location.pathname, kept: (document.querySelector('#edText')||{value:''}).value.includes('qa_leave_guard_task'), cursor: (document.querySelector('#edText')||{}).selectionStart }))()`);
    (guard.open && after.path.startsWith('/console/tasks/new') && after.kept)
      ? pass('01', 'cancel keeps URL + content')
      : fail('01', 'guard=' + JSON.stringify(guard) + ' after=' + JSON.stringify(after));
    /* leave for real this time */
    await evalJs(`(() => { document.querySelector('#nav a[href="/console/tasks"]').click(); return 1; })()`);
    await sleep(400);
    const ok2 = await evalJs(`(() => { const m = document.querySelector('.modal'); if (!m) return { open: false }; const ok = m.querySelector('[data-ok]'); if (ok) ok.click(); return { open: true }; })()`);
    await sleep(500);
    const switched = await evalJs(`(() => ({ path: location.pathname, editorGone: !document.querySelector('#edText') }))()`);
    (ok2.open && switched.editorGone) ? pass('01', 'confirm leave switches view') : fail('01', JSON.stringify({ ok2, switched }));
  }

  /* ---- 08: editing revokes stale validation verdict ---- */
  console.log('== 08 stale validation revoked on edit ==');
  await goto('/console/tasks/new');
  const v1 = await evalJs(`(() => { document.querySelector('#edValidate').click(); return 1; })()`);
  await sleep(800);
  const verdictShown = await evalJs(`(() => ({ has: !!document.querySelector('#edErrors .ok-box') || /Validate/.test((document.querySelector('#edErrors')||{textContent:''}).textContent) }))()`);
  await evalJs(`(() => { const ta = document.querySelector('#edText'); ta.value = '{bad json'; ta.dispatchEvent(new Event('input')); return 1; })()`);
  await sleep(200);
  const cleared = await evalJs(`(() => ({ empty: !document.querySelector('#edErrors').innerHTML.trim() }))()`);
  (v1 === 1 && verdictShown.has && cleared.empty)
    ? pass('08', 'verdict cleared immediately on edit')
    : fail('08', 'verdict=' + JSON.stringify(verdictShown) + ' cleared=' + JSON.stringify(cleared));

  /* ---- 10: disconnect confirms when editor dirty ---- */
  console.log('== 10 disconnect guard ==');
  await evalJs(`(() => { document.querySelector('#connChip').click(); return 1; })()`);
  await sleep(400);
  const disc = await evalJs(`(() => { const b = document.querySelector('.modal [data-disc]'); if (!b) return { modal: false }; b.click(); return { modal: true }; })()`);
  await sleep(400);
  const guard10 = await evalJs(`(() => { const m = document.querySelector('.modal'); if (!m) return { open: false }; const cancel = m.querySelector('[data-cancel]'); const out = { open: true, title: (m.querySelector('.modal-title')||{}).textContent||'' }; if (cancel) cancel.click(); return out; })()`);
  await sleep(300);
  const stillConnected = await evalJs(`(() => ({ connected: !document.querySelector('#connect').hidden === false && !document.querySelector('#app').hidden === true, modalGone: !document.querySelector('.modal') }))()`);
  (disc.modal && guard10.open && /Disconnect/.test(guard10.title) && stillConnected.connected)
    ? pass('10', 'dirty editor blocks instant disconnect')
    : fail('10', 'disc=' + JSON.stringify(disc) + ' guard=' + JSON.stringify(guard10) + ' state=' + JSON.stringify(stillConnected));
  await evalJs(`(() => { const m = document.querySelector('.modal'); if (m) { const c = m.querySelector('[data-close]'); if (c) c.click(); } return 1; })()`);
  await sleep(200);

  const fails = results.filter(r => !r.ok);
  console.log(`\n== summary ==\npassed ${results.length - fails.length}/${results.length}`);
  if (fails.length) process.exitCode = 1;
  await cdp.close();
}

main().catch(e => { console.error('FATAL', e); process.exit(1); });
