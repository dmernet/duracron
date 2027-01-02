/* Expression panel functional test */
import { Cdp } from './cdp_audit_lib.mjs';
const sleep = (ms) => new Promise(r => setTimeout(r, ms));
const list = await fetch(`http://localhost:${process.env.CDP_PORT || '9333'}/json`).then(r => r.json());
const t = list.find(x => x.type === 'page');
const cdp = await Cdp.connect(t.webSocketDebuggerUrl);
await cdp.send('Page.enable'); await cdp.send('Runtime.enable'); await cdp.send('Network.enable');
await cdp.send('Network.setCacheDisabled', { cacheDisabled: true });
await cdp.send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 900, deviceScaleFactor: 2, mobile: false });

async function evalJs(expr) {
  const r = await cdp.send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
  if (r.exceptionDetails) throw new Error(JSON.stringify(r.exceptionDetails, null, 1).slice(0, 400));
  return r.result.value;
}

await cdp.send('Page.navigate', { url: 'http://localhost:8080/console/tasks/new?v=' + Date.now() });
await sleep(1200);
console.log('panel open:', await evalJs(`(() => { document.querySelector('#edExprBtn').click(); return !document.querySelector('#exprPanel').hidden; })()`));
await sleep(1500);
console.log('fn list items:', await evalJs(`document.querySelectorAll('#exprFnList .expr-fn').length`));
console.log('refs:', await evalJs(`[...document.querySelectorAll('.expr-ref')].map(b => b.getAttribute('data-ref'))`));

// evaluate an expression (valid fn)
await evalJs(`(() => {
  document.querySelector('#exprInput').value = 'string.trim(input.name)';
  document.querySelector('#exprInputJson').value = '{"name":"  duracron  "}';
  document.querySelector('#exprEval').click();
  return true;
})()`);
await sleep(900);
console.log('eval result:', await evalJs(`document.querySelector('#exprResult').textContent`));

// object value + nested fn
await evalJs(`(() => {
  document.querySelector('#exprInput').value = '\${{"ok": array.sum([1,2,3]), "when": now().format("yyyy-MM-dd")}}';
  document.querySelector('#exprEval').click();
  return true;
})()`);
await sleep(900);
console.log('object result:', await evalJs(`document.querySelector('#exprResult').textContent`));

// error case
await evalJs(`(() => {
  document.querySelector('#exprInput').value = 'nonexistent.fn(1)';
  document.querySelector('#exprEval').click();
  return true;
})()`);
await sleep(900);
console.log('error result:', await evalJs(`document.querySelector('#exprResult').textContent.slice(0,120)`));

// search filter
await evalJs(`(() => { const s = document.querySelector('#exprFnSearch'); s.value = 'json'; s.dispatchEvent(new Event('input')); return true; })()`);
await sleep(200);
console.log('filtered fns:', await evalJs(`[...document.querySelectorAll('#exprFnList .sig')].map(e => e.textContent).slice(0,8)`));

// fn click inserts into expr input
await evalJs(`(() => { document.querySelector('#exprFnList .expr-fn').click(); return document.querySelector('#exprInput').value; })()`);

await cdp.send('Page.captureScreenshot', {}).then(async r => {
  const { writeFileSync } = await import('node:fs');
  writeFileSync('/tmp/console-shot-expr.png', Buffer.from(r.data, 'base64'));
});
cdp.close();
console.log('done');
