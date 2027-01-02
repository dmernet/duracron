/* DuraCron Console — MCP setup (native page, /console/mcp) */
'use strict';

const mcpUI = { info: null, tab: 'http', tested: null };

function mcpEndpoint() {
  return location.protocol === 'file:' ? 'http://localhost:8080/mcp' : location.origin + '/mcp';
}

function mcpConfigs() {
  const origin = location.protocol === 'file:' ? 'http://localhost:8080' : location.origin;
  return {
    http: JSON.stringify({
      mcpServers: {
        duracron: {
          type: 'http',
          url: mcpEndpoint(),
          headers: { Authorization: 'Bearer <ENGINE_ADMIN_TOKEN>' },
        },
      },
    }, null, 2),
    stdio: JSON.stringify({
      mcpServers: {
        duracron: {
          command: 'python3',
          args: ['/path/to/duracron-tools/mcp/server.py', '--transport', 'stdio'],
          env: {
            DURACRON_API_URL: origin.replace(/:(\d+)$/, ':8000'),
            DURACRON_ADMIN_TOKEN: '<ENGINE_ADMIN_TOKEN>',
            DURACRON_MCP_PROFILE: 'operator',
          },
        },
      },
    }, null, 2),
    claude: `# HTTP transport (no local install)
claude mcp add --transport http duracron ${mcpEndpoint()} \\
  --header "Authorization: Bearer $ENGINE_ADMIN_TOKEN"

# stdio transport
claude mcp add duracron --env DURACRON_API_URL=${origin.replace(/:(\d+)$/, ':8000')} \\
  --env DURACRON_MCP_PROFILE=operator \\
  -- python3 /path/to/duracron-tools/mcp/server.py`,
  };
}

async function mcpFetchInfo() {
  const res = await request('GET', '/mcp/info', { baseUrl: '', token: '', auth: false, timeout: 8000 });
  return res;
}

function renderMcpView(root) {
  root.innerHTML = `<div class="page">
    <div class="page-head">
      <div><h1>MCP ${helpTip('Model Context Protocol server. Agents connect over Streamable HTTP (POST /mcp) or stdio and call named tools instead of raw HTTP.')}</h1></div>
      <div class="head-actions">
        <button class="btn ghost" id="mcpTest" type="button">${icon('pulse', 14)} Run connection test</button>
        <a class="btn ghost" href="/mcp/" target="_blank" rel="noopener">${icon('external', 14)} Setup page</a>
        <button class="btn ghost" id="mcpRefresh" type="button">${icon('refresh', 14)} Refresh</button>
      </div>
    </div>
    <div id="mcpBody"><div class="empty">Loading…</div></div>
    <div id="mcpTestOut"></div>
  </div>`;
  $('#mcpRefresh', root).addEventListener('click', () => loadMcpView(root, true));
  $('#mcpTest', root).addEventListener('click', () => runMcpTest(root));
  loadMcpView(root, false);
}

async function loadMcpView(root, silent) {
  const body = $('#mcpBody', root);
  if (!body) return;
  if (!silent) body.innerHTML = '<div class="empty">Loading…</div>';
  const res = await mcpFetchInfo();
  if (!$('#mcpBody', root)) return;
  if (!res.ok) {
    body.innerHTML = `<div class="empty"><b>MCP endpoint not reachable</b>${esc(errText(res).message)}. The setup page and /mcp endpoint are served by the tools server, not by the engine directly.</div>`;
    return;
  }
  mcpUI.info = res.data;
  renderMcpBody(root);
}

function renderMcpBody(root) {
  const body = $('#mcpBody', root);
  const info = mcpUI.info;
  if (!body || !info) return;
  const allowed = info.tools.filter(t => t.allowed).length;
  const cfgs = mcpConfigs();
  const toolsRows = info.tools.map(t => `<tr>
      <td class="nowrap"><span class="mono">${esc(t.name)}</span></td>
      <td><div>${esc(t.title)}</div><div class="small muted">${esc(t.description.split('.')[0])}</div></td>
      <td class="nowrap">${t.scopes.map(s => `<span class="chip">${esc(s)}</span>`).join(' ')}</td>
      <td class="nowrap">${t.allowed ? stChip('ok', 'allowed') : stChip('bad', 'blocked')}</td>
    </tr>`).join('');
  const profileRows = info.profiles.map(p => `<tr>
      <td class="nowrap"><span class="mono">${esc(p.name)}</span>${p.current ? ' <span class="chip">current</span>' : ''}</td>
      <td>${p.scopes.map(s => `<span class="chip">${esc(s)}</span>`).join(' ')}</td>
      <td>${esc(p.description)}</td>
    </tr>`).join('');

  body.innerHTML = `
    <div class="stat-grid">
      <div class="stat-card"><div class="stat-label">Server</div><div class="stat-value" style="font-size:14px">${esc(info.server)} <span class="muted small">${esc(info.version)}</span></div></div>
      <div class="stat-card"><div class="stat-label">Transport</div><div class="stat-value" style="font-size:14px">Streamable HTTP</div></div>
      <div class="stat-card"><div class="stat-label">Endpoint</div><div class="stat-value" style="font-size:14px">POST <span class="mono">${esc(info.endpoint)}</span></div></div>
      <div class="stat-card"><div class="stat-label">Profile</div><div class="stat-value" style="font-size:14px">${esc(info.profile)}</div></div>
      <div class="stat-card"><div class="stat-label">Tools allowed</div><div class="stat-value" style="font-size:14px">${allowed} / ${info.tools.length}</div></div>
      <div class="stat-card"><div class="stat-label">Engine token</div><div class="stat-value" style="font-size:14px">${info.token_configured ? 'configured on server' : 'from caller header'}</div></div>
    </div>

    <div class="section-head"><h2>Client configuration</h2>
      <div class="seg" id="mcpCfgTabs">
        <button type="button" data-tab="http" class="${mcpUI.tab === 'http' ? 'on' : ''}">HTTP</button>
        <button type="button" data-tab="stdio" class="${mcpUI.tab === 'stdio' ? 'on' : ''}">stdio</button>
        <button type="button" data-tab="claude" class="${mcpUI.tab === 'claude' ? 'on' : ''}">Claude Code</button>
      </div>
    </div>
    <div class="panel" style="padding:12px">
      <div class="toolbar" style="margin-bottom:6px">
        <span class="small muted">Stdin command, HTTP URL or CLI setup. Replace placeholders before use.</span>
        <span style="flex:1"></span>
        <button class="btn sm" id="mcpCopy" type="button">${icon('copy', 13)} Copy</button>
      </div>
      <pre class="code" id="mcpCfgBlock" style="margin:0;white-space:pre;overflow:auto"></pre>
    </div>

    <div class="section-head"><h2>Tools</h2><span class="small muted">${info.tools.length} named operations over /api/v1</span></div>
    <div class="tbl-wrap"><table class="tbl">
      <thead><tr><th>Tool</th><th>Purpose</th><th>Scopes</th><th>Status</th></tr></thead>
      <tbody>${toolsRows}</tbody>
    </table></div>

    <div class="section-head"><h2>Permission profiles</h2><span class="small muted">--profile or DURACRON_MCP_PROFILE</span></div>
    <div class="tbl-wrap"><table class="tbl">
      <thead><tr><th>Profile</th><th>Scopes</th><th>Description</th></tr></thead>
      <tbody>${profileRows}</tbody>
    </table></div>

    <div class="section-head"><h2>Notes</h2></div>
    <div class="panel">
      <div class="kv-row"><span class="k">Protocol versions</span><span class="mono">${(info.protocol_versions || []).map(esc).join(', ')}</span></div>
      <div class="kv-row"><span class="k">Authentication</span><span>Same admin bearer token as the management API. HTTP callers may pass it per request; otherwise start the tools server with ENGINE_ADMIN_TOKEN.</span></div>
      <div class="kv-row"><span class="k">Triggers</span><span>create_route / create_schedule default to enabled=false. Setting enabled=true needs the operator profile.</span></div>
      <div class="kv-row"><span class="k">Secrets</span><span>Write-only; sensitive keys are scrubbed from tool responses before reaching the transcript.</span></div>
      <div class="kv-row"><span class="k">Standalone</span><span>Run <span class="mono">python3 mcp/server.py --transport stdio</span> or <span class="mono">--transport http --port 8090</span>. Zero dependencies.</span></div>
    </div>`;

  const block = $('#mcpCfgBlock', root);
  const setTab = () => {
    block.textContent = cfgs[mcpUI.tab];
    $$('#mcpCfgTabs button', root).forEach(b => b.classList.toggle('on', b.dataset.tab === mcpUI.tab));
  };
  setTab();
  $$('#mcpCfgTabs button', root).forEach(b => b.addEventListener('click', () => { mcpUI.tab = b.dataset.tab; setTab(); }));
  $('#mcpCopy', root).addEventListener('click', () => {
    copyText(cfgs[mcpUI.tab]).then(() => toast('Configuration copied')).catch(() => toast('Copy failed', 'bad'));
  });
}

async function runMcpTest(root) {
  const out = $('#mcpTestOut', root);
  if (!out) return;
  out.innerHTML = '<div class="panel" style="margin-top:12px"><div class="small muted">Testing POST /mcp…</div></div>';
  const base = location.protocol === 'file:' ? 'http://localhost:8080' : '';
  const rpc = async (id, method, params) => {
    const resp = await fetch(base + '/mcp', {
      method: 'POST', cache: 'no-store',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ jsonrpc: '2.0', id, method, params: params || {} }),
    });
    const text = await resp.text();
    if (!resp.ok) throw new Error(`HTTP ${resp.status}: ${text.slice(0, 160)}`);
    return JSON.parse(text);
  };
  try {
    const init = await rpc(1, 'initialize', { protocolVersion: '2025-06-18', capabilities: {}, clientInfo: { name: 'duracron-console', version: '1.0' } });
    const list = await rpc(2, 'tools/list', {});
    const call = await rpc(3, 'tools/call', { name: 'get_capabilities', arguments: { sections: ['meta'] } });
    const sc = call.result && call.result.structuredContent;
    const ok = !!(sc && sc.ok);
    out.innerHTML = `<div class="panel" style="margin-top:12px">
      <div class="kv-row"><span class="k">initialize</span><span>protocol <span class="mono">${esc(init.result.protocolVersion)}</span> · ${esc(init.result.serverInfo.name)} ${esc(init.result.serverInfo.version)}</span></div>
      <div class="kv-row"><span class="k">tools/list</span><span>${list.result.tools.length} tool(s) for profile <span class="mono">${esc((mcpUI.info && mcpUI.info.profile) || '')}</span></span></div>
      <div class="kv-row"><span class="k">tools/call</span><span>${ok ? `${stChip('ok', 'reachable')} get_capabilities returned engine version ${esc(((sc.data || {}).identity || {}).version || '-')}` : `${stChip('bad', 'failed')} ${esc(JSON.stringify(sc && sc.error || {}).slice(0, 200))}`}</span></div>
    </div>`;
  } catch (e) {
    out.innerHTML = `<div class="panel" style="margin-top:12px"><div class="err-box"><b>Connection test failed</b>${esc(e.message || e)}</div></div>`;
  }
}
