/* Mobile viewport check (<=860px) */
import { Cdp } from './cdp_audit_lib.mjs';
const sleep = (ms) => new Promise(r => setTimeout(r, ms));
const list = await fetch(`http://localhost:${process.env.CDP_PORT || '9333'}/json`).then(r => r.json());
const t = list.find(x => x.type === 'page');
const cdp = await Cdp.connect(t.webSocketDebuggerUrl);
await cdp.send('Page.enable'); await cdp.send('Runtime.enable'); await cdp.send('Network.enable');
await cdp.send('Network.setCacheDisabled', { cacheDisabled: true });
await cdp.send('Emulation.setDeviceMetricsOverride', { width: 780, height: 844, deviceScaleFactor: 2, mobile: true });
async function evalJs(expr) {
  const r = await cdp.send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
  if (r.exceptionDetails) throw new Error(JSON.stringify(r.exceptionDetails).slice(0, 300));
  return r.result.value;
}
for (const [name, path] of [['runs', '/console/runs'], ['tasks_new', '/console/tasks/new'], ['more_methods', '/console/methods']]) {
  await cdp.send('Page.navigate', { url: 'http://localhost:8080' + path + '?m=' + Date.now() });
  await sleep(1100);
  const audit = await evalJs(`(() => {
    const win = document.scrollingElement || document.documentElement;
    const main = document.querySelector('.main');
    const nav = document.querySelector('#nav');
    const navRow = nav.getBoundingClientRect();
    return {
      windowScrolls: win.scrollHeight - win.clientHeight > 2,
      mainScrolls: main.scrollHeight - main.clientHeight > 2,
      navHorizontal: navRow.height < 80,
      navClipped: nav.scrollWidth > nav.clientWidth + 2,
      edTextH: (document.querySelector('#edText') || {}).clientHeight || null,
      vh: innerHeight
    };
  })()`);
  console.log(name, JSON.stringify(audit));
  const shot = await cdp.send('Page.captureScreenshot', { format: 'png' });
  const { writeFileSync } = await import('node:fs');
  writeFileSync('/tmp/console-shot-mobile-' + name + '.png', Buffer.from(shot.data, 'base64'));
}
cdp.close();
console.log('done');
