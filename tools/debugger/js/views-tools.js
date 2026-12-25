/* Webhook tester and generic API console */
'use strict';

function httpStatusBadge(status, network) {
  if (network) return '<span class="http-status err">NETWORK ERROR</span>';
  const s = Number(status || 0);
  const cls = s >= 200 && s < 300 ? 'ok' : (s >= 400 && s < 500 ? 'warn' : 'err');
  return `<span class="http-status ${cls}">HTTP ${esc(String(s))}</span>`;
}

function renderRawResponseHtml(entry) {
  if (!entry) {
    return `<div class="empty-state" style="padding:34px 12px">
      <div class="empty-ico">${icon('send', 19)}</div>
      <h4>Send a request to see the response here</h4>
      <p>Shows HTTP  status code, duration, headers, and body (formatted automatically if JSON is JSON).</p>
    </div>`;
  }
  if (entry.network) {
    return `<div class="response-head">${httpStatusBadge(0, true)}<span class="small muted">Duration ${esc(fmtDuration(entry.duration))}</span></div>
      <div class="alert error"><div><div class="alert-title">${esc(entry.error && entry.error.message || 'Network request failed')}</div><div class="small">${esc(entry.error && entry.error.code || 'NETWORK_ERROR')}</div></div></div>
      ${connectedBannerHtml()}`;
  }
  const ct = (entry.headers && (entry.headers['content-type'] || '')) || '';
  const isJson = ct.includes('json') || entry.json !== null;
  let bodyHtml;
  if (entry.json !== null && entry.json !== undefined) bodyHtml = jsonBlock(entry.json, 'tall');
  else if (entry.text) bodyHtml = `<pre class="json tall">${esc(entry.text)}</pre>`;
  else bodyHtml = '<div class="muted small">(empty response body)</div>';
  const envelopeErr = entry.json && typeof entry.json === 'object' && entry.json.success === false && entry.json.error ? entry.json.error : null;
  return `<div class="response-head">
      ${httpStatusBadge(entry.status, false)}
      <span class="chip mono">${esc(fmtDuration(entry.duration))}</span>
      <span class="small muted">${esc(fmtTime(new Date(entry.ts).toISOString()))}</span>
      ${ct ? `<span class="chip mono">${esc(ct)}</span>` : ''}
    </div>
    ${envelopeErr ? `<div class="alert error"><div><div class="alert-title">${esc(envelopeErr.code || 'ERROR')} | ${esc(envelopeErr.message || '')}</div>${envelopeErr.details && envelopeErr.details.length ? jsonBlock(envelopeErr.details, 'short') : ''}</div></div>` : ''}
    <details style="margin-top:10px"><summary class="small muted" style="cursor:pointer">Response headers (${Object.keys(entry.headers || {}).length})</summary><div class="mt-8">${jsonBlock(entry.headers || {}, 'short')}</div></details>
    <div class="drawer-section"><div class="section-title">Response body</div>${bodyHtml}</div>
    ${entry.linkedRunId ? `<div class="alert ok"><div class="row wrap gap-8" style="width:100%">
        <span>Linked Run:</span><span class="mono">${esc(entry.linkedRunId)}</span>${entry.linkedRunStatus ? badge(entry.linkedRunStatus) : ''}
        <span class="spacer"></span>
        <button class="btn primary sm" data-open-run="${esc(entry.linkedRunId)}" type="button">Open Run Monitoring</button>
      </div></div>` : ''}`;
}

/* ================================================================== */
/* Webhook tester                                                      */
/* ================================================================== */
function liveReader(panel,tab){
  let controller,requestInfo,preview=[],cursor=0,bytes=0,dropped=false;
  const state={mode:'auto',reading:false,
    dispose(){controller?.abort();requestInfo=null;},
    stop(){controller?.abort();},
    async resume(headers){
      if(!requestInfo||state.reading)return;
      const result=await request('GET','/webhook-streams/'+encodeURIComponent(requestInfo.id),{
        custom:true,auth:false,log:false,headers:{...headers,'Last-Event-ID':String(cursor),
        'X-DuraCron-Resume-Token':requestInfo.token},live:{...state,resume:true}});
      if(!result.live)panel.textContent='Resume HTTP '+result.status;
      if([204,410].includes(result.status))requestInfo=null;
    },
    async consume(resp,mode,token,ctrl,elapsed){
      controller=ctrl;
      state.reading=true;
      const sse=mode==='sse',decoder=new TextDecoder(),reader=resp.body.getReader();
      const binary=!sse && !resp.headers.get('content-type')?.startsWith('text/');
      if(token || !sse){
        requestInfo=token?{id:resp.headers.get('x-duracron-stream-id'),token}:null;
        preview=[];cursor=bytes=0;dropped=false;
      }
      let first=null,partial='',hex=[],status='Live';
      const start=performance.now();
      function paint(){
        panel.textContent=mode.toUpperCase()+' · '+status+' · headers '+Math.round(elapsed)+' ms · first data '+(first??'-')+' ms · '+bytes+' bytes · last ID '+cursor+'\n'+(dropped?'Earlier preview omitted\n':'')+preview.join(sse?'\n':'');
        panel.style.whiteSpace='pre-wrap';panel.style.overflowWrap='anywhere';
      }
      function add(value){
        first??=Math.round(elapsed+performance.now()-start);
        preview.push(value);
        while(preview.length>200||new TextEncoder().encode(preview.join(sse?'\n':'')).length>262144){preview.shift();dropped=true;}
      }
      paint();
      try{
        while(true){
          const {value,done}=await reader.read();
          if(done)break;
          bytes+=value.byteLength;
          if(sse){
            partial=(partial+decoder.decode(value,{stream:true})).replaceAll('\r\n','\n');
            let end;
            while((end=partial.indexOf('\n\n'))>=0){
              const frame=partial.slice(0,end);partial=partial.slice(end+2);
              if(frame.startsWith(':'))continue;
              const id=Number(/^id: (\d+)$/m.exec(frame)?.[1]);
              if(!id||id<=cursor)continue;
              const event=/^event: (.+)$/m.exec(frame)?.[1];
              const data=JSON.parse(/^data: (.+)$/m.exec(frame)?.[1]);
              add(id+' '+event+' '+JSON.stringify(data));cursor=id;
              if(['done','stream_error'].includes(event)){requestInfo=null;status=event==='done'?'Closed':'Error';}
            }
            if(partial.length>262144)throw Error('Oversized event');
          }else if(binary){
            hex.push(...value.subarray(0,64-hex.length));preview=[];
            add(hex.map(v=>v.toString(16).padStart(2,'0')).join(' '));
          }else add(decoder.decode(value,{stream:true}));
          paint();
        }
        if(status==='Live')status=requestInfo?'Detached':'Closed';
      }catch(e){status=ctrl.signal.aborted?'Stopped':'Error';}
      finally{if(status==='Error')await reader.cancel().catch(()=>{});state.reading=false;reader.releaseLock();paint();}
    }
  };
  tab.live=state;
  return state;
}
function viewWebhooks(root) {
  if (!state.connected) { renderNotConnected(root, 'Webhooks', 'Select or enter a webhook path, send requests, and inspect immediate responses and the linked Run.'); return; }
  root.innerHTML = `
    <div class="page-head">
      <div>
        <h1 class="page-title">Webhooks</h1>
        <p class="page-sub">Webhook endpoints do not require the admin token or login. A Response node returns the HTTP response early while later nodes continue in the background; open the linked Run on the right to monitor progress.</p>
      </div>
      <div class="page-actions">
        <button class="btn" id="whReloadRoutes" type="button">${icon('refresh', 14)} Refresh Routes</button>
      </div>
    </div>
    <div class="split">
      <div>
        <div class="card">
          <div class="card-head"><div class="card-title">${icon('webhooks', 15)} Request Builder</div><span class="card-sub">Send to <span class="mono" id="whBaseHint">${esc(baseUrl())}</span></span></div>
          <div class="card-body">
            <div class="field">
              <label>Select a configured Route (optional, auto-fills method and path)</label>
              <select class="select" id="whRouteSel"><option value="">Loading...</option></select>
              <div class="hint" id="whRouteHint">You can also skip Route selection and enter any webhook path manually below (for example, test an unknown path to get 404 <code>ROUTE_NOT_FOUND</code>).</div>
            </div>
            <div class="form-grid mt-12">
              <div class="field" style="max-width:150px">
                <label>HTTP Method</label>
                <select class="select" id="whMethod">
                  ${['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'].map(m => `<option value="${m}" ${m === 'POST' ? 'selected' : ''}>${m}</option>`).join('')}
                </select>
              </div>
              <div class="field">
                <label>Path (starts with /webhooks/)</label>
                <input class="input mono" id="whPath" value="" spellcheck="false" placeholder="/webhooks/inventory/orders">
              </div>
              <div class="field full">
                <label>Request body JSON</label>
                <textarea class="textarea" id="whBody" rows="9" spellcheck="false" placeholder='{"sku": "SKU-001", "delta": -1}'>{}</textarea>
                <div class="hint">Sent as-is; if the body is not valid JSON, DuraCron returns 400 <code>INVALID_REQUEST</code>, which is useful for testing error cases.</div>
              </div>
              <div class="field">
                <label>Idempotency-Key (optional header)</label>
                <input class="input mono" id="whIdem" placeholder="idempotency key; same key and request replays the committed response" maxlength="255" spellcheck="false">
              </div>
              <div class="field">
                <label>Extra headers JSON (optional)</label>
                <textarea class="textarea" id="whHeaders" rows="2" spellcheck="false" placeholder='{"X-Debug": "1"}'>${'{}'}</textarea>
              </div>
            </div>
            <div id="whReqMsg" class="editor-msg"></div>
            <div class="modal-actions" style="margin-top:12px">
              <select class="select sm" id="whMode"><option value="auto">Auto</option><option value="stream">Raw</option><option value="sse">SSE</option></select>
              <button class="btn ghost" type="button" id="whStop">Stop reading</button>
              <button class="btn ghost" type="button" id="whResume">Resume SSE</button>
              <button class="btn ghost" id="whResetBtn" type="button">Clear Response</button>
              <button class="btn primary" id="whSendBtn" type="button">${icon('send', 14)} Send Webhook</button>
            </div>
          </div>
        </div>
        <div class="card section-gap">
          <div class="card-head"><div class="card-title">Session History <span id="whHistoryCount" class="counter">0</span></div></div>
          <div class="card-body" id="whHistory"><div class="muted small">No Webhook  requests sent yet.</div></div>
        </div>
      </div>
      <div>
        <div class="card response-panel">
          <div class="card-head"><div class="card-title">${icon('info', 15)} Webhook Response</div><span class="card-sub">Actual HTTP  response (not the API envelope)</span></div>
          <div class="card-body" id="whResponse"></div>
        </div>
      </div>
    </div>`;
  const routeSel = $('#whRouteSel', root);
  const methodSel = $('#whMethod', root);
  const pathInput = $('#whPath', root);
  const bodyInput = $('#whBody', root);
  const headersInput = $('#whHeaders', root);
  const idemInput = $('#whIdem', root);
  const msgEl = $('#whReqMsg', root);
  const responseEl = $('#whResponse', root);
  const live=liveReader(responseEl,wb.active);
  $('#whStop',root).onclick=()=>{if(live.reading&&confirm('Stop reading? This detaches SSE or cancels raw output.'))live.stop();};
  $('#whResume',root).onclick=()=>{
    try{live.resume(JSON.parse(headersInput.value||'{}'));}catch(e){toast('Check request headers','warn');}
  };
  const historyEl = $('#whHistory', root);
  let routes = [];
  let lastAutoBody = bodyInput.value;
  let lastHistoryEntries = [];

  function defaultBodyForPath(p) {
    if (/inventory\/orders/i.test(p)) return JSON.stringify({ sku: 'SKU-001', delta: -1 }, null, 2);
    return '{}';
  }
  function updateBodyIfAuto(p) {
    const cur = bodyInput.value;
    if (!cur.trim() || cur === lastAutoBody) {
      const nb = defaultBodyForPath(p);
      bodyInput.value = nb;
      lastAutoBody = nb;
    }
  }
  function routeLabel(r) {
    return `${r.http_method} ${r.webhook_path || '/webhooks/' + r.path} | ${r.name || ''} | ${r.task_id}@${r.task_version}${r.enabled ? '' : ' (Disabled)'}`;
  }
  function renderRouteSelect() {
    const prev = state.webhookSelection;
    if (!routes.length) {
      patchHtml(routeSel, '<option value="">No  Route (enter path manually)</option>');
      return;
    }
    const opts = [`<option value="">- Do not select Route (manual input) -</option>`].concat(routes.map(r => `<option value="${esc(r.route_id)}">${esc(routeLabel(r))}</option>`));
    patchHtml(routeSel, opts.join(''));
    const hadExplicit = routes.some(r => r.route_id === prev);
    if (routeSel.dataset.initialized === '1') {
      const want = hadExplicit ? prev : '';
      if (routeSel.value !== want) routeSel.value = want;
      return;
    }
    routeSel.dataset.initialized = '1';
    let pick = routes.find(r => r.route_id === prev);
    if (!pick) pick = routes.find(r => r.enabled) || routes[0];
    if (pick) {
      routeSel.value = pick.route_id;
      applyRoute(pick, true);
    }
  }
  function applyRoute(route, updateBody = true) {
    if (!route) return;
    state.webhookSelection = route.route_id;
    methodSel.value = route.http_method || 'POST';
    if(pathInput.value!==(route.webhook_path||'/webhooks/'+route.path)){headersInput.value='{}';idemInput.value='';}
    pathInput.value = route.webhook_path || ('/webhooks/' + route.path);
    if (updateBody) updateBodyIfAuto(pathInput.value);
    const hint = $('#whRouteHint', root);
    if (hint) {
      hint.innerHTML = route.enabled
        ? `Selected: ${esc(route.name || route.route_id)} | Binding <code>${esc(route.task_id)}@${esc(route.task_version)}</code> | Input mapping ${route.config && route.config.input_mapping ? Object.keys(route.config.input_mapping).length + ' fields' : 'default'}`
        : `Note: this route is currently<b>Disabled</b>; triggering it returns 404 <code>ROUTE_NOT_FOUND</code>. `;
    }
  }
  async function loadRoutesForWebhook(silent = false) {
    const result = await fetchAllPages('/routes', 200, 5);
    if (state.view !== 'webhooks') return;
    if (!result.res || result.res.network) {
      if (!silent || !routes.length) patchHtml(routeSel, '<option value="">Failed to load routes (manual input still available)</option>');
      return;
    }
    routes = result.items || [];
    state.routesCache = routes;
    renderRouteSelect();
    renderHistory();
  }
  function renderHistory() {
    const countEl = $('#whHistoryCount', root);
    if (countEl) countEl.textContent = String(state.webhookHistory.length);
    if (!state.webhookHistory.length) {
      patchHtml(historyEl, '<div class="muted small">No Webhook  requests. Click a history item to restore the request and response.</div>');
      return;
    }
    patchHtml(historyEl, `<div class="history-list">${state.webhookHistory.map((h, i) => {
      const stat = h.network ? 'ERR' : h.status;
      const cls = h.network || h.status >= 400 ? 'color:var(--red)' : (h.status >= 200 && h.status < 300 ? 'color:var(--green)' : 'color:var(--amber)');
      return `<div class="history-item" data-history-idx="${i}">
        <span class="mono" style="font-weight:700">${esc(h.method)}</span>
        <span class="mono" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1">${esc(h.path)}</span>
        <span class="mono" style="${cls};font-weight:700">${esc(String(stat))}</span>
        <span class="faint">${esc(fmtDuration(h.duration))}</span>
        <span class="faint">${esc(fmtTime(new Date(h.ts).toISOString()))}</span>
      </div>`;
    }).join('')}</div>`);
  }
  function showResponse(entry) {
    lastHistoryEntries = state.webhookHistory;
    responseEl.innerHTML = renderRawResponseHtml(entry);
    bindRunOpenDelegation(responseEl);
    $$('.copy-btn', responseEl).forEach(b => b.addEventListener('click', () => copyText(b.getAttribute('data-copy-text'))));
  }
  routeSel.addEventListener('change', () => {
    const r = routes.find(x => x.route_id === routeSel.value);
    if (r) applyRoute(r, true);
    else {
      state.webhookSelection = null;
      const hint = $('#whRouteHint', root);
      if (hint) hint.textContent = 'Manual mode: fill in the HTTP  method and /webhooks/...  path below.';
    }
  });
  $('#whReloadRoutes', root).addEventListener('click', () => loadRoutesForWebhook(false));
  historyEl.addEventListener('click', (e) => {
    const item = e.target.closest('[data-history-idx]');
    if (!item) return;
    const h = state.webhookHistory[Number(item.getAttribute('data-history-idx'))];
    if (!h) return;
    methodSel.value = h.method;
    pathInput.value = h.path;
    bodyInput.value = h.reqBodyText || '';
    headersInput.value='{}';idemInput.value='';wb.active.review=true;
    showResponse(h);
  });
  $('#whResetBtn', root).addEventListener('click', () => { responseEl.innerHTML = renderRawResponseHtml(null); });
  $('#whSendBtn', root).addEventListener('click', async () => {
    msgEl.innerHTML = '';
    let path = pathInput.value.trim();
    if (!path) { msgEl.innerHTML = '<div class="validation-box error"><div class="v-title">Path cannot be empty</div></div>'; return; }
    if(wb.active.review&&!confirm('Review the target, omitted credentials and request body. Send now?'))return;
    if (!path.startsWith('/')) path = '/' + path;
    let extraHeaders = {};
    const rawHeaders = headersInput.value.trim();
    if (rawHeaders) {
      try { extraHeaders = JSON.parse(rawHeaders); } catch (e) {
        msgEl.innerHTML = `<div class="validation-box error"><div class="v-title">Request headers JSON parse failed</div><div>${esc(e.message)}</div></div>`;
        return;
      }
      if (!extraHeaders || typeof extraHeaders !== 'object' || Array.isArray(extraHeaders)) {
        msgEl.innerHTML = '<div class="validation-box error"><div class="v-title">Invalid headers</div><div>Enter a JSON  object, e.g. {"X-Debug": "1"}</div></div>';
        return;
      }
    }
    const headers = {};
    Object.keys(extraHeaders).forEach(k => { headers[String(k)] = String(extraHeaders[k]); });
    const idem = idemInput.value.trim();
    if (idem && !Object.keys(headers).some(k => k.toLowerCase() === 'idempotency-key')) headers['Idempotency-Key'] = idem;
    const bodyText = bodyInput.value;
    const hasBody = bodyText.trim().length > 0;
    if (hasBody && !Object.keys(headers).some(k => k.toLowerCase() === 'content-type')) headers['Content-Type'] = 'application/json';
    const sendBtn = $('#whSendBtn', root);
    sendBtn.disabled = true;
    sendBtn.innerHTML = '<span class="spinner"></span> Waiting for response...';
    const started = Date.now();
    let res;
    try {
      live.mode=$('#whMode',root).value;
      res = await request(methodSel.value, path, {
        live,
        custom:true,auth: false, headers, body: hasBody ? bodyText : undefined, rawBody: true,
        timeout: 65000, logLabel: `${methodSel.value} ${path}`
      });
    } finally {
      sendBtn.disabled = false;
      sendBtn.innerHTML = `${icon('send', 14)} Send Webhook`;
    }
    if(res.live)return;
    let linkedRunId = null;
    let linkedRunStatus = null;
    let linkedRouteId = null;
    // Try to locate the Run created by this webhook (best effort, does not fail the request display)
    if (res.status >= 200 && res.status < 300) {
      try {
        const runsRes = await request('GET', '/runs?trigger_source=webhook&page=1&page_size=10', { log: false });
        if (runsRes.ok && runsRes.data && Array.isArray(runsRes.data.items)) {
          const chosenRoute = routes.find(r => (r.webhook_path || '/webhooks/' + r.path) === path && r.http_method === methodSel.value) || routes.find(r => r.route_id === state.webhookSelection);
          const candidates = runsRes.data.items.filter(r => new Date(r.created_at).getTime() >= started - 2000);
          let match = null;
          if (chosenRoute) {
            match = candidates.find(r => r.trigger_ref === chosenRoute.route_id) || null;
            linkedRouteId = chosenRoute.route_id;
          }
          if (!match && candidates.length) match = candidates[0];
          if (match) { linkedRunId = match.run_id; linkedRunStatus = match.status; }
        }
      } catch (e) { /* ignore lookup errors */ }
    }
    const entry = {
      ts: Date.now(), method: methodSel.value, path, status: res.status, ok: res.ok, network: res.network,
      duration: res.duration, headers: res.headers, text: res.text, json: res.json, error: res.error,
      linkedRunId, linkedRunStatus, linkedRouteId,
      reqBodyText: bodyText, whHeadersText: rawHeaders, idem
    };
    state.webhookHistory.unshift({...entry,path:path.split('?')[0],headers:{},text:'',json:mask(entry.json),reqBodyText:preview(bodyText),whHeadersText:'',idem:''});
    if (state.webhookHistory.length > 20) state.webhookHistory.pop();
    showResponse(entry);
    renderHistory();
    if (res.network) toast('Webhook Request failed: network error or CORS blocked', 'error');
    else if (res.status >= 200 && res.status < 300) toast(`Webhook Response ${res.status} | ${fmtDuration(res.duration)}`, 'success', 2200);
    else toast(`Webhook Response ${res.status}`, 'warn', 2200);
  });
  state.currentRefresh = () => loadRoutesForWebhook(true);
  renderHistory();
  loadRoutesForWebhook(false);
}

/* ================================================================== */
/* API console                                                         */
/* ================================================================== */
function viewApi(root) {
  if (!state.connected) { renderNotConnected(root, 'API Console', 'Freely construct any management API  request and inspect status code, headers, and the response envelope.'); return; }
  const quick = [
    ['GET', '/healthz'], ['GET', '/readyz'], ['GET', '/tasks?page=1&page_size=20'],
    ['GET', '/runs?page=1&page_size=20'], ['GET', '/methods?page=1&page_size=50'],
    ['GET', '/plugins'], ['GET', '/routes'], ['GET', '/schedules'], ['GET', '/openapi.json']
  ];
  root.innerHTML = `
    <div class="page-head">
      <div>
        <h1 class="page-title">API Console</h1>
        <p class="page-sub">Compose HTTP requests. Supply credentials explicitly in Headers. Changing the target clears them.</p>
      </div>
    </div>
    <div class="split">
      <div class="card">
        <div class="card-head"><div class="card-title">${icon('api', 15)} Request</div><span class="card-sub">${esc(baseUrl())}</span></div>
        <div class="card-body">
          <div class="row wrap gap-6" style="margin-bottom:10px">
            <span class="small muted">Quick endpoints: </span>
            ${quick.map(([m, p]) => `<button class="btn ghost sm mono" data-api-quick="${esc(m)} ${esc(p)}" type="button">${esc(p)}</button>`).join('')}
          </div>
          <div class="form-grid">
            <div class="field" style="max-width:130px">
              <label>Method</label>
              <select class="select" id="apiMethod">
                ${['GET', 'POST', 'PUT', 'PATCH', 'DELETE'].map(m => `<option value="${m}">${m}</option>`).join('')}
              </select>
            </div>
            <div class="field">
              <label>Path (starts with /)</label>
              <input class="input mono" id="apiPath" value="/tasks?page=1&page_size=20" spellcheck="false">
            </div>
            <div class="field full">
              <label>Request headers JSON (optional)</label>
              <textarea class="textarea" id="apiHeaders" rows="2" spellcheck="false" placeholder='{"X-Debug": "1"}'>${'{}'}</textarea>
            </div>
            <div class="field full">
              <label>Request body (JSON / raw text, optional)</label>
              <textarea class="textarea" id="apiBody" rows="7" spellcheck="false" placeholder='{"input": {"message": "hello"}}'></textarea>
            </div>
            <div class="field full">
              <input type="checkbox" hidden id="apiUseAuth"><div class="hint">The profile token is never attached to custom requests.</div>
            </div>
          </div>
          <div id="apiReqMsg" class="editor-msg"></div>
          <div class="modal-actions">
            <button class="btn ghost" id="apiClearResp" type="button">Clear Response</button>
            <button class="btn primary" id="apiSendBtn" type="button">${icon('send', 14)} Send Request</button>
          </div>
        </div>
      </div>
      <div>
        <div class="card response-panel">
          <div class="card-head"><div class="card-title">${icon('info', 15)} Response</div><span class="card-sub">Unified envelope: {success, data, error}</span></div>
          <div class="card-body" id="apiResponse"></div>
        </div>
      </div>
    </div>`;
  const methodSel = $('#apiMethod', root);
  const pathInput = $('#apiPath', root);
  const headersInput = $('#apiHeaders', root);
  const bodyInput = $('#apiBody', root);
  const authCb = $('#apiUseAuth', root);
  authCb.checked=false;authCb.disabled=true;
  authCb.parentElement.title='Provide explicit credentials in Headers';

  const msgEl = $('#apiReqMsg', root);
  const responseEl = $('#apiResponse', root);
  responseEl.innerHTML = renderRawResponseHtml(null);

  $$('[data-api-quick]', root).forEach(btn => btn.addEventListener('click', () => {
    const [m, ...rest] = btn.getAttribute('data-api-quick').split(' ');
    methodSel.value = m;
    pathInput.value = rest.join(' ');headersInput.value='{}';
    msgEl.innerHTML = '';
  }));
  $('#apiClearResp', root).addEventListener('click', () => { responseEl.innerHTML = renderRawResponseHtml(null); });
  $('#apiSendBtn', root).addEventListener('click', async () => {
    msgEl.innerHTML = '';
    let path = pathInput.value.trim();
    if (!path) { msgEl.innerHTML = '<div class="validation-box error"><div class="v-title">Path cannot be empty</div></div>'; return; }
    if (!path.startsWith('/')) path = '/' + path;
    let extraHeaders = {};
    const rawHeaders = headersInput.value.trim();
    if (rawHeaders) {
      try { extraHeaders = JSON.parse(rawHeaders); } catch (e) {
        msgEl.innerHTML = `<div class="validation-box error"><div class="v-title">Request headers JSON parse failed</div><div>${esc(e.message)}</div></div>`;
        return;
      }
      if (!extraHeaders || typeof extraHeaders !== 'object' || Array.isArray(extraHeaders)) {
        msgEl.innerHTML = '<div class="validation-box error"><div class="v-title">Invalid headers</div><div>Enter a JSON object</div></div>';
        return;
      }
    }
    const headers = {};
    Object.keys(extraHeaders).forEach(k => { headers[String(k)] = String(extraHeaders[k]); });
    const bodyText = bodyInput.value;
    const hasBody = bodyText.trim().length > 0;
    if (hasBody && !Object.keys(headers).some(k => k.toLowerCase() === 'content-type')) headers['Content-Type'] = 'application/json';
    const method = methodSel.value;
    if (!hasBody && method === 'GET') {
      // no body for GET
    }
    if(wb.active.review&&!confirm('Review the request, including omitted fields and credentials. Send?'))return;
    const sendBtn = $('#apiSendBtn', root);
    sendBtn.disabled = true;
    sendBtn.innerHTML = '<span class="spinner"></span> Sending...';
    let res;
    try {
      res = await request(method, path, {
        custom:true, auth:false, headers, body: hasBody ? bodyText : undefined, rawBody: true,
        timeout: 65000
      });
    } finally {
      sendBtn.disabled = false;
      sendBtn.innerHTML = `${icon('send', 14)} Send Request`;
    }
    const entry = {
      ts: Date.now(), method, path, status: res.status, ok: res.ok, network: res.network,
      duration: res.duration, headers: res.headers, text: res.text, json: res.json, error: res.error,
      linkedRunId: res.ok && res.data && res.data.run ? res.data.run.run_id : null,
      linkedRunStatus: res.ok && res.data && res.data.run ? res.data.run.status : null
    };
    responseEl.innerHTML = renderRawResponseHtml(entry);
    bindRunOpenDelegation(responseEl);
    if (res.network) toast('Request failed: network error or CORS blocked', 'error');
    else toast(`HTTP ${res.status} | ${fmtDuration(res.duration)}`, res.ok ? 'success' : 'warn', 2000);
  });
}
