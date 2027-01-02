/* Database viewer: business editor + SQL console (requires ENGINE_DEBUG_DB_API=true) */
'use strict';

function ensureDbState() {
  if (!state.dbView) {
    state.dbView = {
      db: 'engine', tab: 'browse', disabled: false,
      tables: null, tablesPath: '', tablesExists: true, tablesLoading: false, tablesError: null,
      selectedTable: null, tableData: null, tableError: null, tableLoading: false,
      tablePage: 1, tablePageSize: 50, subTab: 'data',
      sql: 'SELECT * FROM runs ORDER BY created_at DESC LIMIT 20',
      sqlLimit: 200, sqlResult: null, sqlError: null, sqlRunning: false
    };
  }
  return state.dbView;
}

function dbLabel(db) {
  return db === 'business' ? 'business.db' : 'engine.db';
}

function dbCellHtml(v) {
  if (v === null || v === undefined) return '<span class="null-val">NULL</span>';
  if (typeof v === 'boolean') return v ? 'true' : 'false';
  if (typeof v === 'object') {
    let s;
    try { s = JSON.stringify(v); } catch (e) { s = String(v); }
    const short = s.length > 160 ? s.slice(0, 160) + '...' : s;
    return `<span class="db-cell" title="${esc(s)}">${esc(short)}</span>`;
  }
  const s = String(v);
  if (s === '') return '<span class="faint">""</span>';
  const short = s.length > 160 ? s.slice(0, 160) + '...' : s;
  return `<span class="db-cell" title="${esc(s)}">${esc(short)}</span>`;
}

function dbRowsToObjects(columns, rows) {
  return (rows || []).map(r => {
    const o = {};
    (columns || []).forEach((c, i) => { o[c] = r[i]; });
    return o;
  });
}

function dbCsvEscape(v) {
  if (v === null || v === undefined) return '';
  let s = typeof v === 'object' ? JSON.stringify(v) : String(v);
  if (/[",\r\n]/.test(s)) s = '"' + s.replace(/"/g, '""') + '"';
  return s;
}

function dbRowsToCsv(columns, rows) {
  const lines = [];
  lines.push((columns || []).map(dbCsvEscape).join(','));
  (rows || []).forEach(r => lines.push((r || []).map(dbCsvEscape).join(',')));
  return lines.join('\r\n');
}

function downloadCsv(filename, text) {
  const blob = new Blob(['\ufeff' + text], { type: 'text/csv;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1500);
}

function dbDisabledHtml() {
  const docker = "docker run -d --name duracron -p 8000:8000 -e ENGINE_ADMIN_TOKEN=change-me -e ENGINE_DEBUG_DB_API=true -v duracron_data:/app/data -v duracron_plugins:/app/plugins duracron";
  return `<div class="card db-disabled">
    <div class="empty-state" style="padding:6px 0 18px">
      <div class="empty-ico">${icon('database', 20)}</div>
      <h4>Database API is disabled</h4>
      <p>For security, the database viewer API is disabled by default; start DuraCron with <code>ENGINE_DEBUG_DB_API=true</code> to enable it. It is still protected by Token authentication. Open the Tools console at <code>http://localhost:8080/</code> to use its same-origin proxy (no CORS setting needed).</p>
    </div>
    <div class="section-title">How to enable (restart DuraCron, then click Retest below)</div>
    <div class="cmd">${esc(docker)}<button class="btn ghost sm copy-btn" data-copy-text="${esc(docker)}" type="button">Copy</button></div>
    <div class="hint-box mt-12">
      Enable <code>ENGINE_DEBUG_DB_WRITE=true</code> as well for business editing. Browse DuraCron database <code>engine.db</code> and the business database <code>business.db</code>. The SQL console accepts a single <code>SELECT / WITH / EXPLAIN</code>, at most 500 rows. SQL console writes, PRAGMA, ATTACH etc. are rejected by SQLite read-only mode and authorizer allowlist.
    </div>
    <div class="row mt-16 wrap">
      <button class="btn primary" data-db-retry type="button">${icon('refresh', 14)} Retest</button>
      <span class="small muted">API: <code>GET /debug/db/tables</code> | <code>GET /debug/db/tables/{table}</code> | <code>POST /debug/db/query</code></span>
    </div>
  </div>`;
}

function viewDatabase(root) {
  if (!state.connected) {
    renderNotConnected(root, 'Database', 'Inspect tables and schema in engine.db and business.db and run read-only SQL queries.');
    return;
  }
  const dv = ensureDbState();
  root.innerHTML = `
    <div class="page-head">
      <div>
        <h1 class="page-title">Database</h1>
        <p class="page-sub">Inspect DuraCron SQLite database (<code>engine.db</code>: runs, nodes, jobs, checkpoints, events, idempotency keys, etc.) and the business database (<code>business.db</code>): tables, schema, read-only SQL queries, and visual CRUD for <code>business.db</code> when <code>ENGINE_DEBUG_DB_WRITE=true</code>. Requires DuraCron to be started with <code>ENGINE_DEBUG_DB_API=true</code>.</p>
      </div>
      <div class="page-actions">
        <div class="row gap-6">
          <button class="btn sm" data-db-select="engine" type="button">engine.db</button>
          <button class="btn sm" data-db-select="business" type="button">business.db</button>
        </div>
        <button class="btn" id="dbRefreshBtn" type="button">${icon('refresh', 14)} Refresh</button>
      </div>
    </div>
    <div id="dbContent"><div class="card"><div class="table-empty">Loading...</div></div></div>`;

  const content = $('#dbContent', root);
  bindDbPage(content,dv);
  const updateDbButtons = () => {
    $$('[data-db-select]', root).forEach(b => {
      const active = b.getAttribute('data-db-select') === dv.db;
      b.classList.toggle('primary', active);
      b.classList.toggle('ghost', !active);
    });
  };

  $$('[data-db-select]', root).forEach(btn => btn.addEventListener('click', () => {
    const next = btn.getAttribute('data-db-select');
    if (next === dv.db) return;
    dv.filter={};dv.sort=null;dv.widths={};dv.tablePage=1;
    dv.db = next; dv.editable = false; dv.tableRequest = null;
    dv.tables = null; dv.tablesError = null; dv.tablesLoading = true;
    dv.selectedTable = null; dv.tableData = null; dv.tableError = null; dv.tableLoading = false;
    dv.sqlResult = null; dv.sqlError = null;
    dv.tables = null;
    updateDbButtons();
    loadDbTables(false);
  }));
  $('#dbRefreshBtn', root).addEventListener('click', () => {
    if (dv.tab === 'browse') loadDbTables(false);
    else if (dv.selectedTable) loadDbTable(dv.tablePage);
    else loadDbTables(false);
  });

  content.addEventListener('click', (e) => {
    const edit = e.target.closest('[data-db-edit]');
    if(e.target.closest('[data-cell]'))return;
    if(edit){
      const action=edit.dataset.dbEdit;
      if(action==='duplicate'){openBusinessEditor('insert',Number(edit.dataset.index),true);return;}
      if(action==='delete'){deleteBusinessRow(Number(edit.dataset.index));return;}
      if(action==='rename_table'){openBusinessRenameTable();return;}
      if(action==='drop_table'){dropBusinessTable();return;}
      if(action==='edit_column'){openBusinessEditColumn(edit.dataset.column);return;}
      if(action==='drop_column'){dropBusinessColumn(edit.dataset.column);return;}
      openBusinessEditor(action, edit.dataset.index===undefined?undefined:Number(edit.dataset.index));
      return;
    }
    if (e.target.closest('[data-copy-text]')) return;
    const tabBtn = e.target.closest('[data-db-tab]');
    if (tabBtn) { dv.tab = tabBtn.getAttribute('data-db-tab'); renderDbContent(); return; }
    const tableBtn = e.target.closest('[data-db-table]');
    if(tableBtn&&(e.metaKey||e.ctrlKey)){
      const table=tableBtn.dataset.dbTable;
      const found=wb.tabs.find(t=>t.kind==='database'&&t.identity[0]===dv.db&&t.identity[1]===table);
      if(found)activateTab(found.id);else openTab('database',[dv.db,table],{label:table});
      return;
    }
    if (tableBtn) { selectDbTable(tableBtn.getAttribute('data-db-table')); return; }
    const subBtn = e.target.closest('[data-db-subtab]');
    if (subBtn) { dv.subTab = subBtn.getAttribute('data-db-subtab'); renderDbContent(); return; }
    const pageBtn = e.target.closest('[data-db-page]');
    if (pageBtn && !pageBtn.disabled) { loadDbTable(Number(pageBtn.getAttribute('data-db-page')) || 1); return; }
    if (e.target.closest('[data-db-reload-table]')) { if (dv.selectedTable) loadDbTable(dv.tablePage); return; }
    if (e.target.closest('[data-db-retry]')) { loadDbTables(false); return; }
    const rowBtn = e.target.closest('[data-db-row]');
    if (rowBtn) {
      const source = rowBtn.getAttribute('data-source') || 'table';
      openDbRowModal(source, Number(rowBtn.getAttribute('data-row-index')) || 0);
      return;
    }
    if (e.target.closest('[data-db-sql-run]')) { runDbSql(); return; }
    if (e.target.closest('[data-db-sql-template]')) {
      const name = dv.selectedTable || (dv.db === 'engine' ? 'runs' : '');
      dv.sql = name ? `SELECT * FROM "${name}" LIMIT 20` : (dv.db === 'business' ? "SELECT name, sql FROM sqlite_master WHERE type = 'table' ORDER BY name" : 'SELECT * FROM runs ORDER BY created_at DESC LIMIT 20');
      renderDbContent();
      return;
    }
    if (e.target.closest('[data-db-sql-explain]')) {
      let s = (dv.sql || '').trim();
      if (s && !/^EXPLAIN\b/i.test(s)) dv.sql = 'EXPLAIN QUERY PLAN ' + s;
      renderDbContent();
      runDbSql();
      return;
    }
    const copyBtn = e.target.closest('[data-db-copy-json]');
    if (copyBtn) {
      const source = copyBtn.getAttribute('data-db-copy-json');
      const payload = source === 'sql' ? dv.sqlResult : dv.tableData;
      if (payload) copyText(JSON.stringify(payload, null, 2), 'query results JSON copied');
      return;
    }
    const csvBtn = e.target.closest('[data-db-download-csv]');
    if (csvBtn) {
      const source = csvBtn.getAttribute('data-db-download-csv');
      const payload = source === 'sql' ? dv.sqlResult : dv.tableData;
      if (payload) {
        const name = source === 'sql' ? 'query_result' : `${dv.selectedTable}_page${dv.tablePage}`;
        downloadCsv(`${name}.csv`, dbRowsToCsv(payload.columns, payload.rows));
        toast('CSV download started', 'success', 1800);
      }
      return;
    }
    if (e.target.closest('[data-db-copy-schema]')) {
      if (dv.tableData) copyText(JSON.stringify({ table: dv.tableData.table, type: dv.tableData.type, columns: dv.tableData.columns, indexes: dv.tableData.indexes, sql: dv.tableData.sql }, null, 2), 'Schema JSON copied');
      return;
    }
  });
  content.addEventListener('change', (e) => {
    if (e.target && e.target.id === 'dbPageSize') {
      dv.tablePageSize = Number(e.target.value) || 50;
      loadDbTable(1);
    } else if (e.target && e.target.id === 'dbSqlLimit') {
      dv.sqlLimit = Number(e.target.value) || 200;
    }
  });
  content.addEventListener('input', (e) => {
    if (e.target && e.target.id === 'dbSqlInput') dv.sql = e.target.value;
  });
  content.addEventListener('keydown', (e) => {
    if (e.target && e.target.id === 'dbSqlInput' && (e.ctrlKey || e.metaKey) && e.key === 'Enter') {
      e.preventDefault();
      runDbSql();
    }
  });
  state.currentRefresh = null;
  updateDbButtons();
  dv.tablesLoading = true;
  loadDbTables(false);
}

async function loadDbTables(silent) {
  const dv = ensureDbState();
  const ticket = dv.tablesRequest = {};
  dv.tablesLoading = true;
  if (state.view === 'database') renderDbContent();
  const res = await request('GET', `/debug/db/tables?db=${encodeURIComponent(dv.db)}`, { log: !silent });
  if (ticket !== dv.tablesRequest) return;
  dv.tablesLoading = false;
  if (!res.ok) {
    if (res.error && res.error.code === 'DEBUG_DB_API_DISABLED') {
      dv.disabled = true;
      dv.tablesError = null;
      dv.tables = [];
      renderDbContent();
      return;
    }
    dv.disabled = false;
    dv.tablesError = { status: res.status, error: errorOf(res) };
    if (!dv.tables) dv.tables = [];
    renderDbContent();
    return;
  }
  dv.disabled = false;
  dv.tablesError = null;
  const data = res.data || {};
  dv.editable = dv.db === 'business' && data.editable === true;
  dv.tables = data.tables || [];
  dv.tablesPath = data.path || '';
  dv.tablesExists = data.exists !== false;
  const names = dv.tables.map(t => t.name);
  if (dv.selectedTable && !names.includes(dv.selectedTable)) {
    dv.selectedTable = null; dv.tableData = null; dv.tableError = null;
  }
  if (!dv.selectedTable && names.length) {
    dv.selectedTable = names.includes('runs') ? 'runs' : names[0];
  }
  renderDbContent();
  if (dv.selectedTable && !dv.tableLoading) {
    loadDbTable(dv.tablePage||1);
  }
}

async function loadDbTable(page) {
  const dv = ensureDbState();
  if (!dv.selectedTable) return;
  dv.tablePage = Math.max(1, page || 1);
  const ticket = dv.tableRequest = {};
  dv.tableLoading = true;
  dv.tableError = null;
  if (state.view === 'database') renderDbContent();
  const res = await request('GET', `/debug/db/tables/${encodeURIComponent(dv.selectedTable)}?db=${encodeURIComponent(dv.db)}&page=${dv.tablePage}&page_size=${dv.tablePageSize}`);
  if (ticket !== dv.tableRequest) return;
  dv.tableLoading = false;
  if (res.ok) {
    dv.tableData = res.data;
    const max=Math.max(1,Math.ceil(res.data.total/dv.tablePageSize));
    if(dv.tablePage>max)return loadDbTable(max);
    dv.tableError = null;
  } else {
    dv.tableData = null;
    dv.tableError = { status: res.status, error: errorOf(res) };
  }
  renderDbContent();
}

function selectDbTable(name) {
  const dv = ensureDbState();
  if (dv.selectedTable === name && dv.tableData) return;
  dv.filter={};dv.sort=null;dv.widths={};
  dv.selectedTable = name;
  dv.tableData = null;
  dv.tableError = null;
  dv.subTab = 'data';
  loadDbTable(1);
}

function renderDbContent() {
  const dv = ensureDbState();
  const content = $('#dbContent');
  if (!content) return;
  if (dv.disabled) {
    content.innerHTML = dbDisabledHtml();
    return;
  }
  const tabs = [
    ['browse', 'Tables'],
    ['sql', 'SQL Query']
  ];
  const tabsHtml = `<div class="tabs db-tabs">${tabs.map(([k, label]) => `<button class="tab ${dv.tab === k ? 'active' : ''}" data-db-tab="${k}" type="button">${esc(label)}</button>`).join('')}
    <span class="small muted mono db-source">${esc(dv.db)} | ${esc(dbLabel(dv.db))}${dv.tablesPath ? ' | ' + esc(dv.tablesPath) : ''}</span></div>`;
  content.innerHTML = tabsHtml + (dv.tab === 'browse' ? dbBrowseHtml() : dbSqlHtml());
  if(wb.active?.kind==='database'){
    wb.active.identity=[dv.db,dv.selectedTable,wb.active.id];
    wb.active.label=dv.tab==='sql'?'SQL · '+dv.db:dv.db+' · '+(dv.selectedTable||'Tables');
    tabBar();
  }
  if(dv.selectedRow&&dv.tableData?.edits){
    const index=dv.tableData.edits.findIndex(x=>x.row_id===dv.selectedRow);
    const row=$('[data-source="table"][data-row-index="'+index+'"]',content);
    if(row)row.style.background='var(--panel-3)';
  }
}

function dbBrowseHtml() {
  const dv = ensureDbState();
  if (dv.tablesError) {
    return `<div class="card"><div class="card-body">${errorBoxHtml(dv.tablesError.error, `Failed to load tables (HTTP ${dv.tablesError.status})`)}
      <div class="row mt-12"><button class="btn primary" data-db-retry type="button">Retry</button><span class="small muted">If the error code is DEBUG_DB_API_DISABLED, restart DuraCron with ENGINE_DEBUG_DB_API=true as instructed.</span></div></div></div>`;
  }
  if (!dv.tables) {
    return `<div class="card"><div class="table-empty"><span class="spinner"></span> Loading database tables...</div></div>`;
  }
  const tables = dv.tables;
  const listHtml = tables.length ? tables.map(t => `
    <button class="db-table-item ${t.name === dv.selectedTable ? 'active' : ''}" data-db-table="${esc(t.name)}" type="button" title="${esc(t.name)} | ${esc(t.type)}">
      <span class="name">${esc(t.name)}</span>
      <span class="rowcount" title="rows">${t.rows === null || t.rows === undefined ? '?' : esc(String(t.rows))}</span>
    </button>`).join('') : '<div class="muted small" style="padding:12px">No tables in this database</div>';
  const hint = dv.db === 'business' && !dv.editable
    ? '<div class="hint-box">Read-only. To edit a separate business database, set <code>ENGINE_DEBUG_DB_WRITE=true</code> and restart DuraCron.</div>' : '';
  return `${hint}<div class="db-layout">
    <div class="card db-tables-card">
      <div class="card-head"><div class="card-title">Tables <span class="counter">${tables.length}</span></div>
      ${dv.editable ? '<button class="btn primary sm" data-db-edit="create">+ Table</button>' : ''}${dv.tablesLoading ? '<span class="spinner"></span>' : ''}</div>
      <div class="card-body tight"><div class="db-table-list">${listHtml}</div></div>
    </div>
    <div>${dbTablePanelHtml()}</div>
  </div>`;
}

function dbTablePanelHtml() {
  const dv = ensureDbState();
  if (!dv.selectedTable) {
    return `<div class="card"><div class="empty-state"><div class="empty-ico">${icon('database', 20)}</div><h4>Select a table</h4><p>Select a table from the list to browse its data and schema; or switch to the SQL tab to run read-only SQL.</p>${dv.tablesExists === false ? '<p style="color:var(--amber);margin-top:6px">The database file does not exist</p>' : ''}</div></div>`;
  }
  if (dv.tableError) {
    return `<div class="card"><div class="card-body">${errorBoxHtml(dv.tableError.error, `Loading table "${dv.selectedTable}" failed (HTTP ${dv.tableError.status})`)}
      <div class="row mt-12"><button class="btn primary" data-db-reload-table type="button">Retry</button></div></div></div>`;
  }
  const d = dv.tableData;
  if (!d) {
    return `<div class="card"><div class="table-empty"><span class="spinner"></span> Loading table ${esc(dv.selectedTable)}...</div></div>`;
  }
  const editable = dv.editable && d.editable && !dv.tableLoading;
  const columns = d.columns || [];
  const colNames = d.column_names || columns.map(c => c.name);
  const typeByName = {};
  columns.forEach(c => { typeByName[c.name] = c.type || ''; });
  const rows = d.rows || [];
  const total = Number(d.total || 0);
  const pages = Math.max(1, Math.ceil(total / dv.tablePageSize));
  const offset = (dv.tablePage - 1) * dv.tablePageSize;

  let inner = '';
  if (dv.subTab === 'schema') {
    const colsRows = columns.map(c => `<tr><td class="mono">${esc(String(c.cid))}</td><td class="mono strong">${esc(c.name)}</td><td class="mono">${esc(c.type || '-')}</td><td>${c.notnull ? 'YES' : 'no'}</td><td class="mono">${c.default === null || c.default === undefined ? '<span class="null-val">NULL</span>' : esc(String(c.default))}</td><td>${c.pk ? '<span class="badge st-success"><i class="dot"></i>PK</span>' : '<span class="faint">-</span>'}</td>${editable ? `<td class="nowrap"><button class="btn ghost sm" data-db-edit="edit_column" data-column="${esc(c.name)}" type="button">Edit</button>${c.pk ? '' : `<button class="btn ghost sm" data-db-edit="drop_column" data-column="${esc(c.name)}" type="button" style="color:var(--red)">Drop</button>`}</td>` : ''}</tr>`).join('');
    const idxRows = (d.indexes || []).map(ix => `<tr><td class="mono">${esc(ix.name)}</td><td>${ix.unique ? 'UNIQUE' : 'no'}</td><td>${esc(ix.origin || '-')}</td><td>${ix.partial ? 'YES' : 'no'}</td></tr>`).join('');
    inner = `
      <div class="db-schema-section">
        <div class="section-title">Columns (${columns.length})</div>
        <div class="table-wrap"><table class="table">
          <thead><tr><th>#</th><th>Column</th><th>Type</th><th>NOT NULL</th><th>Default</th><th>PK</th>${editable ? '<th>Actions</th>' : ''}</tr></thead>
          <tbody>${colsRows}</tbody></table></div>
        ${editable ? '<div class="hint-box mt-12">Changing a column type, NOT NULL or default rebuilds the table in one transaction while keeping rowids and indexes. Generated columns, WITHOUT ROWID / STRICT tables, tables with foreign keys and CHECK / UNIQUE / COLLATE constraints are rejected.</div>' : ''}
      </div>
      <div class="db-schema-section">
        <div class="section-title">Indexes (${(d.indexes || []).length})</div>
        ${idxRows ? `<div class="table-wrap"><table class="table"><thead><tr><th>Index name</th><th>Unique</th><th>Origin</th><th>Partial</th></tr></thead><tbody>${idxRows}</tbody></table></div>` : '<div class="muted small">No indexes</div>'}
      </div>
      <div class="db-schema-section">
        <div class="row between"><div class="section-title" style="margin:0">Create table SQL</div><button class="btn ghost sm" data-db-copy-schema type="button">Copy schema JSON</button></div>
        <div class="mt-8">${d.sql ? `<pre class="json short">${esc(d.sql)}</pre>` : '<span class="muted small">(views or system objects have no CREATE TABLE SQL)</span>'}</div>
      </div>`;
  } else {
    const matches=pageRows(rows,dv.filter,dv.sort);
    const tableHtml = rows.length ? `<div class="table-wrap db-data-wrap"><table class="db-data-table">
      <thead><tr><th class="db-rowidx">#</th>${editable ? '<th>Actions</th>' : ''}${colNames.map((name,i) => `<th data-width="${i}" style="min-width:${Number(dv.widths?.[i])||92}px" title="${esc(name)}"><button class="btn ghost sm" data-sort="${i}">${esc(name)} ${dv.sort?.col===i&&dv.sort.dir?(dv.sort.dir>0?'↑':'↓'):'↕'}</button><span class="coltype">${esc(typeByName[name] || '')}</span></th>`).join('')}</tr></thead>
      <tbody>${matches.map(({row,idx}) => `<tr class="clickable" data-db-row data-source="table" data-row-index="${idx}">
        <td class="db-rowidx">${offset + idx + 1}</td>${editable ? `<td class="nowrap"><button class="btn ghost sm" data-db-edit="update" data-index="${idx}" type="button">Edit</button><button class="btn ghost sm" data-db-edit="duplicate" data-index="${idx}" type="button">Copy</button><button class="btn ghost sm" data-db-edit="delete" data-index="${idx}" type="button" style="color:var(--red)">Delete</button></td>` : ''}${row.map((v,i) => `<td ${editable&&cellWritable(d,idx,i)?`tabindex="0" data-cell="${i}" title="Double click or F2 to edit"`:''}>${dbCellHtml(v)}</td>`).join('')}
      </tr>`).join('')}</tbody></table></div>` : '<div class="table-empty">No data in this table</div>';
    inner = `${pageToolbar(dv,colNames,matches.length)}${tableHtml}
      <div class="db-pager">
        <span>Total ${total} rows | # ${dv.tablePage} / ${pages} pages</span>
        <button class="btn ghost sm" data-db-page="${dv.tablePage - 1}" ${dv.tablePage <= 1 ? 'disabled' : ''} type="button">Previous</button>
        <button class="btn ghost sm" data-db-page="${dv.tablePage + 1}" ${dv.tablePage >= pages ? 'disabled' : ''} type="button">Next</button>
        <label class="row small muted gap-6">Per page
          <select class="select sm" id="dbPageSize" style="width:auto">${[25, 50, 100, 200].map(n => `<option value="${n}" ${dv.tablePageSize === n ? 'selected' : ''}>${n}</option>`).join('')}</select>
        </label>
        <span class="spacer"></span>
        <button class="btn ghost sm" data-db-copy-json="table" type="button">Copy page JSON</button>
        <button class="btn ghost sm" data-db-download-csv="table" type="button">Download page CSV</button>
      </div>`;
  }

  return `<div class="card">
    <div class="card-head">
      <div>
        <div class="card-title"><span class="mono">${esc(d.table)}</span> <span class="chip">${esc(d.type)}</span>${dv.db === 'business' ? (editable ? ' <span class="chip pure">Editable</span>' : ' <span class="chip">Read-only</span>') : ''} ${dv.tableLoading ? '<span class="spinner"></span>' : ''}</div>
        <div class="card-sub">${total} rows | ${columns.length} columns | ${esc(dbLabel(dv.db))}</div>
      </div>
      <div class="row gap-6 wrap">
        ${editable ? '<button class="btn sm" data-db-edit="add_column" type="button">+ Column</button><button class="btn primary sm" data-db-edit="insert" type="button">+ Row</button><button class="btn sm" data-db-edit="rename_table" type="button">Rename</button><button class="btn danger sm" data-db-edit="drop_table" type="button">Drop</button>' : ''}
        <button class="btn sm ${dv.subTab === 'data' ? 'primary' : 'ghost'}" data-db-subtab="data" type="button">Data</button>
        <button class="btn sm ${dv.subTab === 'schema' ? 'primary' : 'ghost'}" data-db-subtab="schema" type="button">Schema</button>
        <button class="btn ghost sm" data-db-reload-table type="button" title="Refresh current table">${icon('refresh', 13)}</button>
      </div>
    </div>
    ${inner}
  </div>`;
}

function dbSqlResultHtml() {
  const dv = ensureDbState();
  if (dv.sqlRunning) {
    return `<div class="db-result-info"><span class="spinner"></span> Running query...</div>`;
  }
  if (dv.sqlError) {
    return `<div class="mt-12">${errorBoxHtml(dv.sqlError.error, `Query failed (HTTP ${dv.sqlError.status})`)}</div>`;
  }
  const r = dv.sqlResult;
  if (!r) return '';
  const columns = r.columns || [];
  const rows = r.rows || [];
  const tableHtml = columns.length
    ? `<div class="table-wrap db-data-wrap" style="margin-top:10px;border:1px solid var(--border);border-radius:9px">
        <table class="db-data-table">
          <thead><tr><th class="db-rowidx">#</th>${columns.map(c => `<th>${esc(c)}</th>`).join('')}</tr></thead>
          <tbody>${rows.length ? rows.map((row, idx) => `<tr class="clickable" data-db-row data-source="sql" data-row-index="${idx}">
            <td class="db-rowidx">${idx + 1}</td>${row.map(v => `<td>${dbCellHtml(v)}</td>`).join('')}
          </tr>`).join('') : `<tr><td colspan="${columns.length + 1}" style="text-align:center;color:var(--muted);padding:18px">Query returned 0 rows</td></tr>`}</tbody>
        </table>
      </div>`
    : '<div class="muted small mt-8">(statement returned no result columns)</div>';
  return `<div class="db-result-info">
      <span class="chip mono">${r.row_count} rows</span>
      <span class="chip mono">${esc(String(r.duration_ms))} ms</span>
      <span class="chip mono">limit ${r.limit}</span>
      ${r.truncated ? `<span class="badge st-pending"><i class="dot"></i>Result truncated; showing only the first ${r.limit} rows</span>` : ''}
      <span class="spacer"></span>
      <button class="btn ghost sm" data-db-copy-json="sql" type="button">Copy JSON</button>
      <button class="btn ghost sm" data-db-download-csv="sql" type="button">Download CSV</button>
    </div>${tableHtml}`;
}

function dbSqlHtml() {
  const dv = ensureDbState();
  return `<div class="card">
    <div class="card-head">
      <div class="card-title">${icon('database', 15)} SQL Query | ${esc(dbLabel(dv.db))}</div>
      <span class="card-sub">Read-only: single <code>SELECT / WITH / EXPLAIN</code>, up to 500 rows</span>
    </div>
    <div class="card-body">
      <textarea id="dbSqlInput" class="code-editor" style="min-height:150px" spellcheck="false" placeholder="SELECT * FROM runs ORDER BY created_at DESC LIMIT 20">${esc(dv.sql)}</textarea>
      <div class="db-sql-toolbar">
        <button class="btn primary" data-db-sql-run type="button" ${dv.sqlRunning ? 'disabled' : ''}>${dv.sqlRunning ? '<span class="spinner"></span> Executing...' : icon('play', 13) + ' Run Query'}</button>
        <label class="row small muted gap-6">Max rows
          <select class="select sm" id="dbSqlLimit" style="width:auto">${[100, 200, 500].map(n => `<option value="${n}" ${dv.sqlLimit === n ? 'selected' : ''}>${n}</option>`).join('')}</select>
        </label>
        <span class="small faint">Ctrl / Cmd + Enter Execute</span>
        <span class="spacer"></span>
        <button class="btn ghost sm" data-db-sql-template type="button">Generate  SELECT  template</button>
        <button class="btn ghost sm" data-db-sql-explain type="button">EXPLAIN QUERY PLAN</button>
      </div>
      <div class="hint-box mt-8">
        Connections use SQLite <code>mode=ro</code> + <code>PRAGMA query_only=ON</code>  mode and enable SQLite authorizer allowlist (only SELECT / READ / FUNCTION / RECURSIVE); write operations, multiple statements,PRAGMA, ATTACH etc. are rejected (<code>DEBUG_QUERY_REJECTED</code>). Useful for inspecting <code>execution_jobs</code>, <code>execution_checkpoints</code>, <code>idempotency_keys</code>, <code>execution_events</code> and other low-level tables.
      </div>
      <div id="dbSqlResult">${dbSqlResultHtml()}</div>
    </div>
  </div>`;
}

async function runDbSql() {
  const dv = ensureDbState();
  if (dv.sqlRunning) return;
  const sqlEl = $('#dbSqlInput');
  if (sqlEl) dv.sql = sqlEl.value;
  const sql = (dv.sql || '').trim();
  if (!sql) { toast('Enter the SQL', 'warn'); return; }
  dv.sqlRunning = true;
  dv.sqlError = null;
  renderDbContent();
  const res = await api('POST', '/debug/db/query', { body: { db: dv.db, sql, limit: dv.sqlLimit } });
  if (state.view !== 'database') return;
  dv.sqlRunning = false;
  if (res.ok) {
    dv.sqlResult = res.data;
    dv.sqlError = null;
    toast(`Query complete: ${res.data.row_count} rows | ${res.data.duration_ms} ms${res.data.truncated ? '(truncated)' : ''}`, 'success', 2000);
  } else {
    dv.sqlResult = null;
    dv.sqlError = { status: res.status, error: errorOf(res) };
  }
  renderDbContent();
}

async function decodeCheckpoint(raw) {
  const value = typeof raw === 'string' ? JSON.parse(raw) : raw;
  const keys = Object.keys(value || {});
  const payload = keys.length === 1 && keys[0].endsWith('.zlib.v1') && value[keys[0]];
  if (!payload) return value;
  const bytes = Uint8Array.from(atob(payload), c => c.charCodeAt(0));
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('deflate'));
  return new Response(stream).json();
}

function openDbRowModal(source, index) {
  const dv = ensureDbState();
  let columns, rows, title;
  if (source === 'sql') {
    if (!dv.sqlResult) return;
    columns = dv.sqlResult.columns || [];
    rows = dv.sqlResult.rows || [];
    title = `SQL Result | # ${index + 1} rows`;
  } else {
    if (!dv.tableData) return;
    columns = dv.tableData.column_names || [];
    rows = dv.tableData.rows || [];
    title = `${dv.tableData.table} | # ${(dv.tablePage - 1) * dv.tablePageSize + index + 1} rows`;
  }
  const row = rows[index];
  if (!row) return;
  const obj = {};
  columns.forEach((c, i) => { obj[c] = row[i]; });
  showModal({
    title: 'Row details', subtitle: title, size: 'lg',
    body: `<div class="row between" style="margin-bottom:10px">
        <span class="small muted">Cells show raw values;JSON  section is the full row object</span>
        <button class="btn ghost sm" id="copyDbRowBtn" type="button">Copy row JSON</button>
      </div>
      <div class="table-wrap card" style="max-height:50vh;overflow:auto">
        <table class="table"><thead><tr><th style="width:200px">columns</th><th>Value</th></tr></thead>
        <tbody>${columns.map((c, i) => `<tr><td class="mono">${esc(c)}</td><td>${row[i] === null || row[i] === undefined ? '<span class="null-val">NULL</span>' : jsonBlock(row[i], 'bare')}</td></tr>`).join('')}</tbody></table>
      </div>
      ${obj.execution_state_json ? '<div class="drawer-section"><div class="section-title">Decoded checkpoint</div><div id="dbCheckpoint">Loading…</div></div>' : ''}
      <div class="drawer-section"><div class="section-title">rows JSON</div>${jsonBlock(obj, 'short')}</div>`,
    onMount(body) {
      const preview = $('#dbCheckpoint', body);
      if (preview) {
        decodeCheckpoint(obj.execution_state_json).then(value => {
          preview.innerHTML = jsonBlock(value, 'short');
        }).catch(() => {
          preview.textContent = 'Cannot decode checkpoint. Check the raw value and browser support for DecompressionStream.';
        });
      }
      $('#copyDbRowBtn', body).addEventListener('click', () => copyText(JSON.stringify(obj, null, 2), 'rows JSON copied'));
    }
  });
}

function parseBusinessDefault(raw) {
  const s = String(raw ?? '').trim();
  if (!s) return undefined;
  if (/^-?\d+$/.test(s)) return Number(s);
  if (/^-?\d+\.\d+$/.test(s)) return Number(s);
  return s;
}

function businessColumnRowHtml(withRemove=true) {
  return `<div class="row gap-6 mt-8 wrap" data-column>
    <input class="input" required data-col-name placeholder="Column name" aria-label="Column name" maxlength="128" style="flex:1 1 160px">
    <select class="select" data-col-type style="width:auto" aria-label="Column type"><option>TEXT</option><option>INTEGER</option><option>REAL</option><option>NUMERIC</option></select>
    <label class="row gap-6 small muted"><input type="checkbox" data-col-notnull> NOT NULL</label>
    <input class="input" data-col-default placeholder="Default (optional)" aria-label="Default value" style="width:150px">
    ${withRemove ? '<button type="button" class="btn ghost sm" data-remove aria-label="Remove column">×</button>' : ''}
  </div>`;
}

function readBusinessColumn(el) {
  const name = $('[data-col-name]', el).value.trim();
  const field = { name, type: $('[data-col-type]', el).value, notnull: $('[data-col-notnull]', el).checked };
  const def = parseBusinessDefault($('[data-col-default]', el).value);
  if (def !== undefined) field.default = def;
  return field;
}

function openBusinessEditor(action, index, duplicate=false) {
  const dv = ensureDbState();
  const d = dv.tableData;
  const create = action === 'create', addColumn = action === 'add_column', update = action === 'update';
  const schema = create || addColumn;
  if (dv.db !== 'business' || !dv.editable || (!create && !d?.editable)) return;
  const titles = { create: 'Create table', add_column: 'Add column', insert: 'Add row', update: 'Edit row' };
  let token = update && d.edits[index];
  if (update && !token) return;
  const fields = schema ? [] : d.columns.filter(c => {
    const pos = d.column_names.indexOf(c.name);
    return String(c.type || '').toUpperCase() !== 'BLOB' && !(update && (c.pk || token.binary.includes(pos)));
  });
  const inputs = fields.map((c, i) => {
    const pos = d.column_names.indexOf(c.name);
    return `<div class="mt-12" data-field data-name="${esc(c.name)}" data-pos="${pos}">
      <div class="row between">
        <label class="mono" for="value${i}">${esc(c.name)} <span class="muted small">${esc(c.type || '')}${c.pk ? ' · PK' : ''}${c.notnull ? ' · required' : ''}</span></label>
        <select class="select sm" style="width:auto" aria-label="Value mode for ${esc(c.name)}">
          <option value="skip">${update ? 'Unchanged' : 'Default'}</option>
          <option value="value">Value</option>${c.notnull ? '' : '<option value="null">NULL</option>'}
        </select>
      </div>
      <textarea class="input mono" rows="2" id="value${i}" style="width:100%;height:auto;resize:vertical"></textarea>
    </div>`;
  }).join('');
  showModal({
    title: titles[action], subtitle: create ? 'business.db' : 'business.db / ' + d.table, size: schema ? 'lg' : undefined,
    body: `<form>
      ${create ? '<input class="input" required data-table-name aria-label="Table name" placeholder="Table name" maxlength="128"><p class="small muted mt-8">An automatic <code>id INTEGER PRIMARY KEY</code> column is included. Leave defaults empty to use database defaults.</p>' : ''}
      ${schema
        ? `<div data-columns>${create ? businessColumnRowHtml() + businessColumnRowHtml() : businessColumnRowHtml(false)}</div>
           ${create ? '<button class="btn sm mt-12" type="button" data-more>+ Column</button>' : '<p class="small muted mt-8">Existing rows get NULL unless a default is set.</p>'}`
        : `<div class="small muted">${update ? 'Only changed fields will be saved. Primary keys are locked.' : 'Leave fields on Default to use database defaults.'} Select Value for an empty string.</div>${inputs}`}
      <div class="mt-12" role="alert" style="color:var(--red)"></div>
      <div class="row gap-6 mt-16"><span class="spacer"></span><button type="button" class="btn" data-cancel>Cancel</button>
      <button class="btn primary" type="submit">${update ? 'Save changes' : titles[action]}</button></div>
    </form>`,
    onMount(body, close) {
      const form = $('form', body);
      $('[data-cancel]', form).onclick = () => close();
      if (create) {
        $('[data-more]', form).onclick = () => $('[data-columns]', form).insertAdjacentHTML('beforeend', businessColumnRowHtml());
        form.onclick = e => { if (e.target.matches('[data-remove]')) e.target.closest('[data-column]').remove(); };
      }
      const groups = $$('[data-field]', form);
      groups.forEach(el => {
        const mode = $('select', el), input = $('textarea', el);
        const pos = Number(el.dataset.pos);
        const old = (update || duplicate) ? d.rows[index][pos] : null;
        if (duplicate) mode.value = old === null ? 'null' : 'value';
        if (old !== null && old !== undefined) { mode.value = 'value'; input.value = String(old); }
        input.placeholder = update ? 'NULL' : 'Default';
        if (mode.value === 'null') input.disabled = true;
        input.oninput = () => { mode.value = 'value'; };
        mode.onchange = () => { input.disabled = mode.value === 'null'; };
      });
      form.onsubmit = async e => {
        e.preventDefault();
        const error = $('[role=alert]', form);
        const submit = $('[type=submit]', form);
        if (submit.disabled) return;
        let res;
        const schema_revision = d?.schema_revision || '';
        if (create) {
          const table = $('[data-table-name]', form).value.trim();
          const columns = $$('[data-column]', form).map(readBusinessColumn).filter(c => c.name);
          if (!table) { error.textContent = 'Table name is required.'; return; }
          submit.disabled = true;
          res = await api('POST', '/debug/db/business/tables', { body: { name: table, columns } });
        } else if (addColumn) {
          const column = readBusinessColumn($('[data-column]', form));
          if (!column.name) { error.textContent = 'Column name is required.'; return; }
          submit.disabled = true;
          res = await api('POST', `/debug/db/business/tables/${encodeURIComponent(d.table)}/columns`, { body: { column, schema_revision } });
        } else {
          const values = Object.create(null);
          groups.forEach(el => {
            const mode = $('select', el).value;
            if (mode !== 'skip') values[el.dataset.name] = mode === 'null' ? null : $('textarea', el).value;
          });
          if (update && !Object.keys(values).length) { error.textContent = 'Change a field first.'; return; }
          const base = `/debug/db/business/tables/${encodeURIComponent(d.table)}/rows`;
          submit.disabled = true;
          res = update
            ? await api('PATCH', `${base}/${encodeURIComponent(token.row_id)}`, { body: { values, revision: token.revision } })
            : await api('POST', base, { body: { values } });
        }
        submit.disabled = false;
        if (!res.ok) {
          error.textContent = errorOf(res).message;
          if (update && res.status === 409) {
            const retry = document.createElement('button');
            retry.type = 'button'; retry.className = 'btn sm'; retry.textContent = 'Reload and compare';
            error.append(retry);
            retry.onclick = async () => {
              const fresh = await request('GET', `/debug/db/tables/${encodeURIComponent(d.table)}?db=business&page=${dv.tablePage}&page_size=${dv.tablePageSize}`);
              const j = fresh.data?.edits?.findIndex(x => x.row_id === token.row_id);
              if (!fresh.ok || !(j >= 0) || !equalJson(fresh.data.column_names, d.column_names)) {
                error.textContent = 'Row missing or schema changed. Copy changes and refresh.'; return;
              }
              const diff = Object.entries(values).map(([name, v]) => [name, fresh.data.rows[j][d.column_names.indexOf(name)], v]);
              if (confirm('Field, current, proposed\n' + JSON.stringify(diff, null, 2) + '\nReview this revision and Save again?')) {
                token = fresh.data.edits[j]; error.textContent = 'Revision updated. Review and save.';
              }
            };
          }
          return;
        }
        close();
        toast('Changes saved', 'success');
        if (dv.db !== 'business' || state.view !== 'database') return;
        dv.tableRequest = null;
        dv.tableLoading = false;
        if (create) {
          dv.selectedTable = res.data.table;
          dv.tableData = null; dv.tablePage = 1; dv.filter = {}; dv.sort = null; dv.subTab = 'data';
        } else if (addColumn) {
          dv.subTab = 'schema';
        } else {
          dv.selectedTable = d.table;
          dv.subTab = 'data';
          if (update) dv.selectedRow = token.row_id;
          else dv.tablePage = Math.ceil((Number(d.total || 0) + 1) / dv.tablePageSize);
        }
        loadDbTables(false);
      };
    }
  });
}

function openBusinessRenameTable() {
  const dv = ensureDbState();
  const d = dv.tableData;
  if (!d) return;
  showModal({
    title: 'Rename table', subtitle: 'business.db / ' + d.table,
    body: `<form>
      <input class="input" required data-table-name value="${esc(d.table)}" maxlength="128" aria-label="New table name">
      <p class="small muted mt-8">SQLite updates indexes, triggers and references to the renamed table.</p>
      <div class="mt-12" role="alert" style="color:var(--red)"></div>
      <div class="row gap-6 mt-16"><span class="spacer"></span><button type="button" class="btn" data-cancel>Cancel</button><button class="btn primary" type="submit">Rename</button></div>
    </form>`,
    onMount(body, close) {
      const form = $('form', body);
      $('[data-cancel]', form).onclick = () => close();
      form.onsubmit = async e => {
        e.preventDefault();
        const alert = $('[role=alert]', form);
        const name = $('[data-table-name]', form).value.trim();
        if (!name) { alert.textContent = 'Table name is required.'; return; }
        const submit = $('[type=submit]', form);
        if (submit.disabled) return;
        submit.disabled = true;
        const res = await api('PATCH', `/debug/db/business/tables/${encodeURIComponent(d.table)}`, {
          body: { name, schema_revision: d.schema_revision || '' }
        });
        submit.disabled = false;
        if (!res.ok) { alert.textContent = errorOf(res).message; return; }
        close();
        toast('Table renamed', 'success');
        if (dv.db !== 'business' || state.view !== 'database') return;
        dv.selectedTable = res.data.table;
        dv.tableData = null; dv.tableError = null; dv.tablePage = 1; dv.filter = {}; dv.sort = null; dv.subTab = 'data';
        loadDbTables(false);
      };
    }
  });
}

async function dropBusinessTable() {
  const dv = ensureDbState();
  const d = dv.tableData;
  if (!d) return;
  const ok = await confirmModal({
    title: 'Drop table',
    message: `Drop table "${d.table}"? This deletes the table, its rows and its indexes.`,
    detailHtml: '<div class="hint-box">This cannot be undone.</div>',
    confirmText: 'Drop table', danger: true
  });
  if (!ok) return;
  const res = await api('DELETE', `/debug/db/business/tables/${encodeURIComponent(d.table)}?schema_revision=${encodeURIComponent(d.schema_revision || '')}`);
  if (!res.ok) { showErrorModal(res, { title: 'Drop table failed' }); return; }
  toast('Table dropped', 'success');
  dv.selectedTable = null; dv.tableData = null; dv.tableError = null; dv.subTab = 'data';
  loadDbTables(false);
}

function openBusinessEditColumn(columnName) {
  const dv = ensureDbState();
  const d = dv.tableData;
  if (!d) return;
  const col = (d.columns || []).find(c => c.name === columnName);
  if (!col) return;
  const types = ['TEXT', 'INTEGER', 'REAL', 'NUMERIC'];
  if (col.type && !types.includes(String(col.type).toUpperCase())) types.unshift(col.type);
  const currentType = String(col.type || '');
  const options = types.map(t => `<option value="${esc(t)}" ${t.toUpperCase() === currentType.toUpperCase() ? 'selected' : ''}>${esc(t)}</option>`).join('');
  showModal({
    title: 'Edit column', subtitle: 'business.db / ' + d.table + '.' + columnName,
    body: `<form>
      <label class="small muted" for="dbColName">Name</label>
      <input class="input" id="dbColName" required data-col-name value="${esc(col.name)}" maxlength="128">
      <div class="row gap-6 mt-8 wrap">
        <label class="row gap-6 small muted">Type <select class="select" data-col-type style="width:auto">${options}</select></label>
        <label class="row gap-6 small muted"><input type="checkbox" data-col-notnull ${col.notnull ? 'checked' : ''}> NOT NULL</label>
      </div>
      <label class="small muted mt-8" for="dbColDefault">Default</label>
      <div class="row gap-6 mt-6">
        <select class="select" data-default-mode style="width:auto" aria-label="Default mode"><option value="keep">Keep current</option><option value="none">None</option><option value="value">Value</option></select>
        <input class="input" id="dbColDefault" data-col-default placeholder="New default value" style="width:180px" disabled>
      </div>
      <div class="small muted mt-6">Current: <code>${col.default === null || col.default === undefined ? 'none' : esc(String(col.default))}</code></div>
      <div class="small muted mt-8">Changing type, NOT NULL or default rebuilds the table and preserves rowids and indexes.</div>
      <div class="mt-12" role="alert" style="color:var(--red)"></div>
      <div class="row gap-6 mt-16"><span class="spacer"></span><button type="button" class="btn" data-cancel>Cancel</button><button class="btn primary" type="submit">Save changes</button></div>
    </form>`,
    onMount(body, close) {
      const form = $('form', body);
      const modeEl = $('[data-default-mode]', form);
      const defInput = $('[data-col-default]', form);
      $('[data-cancel]', form).onclick = () => close();
      modeEl.onchange = () => { defInput.disabled = modeEl.value !== 'value'; };
      form.onsubmit = async e => {
        e.preventDefault();
        const alert = $('[role=alert]', form);
        const changes = {};
        const name = $('[data-col-name]', form).value.trim();
        if (name !== col.name) changes.name = name;
        const typeVal = $('[data-col-type]', form).value;
        if (typeVal !== currentType && typeVal !== '') changes.type = typeVal;
        const notnull = $('[data-col-notnull]', form).checked;
        if (notnull !== !!col.notnull) changes.notnull = notnull;
        if (modeEl.value === 'none') changes.default = null;
        else if (modeEl.value === 'value') {
          const value = parseBusinessDefault(defInput.value);
          changes.default = value === undefined ? null : value;
        }
        if (!Object.keys(changes).length) { alert.textContent = 'No changes.'; return; }
        const submit = $('[type=submit]', form);
        if (submit.disabled) return;
        submit.disabled = true;
        const res = await api('PATCH', `/debug/db/business/tables/${encodeURIComponent(d.table)}/columns/${encodeURIComponent(col.name)}`, {
          body: { ...changes, schema_revision: d.schema_revision || '' }
        });
        submit.disabled = false;
        if (!res.ok) { alert.textContent = errorOf(res).message; return; }
        close();
        toast('Column updated', 'success');
        if (dv.db !== 'business' || state.view !== 'database') return;
        dv.subTab = 'schema';
        loadDbTables(false);
      };
    }
  });
}

async function dropBusinessColumn(columnName) {
  const dv = ensureDbState();
  const d = dv.tableData;
  if (!d) return;
  const ok = await confirmModal({
    title: 'Drop column',
    message: `Drop column "${columnName}" from "${d.table}"?`,
    detailHtml: '<div class="hint-box">This deletes the column and its data. Columns used by indexes, constraints or generated expressions are rejected by SQLite.</div>',
    confirmText: 'Drop column', danger: true
  });
  if (!ok) return;
  const res = await api('DELETE', `/debug/db/business/tables/${encodeURIComponent(d.table)}/columns/${encodeURIComponent(columnName)}?schema_revision=${encodeURIComponent(d.schema_revision || '')}`);
  if (!res.ok) { showErrorModal(res, { title: 'Drop column failed' }); return; }
  toast('Column dropped', 'success');
  dv.subTab = 'schema';
  loadDbTables(false);
}

async function deleteBusinessRow(index) {
  const dv = ensureDbState();
  const d = dv.tableData;
  if (!d) return;
  const token = (d.edits || [])[index];
  if (!token) return;
  const cols = d.column_names || [];
  const row = (d.rows || [])[index] || [];
  const summary = cols.slice(0, 4).map((c, i) => `${c}=${JSON.stringify(row[i])}`).join(', ');
  const ok = await confirmModal({
    title: 'Delete row',
    message: `Delete row ${token.row_id} from "${d.table}"?`,
    detailHtml: `<div class="hint-box">${esc(summary)}</div>`,
    confirmText: 'Delete row', danger: true
  });
  if (!ok) return;
  const res = await api('DELETE', `/debug/db/business/tables/${encodeURIComponent(d.table)}/rows/${encodeURIComponent(token.row_id)}?revision=${encodeURIComponent(token.revision)}`);
  if (!res.ok) { showErrorModal(res, { title: 'Delete row failed' }); return; }
  toast('Row deleted', 'success');
  loadDbTables(false);
}

function pageRows(rows,filter={},sort){
  const q=String(filter.q??'').toLowerCase();
  const out=rows.map((row,idx)=>({row,idx})).filter(({row})=>{
    const vals=filter.col>=0?[row[filter.col]]:row;
    return vals.some(v=>filter.mode==='NULL'?v===null:!q||v!==null&&(filter.mode==='Exact'?String(v).toLowerCase()===q:String(v).toLowerCase().includes(q)));
  });
  if(sort?.dir)out.sort((a,b)=>{
    const x=a.row[sort.col],y=b.row[sort.col];
    if(x===null||y===null)return Number(x===null)-Number(y===null);
    const num=typeof x==='number'&&typeof y==='number';
    return sort.dir*(num?x-y:String(x)<String(y)?-1:String(x)>String(y)?1:0);
  });
  return out;
}
function pageToolbar(dv,cols,count){
  const f=dv.filter||{};
  return `<div class="row wrap gap-6" style="padding:12px"><strong>Current page</strong><select class="select sm" style="width:auto" id="fieldFilter"><option value="-1">All fields</option>${cols.map((x,i)=>`<option value="${i}" ${i===f.col?'selected':''}>${esc(x)}</option>`).join('')}</select><select class="select sm" style="width:auto" id="filterMode">${['Contains','Exact','NULL'].map(m=>`<option ${f.mode===m?'selected':''}>${m}</option>`).join('')}</select><input id="pageFilter" class="input" style="width:160px" placeholder="Filter rows" value="${esc(f.q||'')}"><span>${count} matches</span></div>`;
}
function cellWritable(d,r,i){
  const col=d.columns.find(c=>c.name===d.column_names[i]);
  return !!(d.editable&&col&&!col.pk&&col.type.toUpperCase()!=='BLOB'&&!d.edits[r].binary.includes(i));
}
function editCell(cell){
  const dv=ensureDbState(),d=dv.tableData;
  const r=Number(cell.closest('tr').dataset.rowIndex),i=Number(cell.dataset.cell);
  if(!dv.editable||dv.tableLoading||!cellWritable(d,r,i)||$('textarea',cell))return;
  const old=d.rows[r][i],field=d.column_names[i];
  let token=d.edits[r];
  cell.innerHTML='<textarea class="input"></textarea><label><input type="checkbox"> NULL</label><button class="btn sm primary">Save</button><button class="btn sm">Cancel</button><div role="alert"></div>';
  const input=$('textarea',cell),nil=$('input',cell),[save,cancel]=$$('button',cell),message=$('[role=alert]',cell);
  input.value=old??'';nil.checked=old===null;
  input.oninput=()=>nil.checked=false;
  input.focus();input.select();
  cell.onclick=e=>e.stopPropagation();
  cancel.onclick=renderDbContent;
  input.onkeydown=e=>{
    e.stopPropagation();
    if(e.key==='Escape')cancel.click();
    if(e.key==='Enter'&&!e.shiftKey&&(!input.value.includes('\n')||e.ctrlKey||e.metaKey)){e.preventDefault();save.click();}
  };
  save.onclick=async()=>{
    save.disabled=true;
    const result=await api('PATCH',`/debug/db/business/tables/${encodeURIComponent(d.table)}/rows/${encodeURIComponent(token.row_id)}`,{body:{values:{[field]:nil.checked?null:input.value},revision:token.revision}});
    save.disabled=false;
    if(result.ok){dv.selectedRow=token.row_id;loadDbTables(false);return;}
    message.textContent=errorOf(result).message;
    if(result.status!==409)return;
    const reload=document.createElement('button');reload.className='btn sm';reload.textContent='Reload and compare';message.append(reload);
    reload.onclick=async()=>{
      const fresh=await request('GET','/debug/db/tables/'+encodeURIComponent(d.table)+'?db=business&page='+dv.tablePage+'&page_size='+dv.tablePageSize);
      const index=fresh.data?.edits?.findIndex(x=>x.row_id===token.row_id);
      if(!fresh.ok||!(index>=0)||!equalJson(fresh.data.column_names,d.column_names)){message.textContent='Row missing or schema changed. Copy your value and refresh.';return;}
      const latest=fresh.data.rows[index][i];
      if(confirm('Current: '+JSON.stringify(latest)+'\nProposed: '+JSON.stringify(nil.checked?null:input.value)+'\nUse this revision? Click Save again to submit.')){
        token=fresh.data.edits[index];message.textContent='Revision refreshed. Review and save.';
      }
    };
  };
}
function bindDbPage(content,dv){
  function apply(){
    dv.filter={col:Number($('#fieldFilter').value),mode:$('#filterMode').value,q:$('#pageFilter').value};
    const focus=document.activeElement.id,pos=$('#pageFilter').selectionStart;
    renderDbContent();$('#'+focus)?.focus();if(focus==='pageFilter')$('#pageFilter').setSelectionRange(pos,pos);
  }
  content.addEventListener('change',e=>{if(e.target.matches('#fieldFilter,#filterMode'))apply();});
  content.addEventListener('input',e=>{if(e.target.id==='pageFilter')apply();});
  content.addEventListener('click',e=>{
    const header=e.target.closest('[data-sort]');
    if(header){
      const col=Number(header.dataset.sort),dir=dv.sort?.col===col?dv.sort.dir:0;
      dv.sort={col,dir:dir===1?-1:dir===-1?0:1};renderDbContent();
    }
  });
  content.addEventListener('pointerup',e=>{
    const th=e.target.closest('th[data-width]');
    if(th)(dv.widths??={})[th.dataset.width]=th.offsetWidth;
  });
  content.addEventListener('dblclick',e=>{const cell=e.target.closest('[data-cell]');if(cell)editCell(cell);});
  content.addEventListener('keydown',e=>{if(e.key==='F2'&&e.target.matches('[data-cell]')){e.preventDefault();editCell(e.target);}});
}
