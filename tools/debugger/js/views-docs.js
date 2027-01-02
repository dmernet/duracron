/* Node Docs: full reference page for Task Builder blocks, built-in methods and expressions.
 * The same documentation registry powers the collapsible help panel in Task Builder. */
'use strict';

function docsConceptsHtml() {
  return `<section class="docs-section" id="doc-concepts">
    <h2 class="docs-h2">Concepts</h2>
    <article class="doc-entry">
      <div class="doc-entry-head"><div>
        <h3 class="doc-entry-title">How a Task is built</h3>
        <div class="doc-entry-sub">Blocks compile to nodes and edges; the engine executes the compiled definition</div>
      </div></div>
      <div class="doc-block doc-usage">
        <p>The Task Builder is a nested block editor. Blocks run top to bottom from <code>start</code> to <code>end</code>. Every block has a <code>node_id</code>; ports and edges are generated automatically from the block structure.</p>
        <ul>
          <li><strong>Task info</strong> — identity, triggers and the Run timeout (<code>settings.timeout</code>).</li>
          <li><strong>Input fields</strong> — compiled into <code>input_schema</code>; read values as <code>input.&lt;name&gt;</code>.</li>
          <li><strong>Blocks</strong> — Method, Response, If, Case, Loop, Parallel and Subflow. If/Case/Loop/Parallel/Subflow contain nested slots; an empty slot connects straight to the next block.</li>
          <li><strong>Output</strong> — <em>Last step output</em> (default) or a custom mapping of <code>$ref</code> expressions assembled by the <code>end</code> node.</li>
        </ul>
        <p>The JSON preview and Graph view update live. <strong>Validate Draft</strong> and <strong>Validate Publish</strong> run the engine's checks without saving; the engine remains the final authority.</p>
      </div>
      <div class="doc-block">
        <div class="doc-label">Values, $ref and expressions</div>
        <ul>
          <li><strong>Value</strong> inputs send a literal value. Objects, arrays and <code>any</code> use the recursive JSON + <code>$ref</code> tree editor.</li>
          <li><strong>$ref</strong> objects are <code>{"$ref": "path.to.value"}</code>. They resolve at runtime against the Run context. Only one key is allowed inside a <code>$ref</code> object.</li>
          <li>Available reference roots: <code>input</code> (Run input; <code>input.&lt;field&gt;</code>), <code>nodes</code> (<code>nodes.&lt;node_id&gt;.output</code>, <code>nodes.&lt;node_id&gt;.error</code>), <code>loop</code> (<code>loop.item</code>, <code>loop.index</code>, <code>loop.nodes.&lt;id&gt;.output</code>), <code>parallel</code>, and <code>subflow</code>.</li>
          <li>Missing references fail at runtime with <code>CONTEXT_REF_NOT_FOUND</code>; a <code>$ref</code> object with extra keys fails validation.</li>
          <li><strong>Use structured operators for conditions, or enable dc1 for expression mode. Binary operators need <code>left</code> and <code>right</code>; unary <code>is_null</code>/<code>not_null</code> need <code>left</code>; <code>not</code> needs <code>operand</code>; <code>and</code>/<code>or</code> need an <code>operands</code> array.</li>
          <li><strong>dc1 expressions and functions</strong> — set <code>settings.expression_language = "dc1"</code> (Task info checkbox in the Builder) to use <code>\${ ... }</code> expressions with built-in functions such as <code>string.trim</code>, <code>date.now</code> or <code>array.join</code>. Builder method inputs, If conditions, Case subjects and Loop collections offer an <strong>ƒ Expression</strong> mode. See the <button class="btn ghost sm" type="button" data-open-functions-inline>Functions reference</button> for every function with parameters, examples and Try it.</li>
        </ul>
      </div>
      <div class="doc-block">
        <div class="doc-label">Testing a node</div>
        <p>Execute method calls one method and can have side effects. Developer Tools uses the current definition. Compatibility mode saves a draft first. Preview resolves values without calling the method.</p>
      </div>
    </article>
  </section>`;
}

function docsTocHtml(instanceDocs) {
  const blockLinks = Object.values(NODE_DOC_BLOCKS)
    .map(b => `<a href="#${esc(b.anchor)}" data-doc-link="${esc(b.anchor)}">${esc(b.title)}</a>`).join('');
  const methodLinks = nodeDocMethodsSorted()
    .map(m => `<a href="#${esc(m.anchor)}" data-doc-link="${esc(m.anchor)}"><span class="mono">${esc(m.title)}</span></a>`).join('');
  const instanceLinks = (instanceDocs || [])
    .map(m => `<a href="#${esc(m.anchor)}" data-doc-link="${esc(m.anchor)}"><span class="mono">${esc(m.title)}</span></a>`).join('');
  return `<aside class="docs-toc card">
    <div class="card-head"><div class="card-title">On this page</div></div>
    <div class="card-body docs-toc-body">
      <a href="#doc-concepts" data-doc-link="doc-concepts" class="doc-toc-top">Concepts</a>
      <div class="doc-toc-group">Node types</div>
      ${blockLinks}
      <div class="doc-toc-group">Built-in methods</div>
      ${methodLinks}
      <div class="doc-toc-group" id="docsTocInstanceGroup"${instanceLinks ? '' : ' hidden'}>Instance methods</div>
      <div id="docsTocInstance">${instanceLinks}</div>
    </div>
  </aside>`;
}

function docsInstanceMethodsHtml(methods) {
  const known = new Set(Object.keys(NODE_DOC_METHODS));
  const extra = (methods || []).filter(m => m && m.method_id && !known.has(m.method_id));
  if (!extra.length) return '<p class="muted small">No additional methods are loaded. Connect and open the Methods page to see plugin methods from the instance.</p>';
  const seen = new Set();
  const entries = [];
  for (const m of extra) {
    const key = m.method_id;
    if (seen.has(key)) continue;
    seen.add(key);
    const versions = extra.filter(x => x.method_id === key).map(x => x.version).filter(Boolean);
    const doc = nodeDocFromMethodMeta({ ...m, version: versions.includes(m.version) ? m.version : versions[0], versions });
    entries.push(nodeDocEntryHtml(doc, { compact: true }));
  }
  return entries.join('');
}

function scrollToDocAnchor(anchor) {
  if (!anchor) return;
  const el = document.getElementById(anchor);
  if (!el) return;
  el.scrollIntoView({ behavior: 'smooth', block: 'start' });
  el.classList.add('doc-flash');
  setTimeout(() => el.classList.remove('doc-flash'), 1600);
  $$('.docs-toc a[data-doc-link]').forEach(a => a.classList.toggle('active', a.dataset.docLink === anchor));
  try { history.replaceState(null, '', '#' + anchor); } catch { /* file:// */ }
}

function openNodeDocs(anchor) {
  state.docsAnchor = anchor || 'doc-concepts';
  if (state.view === 'docs' && $('#docsContent')) {
    scrollToDocAnchor(state.docsAnchor);
    return;
  }
  setView('docs');
  setTimeout(() => scrollToDocAnchor(state.docsAnchor), 0);
}

function bindDocsPage(root) {
  root.addEventListener('click', (e) => {
    if (e.target.closest('[data-open-functions-inline]')) {
      if (typeof openFunctionsPage === 'function') openFunctionsPage('doc-functions');
      return;
    }
    const link = e.target.closest('[data-doc-link]');
    if (!link) return;
    e.preventDefault();
    scrollToDocAnchor(link.dataset.docLink);
  });
  const search = $('#docsSearch', root);
  if (search) {
    search.addEventListener('input', () => {
      const q = search.value.trim().toLowerCase();
      $$('.doc-entry', root).forEach(el => {
        el.hidden = !!q && !el.textContent.toLowerCase().includes(q);
      });
      $$('.docs-section', root).forEach(sec => {
        const entries = $$('.doc-entry', sec);
        if (entries.length) sec.hidden = entries.every(el => el.hidden);
      });
      const status = $('#docsSearchStatus', root);
      if (status) {
        const shown = $$('.doc-entry', root).filter(el => !el.hidden).length;
        status.textContent = q ? `${shown} matching section${shown === 1 ? '' : 's'}` : '';
      }
    });
  }
}

async function loadDocsInstance(root) {
  try {
    const result = await fetchAllPages('/methods', 100);
    if (!result.res?.ok || result.partial || state.view !== 'docs') return;
    const html = docsInstanceMethodsHtml(result.items);
    const box = $('#docsInstanceMethods', root);
    if (box) box.innerHTML = html;
    const toc = $('#docsTocInstance', root);
    const group = $('#docsTocInstanceGroup', root);
    if (toc) {
      toc.innerHTML = result.items
        .filter((m, i, arr) => !NODE_DOC_METHODS[m.method_id] && arr.findIndex(x => x.method_id === m.method_id) === i)
        .map(m => `<a href="#${esc(NODE_DOC_ANCHOR('method', m.method_id))}" data-doc-link="${esc(NODE_DOC_ANCHOR('method', m.method_id))}"><span class="mono">${esc(m.method_id)}</span></a>`).join('');
    }
    if (group) group.hidden = !toc || !toc.children.length;
  } catch (e) {
    if (!(e instanceof ExpiredRequest)) throw e;
  }
}

function viewDocs(root) {
  if (!state.connected) {
    renderNotConnected(root, 'Nodes', 'Reference for Task Builder blocks, built-in methods, references and examples.');
    return;
  }
  const blocks = ['method', 'response', 'if', 'case', 'loop', 'parallel', 'subflow']
    .map(k => NODE_DOC_BLOCKS[k]).filter(Boolean);
  const methods = nodeDocMethodsSorted();
  const anchor = state.docsAnchor || (typeof location !== 'undefined' && /^#doc-/.test(location.hash) ? location.hash.slice(1) : '');
  root.innerHTML = `
    <div class="page-head">
      <div>
        <h1 class="page-title">Nodes</h1>
        <p class="page-sub">Detailed usage and examples for Task Builder blocks, references and built-in methods. The Task Builder help panel on the right shows the same content for the node being edited; focusing a block jumps the panel to its entry.</p>
      </div>
      <div class="page-actions">
        <input class="input doc-search" id="docsSearch" type="search" placeholder="Filter documentation…" aria-label="Filter documentation">
        <button class="btn" id="docsBackBuilder" type="button">Open Task Builder</button>
      </div>
    </div>
    <div class="docs-layout">
      ${docsTocHtml()}
      <div class="docs-content" id="docsContent">
        <div class="docs-search-status small muted" id="docsSearchStatus"></div>
        ${docsConceptsHtml()}
        <section class="docs-section" id="doc-blocks">
          <h2 class="docs-h2">Node types</h2>
          <p class="docs-section-sub">Block kinds available in the Task Builder palette. Each section lists fields, outputs and a generated node example.</p>
          ${blocks.map(b => nodeDocEntryHtml(b)).join('')}
        </section>
        <section class="docs-section" id="doc-methods">
          <h2 class="docs-h2">Built-in methods</h2>
          <p class="docs-section-sub">Core methods shipped with DuraCron. Inputs and output are shown as declared by the method schema; availability can differ when a method is disabled by server configuration.</p>
          ${methods.map(m => nodeDocEntryHtml(m)).join('')}
        </section>
        <section class="docs-section" id="doc-instance-methods">
          <h2 class="docs-h2">Instance methods</h2>
          <p class="docs-section-sub">Methods discovered from this instance that are not covered above (for example plugin methods, or another method version).</p>
          <div id="docsInstanceMethods"><div class="table-empty">Loading methods…</div></div>
        </section>
      </div>
    </div>`;
  bindDocsPage(root);
  const back = $('#docsBackBuilder', root);
  if (back) back.onclick = () => setView('builder');
  if (anchor) setTimeout(() => scrollToDocAnchor(anchor), 0);
  loadDocsInstance(root);
}

function viewExpressionGuide(root) {
  root.innerHTML = `<section class="card">
    <div class="card-head"><div class="card-title">Working with expressions</div>
      <button type="button" class="btn" data-catalog>Browse functions</button></div>
    <div class="card-body">
      <h3>Choose the value source</h3>
      <p>Use Value for constants, $ref to pass an existing field unchanged, or Expression to compute a value. Choosing Expression enables dc1 for the task.</p>
      <h3>Try it in a task</h3>
      <ol><li>Open Tasks, create a task and select Expression on a method input.</li>
      <li>Click ƒ Edit. Choose string.trim, then insert input.message inside the parentheses.</li>
      <li>Set the sample message to <code>"  SKU-123  "</code>. Preview should return <code>"SKU-123"</code>. Apply the result to store the expression.</li></ol>
      <pre class="doc-code">string.trim(input.message)
input.amount &gt;= 100
nodes.lookup.output.count
loop.item</pre>
      <p>Enter bare expressions in block fields. In JSON, wrap them once as <code>"\${string.trim(input.message)}"</code>. A reference object looks like <code>{"$ref":"input.message"}</code>.</p>
      <h3>Check the context</h3>
      <p>A branch may skip an upstream node. Supply the relevant output or choose a recorded attempt in Runs. For a loop, verify the item and index. A missing path can produce CONTEXT_REF_NOT_FOUND.</p>
      <h3>Reproduce a time-dependent value</h3>
      <p>Set the task time zone and use an ISO timestamp with an offset. For the scheduled clock, supply the scheduled instant. The preview never runs methods or plugin functions.</p>
    </div></section>`;
  root.querySelector('[data-catalog]').onclick = () => openFunctionsPage('doc-functions');
}
