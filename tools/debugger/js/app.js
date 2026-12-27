/* App bootstrap: navigation, view routing, polling */
'use strict';

const NAV_ITEMS = [
  { group: 'Monitoring' },
  { view: 'overview', label: 'Overview', icon: 'overview' },
  { view: 'queue', label: 'Execution Queue', icon: 'queue' },
  { view: 'runs', label: 'Runs', icon: 'runs' },
  { view: 'events', label: 'Event Feed', icon: 'send' },
  { view: 'stats', label: 'Statistics', icon: 'info' },
  { group: 'Orchestration' },
  { view: 'tasks', label: 'Tasks', icon: 'tasks' },
  { view: 'builder', label: 'Task Builder', icon: 'builder' },
  { view: 'methods', label: 'Methods', icon: 'methods' },
  { view: 'plugins', label: 'Plugins', icon: 'plugins' },
  { view: 'examples', label: 'Examples', icon: 'download' },
  { view: 'bundles', label: 'Bundles', icon: 'upload' },
  { view: 'routes', label: 'Routes', icon: 'routes' },
  { view: 'schedules', label: 'Schedules', icon: 'schedules' },
  { group: 'Platform' },
  { view: 'secrets', label: 'Secrets', icon: 'lock' },
  { view: 'artifacts', label: 'Artifacts', icon: 'download' },
  { view: 'subscriptions', label: 'Subscriptions', icon: 'send' },
  { view: 'audit', label: 'Audit Trail', icon: 'info' },
  { group: 'Debugging' },
  { view: 'tests', label: 'Tests', icon: 'play' },
  { view: 'database', label: 'Database', icon: 'database' },
  { view: 'webhooks', label: 'Webhooks', icon: 'webhooks' },
  { view: 'api', label: 'API Console', icon: 'api' }
];

const VIEW_RENDERERS = {
  overview: () => viewOverview($('#view')),
  queue: () => viewQueue($('#view')),
  runs: () => viewRuns($('#view')),
  tasks: () => viewTasks($('#view')),
  builder: () => viewBuilder($('#view')),
  methods: () => viewMethods($('#view')),
  plugins: () => viewPlugins($('#view')),
  examples: () => viewExamples($('#view')),
  routes: () => viewRoutes($('#view')),
  schedules: () => viewSchedules($('#view')),
  database: () => viewDatabase($('#view')),
  webhooks: () => viewWebhooks($('#view')),
  api: () => viewApi($('#view')),
  secrets: () => viewSecrets($('#view')),
  artifacts: () => viewArtifacts($('#view')),
  audit: () => viewAudit($('#view')),
  events: () => viewEvents($('#view')),
  subscriptions: () => viewSubscriptions($('#view')),
  stats: () => viewStats($('#view')),
  bundles: () => viewBundles($('#view')),
  tests: () => viewTests($('#view'))
};

function renderNav() {
  const nav = $('#nav');
  if (!nav) return;
  nav.innerHTML = NAV_ITEMS.map(item => {
    if (item.group) return `<div class="nav-group-label">${esc(item.group)}</div>`;
    const active = item.view === state.view ? ' active' : '';
    return `<button class="nav-item${active}" data-view="${esc(item.view)}" type="button">${icon(item.icon, 16)}<span class="nav-label">${esc(item.label)}</span></button>`;
  }).join('');
  nav.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-view]');
    if (!btn) return;
    setView(btn.getAttribute('data-view'));
  });
}

function updateNavActive() {
  $$('#nav .nav-item').forEach(el => {
    el.classList.toggle('active', el.getAttribute('data-view') === state.view);
  });
}

let lastAutoPollAt=0;
function startPolling(){
  async function tick(){
    showLock();
    if(document.hidden||!state.connected||!state.currentRefresh||!state.autoRefreshMs||activeModalClose||state.polling||wb.writes.size||Date.now()-lastAutoPollAt<state.autoRefreshMs)return;
    state.polling=true;
    try {await state.currentRefresh();}
    catch(e){if(!(e instanceof ExpiredRequest))diagnostic('Error','Refresh failed');}
    finally {state.polling=false;lastAutoPollAt=Date.now();}
  }
  setInterval(tick,500);
  document.addEventListener('visibilitychange',()=>{if(!document.hidden){lastAutoPollAt=0;tick();}});
}

function initApp() {
  initCoreUi();
  renderNav();
  initWorkspace();
  startPolling();
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && !activeModalClose) {
      closeDrawer();
    }
  });
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initApp);
} else {
  initApp();
}
