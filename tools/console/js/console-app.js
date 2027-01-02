/* DuraCron Console — connection flow, routing, navigation, polling */
'use strict';

function normalizeUrl(raw) {
  let s = String(raw || '').trim();
  if (!s) return '';
  if (!/^https?:\/\//i.test(s)) s = 'http://' + s;
  return s.replace(/\/+$/, '');
}

function hostOf(url) {
  try { return new URL(url).host; } catch (e) { return url || ''; }
}

// Keep the file:// build navigable without requiring a local web server.
function routeUrl(path) {
  return location.protocol === 'file:' ? '#' + path.slice('/console'.length) : path;
}

function currentPath() {
  if (location.hash.startsWith('#/')) {
    const [route, ...query] = location.hash.slice(2).split('?');
    const aliases = { more: 'all', 'more/tasks': 'task-versions', 'more/runs': 'run-search' };
    const page = Object.hasOwn(aliases, route) ? aliases[route] : route.replace(/^more\//, '');
    const path = new URL('/console/' + (page || 'runs'), 'http://localhost').pathname;
    if (!path.startsWith('/console/')) return '/console/runs';
    return path + (query.length ? '?' + query.join('?') : '');
  }
  if (location.protocol === 'file:') return '/console/runs';
  return location.pathname.replace(/^\/console\/(index\.html)?$/, '/console/runs') + location.search;
}

function replaceRoute(path) {
  history.replaceState(null, '', routeUrl(path));
  state.lastPath = path;
}

async function goto(path, fromHistory = false) {
  if (!state.connected) return;
  const prev = state.lastPath;
  if (!fromHistory && path === prev) return;
  if (editorUI.saving || (isEditorPath(prev) && editorIsDirty() &&
      !await confirmDialog({ title: 'Discard unsaved changes?', message: 'Leaving this workspace will discard your unsaved edits.', confirmText: 'Leave', danger: true }))) {
    if (fromHistory) replaceRoute(prev);
    return;
  }
  if (fromHistory) replaceRoute(path);
  else history.pushState(null, '', routeUrl(path));
  renderRoute();
}

function parseRoute() {
  const raw = currentPath().slice('/console/'.length);
  const parts = raw.split('?')[0].split('/').filter(Boolean).map(p => { try { return decodeURIComponent(p); } catch (e) { return p; } });
  if (parts[0] === 'tasks') {
    if (parts[1] === 'new') return { name: 'task-new' };
    if (parts[1] === 'edit' && parts[2] && parts[3]) return { name: 'task-edit', taskId: parts[2], version: parts[3] };
    return { name: 'tasks' };
  }
  if (parts[0] && parts[0] !== 'runs') {
    const aliases = { all: null, 'run-search': 'runs', 'task-versions': 'tasks' };
    return { name: 'more', sub: Object.hasOwn(aliases, parts[0]) ? aliases[parts[0]] : parts[0] };
  }
  return { name: 'runs', runId: parts[0] === 'runs' ? parts[1] : '' };
}

function renderNav() {
  const nav = $('#nav');
  if (!nav) return;
  const route = parseRoute();
  const current = route.name==='more' ? route.sub
    : route.name==='runs' ? 'runs' : 'tasks';
  const title = route.name === 'task-new' ? 'New task' : route.name === 'task-edit' ? 'Edit task'
    : route.name === 'more' && TOOL_PAGES[route.sub] ? toolTitle(route.sub)
    : TOOL_PAGES[current]?.title || 'Console';
  document.title = title + ' · DuraCron Console';
  nav.innerHTML = TOOL_GROUPS.map(group =>
    `<div class="nav-label">${esc(group)}</div>` + toolLinks(group).map(([key,meta]) =>
      `<a class="nav-item tool${key===current?' active':''}" href="${toolUrl(key)}"${toolTarget(key)} ${key===current?'aria-current="page"':''} title="${esc(meta.desc)}">${icon(meta.icon,15)}<span>${esc(meta.title)}</span></a>`
    ).join('')
  ).join('');
  nav.querySelector('[aria-current]')?.scrollIntoView({block:'nearest', inline:'nearest'});
}

function bindPageFinder() {
  const button = $('#jumpBtn');
  const dialog = $('#jump');
  const query = $('#jumpQuery');
  const results = $('#jumpResults');
  const shortcut = /Mac|iPhone|iPad/.test(navigator.platform) ? '⌘ K' : 'Ctrl K';
  button.innerHTML = icon('search', 15) + '<span>Find a page</span><kbd>' + shortcut + '</kbd>';
  const pages = TOOL_GROUPS.flatMap(group => toolLinks(group).map(([key, meta]) =>
    [meta.title, group, toolUrl(key), meta.desc]));
  pages.push(['Advanced search', 'Runs', '/console/run-search', ''],
    ['Version tools', 'Tasks', '/console/task-versions', '']);

  function filter() {
    const words = query.value.trim().toLowerCase().split(/\s+/);
    const matches = pages.filter(([title, group, , desc]) =>
      words.every(word => (title + ' ' + group + ' ' + desc).toLowerCase().includes(word)));
    matches.sort(([a], [b]) => Number(b.toLowerCase().startsWith(words[0])) - Number(a.toLowerCase().startsWith(words[0])));
    results.innerHTML = matches.map(([title, group, href]) =>
      `<a class="nav-item" href="${href}">${esc(title)}<small>${esc(group)}</small></a>`).join('');
    results.scrollTop = 0;
    $('#jumpStatus').textContent = matches.length ? '' : 'No matching pages. Try another search.';
  }
  button.onclick = () => {
    query.value = '';
    filter();
    dialog.showModal();
  };
  query.oninput = filter;
  dialog.querySelector('button').onclick = () => dialog.close();
  results.onclick = e => { if (e.target.closest('a')) dialog.close(); };
  dialog.onkeydown = e => {
    if (e.key === 'Escape') return e.stopPropagation();
    if (e.isComposing) return;
    if (e.key === 'Enter' && e.target === query) {
      e.preventDefault();
      results.firstElementChild?.click();
    }
    if (['ArrowDown', 'ArrowUp'].includes(e.key)) {
      e.preventDefault();
      const items = [query, ...results.children];
      const offset = e.key === 'ArrowDown' ? 1 : -1;
      items[(items.indexOf(e.target) + offset + items.length) % items.length].focus();
    }
  };
}

function pageShortcut(e) {
  if (!state.connected || e.defaultPrevented || e.isComposing || e.altKey || e.shiftKey) return;
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k' && !$('#modalRoot').firstElementChild) {
    e.preventDefault();
    if (!$('#jump').open) $('#jumpBtn').click();
  }
}

function renderRoute() {
  if (!state.connected) return;
  state.lastPath = currentPath();
  const route = parseRoute();
  state.view = (route.name === 'task-edit' || route.name === 'task-new') ? 'tasks' : route.name;
  state.refresh = null;
  closeRunDrawer(false);
  renderNav();
  const view = $('#view');
  if (!view) return;
  const isEditor = route.name === 'task-edit' || route.name === 'task-new';
  const main = document.querySelector('.main');
  if (main) main.classList.toggle('editor-mode', isEditor);
  const backTop = $('#backTop');
  if (backTop) backTop.classList.remove('show');
  view.classList.remove('t-wide');
  if (route.name === 'runs') { renderRunsView(view); if (route.runId) openRunDrawer(route.runId); }
  else if (route.name === 'tasks') renderTasksView(view);
  else if (route.name === 'task-new') renderEditorView(view, null, null);
  else if (route.name === 'task-edit') renderEditorView(view, route.taskId, route.version);
  else if (route.name === 'more') renderMoreView(view, route);
  if (main) main.scrollTop = 0;
}

function updateConnUi() {
  const chip = $('#connChip');
  const label = $('#connLabel');
  if (chip) {
    chip.classList.toggle('online', !!state.connected);
    chip.classList.toggle('offline', !state.connected);
  }
  if (label) label.textContent = state.connected ? hostOf(state.baseUrl) : 'Disconnected';
}

/* --------------------------------- connect -------------------------------- */
const CONNECT_HINT = 'Port 8080 uses the built-in proxy without CORS. For local files, first configure ENGINE_CORS_ORIGINS.';

function logoMarkup(size) {
  return `<svg viewBox="0 0 32 32" aria-hidden="true" style="width:${size}px;height:${size}px;border-radius:${Math.round(size / 4.5)}px">
    <rect x="0.5" y="0.5" width="31" height="31" rx="6.5" fill="var(--mark-bg)" stroke="var(--mark-border)" stroke-width="1"/>
    <path d="M9 10.5 15 16l-6 5.5" fill="none" stroke="var(--mark-fg)" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>
    <rect x="17.5" y="19.3" width="6.5" height="2.4" rx="1.2" fill="var(--accent)"/>
  </svg>`;
}

function showConnectView(errorMessage) {
  $('#app').hidden = true;
  const root = $('#connect');
  root.hidden = false;
  root.innerHTML = `<div class="connect-card">
    <div class="connect-brand">${logoMarkup(32)}<div><b>DuraCron</b><span>Console</span></div></div>
    <h1>Connect to an instance</h1>
    <p>Enter the DuraCron instance URL and admin token to view runs and tasks.</p>
    <div class="field">
      <label for="cUrl">Instance URL</label>
      <input class="input" id="cUrl" type="text" placeholder="http://localhost:8080" autocomplete="off" spellcheck="false" value="${esc(state.baseUrl)}">
    </div>
    <div class="field">
      <label for="cToken">Admin Token ${helpTip('Use the instance ENGINE_ADMIN_TOKEN. Leave blank if authentication is disabled.')}</label>
      <input class="input" id="cToken" type="password" placeholder="Optional without authentication" autocomplete="off" spellcheck="false" value="${esc(state.token)}">
    </div>
    <div class="connect-row">
      <input type="checkbox" id="cRemember" ${state.remember ? 'checked' : ''}>
      <label for="cRemember" style="cursor:pointer">Remember Token</label>
    </div>
    <button class="btn primary connect-btn" id="cGo" type="button">Connect</button>
    ${errorMessage ? `<div class="connect-err">${esc(errorMessage)}</div>` : ''}
    <div class="connect-hint">${esc(CONNECT_HINT)}</div>
    ${location.protocol === 'file:' ? '' : '<a class="btn ghost" href="/examples/">Browse examples without connecting</a>'}
  </div>`;

  const go = async () => {
    const btn = $('#cGo');
    if (!btn || btn.disabled) return;
    const errEl = root.querySelector('.connect-err');
    if (errEl) errEl.remove();
    const url = normalizeUrl($('#cUrl').value);
    if (!url) { root.querySelector('#cGo').insertAdjacentHTML('afterend', '<div class="connect-err">Enter an instance URL.</div>'); return; }
    btn.disabled = true;
    btn.innerHTML = '<span class="spin"></span> Connecting';
    const result = await connectWith(url, $('#cToken').value.trim(), $('#cRemember').checked);
    if (!result.ok) {
      btn.disabled = false;
      btn.textContent = 'Connect';
      root.insertAdjacentHTML('beforeend', '');
      const box = document.createElement('div');
      box.className = 'connect-err';
      box.textContent = result.message || 'Connection failed';
      root.querySelector('.connect-btn').after(box);
      return;
    }
    enterApp();
  };
  $('#cGo').addEventListener('click', go);
  ['#cUrl', '#cToken'].forEach(sel => root.querySelector(sel).addEventListener('keydown', (e) => { if (e.key === 'Enter') go(); }));
}

async function connectWith(rawUrl, token, remember) {
  const url = normalizeUrl(rawUrl);
  if (!url) return { ok: false, message: 'Enter an instance URL.' };
  
  const probe = { baseUrl: url, token: token || '' };
  const health = await request('GET', '/healthz', { auth: false, timeout: 6000, ...probe });
  if (!health.ok) {
    return { ok: false, message: health.network ? `Cannot reach ${url} (${health.error.message})` : `Health check failed: ${errText(health).message}` };
  }
  const ready = await request('GET', '/readyz', { auth: false, timeout: 6000, ...probe });
  const tasks = await request('GET', '/tasks?page=1&page_size=1', { timeout: 8000, ...probe });
  if (tasks.status === 401) return { ok: false, message: 'Enter a valid admin token and try again.' };
  if (!tasks.ok) return { ok: false, message: `Management API unavailable: ${errText(tasks).message}` };
  const info = await request('GET', '/api/v1/meta', { ...probe, timeout: 4000 });
  state.devTools = !!info.data?.features?.developer_tools;
  exprPanelUI.functions = null;
  state.baseUrl = url;
  state.token = token || '';
  state.remember = !!remember;
  state.connected = true;
  state.ready = ready.ok;
  savePrefs();
  return { ok: true, ready: ready.ok };
}

function enterApp() {
  $('#connect').hidden = true;
  $('#app').hidden = false;
  updateConnUi();
  applyTheme();
  replaceRoute(currentPath());
  renderRoute();
}

function openSettingsModal() {
  const body = `
    <div class="field"><label for="sUrl">Instance URL</label><input class="input" id="sUrl" type="text" autocomplete="off" spellcheck="false" value="${esc(state.baseUrl)}"></div>
    <div class="field"><label for="sToken">Admin Token ${helpTip('Use the instance ENGINE_ADMIN_TOKEN. Leave blank if authentication is disabled.')}</label><input class="input" id="sToken" type="password" autocomplete="off" spellcheck="false" value="${esc(state.token)}"></div>
    <div class="connect-row" style="margin-bottom:4px"><input type="checkbox" id="sRemember" ${state.remember ? 'checked' : ''}><label for="sRemember" style="cursor:pointer">Remember Token</label></div>
    <div id="sErr"></div>`;
  openModal({
    title: 'Connection settings',
    body,
    footer: '<button class="btn" data-disc type="button">Disconnect</button><span class="spacer"></span><button class="btn primary" data-save type="button">Save and reconnect</button>',
    onMount(root, close) {
      root.querySelector('[data-disc]').addEventListener('click', async () => {

        if (editorIsDirty()) {
          close();
          const ok = await confirmDialog({ title: 'Disconnect?', message: 'Disconnecting will discard unsaved edits.', confirmText: 'Disconnect', danger: true });
          if (!ok) return;
        }
        state.connected = false;
        close();
        showConnectView('Disconnected.');
      });
      root.querySelector('[data-save]').addEventListener('click', async () => {
        if (editorIsDirty() && !window.confirm('Reconnect and discard unsaved edits?')) return;
        const btn = root.querySelector('[data-save]');
        btn.disabled = true;
        const result = await connectWith(root.querySelector('#sUrl').value, root.querySelector('#sToken').value.trim(), root.querySelector('#sRemember').checked);
        btn.disabled = false;
        if (!result.ok) { root.querySelector('#sErr').innerHTML = `<div class="connect-err">${esc(result.message)}</div>`; return; }
        close();
        toast('Reconnected');
        updateConnUi();
        renderRoute();
      });
    }
  });
}

/* ---------------------------------- boot ---------------------------------- */
function isEditorPath(path) {
  return /^\/console\/tasks\/(new|edit)\b/.test(path);
}

function bindChrome() {
  $('#themeBtn').addEventListener('click', () => {
    state.theme = state.theme === 'dark' ? 'light' : 'dark';
    applyTheme();
    savePrefs();
  });
  $('#connChip').addEventListener('click', () => { if (state.connected) openSettingsModal(); });

  document.addEventListener('click', e => {
    if (e.defaultPrevented || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    const a = e.target.closest('a[href^="/console/"]');
    if (!a || a.target || a.hasAttribute('download')) return;
    e.preventDefault();
    goto(a.getAttribute('href'));
  });
  // popstate also fires for fragment navigation from old bookmarks.
  window.addEventListener('popstate', () => goto(currentPath(), true));
  window.addEventListener('beforeunload', (e) => {
    if (state.connected && (editorUI.saving || editorIsDirty())) {
      e.preventDefault();
      e.returnValue = '';
    }
  });
  const main = document.querySelector('.main');
  const backTop = $('#backTop');
  if (main && backTop) {
    main.addEventListener('scroll', () => {
      backTop.classList.toggle('show', main.scrollTop > 320);
    }, { passive: true });
    backTop.addEventListener('click', () => main.scrollTo({ top: 0, behavior: 'smooth' }));
  }
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && !document.querySelector('#modalRoot').innerHTML && runDrawer.runId) closeRunDrawer();
  });
}

async function boot() {
  if (location.hash.startsWith('#/') && location.protocol !== 'file:') replaceRoute(currentPath());
  loadPrefs();
  applyTheme();
  renderNav();
  bindChrome();
  bindPageFinder();
  document.addEventListener('keydown', pageShortcut);
  updateConnUi();
  const result = await connectWith(state.baseUrl, state.token, state.remember);
  if (result.ok) enterApp();
  else showConnectView(result.message);

  let last = 0;
  setInterval(() => {
    if (!state.connected || document.hidden || !state.autoRefresh) return;
    if (Date.now() - last < 2000) return;
    last = Date.now();
    if (runDrawer.runId) runDrawerTick();
    if (typeof state.refresh === 'function') {
      try { state.refresh(); } catch (e) { /* keep polling */ }
    }
  }, 1000);
}

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
else boot();
