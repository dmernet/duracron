/* DuraCron Console — More: native sub pages routed under /console/<page> */
'use strict';

const TOOL_PAGES = {
  overview: {"view": "overview", "group": "Workspace", "icon": "grid", "title": "Overview", "desc": "Instance health, version, queue and recent runs."},
  tasks: {"view": "tasks", "group": "Workflows", "icon": "tasks", "title": "Tasks", "desc": "Build, version, validate and publish tasks.", "href": "/console/tasks"},
  routes: {"view": "routes", "group": "Workflows", "icon": "route", "title": "Routes", "desc": "Bind HTTP endpoints to published task versions."},
  schedules: {"view": "schedules", "group": "Workflows", "icon": "calendar", "title": "Schedules", "desc": "Configure cron schedules, run a task now and inspect firing history."},
  subscriptions: {"view": "subscriptions", "group": "Workflows", "icon": "bell", "title": "Subscriptions", "desc": "Manage outbound notifications and inspect delivery history."},
  runs: {"view": "runs", "group": "Operations", "icon": "runs", "title": "Runs", "desc": "Inspect runs, signals, retries and execution history.", "href": "/console/runs"},
  queue: {"view": "queue", "group": "Operations", "icon": "list", "title": "Queue", "desc": "Inspect active work, pause the queue or resume processing."},
  events: {"view": "events", "group": "Operations", "icon": "pulse", "title": "Events", "desc": "Follow run and execution events."},
  stats: {"view": "stats", "group": "Operations", "icon": "chart", "title": "Metrics", "desc": "Inspect runtime counters and Prometheus metrics."},
  audit: {"view": "audit", "group": "Operations", "icon": "list", "title": "Audit", "desc": "Review administrative changes."},
  methods: {"view": "methods", "group": "Resources", "icon": "method", "title": "Methods", "desc": "Explore registered methods, versions, schemas and retry policies."},
  functions: {"view": "functions", "group": "Resources", "icon": "code", "title": "Functions", "desc": "Search built-in and plugin functions and preview expressions."},
  plugins: {"view": "plugins", "group": "Resources", "icon": "plugin", "title": "Plugins", "desc": "Install, enable, disable and remove Python plugins."},
  bundles: {"view": "bundles", "group": "Resources", "icon": "box", "title": "Bundles", "desc": "Preview and import tasks, routes and schedules supplied by plugins."},
  secrets: {"view": "secrets", "group": "Resources", "icon": "lock", "title": "Secrets", "desc": "Create, rotate and remove write-only secrets."},
  artifacts: {"view": "artifacts", "group": "Resources", "icon": "file", "title": "Artifacts", "desc": "Upload, download and remove binary files."},
  tests: {"view": "tests", "group": "Development", "icon": "check", "title": "Tests", "desc": "Discover tests, run suites and review results."},
  mcp: {"view": "mcp", "group": "Development", "icon": "mcp", "title": "MCP", "desc": "Connect coding agents: tools, permission profiles and setup snippets.", "native": true},
  skills: {"view": "skills", "group": "Development", "icon": "book", "title": "Skills", "desc": "Agent skills for workflow authoring and plugin development: browse, preview and ZIP download.", "ext": true, "extLabel": "standalone", "href": "/skills/"},
  "plugin-builder": {"view": "plugin-builder", "group": "Development", "icon": "wrench", "title": "Plugin Builder", "desc": "Author Python plugin packages in the standalone builder: manifest, methods, contracts and ZIP.", "ext": true, "extLabel": "standalone", "href": "/plugin-builder/"},
  tester: {"view": "tester", "group": "Development", "icon": "terminal", "title": "Request tester", "desc": "Send HTTP requests to the management API or webhook endpoints. History, quick presets, routes and linked runs.", "native": true},
  database: {"view": "database", "group": "Development", "icon": "db", "title": "Database", "desc": "Browse tables, run read-only SQL and edit business.db (write mode)."}
};
const TOOL_GROUPS = [...new Set(Object.values(TOOL_PAGES).map(p=>p.group).filter(Boolean))];
function toolLinks(group) {
  return Object.entries(TOOL_PAGES).filter(([,p])=>p.group===group);
}
function toolUrl(key) {
  return TOOL_PAGES[key].href || '/console/'+key;
}
function toolTarget(key) {
  return TOOL_PAGES[key].ext ? ' target="_blank" rel="noopener"' : '';
}
function toolTitle(key) {
  return ({tasks:'Version tools',runs:'Advanced search'})[key] || TOOL_PAGES[key].title;
}
function toolParent(key) {
  return key==='tasks' ? '/console/tasks' : '/console/runs';
}


/* native page renderers, keyed by the More sub path. Arrows defer resolution
 * so load order never matters. */
const NATIVE_MORE_VIEWS = {
  overview: (root) => renderOverviewView(root),
  routes: (root) => renderRoutesView(root),
  schedules: (root) => renderSchedulesView(root),
  subscriptions: (root) => renderSubscriptionsView(root),
  queue: (root) => renderQueueView(root),
  events: (root) => renderEventsView(root),
  stats: (root) => renderStatsView(root),
  audit: (root) => renderAuditView(root),
  methods: (root) => renderMethodsView(root),
  functions: (root) => renderFunctionsView(root),
  plugins: (root) => renderPluginsView(root),
  bundles: (root) => renderBundlesView(root),
  secrets: (root) => renderSecretsView(root),
  artifacts: (root) => renderArtifactsView(root),
  tests: (root) => renderTestsView(root),
  database: (root) => renderDatabaseView(root),
  tester: (root) => renderTesterView(root),
  mcp: (root) => renderMcpView(root)
};

function renderMoreView(root, route) {
  const sub = route && route.sub;
  const renderer = sub && NATIVE_MORE_VIEWS[sub];
  if (renderer) {
    if (sub === 'tester') root.classList.add('t-wide');
    renderer(root);
    return;
  }
  // 'all' and removed pages fall back to the default view.
  replaceRoute('/console/runs');
  renderRunsView(root);
}
