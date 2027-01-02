/* DuraCron Console — native Database view: table browser, read-only SQL console
 * and visual CRUD editor for business.db (requires ENGINE_DEBUG_DB_API=true;
 * editing additionally requires ENGINE_DEBUG_DB_WRITE=true and a separate
 * business database). */
'use strict';

const DB_COLUMN_TYPES = ['TEXT', 'INTEGER', 'REAL', 'NUMERIC'];
const DB_DEFAULT_SQL = {
  engine: 'SELECT * FROM runs ORDER BY created_at DESC LIMIT 20',
  business: "SELECT name, sql FROM sqlite_master WHERE type = 'table' ORDER BY name"
};

const dbUI = {
  db: 'engine', tab: 'browse', subTab: 'data',
  tables: null, editable: false, tablesPath: '', tablesExists: true,
  tablesError: null, tablesLoading: false, disabled: false,
  selectedTable: null, tableData: null, tableError: null, tableLoading: false,
  tablePage: 1, tablePageSize: 50, selectedRowId: null,
  sql: DB_DEFAULT_SQL.engine, sqlLimit: 200,
  sqlResult: null, sqlError: null, sqlRunning: false,
  root: null
};

function dbActiveRoot() {
  const root = dbUI.root;
  return root && root.isConnected && root.querySelector('#dbContent') ? root : null;
}

function dbTableEditable(d) {
  return dbUI.db === 'business' && dbUI.editable === true && !!(d && d.editable);
}

function dbJsonEqual(a, b) {
  return JSON.stringify(a) === JSON.stringify(b);
}

function dbParseDefault(raw) {
  const s = String(raw ?? '').trim();
  if (!s) return undefined;
  if (/^-?\d+$/.test(s)) return Number(s);
  if (/^-?\d+\.\d+$/.test(s)) return Number(s);
  return s;
}

function dbCellHtml(v) {
  if (v === null || v === undefined) return '<span class="null-val">NULL</span>';
  if (typeof v === 'boolean') return v ? 'true' : 'false';
  let s;
  try { s = typeof v === 'object' ? JSON.stringify(v) : String(v); } catch (e) { s = String(v); }
  if (s === '') return '<span class="db-empty-val">""</span>';
  const short = s.length > 160 ? s.slice(0, 160) + '…' : s;
  return `<span class="db-cell" title="${esc(s)}">${esc(short)}</span>`;
}

function dbCsvEscape(v) {
  if (v === null || v === undefined) return '';
  let s = typeof v === 'object' ? JSON.stringify(v) : String(v);
  if (/[",\r\n]/.test(s)) s = '"' + s.replace(/"/g, '""') + '"';
  return s;
}

function dbRowsToCsv(columns, rows) {
  const lines = [(columns || []).map(dbCsvEscape).join(',')];
  (rows || []).forEach(r => lines.push((r || []).map(dbCsvEscape).join(',')));
  return lines.join('\r\n');
}

function dbDisabledHtml() {
  return `<div class="panel db-disabled">
    <div class="db-disabled-ico">${icon('db', 22)}</div>
    <b>Database API is disabled</b>
    <p class="muted small">For security the database viewer API is off by default. Start DuraCron with
      <span class="mono">ENGINE_DEBUG_DB_API=true</span> to browse tables and run read-only SQL.
      Add <span class="mono">ENGINE_DEBUG_DB_WRITE=true</span> to enable the business.db editor.
      Endpoints stay protected by the admin token.</p>
    <button class="btn primary" data-db-retry type="button">${icon('refresh', 13)} Retest</button>
  </div>`;
}

/* -------------------------------------------------------------------------- */
/* Page shell and event wiring                                                */
/* -------------------------------------------------------------------------- */

async function renderDatabaseView(root) {
  dbUI.root = root;
  root.classList.add('t-wide');
  root.innerHTML = `<div class="page">
    <div class="page-head">
      <div>
        <h1>Database ${helpTip('Inspect engine.db and business.db. Browse tables and schema, run read-only SQL (SELECT / WITH / EXPLAIN, max 500 rows). With ENGINE_DEBUG_DB_WRITE=true, business.db tables, columns and rows can be edited here. Requires ENGINE_DEBUG_DB_API=true.')}</h1>
        <p class="page-sub">Browse <span class="mono">engine.db</span> and <span class="mono">business.db</span>. The SQL console is read-only; edits to <span class="mono">business.db</span> use the visual editor.</p>
      </div>
      <div class="head-actions">
        <div class="seg" role="group" aria-label="Database">
          <button class="${dbUI.db === 'engine' ? 'on' : ''}" data-db-select="engine" type="button">engine.db</button>
          <button class="${dbUI.db === 'business' ? 'on' : ''}" data-db-select="business" type="button">business.db</button>
        </div>
        <button class="btn ghost" id="dbRef" type="button">${icon('refresh', 13)} Refresh</button>
      </div>
    </div>
    <div id="dbContent"><div class="panel"><div class="empty">Loading…</div></div></div>
  </div>`;

  $$('[data-db-select]', root).forEach(btn => btn.addEventListener('click', () => {
    const next = btn.getAttribute('data-db-select');
    if (next === dbUI.db) return;
    const previous = dbUI.db;
    dbUI.db = next;
    if (dbUI.sql === DB_DEFAULT_SQL[previous]) dbUI.sql = DB_DEFAULT_SQL[next];
    dbUI.tables = null; dbUI.tablesError = null; dbUI.disabled = false;
    dbUI.tablesExists = true; dbUI.tablesLoading = false;
    dbUI.selectedTable = null; dbUI.tableData = null; dbUI.tableError = null;
    dbUI.tablePage = 1; dbUI.selectedRowId = null; dbUI.subTab = 'data';
    dbUI.sqlResult = null; dbUI.sqlError = null;
    $$('[data-db-select]', root).forEach(b => b.classList.toggle('on', b === btn));
    loadDbTables(root, false);
  }));

  root.querySelector('#dbRef').addEventListener('click', () => {
    if (dbUI.tab === 'sql') { loadDbTables(root, false); return; }
    if (dbUI.selectedTable) loadDbTables(root, false);
    else loadDbTables(root, false);
  });

  const content = root.querySelector('#dbContent');
  content.addEventListener('click', (e) => {
    if (e.target.closest('.db-cell-edit')) return;

    const editBtn = e.target.closest('[data-db-edit]');
    if (editBtn) {
      dbHandleEditAction(editBtn, root);
      return;
    }
    if (e.target.closest('[data-db-retry]')) { loadDbTables(root, false); return; }

    const tabBtn = e.target.closest('[data-db-tab]');
    if (tabBtn) { dbUI.tab = tabBtn.getAttribute('data-db-tab'); renderDbContent(root); return; }

    const tableBtn = e.target.closest('[data-db-table]');
    if (tableBtn) { selectDbTable(root, tableBtn.getAttribute('data-db-table')); return; }

    const subBtn = e.target.closest('[data-db-subtab]');
    if (subBtn) { dbUI.subTab = subBtn.getAttribute('data-db-subtab'); renderDbContent(root); return; }

    const pageBtn = e.target.closest('[data-db-page]');
    if (pageBtn && !pageBtn.disabled) { loadDbTable(root, Number(pageBtn.getAttribute('data-db-page')) || 1); return; }

    if (e.target.closest('[data-db-reload-table]')) { if (dbUI.selectedTable) loadDbTable(root, dbUI.tablePage); return; }
    if (e.target.closest('[data-db-sql-run]')) { runDbSql(root); return; }
    if (e.target.closest('[data-db-sql-template]')) {
      const name = dbUI.selectedTable || (dbUI.db === 'engine' ? 'runs' : '');
      dbUI.sql = name ? `SELECT * FROM "${name}" LIMIT 20` : DB_DEFAULT_SQL[dbUI.db];
      const ta = root.querySelector('#dbSqlInput');
      if (ta) ta.value = dbUI.sql;
      return;
    }
    if (e.target.closest('[data-db-sql-explain]')) {
      const ta = root.querySelector('#dbSqlInput');
      let s = (ta ? ta.value : dbUI.sql).trim();
      if (s && !/^EXPLAIN\b/i.test(s)) s = 'EXPLAIN QUERY PLAN ' + s;
      dbUI.sql = s;
      if (ta) ta.value = s;
      runDbSql(root);
      return;
    }

    const copyBtn = e.target.closest('[data-db-copy-json]');
    if (copyBtn) {
      const payload = copyBtn.getAttribute('data-db-copy-json') === 'sql' ? dbUI.sqlResult : dbUI.tableData;
      if (payload) copyText(JSON.stringify(payload, null, 2), 'Query results JSON copied');
      return;
    }
    const csvBtn = e.target.closest('[data-db-download-csv]');
    if (csvBtn) {
      const payload = csvBtn.getAttribute('data-db-download-csv') === 'sql' ? dbUI.sqlResult : dbUI.tableData;
      if (payload) {
        const name = csvBtn.getAttribute('data-db-download-csv') === 'sql' ? 'query_result' : `${dbUI.selectedTable}_page${dbUI.tablePage}`;
        downloadBlob(`${name}.csv`, new Blob(['\ufeff' + dbRowsToCsv(payload.columns || payload.column_names, payload.rows)], { type: 'text/csv;charset=utf-8' }));
        toast('CSV download started');
      }
      return;
    }

    const rowBtn = e.target.closest('[data-db-row]');
    if (rowBtn) {
      const source = rowBtn.getAttribute('data-source') || 'table';
      if (source === 'table' && dbTableEditable(dbUI.tableData) && e.target.closest('[data-cell]')) return;
      openDbRowModal(source, Number(rowBtn.getAttribute('data-row-index')) || 0);
      return;
    }
  });

  content.addEventListener('dblclick', (e) => {
    const cell = e.target.closest('[data-cell]');
    if (cell) editDbCell(cell);
  });

  content.addEventListener('change', (e) => {
    if (e.target && e.target.id === 'dbPageSize') { dbUI.tablePageSize = Number(e.target.value) || 50; loadDbTable(root, 1); }
    else if (e.target && e.target.id === 'dbSqlLimit') { dbUI.sqlLimit = Number(e.target.value) || 200; }
  });
  content.addEventListener('input', (e) => { if (e.target && e.target.id === 'dbSqlInput') dbUI.sql = e.target.value; });
  content.addEventListener('keydown', (e) => {
    if (e.target && e.target.id === 'dbSqlInput' && (e.ctrlKey || e.metaKey) && e.key === 'Enter') {
      e.preventDefault();
      runDbSql(root);
    } else if (e.key === 'F2' && e.target.matches('[data-cell]')) {
      e.preventDefault();
      editDbCell(e.target);
    }
  });

  state.refresh = null;
  await loadDbTables(root, false);
}

function dbHandleEditAction(btn, root) {
  const action = btn.getAttribute('data-db-edit');
  const index = btn.hasAttribute('data-index') ? Number(btn.getAttribute('data-index')) : -1;
  if (action === 'create') return openDbCreateTable();
  if (action === 'insert') return openDbRowForm('insert');
  if (action === 'update') return openDbRowForm('update', index);
  if (action === 'duplicate') return openDbRowForm('duplicate', index);
  if (action === 'delete') return deleteDbRow(index, root);
  if (action === 'add_column') return openDbAddColumn();
  if (action === 'edit_column') return openDbEditColumn(btn.getAttribute('data-column'));
  if (action === 'drop_column') return dropDbColumn(btn.getAttribute('data-column'), root);
  if (action === 'rename_table') return openDbRenameTable();
  if (action === 'drop_table') return dropDbTable(root);
}

/* -------------------------------------------------------------------------- */
/* Loading tables and rows                                                    */
/* -------------------------------------------------------------------------- */

async function loadDbTables(root, silent) {
  dbUI.tablesLoading = true;
  if (dbUI.tables) renderDbContent(root);
  const res = await request('GET', `/debug/db/tables?db=${encodeURIComponent(dbUI.db)}`);
  dbUI.tablesLoading = false;
  if (!dbActiveRoot()) return;
  if (!res.ok) {
    if (res.error && res.error.code === 'DEBUG_DB_API_DISABLED') {
      dbUI.disabled = true;
      dbUI.tablesError = null;
      dbUI.tables = [];
      renderDbContent(root);
      return;
    }
    dbUI.disabled = false;
    dbUI.tablesError = res;
    if (!dbUI.tables) dbUI.tables = [];
    renderDbContent(root);
    return;
  }
  dbUI.disabled = false;
  dbUI.tablesError = null;
  const data = res.data || {};
  dbUI.editable = dbUI.db === 'business' && data.editable === true;
  dbUI.tables = data.tables || [];
  dbUI.tablesPath = data.path || '';
  dbUI.tablesExists = data.exists !== false;
  const names = dbUI.tables.map(t => t.name);
  if (dbUI.selectedTable && !names.includes(dbUI.selectedTable)) {
    dbUI.selectedTable = null; dbUI.tableData = null; dbUI.tableError = null; dbUI.selectedRowId = null;
  }
  if (!dbUI.selectedTable && names.length) {
    dbUI.selectedTable = dbUI.db === 'engine' && names.includes('runs') ? 'runs' : names[0];
  }
  renderDbContent(root);
  if (dbUI.selectedTable && !dbUI.tableLoading) loadDbTable(root, dbUI.tablePage || 1);
}

async function loadDbTable(root, page) {
  if (!dbUI.selectedTable) return;
  dbUI.tablePage = Math.max(1, page || 1);
  dbUI.tableLoading = true;
  dbUI.tableError = null;
  if (dbUI.tableData) renderDbContent(root);
  const res = await request('GET', `/debug/db/tables/${encodeURIComponent(dbUI.selectedTable)}?db=${encodeURIComponent(dbUI.db)}&page=${dbUI.tablePage}&page_size=${dbUI.tablePageSize}`);
  dbUI.tableLoading = false;
  if (!dbActiveRoot()) return;
  if (res.ok) {
    dbUI.tableData = res.data;
    const max = Math.max(1, Math.ceil((res.data.total || 0) / dbUI.tablePageSize));
    if (dbUI.tablePage > max) return loadDbTable(root, max);
    dbUI.tableError = null;
  } else {
    dbUI.tableData = null;
    dbUI.tableError = res;
  }
  renderDbContent(root);
}

function selectDbTable(root, name) {
  if (dbUI.selectedTable === name && dbUI.tableData) return;
  dbUI.selectedTable = name;
  dbUI.tableData = null;
  dbUI.tableError = null;
  dbUI.tablePage = 1;
  dbUI.subTab = 'data';
  dbUI.selectedRowId = null;
  renderDbContent(root);
  loadDbTable(root, 1);
}

/* -------------------------------------------------------------------------- */
/* Rendering                                                                  */
/* -------------------------------------------------------------------------- */

function renderDbContent(root) {
  const content = root.querySelector('#dbContent');
  if (!content) return;
  if (dbUI.disabled) {
    content.innerHTML = dbDisabledHtml();
    return;
  }
  const tabsHtml = `<div class="db-tabs-bar">
    <div class="seg" role="tablist" aria-label="Database sections">
      <button class="${dbUI.tab === 'browse' ? 'on' : ''}" data-db-tab="browse" type="button">Tables${dbUI.tables ? ` <span class="n">${dbUI.tables.length}</span>` : ''}</button>
      <button class="${dbUI.tab === 'sql' ? 'on' : ''}" data-db-tab="sql" type="button">SQL query</button>
    </div>
    <span class="db-path" title="${esc(dbUI.tablesPath || '')}">${esc(dbUI.db)}.db${dbUI.tablesPath ? ' · ' + esc(dbUI.tablesPath) : ''}</span>
  </div>`;
  content.innerHTML = tabsHtml + (dbUI.tab === 'browse' ? dbBrowseHtml(root) : dbSqlHtml());
}

function dbBrowseHtml(root) {
  if (dbUI.tablesError) {
    if (dbUI.tablesError.error && dbUI.tablesError.error.code === 'DEBUG_DB_API_DISABLED') {
      return dbDisabledHtml();
    }
    return `<div class="panel"><div class="db-pad">${errorBox(dbUI.tablesError, `Failed to load tables (HTTP ${dbUI.tablesError.status})`)}
      <div style="margin-top:10px"><button class="btn primary" data-db-retry type="button">Retry</button></div></div></div>`;
  }
  if (!dbUI.tables) return '<div class="panel"><div class="empty">Loading database tables…</div></div>';

  const editable = dbUI.db === 'business' && dbUI.editable;
  const listHtml = dbUI.tables.length ? dbUI.tables.map(t => `
    <button class="db-item ${t.name === dbUI.selectedTable ? 'on' : ''}" data-db-table="${esc(t.name)}" type="button" title="${esc(t.name)} · ${esc(t.type || 'table')}">
      <span class="mono">${esc(t.name)}</span><span class="rc">${t.rows === null || t.rows === undefined ? '?' : esc(String(t.rows))}</span>
    </button>`).join('') : `<div class="db-side-empty">No tables${editable ? '<br>Create one to get started.' : ' in this database.'}</div>`;

  const side = `<div class="db-side">
    <div class="db-side-head">
      <span class="db-side-title">Tables</span>
      ${editable ? `<button class="btn sm" data-db-edit="create" type="button">${icon('plus', 12)} New</button>` : ''}
    </div>
    <div class="db-side-list">${listHtml}</div>
  </div>`;

  const readOnlyNote = dbUI.db === 'business' && !dbUI.editable
    ? `<div class="db-note warn">${icon('lock', 13)} <span><b>business.db is read-only.</b> Start DuraCron with <span class="mono">ENGINE_DEBUG_DB_WRITE=true</span> (alongside <span class="mono">ENGINE_DEBUG_DB_API=true</span>) to create tables, edit schema and change rows here.</span></div>`
    : '';

  return `${readOnlyNote}<div class="db-layout">${side}<div>${dbTablePanelHtml()}</div></div>`;
}

function dbTablePanelHtml() {
  if (!dbUI.selectedTable) {
    const editable = dbUI.db === 'business' && dbUI.editable;
    const emptyHint = dbUI.tablesExists === false ? 'The database file does not exist.' : 'Select a table from the list to browse it.';
    return `<div class="panel"><div class="empty">
      <b>${dbUI.tables && !dbUI.tables.length ? 'No tables yet' : 'Select a table'}</b>
      <div>${emptyHint}</div>
      ${editable && dbUI.tables && !dbUI.tables.length ? `<button class="btn primary" data-db-edit="create" type="button" style="margin-top:12px">${icon('plus', 12)} New table</button>` : ''}
    </div></div>`;
  }
  if (dbUI.tableError) {
    return `<div class="panel"><div class="db-pad">${errorBox(dbUI.tableError, `Loading table "${dbUI.selectedTable}" failed`)}
      <div style="margin-top:10px"><button class="btn primary" data-db-reload-table type="button">Retry</button></div></div></div>`;
  }
  const d = dbUI.tableData;
  if (!d) return `<div class="panel"><div class="empty">Loading table ${esc(dbUI.selectedTable)}…</div></div>`;

  const editable = dbTableEditable(d);
  const columns = d.columns || [];
  const colNames = d.column_names || columns.map(c => c.name);
  const typeByName = {};
  columns.forEach(c => { typeByName[c.name] = c.type || ''; });
  const total = Number(d.total || 0);

  const head = `<div class="db-panel-head">
    <div class="db-head-main">
      <div class="db-head-title">
        <span class="mono db-table-name">${esc(d.table)}</span>
        <span class="chip">${esc(d.type || 'table')}</span>
        ${dbUI.db === 'business' ? (editable ? '<span class="chip db-chip-write">Writable</span>' : '<span class="chip line">Read-only</span>') : ''}
        ${dbUI.tableLoading ? '<span class="muted small">refreshing…</span>' : ''}
      </div>
      <div class="db-head-meta muted small">${total} rows · ${columns.length} columns${dbUI.db === 'business' && editable ? '' : ' · click a row to inspect values'}</div>
    </div>
    <div class="db-head-tools">
      <div class="seg" role="tablist" aria-label="Table sections">
        <button class="${dbUI.subTab === 'data' ? 'on' : ''}" data-db-subtab="data" type="button">Data</button>
        <button class="${dbUI.subTab === 'schema' ? 'on' : ''}" data-db-subtab="schema" type="button">Schema</button>
      </div>
      <button class="btn ghost sm" data-db-reload-table type="button" title="Refresh table" aria-label="Refresh table">${icon('refresh', 13)}</button>
    </div>
  </div>`;

  let actionbar = '';
  if (editable) {
    actionbar = `<div class="db-actionbar">
      ${dbUI.subTab === 'data'
        ? `<button class="btn primary sm" data-db-edit="insert" type="button">${icon('plus', 12)} Add row</button>`
        : `<button class="btn primary sm" data-db-edit="add_column" type="button">${icon('plus', 12)} Add column</button>`}
      <button class="btn sm" data-db-edit="rename_table" type="button">Rename table</button>
      <button class="btn danger sm" data-db-edit="drop_table" type="button">Drop table</button>
      <span class="spacer"></span>
      ${dbUI.subTab === 'data' ? '<span class="db-inline-hint">Double-click a cell to edit · click # to view a row</span>' : ''}
    </div>`;
  }

  const inner = dbUI.subTab === 'schema'
    ? dbSchemaHtml(d, editable)
    : dbDataHtml(d, editable);

  return `<div class="panel db-table-panel">${head}${actionbar}${inner}</div>`;
}

function dbDataHtml(d, editable) {
  const columns = d.columns || [];
  const colNames = d.column_names || columns.map(c => c.name);
  const typeByName = {};
  columns.forEach(c => { typeByName[c.name] = c.type || ''; });
  const rows = d.rows || [];
  const total = Number(d.total || 0);
  const pages = Math.max(1, Math.ceil(total / dbUI.tablePageSize));
  const offset = (dbUI.tablePage - 1) * dbUI.tablePageSize;

  const tableHtml = rows.length
    ? `<div class="tbl-wrap db-data-wrap"><table class="tbl db-data-table">
      <thead><tr>
        <th class="db-rowidx">#</th>
        ${colNames.map(name => `<th title="${esc(name)}">${esc(name)} <span class="db-coltype">${esc(typeByName[name] || '')}</span></th>`).join('')}
        ${editable ? '<th class="db-actions-col">Actions</th>' : ''}
      </tr></thead>
      <tbody>${rows.map((row, idx) => {
        const selected = editable && d.edits && d.edits[idx] && d.edits[idx].row_id === dbUI.selectedRowId;
        return `<tr class="clickable${selected ? ' db-row-sel' : ''}" data-db-row data-source="table" data-row-index="${idx}">
          <td class="muted mono db-rowidx" title="${editable ? 'View row details' : 'View row'}">${offset + idx + 1}</td>
          ${row.map((v, i) => {
            const writable = editable && dbCellWritable(d, idx, i);
            return `<td${writable ? ` class="db-cell-edit-td" tabindex="0" data-cell="${i}" title="Double-click or press F2 to edit"` : ''}>${dbCellHtml(v)}</td>`;
          }).join('')}
          ${editable ? `<td class="db-actions-col"><div class="db-row-actions">
            <button class="btn ghost sm" data-db-edit="update" data-index="${idx}" type="button">Edit</button>
            <button class="btn ghost sm" data-db-edit="duplicate" data-index="${idx}" type="button">Copy</button>
            <button class="btn ghost sm db-danger" data-db-edit="delete" data-index="${idx}" type="button">Delete</button>
          </div></td>` : ''}
        </tr>`;
      }).join('')}</tbody></table></div>`
    : `<div class="empty"><b>No rows in this table</b>${editable ? '<div style="margin-top:10px"><button class="btn primary sm" data-db-edit="insert" type="button">' + icon('plus', 12) + ' Add first row</button></div>' : ''}</div>`;

  return `${tableHtml}
    <div class="pager db-pager">
      <span>Total ${total} rows · page ${dbUI.tablePage} / ${pages}</span>
      <button class="btn ghost sm" data-db-page="${dbUI.tablePage - 1}" ${dbUI.tablePage <= 1 ? 'disabled' : ''} type="button">Previous</button>
      <button class="btn ghost sm" data-db-page="${dbUI.tablePage + 1}" ${dbUI.tablePage >= pages ? 'disabled' : ''} type="button">Next</button>
      <label class="muted small db-inline-label">Per page
        <select class="select sm" id="dbPageSize" style="width:auto">${[25, 50, 100, 200].map(n => `<option value="${n}" ${dbUI.tablePageSize === n ? 'selected' : ''}>${n}</option>`).join('')}</select>
      </label>
      <span class="spacer"></span>
      <button class="btn ghost sm" data-db-copy-json="table" type="button">Copy page JSON</button>
      <button class="btn ghost sm" data-db-download-csv="table" type="button">Download CSV</button>
    </div>`;
}

function dbSchemaHtml(d, editable) {
  const columns = d.columns || [];
  const colRows = columns.map(c => `<tr>
    <td class="mono muted">${esc(String(c.cid))}</td>
    <td class="mono db-col-name">${esc(String(c.name))}</td>
    <td class="mono">${esc(c.type || '-')}</td>
    <td>${c.notnull ? 'YES' : 'no'}</td>
    <td>${c.default === null || c.default === undefined ? '<span class="null-val">NULL</span>' : `<span class="mono">${esc(String(c.default))}</span>`}</td>
    <td>${c.pk ? '<span class="chip db-chip-pk">PK</span>' : '<span class="muted">-</span>'}</td>
    ${editable ? `<td class="nowrap"><div class="db-row-actions">
      <button class="btn ghost sm" data-db-edit="edit_column" data-column="${esc(c.name)}" type="button">Edit</button>
      ${c.pk ? '' : `<button class="btn ghost sm db-danger" data-db-edit="drop_column" data-column="${esc(c.name)}" type="button">Drop</button>`}
    </div></td>` : ''}
  </tr>`).join('');

  const idxRows = (d.indexes || []).map(ix => `<tr>
    <td class="mono">${esc(ix.name)}</td>
    <td>${ix.unique ? 'UNIQUE' : 'no'}</td>
    <td>${esc(ix.origin || '-')}</td>
    <td>${ix.partial ? 'YES' : 'no'}</td>
  </tr>`).join('');

  return `<div class="db-schema-section">
      <div class="db-schema-title">Columns <span class="muted">(${columns.length})</span></div>
      <div class="tbl-wrap"><table class="tbl">
        <thead><tr><th>#</th><th>Column</th><th>Type</th><th>NOT NULL</th><th>Default</th><th>PK</th>${editable ? '<th>Actions</th>' : ''}</tr></thead>
        <tbody>${colRows}</tbody>
      </table></div>
      ${editable ? '<div class="db-hint">Changing a column name, type, NOT NULL or default runs in one transaction and keeps rows, rowids and indexes. Tables using foreign keys, UNIQUE, CHECK, WITHOUT ROWID / STRICT or generated columns are rejected with the reason.</div>' : ''}
    </div>
    <div class="db-schema-section">
      <div class="db-schema-title">Indexes <span class="muted">(${(d.indexes || []).length})</span></div>
      ${idxRows ? `<div class="tbl-wrap"><table class="tbl"><thead><tr><th>Index</th><th>Unique</th><th>Origin</th><th>Partial</th></tr></thead><tbody>${idxRows}</tbody></table></div>` : '<div class="muted small">No indexes</div>'}
    </div>
    <div class="db-schema-section">
      <div class="db-schema-title">Create table SQL</div>
      ${d.sql ? `<pre class="doc-code">${esc(d.sql)}</pre>` : '<div class="muted small">(views and system objects have no CREATE TABLE SQL)</div>'}
    </div>`;
}

function dbSqlHtml() {
  const editableBusiness = dbUI.db === 'business' && dbUI.editable;
  const note = editableBusiness
    ? '<div class="db-note">SQL here is always read-only. To insert, edit or delete rows in <span class="mono">business.db</span>, use the Tables tab editor.</div>'
    : '';
  return `<div class="panel"><div class="db-pad">
    <div class="section-head" style="margin-bottom:10px"><div class="sub-title">SQL query · ${esc(dbUI.db)}</div><span class="muted small">read-only · single SELECT / WITH / EXPLAIN · max 500 rows</span></div>
    ${note}
    <textarea id="dbSqlInput" class="code-editor" style="min-height:140px;border:1px solid var(--line-2);border-radius:var(--radius-sm);padding:12px;resize:vertical" spellcheck="false" placeholder="SELECT * FROM runs ORDER BY created_at DESC LIMIT 20">${esc(dbUI.sql)}</textarea>
    <div class="toolbar" style="margin-top:10px">
      <button class="btn primary" data-db-sql-run type="button" ${dbUI.sqlRunning ? 'disabled' : ''}>${dbUI.sqlRunning ? 'Executing…' : icon('play', 12) + ' Run query'}</button>
      <label class="muted small db-inline-label">Max rows
        <select class="select sm" id="dbSqlLimit" style="width:auto">${[100, 200, 500].map(n => `<option value="${n}" ${dbUI.sqlLimit === n ? 'selected' : ''}>${n}</option>`).join('')}</select>
      </label>
      <span class="muted small">Ctrl / Cmd + Enter to execute</span>
      <span class="spacer"></span>
      <button class="btn ghost sm" data-db-sql-template type="button">SELECT template</button>
      <button class="btn ghost sm" data-db-sql-explain type="button">EXPLAIN QUERY PLAN</button>
    </div>
    <div id="dbSqlResult" style="margin-top:12px">${dbSqlResultHtml()}</div>
  </div></div>`;
}

function dbSqlResultHtml() {
  if (dbUI.sqlRunning) return '<div class="empty">Running query…</div>';
  if (dbUI.sqlError) return errorBox(dbUI.sqlError, `Query failed (HTTP ${dbUI.sqlError.status})`);
  const r = dbUI.sqlResult;
  if (!r) return '';
  const columns = r.columns || [];
  const rows = r.rows || [];
  const tableHtml = columns.length
    ? `<div class="tbl-wrap" style="margin-top:10px"><table class="tbl">
        <thead><tr><th class="db-rowidx">#</th>${columns.map(c => `<th>${esc(c)}</th>`).join('')}</tr></thead>
        <tbody>${rows.length ? rows.map((row, idx) => `<tr class="clickable" data-db-row data-source="sql" data-row-index="${idx}">
          <td class="muted mono db-rowidx">${idx + 1}</td>${row.map(v => `<td>${dbCellHtml(v)}</td>`).join('')}
        </tr>`).join('') : `<tr><td colspan="${columns.length + 1}" style="text-align:center;color:var(--ink-3);padding:18px">Query returned 0 rows</td></tr>`}</tbody></table></div>`
    : '<div class="muted small" style="margin-top:8px">(statement returned no result columns)</div>';
  return `<div class="inline-group" style="gap:6px">
      <span class="chip mono">${r.row_count} rows</span>
      <span class="chip mono">${esc(String(r.duration_ms))} ms</span>
      <span class="chip mono">limit ${r.limit}</span>
      ${r.truncated ? '<span class="st wait"><i></i>truncated</span>' : ''}
      <span class="spacer"></span>
      <button class="btn ghost sm" data-db-copy-json="sql" type="button">Copy JSON</button>
      <button class="btn ghost sm" data-db-download-csv="sql" type="button">Download CSV</button>
    </div>${tableHtml}`;
}

/* -------------------------------------------------------------------------- */
/* SQL runner                                                                 */
/* -------------------------------------------------------------------------- */

async function runDbSql(root) {
  if (dbUI.sqlRunning) return;
  const sqlEl = root.querySelector('#dbSqlInput');
  if (sqlEl) dbUI.sql = sqlEl.value;
  const sql = (dbUI.sql || '').trim();
  if (!sql) { toast('Enter the SQL first', 'bad'); return; }
  dbUI.sqlRunning = true;
  dbUI.sqlError = null;
  const box = root.querySelector('#dbSqlResult');
  if (box) box.innerHTML = dbSqlResultHtml();
  const res = await request('POST', '/debug/db/query', { body: { db: dbUI.db, sql, limit: dbUI.sqlLimit } });
  dbUI.sqlRunning = false;
  if (!dbActiveRoot()) return;
  if (res.ok) {
    dbUI.sqlResult = res.data;
    dbUI.sqlError = null;
    toast(`Query complete: ${res.data.row_count} rows · ${res.data.duration_ms} ms`, 'ok');
  } else {
    dbUI.sqlResult = null;
    dbUI.sqlError = res;
  }
  const resultBox = root.querySelector('#dbSqlResult');
  if (resultBox) resultBox.innerHTML = dbSqlResultHtml();
  else renderDbContent(root);
}

/* -------------------------------------------------------------------------- */
/* Row details modal                                                          */
/* -------------------------------------------------------------------------- */

async function openDbRowModal(source, index) {
  let columns, rows, title;
  if (source === 'sql') {
    if (!dbUI.sqlResult) return;
    columns = dbUI.sqlResult.columns || [];
    rows = dbUI.sqlResult.rows || [];
    title = `SQL result · row ${index + 1}`;
  } else {
    if (!dbUI.tableData) return;
    columns = dbUI.tableData.column_names || [];
    rows = dbUI.tableData.rows || [];
    title = `${dbUI.tableData.table} · row ${(dbUI.tablePage - 1) * dbUI.tablePageSize + index + 1}`;
  }
  const row = rows[index];
  if (!row) return;
  const obj = {};
  columns.forEach((c, i) => { obj[c] = row[i]; });
  const editableRow = source === 'table' && dbTableEditable(dbUI.tableData);
  openModal({
    title: 'Row details',
    wide: true,
    body: `
      <div class="inline-group" style="justify-content:space-between;margin-bottom:10px">
        <span class="muted small">${esc(title)}</span>
        <button class="btn ghost sm" id="copyDbRow" type="button">${icon('copy', 12)} Copy row JSON</button>
      </div>
      <div class="tbl-wrap" style="max-height:50vh;overflow:auto"><table class="tbl">
        <thead><tr><th style="width:180px">Column</th><th>Value</th></tr></thead>
        <tbody>${columns.map((c, i) => `<tr><td class="mono">${esc(c)}</td><td>${row[i] === null || row[i] === undefined ? '<span class="null-val">NULL</span>' : (typeof row[i] === 'object' ? jsonBlock(row[i]) : esc(String(row[i])))}</td></tr>`).join('')}</tbody>
      </table></div>
      ${obj.execution_state_json ? '<div class="db-schema-title" style="margin-top:12px">Decoded checkpoint</div><div id="dbCheckpoint"><div class="muted small">Decoding…</div></div>' : ''}`,
    footer: editableRow ? `<button class="btn danger sm" data-row-action="delete" type="button">Delete row</button>
      <button class="btn sm" data-row-action="duplicate" type="button">Duplicate</button>
      <span class="spacer"></span>
      <button class="btn primary sm" data-row-action="edit" type="button">Edit row</button>` : '',
    onMount(rootEl, close) {
      rootEl.querySelector('#copyDbRow').addEventListener('click', () => copyText(JSON.stringify(obj, null, 2), 'Row JSON copied'));
      const preview = rootEl.querySelector('#dbCheckpoint');
      if (preview) {
        decodeCheckpoint(obj.execution_state_json).then(value => {
          preview.innerHTML = jsonBlock(value);
        }).catch(() => {
          preview.textContent = 'Cannot decode the checkpoint (needs DecompressionStream support).';
        });
      }
      if (editableRow) {
        const edit = rootEl.querySelector('[data-row-action="edit"]');
        const dup = rootEl.querySelector('[data-row-action="duplicate"]');
        const del = rootEl.querySelector('[data-row-action="delete"]');
        if (edit) edit.onclick = () => { close(); openDbRowForm('update', index); };
        if (dup) dup.onclick = () => { close(); openDbRowForm('duplicate', index); };
        if (del) del.onclick = () => { close(); deleteDbRow(index, dbActiveRoot()); };
      }
    }
  });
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

/* -------------------------------------------------------------------------- */
/* Mutation helpers                                                           */
/* -------------------------------------------------------------------------- */

function dbFormError(el, message) {
  el.innerHTML = `<div class="err-box"><b>Invalid input</b>${esc(message)}</div>`;
}

function dbConflictReload(alertEl, res, root, close) {
  alertEl.innerHTML = errorBox(res, res.status === 409 ? 'Table changed' : 'Operation failed');
  if (res.status !== 409) return;
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'btn sm';
  btn.textContent = 'Reload table';
  btn.onclick = () => {
    if (close) close();
    const view = root || dbActiveRoot();
    if (view) loadDbTables(view, false);
  };
  alertEl.appendChild(btn);
}

function dbErrorModal(title, res, root) {
  openModal({
    title,
    body: `<div class="db-form-err">${errorBox(res, title)}</div>
      <div class="db-form-actions"><button class="btn" data-cancel type="button">Close</button><button class="btn primary" data-reload type="button">Reload table</button></div>`,
    onMount(modalRoot, close) {
      modalRoot.querySelector('[data-cancel]').onclick = close;
      modalRoot.querySelector('[data-reload]').onclick = () => {
        close();
        const view = root || dbActiveRoot();
        if (view) loadDbTables(view, false);
      };
    }
  });
}

function dbCellWritable(d, r, i) {
  const col = (d.columns || []).find(c => c.name === (d.column_names || [])[i]);
  if (!col || col.pk || String(col.type || '').toUpperCase() === 'BLOB') return false;
  const edits = d.edits || [];
  if (!edits[r]) return false;
  return !(edits[r].binary || []).includes(i);
}

/* -------------------------------------------------------------------------- */
/* Column builder (create table / add column)                                 */
/* -------------------------------------------------------------------------- */

function dbColumnBuilderRowHtml(withRemove) {
  return `<div class="db-col-row" data-column>
    <input class="input" data-col-name placeholder="Column name" aria-label="Column name" maxlength="128" autocomplete="off">
    <select class="select" data-col-type aria-label="Column type">${DB_COLUMN_TYPES.map(t => `<option value="${t}">${t}</option>`).join('')}</select>
    <label class="db-check"><input type="checkbox" data-col-notnull> NOT NULL</label>
    <input class="input" data-col-default placeholder="Default (optional)" aria-label="Default value" autocomplete="off">
    ${withRemove ? '<button type="button" class="icon-btn db-col-remove" data-remove aria-label="Remove column" title="Remove column">' + icon('close', 13) + '</button>' : '<span></span>'}
  </div>`;
}

function dbColumnBuilderHtml() {
  return `<div class="db-col-wrap">
    <div class="db-col-head"><span>Name</span><span>Type</span><span>Constraints</span><span>Default</span><span></span></div>
    <div data-columns>${dbColumnBuilderRowHtml(true)}${dbColumnBuilderRowHtml(true)}</div>
  </div>`;
}

function readDbColumn(el) {
  const name = el.querySelector('[data-col-name]').value.trim();
  const field = {
    name,
    type: el.querySelector('[data-col-type]').value,
    notnull: el.querySelector('[data-col-notnull]').checked
  };
  const def = dbParseDefault(el.querySelector('[data-col-default]').value);
  if (def !== undefined) field.default = def;
  return field;
}

/* -------------------------------------------------------------------------- */
/* Business table actions                                                     */
/* -------------------------------------------------------------------------- */

function openDbCreateTable() {
  if (dbUI.db !== 'business' || !dbUI.editable) return;
  openModal({
    title: 'Create table',
    wide: true,
    body: `<form id="dbCreateTableForm" novalidate>
      <div class="db-modal-sub">business.db</div>
      <div class="field">
        <label for="dbNewTableName">Table name</label>
        <input class="input" id="dbNewTableName" data-table-name maxlength="128" placeholder="e.g. orders" autocomplete="off">
        <div class="field-hint">An <span class="mono">id INTEGER PRIMARY KEY</span> column is added automatically.</div>
      </div>
      <div class="field">
        <label>Columns</label>
        ${dbColumnBuilderHtml()}
        <div><button class="btn sm" type="button" data-more>${icon('plus', 12)} Add column</button></div>
        <div class="field-hint">Default values accept plain text or numbers; leave empty for none. All columns are optional — the table is created even without extra columns.</div>
      </div>
      <div class="db-form-err" role="alert"></div>
      <div class="db-form-actions">
        <button class="btn" type="button" data-cancel>Cancel</button>
        <button class="btn primary" type="submit">Create table</button>
      </div>
    </form>`,
    onMount(modalRoot, close) {
      const form = modalRoot.querySelector('#dbCreateTableForm');
      const err = form.querySelector('.db-form-err');
      const submit = form.querySelector('[type="submit"]');
      const columnsBox = form.querySelector('[data-columns]');
      form.querySelector('[data-cancel]').onclick = close;
      form.querySelector('[data-more]').onclick = () => columnsBox.insertAdjacentHTML('beforeend', dbColumnBuilderRowHtml(true));
      form.addEventListener('click', (e) => {
        const rm = e.target.closest('[data-remove]');
        if (!rm) return;
        const row = rm.closest('[data-column]');
        if (columnsBox.querySelectorAll('[data-column]').length > 1) row.remove();
        else {
          row.querySelector('[data-col-name]').value = '';
          row.querySelector('[data-col-type]').value = 'TEXT';
          row.querySelector('[data-col-notnull]').checked = false;
          row.querySelector('[data-col-default]').value = '';
        }
      });
      form.onsubmit = async (e) => {
        e.preventDefault();
        if (submit.disabled) return;
        const name = form.querySelector('[data-table-name]').value.trim();
        if (!name) { dbFormError(err, 'Table name is required.'); return; }
        const columns = Array.from(columnsBox.querySelectorAll('[data-column]')).map(readDbColumn).filter(c => c.name);
        const seen = new Set();
        for (const col of columns) {
          const key = col.name.toLowerCase();
          if (key === 'id') { dbFormError(err, 'Column name "id" is reserved for the automatic primary key.'); return; }
          if (seen.has(key)) { dbFormError(err, `Duplicate column name: ${col.name}`); return; }
          seen.add(key);
        }
        submit.disabled = true;
        err.innerHTML = '';
        const res = await request('POST', '/debug/db/business/tables', { body: { name, columns } });
        submit.disabled = false;
        if (!res.ok) { dbConflictReload(err, res, dbActiveRoot(), close); return; }
        close();
        toast('Table created', 'ok');
        dbUI.selectedTable = res.data.table;
        dbUI.tableData = null; dbUI.tableError = null; dbUI.tablePage = 1;
        dbUI.subTab = 'data'; dbUI.selectedRowId = null;
        const view = dbActiveRoot();
        if (view) loadDbTables(view, false);
      };
    }
  });
}

function openDbRenameTable() {
  const d = dbUI.tableData;
  if (!dbTableEditable(d)) return;
  openModal({
    title: 'Rename table',
    body: `<form id="dbRenameTableForm" novalidate>
      <div class="db-modal-sub">business.db / ${esc(d.table)}</div>
      <div class="field">
        <label for="dbRenameTableName">New table name</label>
        <input class="input" id="dbRenameTableName" data-table-name maxlength="128" value="${esc(d.table)}" autocomplete="off">
        <div class="field-hint">SQLite updates indexes, triggers and references to the renamed table.</div>
      </div>
      <div class="db-form-err" role="alert"></div>
      <div class="db-form-actions">
        <button class="btn" type="button" data-cancel>Cancel</button>
        <button class="btn primary" type="submit">Rename table</button>
      </div>
    </form>`,
    onMount(modalRoot, close) {
      const form = modalRoot.querySelector('#dbRenameTableForm');
      const err = form.querySelector('.db-form-err');
      const submit = form.querySelector('[type="submit"]');
      form.querySelector('[data-cancel]').onclick = close;
      form.onsubmit = async (e) => {
        e.preventDefault();
        if (submit.disabled) return;
        const name = form.querySelector('[data-table-name]').value.trim();
        if (!name) { dbFormError(err, 'Table name is required.'); return; }
        if (name === d.table) { dbFormError(err, 'New table name must differ from the current name.'); return; }
        submit.disabled = true;
        err.innerHTML = '';
        const res = await request('PATCH', `/debug/db/business/tables/${encodeURIComponent(d.table)}`, {
          body: { name, schema_revision: d.schema_revision || '' }
        });
        submit.disabled = false;
        if (!res.ok) { dbConflictReload(err, res, dbActiveRoot(), close); return; }
        close();
        toast('Table renamed', 'ok');
        dbUI.selectedTable = res.data.table;
        dbUI.tableData = null; dbUI.tableError = null; dbUI.tablePage = 1;
        dbUI.subTab = 'data'; dbUI.selectedRowId = null;
        const view = dbActiveRoot();
        if (view) loadDbTables(view, false);
      };
    }
  });
}

async function dropDbTable(root) {
  const d = dbUI.tableData;
  if (!dbTableEditable(d)) return;
  const ok = await confirmDialog({
    title: 'Drop table',
    message: `Drop table "${d.table}"? This permanently deletes its rows, indexes and triggers.`,
    confirmText: 'Drop table',
    danger: true
  });
  if (!ok) return;
  const res = await request('DELETE', `/debug/db/business/tables/${encodeURIComponent(d.table)}?schema_revision=${encodeURIComponent(d.schema_revision || '')}`);
  if (!res.ok) { dbErrorModal('Drop table failed', res, root); return; }
  toast('Table dropped', 'ok');
  dbUI.selectedTable = null; dbUI.tableData = null; dbUI.tableError = null;
  dbUI.subTab = 'data'; dbUI.selectedRowId = null;
  const view = root || dbActiveRoot();
  if (view) loadDbTables(view, false);
}

/* -------------------------------------------------------------------------- */
/* Business column actions                                                    */
/* -------------------------------------------------------------------------- */

function openDbAddColumn() {
  const d = dbUI.tableData;
  if (!dbTableEditable(d)) return;
  openModal({
    title: 'Add column',
    wide: true,
    body: `<form id="dbAddColumnForm" novalidate>
      <div class="db-modal-sub">business.db / ${esc(d.table)}</div>
      <div class="db-col-wrap">
        <div class="db-col-head"><span>Name</span><span>Type</span><span>Constraints</span><span>Default</span><span></span></div>
        <div>${dbColumnBuilderRowHtml(false)}</div>
      </div>
      <p class="field-hint">Existing rows receive NULL unless a default value is set.</p>
      <div class="db-form-err" role="alert"></div>
      <div class="db-form-actions">
        <button class="btn" type="button" data-cancel>Cancel</button>
        <button class="btn primary" type="submit">Add column</button>
      </div>
    </form>`,
    onMount(modalRoot, close) {
      const form = modalRoot.querySelector('#dbAddColumnForm');
      const err = form.querySelector('.db-form-err');
      const submit = form.querySelector('[type="submit"]');
      form.querySelector('[data-cancel]').onclick = close;
      form.onsubmit = async (e) => {
        e.preventDefault();
        if (submit.disabled) return;
        const column = readDbColumn(form.querySelector('[data-column]'));
        if (!column.name) { dbFormError(err, 'Column name is required.'); return; }
        if (column.name.toLowerCase() === 'id') { dbFormError(err, 'Column name "id" already exists as the primary key.'); return; }
        submit.disabled = true;
        err.innerHTML = '';
        const res = await request('POST', `/debug/db/business/tables/${encodeURIComponent(d.table)}/columns`, {
          body: { column, schema_revision: d.schema_revision || '' }
        });
        submit.disabled = false;
        if (!res.ok) { dbConflictReload(err, res, dbActiveRoot(), close); return; }
        close();
        toast('Column added', 'ok');
        dbUI.subTab = 'schema';
        const view = dbActiveRoot();
        if (view) loadDbTables(view, false);
      };
    }
  });
}

function openDbEditColumn(columnName) {
  const d = dbUI.tableData;
  if (!dbTableEditable(d)) return;
  const col = (d.columns || []).find(c => c.name === columnName);
  if (!col) return;
  const currentType = String(col.type || '');
  const typeList = DB_COLUMN_TYPES.slice();
  if (currentType && !typeList.some(t => t.toUpperCase() === currentType.toUpperCase())) typeList.unshift(currentType);
  const typeOptions = typeList.map(t => `<option value="${esc(t)}" ${t.toUpperCase() === currentType.toUpperCase() ? 'selected' : ''}>${esc(t)}</option>`).join('');
  const defaultLabel = col.default === null || col.default === undefined ? 'none' : String(col.default);
  openModal({
    title: 'Edit column',
    body: `<form id="dbEditColumnForm" novalidate>
      <div class="db-modal-sub">business.db / ${esc(d.table)}.${esc(col.name)}</div>
      <div class="field">
        <label for="dbEditColName">Column name</label>
        <input class="input" id="dbEditColName" data-name maxlength="128" value="${esc(col.name)}" autocomplete="off">
      </div>
      <div class="db-field-grid">
        <div class="field">
          <label for="dbEditColType">Type</label>
          <select class="select" id="dbEditColType" data-type>${typeOptions}</select>
        </div>
        <div class="field">
          <label>Constraints</label>
          <label class="db-check db-check-field"><input type="checkbox" data-notnull ${col.notnull ? 'checked' : ''}> NOT NULL</label>
        </div>
      </div>
      <div class="field">
        <label for="dbEditColDefault">Default</label>
        <div class="db-default-edit">
          <select class="select" data-default-mode aria-label="Default mode">
            <option value="keep">Keep current</option>
            <option value="none">None</option>
            <option value="value">Set to</option>
          </select>
          <input class="input" id="dbEditColDefault" data-default-value placeholder="New default value" value="" disabled autocomplete="off">
        </div>
        <div class="field-hint">Current: <span class="mono">${esc(defaultLabel)}</span>. Enter plain text or a number for a new default.</div>
      </div>
      <div class="db-hint">Changing type, NOT NULL or default rebuilds the table in one transaction and keeps rows, rowids and indexes.</div>
      <div class="db-form-err" role="alert"></div>
      <div class="db-form-actions">
        <button class="btn" type="button" data-cancel>Cancel</button>
        <button class="btn primary" type="submit">Save changes</button>
      </div>
    </form>`,
    onMount(modalRoot, close) {
      const form = modalRoot.querySelector('#dbEditColumnForm');
      const err = form.querySelector('.db-form-err');
      const submit = form.querySelector('[type="submit"]');
      const modeEl = form.querySelector('[data-default-mode]');
      const defInput = form.querySelector('[data-default-value]');
      form.querySelector('[data-cancel]').onclick = close;
      modeEl.onchange = () => {
        defInput.disabled = modeEl.value !== 'value';
        if (!defInput.disabled) defInput.focus();
      };
      form.onsubmit = async (e) => {
        e.preventDefault();
        if (submit.disabled) return;
        const changes = {};
        const name = form.querySelector('[data-name]').value.trim();
        if (!name) { dbFormError(err, 'Column name is required.'); return; }
        if (name !== col.name) changes.name = name;
        const typeVal = form.querySelector('[data-type]').value;
        if (typeVal.toUpperCase() !== currentType.toUpperCase()) changes.type = typeVal;
        const notnull = form.querySelector('[data-notnull]').checked;
        if (notnull !== !!col.notnull) changes.notnull = notnull;
        if (modeEl.value === 'none') changes.default = null;
        else if (modeEl.value === 'value') {
          if (!defInput.value.trim()) { dbFormError(err, 'Enter a default value or choose None.'); return; }
          changes.default = dbParseDefault(defInput.value);
        }
        if (!Object.keys(changes).length) { dbFormError(err, 'No changes to save.'); return; }
        submit.disabled = true;
        err.innerHTML = '';
        const res = await request('PATCH', `/debug/db/business/tables/${encodeURIComponent(d.table)}/columns/${encodeURIComponent(col.name)}`, {
          body: { ...changes, schema_revision: d.schema_revision || '' }
        });
        submit.disabled = false;
        if (!res.ok) { dbConflictReload(err, res, dbActiveRoot(), close); return; }
        close();
        toast('Column updated', 'ok');
        dbUI.subTab = 'schema';
        const view = dbActiveRoot();
        if (view) loadDbTables(view, false);
      };
    }
  });
}

async function dropDbColumn(columnName, root) {
  const d = dbUI.tableData;
  if (!dbTableEditable(d)) return;
  const ok = await confirmDialog({
    title: 'Drop column',
    message: `Drop column "${columnName}" from "${d.table}"? This deletes the column data. Columns used by indexes or constraints may be rejected.`,
    confirmText: 'Drop column',
    danger: true
  });
  if (!ok) return;
  const res = await request('DELETE', `/debug/db/business/tables/${encodeURIComponent(d.table)}/columns/${encodeURIComponent(columnName)}?schema_revision=${encodeURIComponent(d.schema_revision || '')}`);
  if (!res.ok) { dbErrorModal('Drop column failed', res, root); return; }
  toast('Column dropped', 'ok');
  dbUI.subTab = 'schema';
  const view = root || dbActiveRoot();
  if (view) loadDbTables(view, false);
}

/* -------------------------------------------------------------------------- */
/* Business row actions                                                       */
/* -------------------------------------------------------------------------- */

function openDbRowForm(mode, index) {
  const d = dbUI.tableData;
  if (!dbTableEditable(d)) return;
  const isUpdate = mode === 'update';
  const hasSource = isUpdate || mode === 'duplicate';
  const source = hasSource ? (d.rows || [])[index] : null;
  const sourceToken = isUpdate ? (d.edits || [])[index] : null;
  if (hasSource && !source) return;
  if (isUpdate && !sourceToken) return;

  const columns = d.columns || [];
  const names = d.column_names || columns.map(c => c.name);
  const binary = sourceToken && Array.isArray(sourceToken.binary) ? sourceToken.binary : [];
  const fields = [];
  const locked = [];
  columns.forEach(c => {
    const pos = names.indexOf(c.name);
    if (pos < 0) return;
    const type = String(c.type || '').toUpperCase();
    const reason = c.pk ? 'PRIMARY KEY' : type === 'BLOB' ? 'BLOB' : binary.includes(pos) ? 'binary' : '';
    if (reason) {
      if (hasSource && source) locked.push({ name: c.name, reason, value: source[pos] });
      return;
    }
    fields.push({ col: c, pos, type: c.type || '' });
  });

  const fieldHtml = fields.map(({ col, pos, type }) => {
    const old = hasSource ? source[pos] : undefined;
    const oldIsNull = hasSource && (old === null || old === undefined);
    let initialMode;
    if (hasSource) initialMode = oldIsNull ? 'null' : 'value';
    else initialMode = 'default';
    if (initialMode === 'null' && col.notnull) initialMode = 'value';
    const oldText = oldIsNull ? '' : (old !== undefined && typeof old === 'object' ? JSON.stringify(old) : String(old ?? ''));
    const modeOptions = [];
    if (isUpdate) {
      modeOptions.push(['value', 'Value']);
      modeOptions.push(['unchanged', 'Unchanged']);
      if (!col.notnull) modeOptions.push(['null', 'NULL']);
    } else {
      modeOptions.push(['default', 'Default']);
      modeOptions.push(['value', 'Value']);
      if (!col.notnull) modeOptions.push(['null', 'NULL']);
    }
    return `<div class="db-row-field" data-field data-name="${esc(col.name)}" data-pos="${pos}">
      <div class="db-row-label">
        <span class="mono">${esc(col.name)}</span>
        <span class="muted small db-field-meta">${esc(type)}${col.notnull ? ' · required' : ''}</span>
      </div>
      <div class="db-row-control">
        <select class="select sm" data-mode aria-label="Value mode for ${esc(col.name)}">
          ${modeOptions.map(([v, label]) => `<option value="${v}" ${v === initialMode ? 'selected' : ''}>${label}</option>`).join('')}
        </select>
        <textarea class="input db-row-input" rows="1" data-input spellcheck="false" placeholder="Enter value" ${initialMode === 'value' ? '' : 'disabled'}>${esc(oldText)}</textarea>
      </div>
    </div>`;
  }).join('');

  const lockedHtml = locked.length ? `<div class="db-locked">
    <div class="db-locked-title">Read-only fields</div>
    ${locked.map(f => `<div class="db-locked-row">
      <span class="mono">${esc(f.name)}</span>
      <span class="muted small">${esc(f.reason)}</span>
      <span class="mono db-locked-val">${f.value === null || f.value === undefined ? 'NULL' : esc(typeof f.value === 'object' ? JSON.stringify(f.value) : String(f.value))}</span>
    </div>`).join('')}
  </div>` : '';

  const titles = { insert: 'Add row', update: 'Edit row', duplicate: 'Duplicate row' };
  const submitLabel = isUpdate ? 'Save changes' : (mode === 'duplicate' ? 'Add copy' : 'Add row');
  const sub = `business.db / ${esc(d.table)}${isUpdate ? ` / row ${esc(sourceToken.row_id)}` : mode === 'duplicate' ? ` / copy of row ${esc((d.edits || [])[index]?.row_id || '')}` : ''}`;
  const note = isUpdate
    ? 'Change the fields you want to update. Primary keys and binary fields stay read-only.'
    : mode === 'duplicate'
      ? 'Review the copied values, then save them as a new row.'
      : 'Leave fields on Default to let SQLite fill them, or choose Value / NULL to provide one.';

  openModal({
    title: titles[mode],
    wide: true,
    body: `<form id="dbRowForm" novalidate>
      <div class="db-modal-sub">${sub}</div>
      <p class="db-form-note">${note}</p>
      ${lockedHtml}
      <div class="db-row-fields">${fieldHtml || '<div class="muted small">No editable columns.</div>'}</div>
      <div class="db-form-err" role="alert"></div>
      <div class="db-form-actions">
        <button class="btn" type="button" data-cancel>Cancel</button>
        <button class="btn primary" type="submit" ${fields.length || !isUpdate ? '' : 'disabled'}>${submitLabel}</button>
      </div>
    </form>`,
    onMount(modalRoot, close) {
      const form = modalRoot.querySelector('#dbRowForm');
      const err = form.querySelector('.db-form-err');
      const submit = form.querySelector('[type="submit"]');
      const fieldEls = Array.from(form.querySelectorAll('[data-field]'));
      form.querySelector('[data-cancel]').onclick = close;
      fieldEls.forEach(el => {
        const modeEl = el.querySelector('[data-mode]');
        const input = el.querySelector('[data-input]');
        modeEl.onchange = () => {
          input.disabled = modeEl.value !== 'value';
          if (!input.disabled) input.focus();
        };
        input.oninput = () => {
          if (modeEl.value !== 'value' && !input.disabled) modeEl.value = 'value';
        };
      });

      let currentToken = sourceToken;
      form.onsubmit = async (e) => {
        e.preventDefault();
        if (submit.disabled) return;
        const values = {};
        fieldEls.forEach(el => {
          const modeEl = el.querySelector('[data-mode]');
          const input = el.querySelector('[data-input]');
          if (modeEl.value === 'value') values[el.dataset.name] = input.value;
          else if (modeEl.value === 'null') values[el.dataset.name] = null;
        });
        submit.disabled = true;
        err.innerHTML = '';
        let res;
        if (isUpdate) {
          res = await request('PATCH', `/debug/db/business/tables/${encodeURIComponent(d.table)}/rows/${encodeURIComponent(currentToken.row_id)}`, {
            body: { values, revision: currentToken.revision }
          });
        } else {
          res = await request('POST', `/debug/db/business/tables/${encodeURIComponent(d.table)}/rows`, { body: { values } });
        }
        submit.disabled = false;
        if (!res.ok) {
          if (isUpdate && res.status === 409) {
            err.innerHTML = errorBox(res, 'Row changed');
            const info = document.createElement('div');
            info.className = 'db-conflict-note';
            info.textContent = 'Checking the latest row…';
            err.appendChild(info);
            const fresh = await request('GET', `/debug/db/tables/${encodeURIComponent(d.table)}?db=business&page=${dbUI.tablePage}&page_size=${dbUI.tablePageSize}`);
            if (!fresh.ok || !fresh.data || !fresh.data.edits) {
              info.textContent = 'Could not reload the table. Close this dialog and refresh.';
              return;
            }
            const j = fresh.data.edits.findIndex(item => item.row_id === currentToken.row_id);
            if (j < 0 || !dbJsonEqual(fresh.data.column_names || [], d.column_names || [])) {
              info.textContent = 'This row no longer exists or the table schema changed. Reload the table to continue.';
              const reload = document.createElement('button');
              reload.type = 'button';
              reload.className = 'btn sm';
              reload.textContent = 'Reload table';
              reload.onclick = () => { close(); const view = dbActiveRoot(); if (view) loadDbTables(view, false); };
              err.appendChild(reload);
              return;
            }
            const latestRow = fresh.data.rows[j] || [];
            const diffs = [];
            (d.column_names || []).forEach((name, pos) => {
              if (!(name in values)) return;
              const latest = latestRow[pos];
              if (JSON.stringify(latest) !== JSON.stringify(values[name])) {
                diffs.push(`${name}: server ${JSON.stringify(latest)} → yours ${JSON.stringify(values[name])}`);
              }
            });
            info.textContent = 'The row changed on the server since it was loaded.' + (diffs.length ? ' ' + diffs.slice(0, 6).join('; ') : '');
            const retry = document.createElement('button');
            retry.type = 'button';
            retry.className = 'btn sm';
            retry.textContent = 'Save with latest revision';
            retry.onclick = () => {
              if (submit.disabled) return;
              currentToken = fresh.data.edits[j];
              form.requestSubmit();
            };
            err.appendChild(retry);
            return;
          }
          err.innerHTML = errorBox(res, isUpdate ? 'Save failed' : 'Add row failed');
          return;
        }
        close();
        toast(isUpdate ? 'Row updated' : 'Row added', 'ok');
        const view = dbActiveRoot();
        if (!view) return;
        dbUI.selectedRowId = res.data && res.data.row_id ? res.data.row_id : null;
        if (!isUpdate) dbUI.tablePage = Math.max(1, Math.ceil((Number(d.total || 0) + 1) / dbUI.tablePageSize));
        loadDbTables(view, false);
      };
    }
  });
}

async function deleteDbRow(index, root) {
  const d = dbUI.tableData;
  if (!dbTableEditable(d)) return;
  const token = (d.edits || [])[index];
  const row = (d.rows || [])[index];
  if (!token || !row) return;
  const names = d.column_names || [];
  const summary = names.slice(0, 4).map((name, i) => `${name}=${JSON.stringify(row[i])}`).join(', ');
  const ok = await confirmDialog({
    title: 'Delete row',
    message: `Delete row ${token.row_id} from "${d.table}"?${summary ? ' ' + summary.slice(0, 220) : ''}`,
    confirmText: 'Delete row',
    danger: true
  });
  if (!ok) return;
  const res = await request('DELETE', `/debug/db/business/tables/${encodeURIComponent(d.table)}/rows/${encodeURIComponent(token.row_id)}?revision=${encodeURIComponent(token.revision)}`);
  if (!res.ok) { dbErrorModal('Delete row failed', res, root); return; }
  toast('Row deleted', 'ok');
  if (dbUI.selectedRowId === token.row_id) dbUI.selectedRowId = null;
  const view = root || dbActiveRoot();
  if (view) loadDbTables(view, false);
}

/* -------------------------------------------------------------------------- */
/* Inline cell editing                                                        */
/* -------------------------------------------------------------------------- */

function editDbCell(cell) {
  const root = dbActiveRoot();
  const d = dbUI.tableData;
  if (!root || !dbTableEditable(d) || dbUI.tableLoading) return;
  if (!cell || cell.querySelector('.db-cell-edit')) return;
  const tr = cell.closest('tr');
  if (!tr) return;
  const r = Number(tr.dataset.rowIndex);
  const i = Number(cell.dataset.cell);
  const token = (d.edits || [])[r];
  if (!token || !dbCellWritable(d, r, i)) return;
  const field = (d.column_names || [])[i];
  if (!field) return;
  const old = (d.rows || [])[r] ? (d.rows || [])[r][i] : null;
  const oldIsNull = old === null || old === undefined;
  const text = oldIsNull ? '' : (typeof old === 'object' ? JSON.stringify(old) : String(old));

  cell.classList.add('db-cell-editing');
  cell.innerHTML = `<div class="db-cell-edit">
    <textarea class="input db-cell-input" rows="2" spellcheck="false" aria-label="Edit ${esc(field)}" ${oldIsNull ? 'disabled' : ''}>${esc(text)}</textarea>
    <div class="db-cell-edit-bar">
      <label class="db-null-check"><input type="checkbox" data-null ${oldIsNull ? 'checked' : ''}> NULL</label>
      <button class="btn sm primary" type="button" data-save>Save</button>
      <button class="btn sm" type="button" data-cancel>Cancel</button>
    </div>
    <div class="db-cell-err" role="alert"></div>
  </div>`;

  const input = cell.querySelector('.db-cell-input');
  const nil = cell.querySelector('[data-null]');
  const saveBtn = cell.querySelector('[data-save]');
  const cancelBtn = cell.querySelector('[data-cancel]');
  const err = cell.querySelector('.db-cell-err');

  nil.onchange = () => {
    input.disabled = nil.checked;
    if (!input.disabled) input.focus();
  };
  input.oninput = () => {
    if (nil.checked) { nil.checked = false; input.disabled = false; }
  };
  cancelBtn.onclick = () => renderDbContent(root);

  let currentToken = token;
  const doSave = async () => {
    if (saveBtn.disabled) return;
    const value = nil.checked ? null : input.value;
    saveBtn.disabled = true;
    err.innerHTML = '';
    const res = await request('PATCH', `/debug/db/business/tables/${encodeURIComponent(d.table)}/rows/${encodeURIComponent(currentToken.row_id)}`, {
      body: { values: { [field]: value }, revision: currentToken.revision }
    });
    saveBtn.disabled = false;
    if (res.ok) {
      toast('Cell updated', 'ok');
      dbUI.selectedRowId = currentToken.row_id;
      const view = dbActiveRoot();
      if (view) loadDbTable(view, dbUI.tablePage);
      return;
    }
    if (res.status === 409) {
      err.innerHTML = errorBox(res, 'Row changed');
      const info = document.createElement('div');
      info.className = 'db-conflict-note';
      info.textContent = 'Checking the latest row…';
      err.appendChild(info);
      const fresh = await request('GET', `/debug/db/tables/${encodeURIComponent(d.table)}?db=business&page=${dbUI.tablePage}&page_size=${dbUI.tablePageSize}`);
      if (!fresh.ok || !fresh.data || !fresh.data.edits) { info.textContent = 'Could not reload the table.'; return; }
      const j = fresh.data.edits.findIndex(item => item.row_id === currentToken.row_id);
      if (j < 0 || !dbJsonEqual(fresh.data.column_names || [], d.column_names || [])) {
        info.textContent = 'This row no longer exists or the table schema changed. Refresh the table.';
        return;
      }
      const latest = (fresh.data.rows[j] || [])[i];
      info.textContent = `Latest value: ${JSON.stringify(latest)} · Your value: ${JSON.stringify(value)}`;
      const retry = document.createElement('button');
      retry.type = 'button';
      retry.className = 'btn sm';
      retry.textContent = 'Use latest revision & save';
      retry.onclick = () => {
        currentToken = fresh.data.edits[j];
        doSave();
      };
      err.appendChild(retry);
      return;
    }
    err.innerHTML = errorBox(res, 'Save failed');
  };
  saveBtn.onclick = doSave;
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { e.preventDefault(); cancelBtn.click(); }
    else if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); saveBtn.click(); }
  });
  input.focus();
  input.select();
}
