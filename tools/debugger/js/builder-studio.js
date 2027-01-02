'use strict';

const studioBase = '/api/v1/developer-tools/';
const studioPost = (path,body) => api('POST',studioBase+path,{body,log:false});
const studioInstant = tab => tab.studioSample?.clocks?.[tab.builder.meta.expression_clock || 'run_start'] || undefined;

async function studioProbe() {
  const tab = wb.active;
  const res = await api('GET','/api/v1/meta',{log:false});
  state.devTools = !!res.data?.features?.developer_tools;
  if (state.devTools && tab === wb.active && $('#builderForm')) renderBuilderForm();
}

function studioToolbar(st) {
  const t = wb.active, sample = t.studioSample;
  return `<div class="studio-toolbar">
    <strong>${esc(st.meta.task_id)} @ ${esc(st.meta.version)}</strong>
    ${t.source ? `<small>Source ${esc(t.source)}</small>` : ''}
    <button type="button" class="btn sm" data-action="undo">Undo</button>
    <button type="button" class="btn sm" data-action="redo">Redo</button>
    <button type="button" class="btn sm" data-action="locate">Find block</button>
    <button type="button" class="btn sm" data-action="edit-definition">Edit JSON</button>
    ${sample ? `<button class="btn sm" type="button" data-action="clear-sample">Clear ${sample.modified ? 'custom ' : 'historical '}sample · ${esc(sample.run_id || 'this workspace')} ${esc(sample.execution?.scope_key || '')}</button>` : ''}
    ${state.devTools ? '' : '<small>Compatibility mode · Node tests save a draft first</small>'}
  </div>`;
}

// Keep transient test data outside the undo stack and task definition.
function studioRecord(syncModel = false) {
  const t = wb.active;
  if (!t?.builder) return;
  const {testCtx,...model} = t.builder;
  const blocks = new Set();
  builderWalkBlocks(model.blocks,b=>blocks.add(b));
  const snapshot = JSON.stringify(model,function(key,value){
    return blocks.has(this) && (key==='collapsed' || key==='_nid') ? undefined : value;
  });
  const h = t.studioHistory ??= {past:[],future:[],current:snapshot};
  if (syncModel) h.current = snapshot;
  if (snapshot !== h.current) {
    h.past.push(h.current);
    if (h.past.length > 30) h.past.shift();
    h.current = snapshot;
    h.future.length = 0;
  }
  for (const [action,list] of [['undo',h.past],['redo',h.future]]) {
    const el = $(`.studio-toolbar [data-action="${action}"]`);
    if (el) el.disabled = !list.length;
  }
  const summary = $('.studio-setup summary span');
  if (summary) summary.textContent = (model.meta.name || model.meta.task_id)+' · '+model.meta.triggers.join(' / ')+' · '+model.inputs.length+' input'+(model.inputs.length===1?'':'s');
  const title = $('.studio-toolbar strong');
  if (title) title.textContent = model.meta.task_id+' @ '+model.meta.version;
}

function studioRestore(t,back) {
  const h = t.studioHistory;
  if (!h) return;
  const source = back ? h.past : h.future;
  if (!source.length) return;
  (back ? h.future : h.past).push(h.current);
  h.current = source.pop();
  const captures = t.builder.testCtx;
  t.builder = JSON.parse(h.current);
  if (captures) t.builder.testCtx = captures;
  markBuilderDirty();
  renderBuilderForm();
  updateBuilderPreview();
}

function builderFocusNode(id) {
  const st = builderCurrent();
  const block = builderNodeEntries(st).find(e => e.id === id)?.block;
  if (!block) return false;
  studioFocus(st,block);
  return true;
}

function studioFocus(st,block) {
  let ancestor = block;
  while (ancestor) {
    ancestor.collapsed = false;
    ancestor = builderLocate(ancestor.id,st.blocks)?.parent;
  }
  renderBuilderForm();
  updateBuilderPreview();
  const el = $(`.builder-step[data-block-id="${block.id}"]`);
  el?.scrollIntoView({block:'center'});
  el?.querySelector('.builder-nodeid')?.focus({preventScroll:true});
}

function studioDialog(title,html) {
  const d = document.createElement('dialog');
  d.className = 'studio-dialog';
  d.setAttribute('aria-label',title);
  d.innerHTML = `<header><strong>${esc(title)}</strong><button class="btn sm" type="button">Close</button></header>${html}`;
  d.querySelector('header button').onclick = () => d.close();
  d.onkeydown = e => e.stopPropagation();
  d.onclose = () => d.remove();
  document.body.append(d);
  d.showModal();
  return d;
}

function studioAction(action,btn,st) {
  const t = wb.active;
  if (action === 'edit-definition') studioEditDefinition(t);
  else if (action === 'undo' || action === 'redo') studioRestore(t,action==='undo');
  else if (action === 'clear-sample') {
    delete t.studioSample;
    renderBuilderForm();
    updateBuilderPreview();
  } else if (action === 'locate') {
    const entries = builderNodeEntries(st);
    const d = studioDialog('Find block','<input autofocus class="input" placeholder="Search by node ID, name or method"><div class="studio-list"></div>');
    const filter = d.querySelector('input');
    filter.oninput = () => {
      const list = d.querySelector('.studio-list');
      list.replaceChildren();
      for (const {id,kind,block} of entries) {
        const label = [id,kind,block.name,block.method_id].filter(Boolean).join(' · ');
        if (!label.toLowerCase().includes(filter.value.toLowerCase())) continue;
        const button = document.createElement('button');
        button.textContent = label;
        button.onclick = () => { d.close(); studioFocus(st,block); };
        list.append(button);
      }
    };
    filter.oninput();
  } else if (action === 'edit-expression' || action === 'simulate') {
    const input = btn.closest('.bi-expr')?.querySelector('input');
    const block = builderLocate(input?.dataset.blockId || btn.dataset.blockId,st.blocks)?.block;
    studioPreview(st,block,input);
  } else if (action === 'place') studioPlace(st,builderLocate(btn.dataset.blockId,st.blocks));
  else return false;
  return true;
}

function studioPlace(st,loc) {
  const moves = [];
  function visit(list,path) {
    for (const b of list) {
      if (b === loc.block) continue;
      const label = path+' / '+(b.node_id || b.kind);
      moves.push({list,b,label:label+' before'});
      for (const {slot,arr} of builderChildLists(b)) visit(arr,label+' / '+slot);
    }
    moves.push({list,label:path+' end'});
  }
  visit(st.blocks,'Main flow');
  const d = studioDialog(loc.block.node_id+' · Position',`
    <label>Move this block and its children<select class="select">${moves.map(m=>`<option>${esc(m.label)}</option>`).join('')}</select></label>
    <button class="btn" data-place>Move here</button>
    <hr><label>New block<select class="select">${BUILDER_BLOCK_KINDS.map(k=>`<option value="${k}">${BUILDER_BLOCK_LABELS[k]}</option>`).join('')}</select></label>
    <button class="btn" data-before>Insert before</button> <button class="btn" data-after>Insert after</button>`);
  const [dest,kind] = d.querySelectorAll('select');
  const finish = block => { d.close(); markBuilderDirty(); studioFocus(st,block); };
  d.querySelector('[data-place]').onclick = () => {
    const m = moves[dest.selectedIndex];
    if (m.list!==loc.list && !confirm('Moving across branches can change which fields are available. Validate after moving. Continue?')) return;
    loc.list.splice(loc.index,1);
    m.list.splice(m.b ? m.list.indexOf(m.b) : m.list.length,0,loc.block);
    finish(loc.block);
  };
  for (const [key,offset] of [['before',0],['after',1]]) {
    d.querySelector('[data-'+key+']').onclick = () => {
      const b = builderMakeBlock(kind.value,st);
      loc.list.splice(loc.index+offset,0,b);
      finish(b);
    };
  }
}

function studioErrors(box,errors) {
  box.innerHTML = `<div class="validation-box error"><strong>Validation failed</strong>${errors.map((e,i)=>`<p>${e.node_id ? `<button class="btn sm" data-index="${i}">Locate ${esc(e.node_id)}</button>` : ''} ${esc(e.field || '')} ${esc(e.message)} · ${esc(e.hint || '')}</p>`).join('')}</div>`;
  box.querySelectorAll('[data-index]').forEach(b => b.onclick = () => {
    if (!builderFocusNode(errors[b.dataset.index].node_id)) toast('Check task inputs or outputs','warn');
  });
}

async function studioPublish(tab,def) {
  let impact = '';
  if (state.devTools) {
    const path = taskPath([def.task_id,def.version]);
    const source = tab.source?.split('@').at(-1);
    const against = source && source!==def.version ? '?against='+encodeURIComponent(source) : '';
    const r = await api('GET',studioBase.slice(0,-1)+path+'/impact'+against,{log:false});
    impact = r.ok ? (r.data.bindings.map(b=>b.kind+' '+b.id+' → '+b.task_version).join('\n') || 'No bindings') : 'Impact unavailable. Check bindings manually.';
    const changes = r.data?.diff?.changes;
    if (changes) impact += '\nCompared with  '+source+' :  '+changes.length+'  changes\n'+
      changes.slice(0,8).map(x=>x.change_type+' · '+x.path).join('\n');
  }
  return tab===wb.active && !tab.dirty && confirm(`Draft saved. Publish ${def.task_id}@${def.version}?\nPublished versions are immutable. Bindings stay pinned.\n${impact}`);
}

async function builderHistorySample(runId,executionId) {
  const tab = wb.active;
  const r = await api('GET',studioBase+'runs/'+encodeURIComponent(runId)+'/context'+
    (executionId ? '?execution_id='+encodeURIComponent(executionId) : ''),{log:false});
  if (!r.ok) return toast(errorOf(r).message,'error');
  const s = r.data;
  if (tab!==wb.active || tab.source!==s.task_id+'@'+s.version) return toast('Sample and source versions do not match.','warn');
  tab.studioSample = s;
  delete tab.builder.testCtx;
  if (!builderFocusNode(s.execution?.node_id)) { renderBuilderForm(); updateBuilderPreview(); }
  toast('Historical sample loaded. Edit its context in Preview.','success');
}

function studioPreview(st,block,input) {
  const tab = wb.active, tools = state.devTools;
  const context = builderTestContext(st);
  const {def} = builderBuild(st);
  const node_id = block?._nid || 'end';
  const row = block?.inputs?.[input?.dataset.row];
  const expected = row && builderMethodInfo(block.method_id,block.method_version)?.input_schema?.properties?.[row.key];
  const expectedType = expected?.type || (block?.kind==='if' ? 'boolean' : row?.type);
  const clock = st.meta.expression_clock || 'run_start';
  const sample = tab.studioSample;
  const sampleKeys = Object.keys(context.input || {}).filter(k=>typeof context.input[k]==='string');
  const title = input ? 'Expression editor · '+node_id+' / '+(row?.key || input.dataset.prop) : 'Node preview · '+node_id;
  const d = studioDialog(title,`<div class="studio-grid">
    <section>
      <strong>Available fields</strong><p class="hint" data-info></p>
      <div class="studio-list" data-refs></div>
      <div data-fields>${sampleKeys.map((k,i)=>`<label>input · ${esc(k)}<input class="input" data-key="${i}" value="${esc(context.input[k])}"></label>`).join('')}</div>
      <label>${sample ? (sample.modified ? 'Custom sample ' : 'Historical run ')+esc(sample.run_id || '') : 'Sample input and captured outputs'} · Preview only by default
        <textarea rows="9" class="input mono" data-context spellcheck="false">${esc(JSON.stringify(tools ? context : context.input,null,2))}</textarea>
      </label>
      ${tools ? '<button class="btn sm" data-pin>Use sample and clock for node tests</button>' : ''}
      <p class="hint">${esc(sample?.warnings?.join(' ') || '')}</p>
    </section>
    <section>
      ${input ? `<label>dc1 expression ${expectedType ? ' · Expected '+esc(expectedType) : ''}
        <textarea class="input mono" data-code autofocus rows="4" spellcheck="false" placeholder="string.trim(input.name)">${esc(input.value)}</textarea></label>
        <p class="hint">Enter an expression. The editor adds \${ } automatically. Select text to wrap it in a function or click a field to insert it.</p>
        <input class="input" data-search type="search" aria-label="Find function" placeholder="Search functions or parameters, e.g. trim">
        <div class="studio-list" data-functions></div><div class="hint" data-example></div>` :
        `<strong>${esc(block.kind)} · Current configuration</strong><pre>${esc(JSON.stringify(def.nodes.find(n=>n.node_id===node_id)?.config,null,2))}</pre>`}
      <label>${esc(clock)} · ${esc(st.meta.expression_timezone || 'UTC')}
        <input class="input" data-instant value="${esc(studioInstant(tab) || '')}" placeholder="${clock==='scheduled' ? 'Required: offset-aware ISO timestamp' : 'Leave blank for current time'}">
      </label>
    </section>
    <section>
      <strong>Result</strong>
      <p class="hint">Preview does not run methods or plugins. ${tools ? 'Valid for this sample only.' : 'Compatibility mode only supports input.'}</p>
      <button class="btn primary" data-run>Preview</button>
      ${input ? '<button class="btn" data-apply>Apply to field</button>' : ''}
      <pre aria-live="polite" data-output>Ready to preview</pre>
    </section>
  </div>`);
  const get = key => d.querySelector('[data-'+key+']');
  const code = get('code'), output = get('output');
  let revision = 0;
  function invalidate() {
    revision++;
    get('jump')?.remove();
    if (get('pin')) get('pin').textContent='Use sample and clock for node tests';
    output.textContent = 'Changed. Preview again.';
  }
  for (const el of [code,get('context'),get('instant')]) if (el) el.oninput = invalidate;
  const contextField = get('context');
  const fields = get('fields').querySelectorAll('[data-key]');
  contextField.oninput = () => {
    invalidate();
    let obj;
    try { obj = JSON.parse(contextField.value); } catch { /* incomplete JSON */ }
    for (const f of fields) {
      const value = (tools ? obj?.input : obj)?.[sampleKeys[f.dataset.key]];
      f.disabled = typeof value!=='string';
      f.value = f.disabled ? '' : value;
    }
  };
  for (const f of fields) f.oninput = () => {
    const obj = JSON.parse(contextField.value);
    (tools ? obj.input : obj)[sampleKeys[f.dataset.key]] = f.value;
    contextField.value = JSON.stringify(obj,null,2);
    invalidate();
  };
  function insert(text,wrap=false) {
    const {selectionStart:a,selectionEnd:b} = code;
    const selected = code.value.slice(a,b);
    code.setRangeText(wrap ? text+'('+selected+')' : text,a,b,'end');
    code.focus();
    if (wrap && !selected) code.selectionEnd = code.selectionStart = a+text.length+1;
    invalidate();
  }
  function refs(items) {
    const list = get('refs');
    list.replaceChildren();
    for (const r of items) {
      const el = document.createElement(code ? 'button' : 'div');
      el.textContent = r.path+' · '+r.type+(r.availability==='conditional' ? ' · May be missing' : '');
      if (code) el.onclick = () => insert(r.path);
      list.append(el);
    }
  }
  refs(st.inputs.filter(f=>f.name).map(f=>({path:/^[a-zA-Z_]\w*$/.test(f.name) ? 'input.'+f.name : 'input['+JSON.stringify(f.name)+']',type:f.type})));
  if (tools) studioPost('inspect',{definition:def,node_id}).then(r => {
    if (!d.open) return;
    if (r.ok) refs(r.data.references);
    get('info').textContent = r.ok ? 'References · '+(r.data.used_references.join(', ') || 'None') : 'Only input fields are shown. '+errorOf(r).message;
  });
  if (code) {
    const catalog = tools ? api('GET',studioBase+'functions',{log:false})
      : fetchAllPages('/api/v1/functions',100).then(({res,items}) => res.ok ? {ok:true,data:{items}} : res);
    catalog.then(r => {
      if (!d.open) return;
      const list = get('functions'), filter = get('search');
      if (!r.ok) { list.textContent = errorOf(r).message; return; }
      filter.oninput = () => {
        list.replaceChildren();
        for (const f of r.data.items) {
          const label = f.signature || f.function_id;
          if (!(label+' '+f.function_id+' '+JSON.stringify(f.parameters)).toLowerCase().includes(filter.value.toLowerCase())) continue;
          const btn = document.createElement('button');
          btn.textContent = label+(f.preview_supported===false ? ' · Requires execution' : '');
          btn.onclick = () => {
            const note = functionDocNote(f.function_id);
            get('example').textContent = [note?.summary,note?.example && 'Example '+note.example].filter(Boolean).join(' · ') || label;
            insert(f.function_id,true);
          };
          list.append(btn);
        }
        if (!list.children.length) list.textContent = 'No matching functions';
      };
      filter.oninput();
    });
    get('apply').onclick = () => {
      const raw = code.value.trim().replace(/^\$\{([\s\S]*)\}$/, '$1').trim();
      if (!raw || !input.isConnected || wb.active!==tab) return toast('Check the expression and target field.','warn');
      builderEnableDc1(st);
      input.value = raw;
      input.dispatchEvent(new Event('input',{bubbles:true}));
      d.close();
    };
  }
  if (tools) get('pin').onclick = () => {
    let ctx;
    try { ctx=JSON.parse(contextField.value); } catch { output.textContent='Check context JSON'; return; }
    const object = x=>x && typeof x==='object' && !Array.isArray(x);
    if (!object(ctx) || Object.keys(ctx).some(k=>!['input','run','nodes','loop','parallel','subflow'].includes(k) || !object(ctx[k]))) {
      output.textContent='Each context root must be an object.'; return;
    }
    const instant = get('instant').value.trim();
    if ((!instant && clock==='scheduled') || (instant && (!Number.isFinite(Date.parse(instant)) || !/(Z|[+-]\d\d:\d\d)$/i.test(instant)))) {
      output.textContent='Provide an offset-aware ISO timestamp'; return;
    }
    tab.studioSample = {...sample,modified:true,context:ctx,clocks:{...sample?.clocks,[clock]:instant}};
    delete st.testCtx;
    const bar = $('.studio-toolbar');
    if (bar) bar.outerHTML=studioToolbar(st);
    studioRecord();
    get('pin').textContent='Applied to this workspace';
  };
  get('run').onclick = async () => {
    get('jump')?.remove();
    let data;
    try { data = JSON.parse(get('context').value); }
    catch { output.textContent = 'Context JSON is invalid'; return; }
    const instant = get('instant').value.trim();
    if (clock==='scheduled' && !instant) { output.textContent = 'Enter a scheduled time, e.g. 2027-01-01T08:00:00+08:00'; return; }
    const body = {instant:instant || new Date().toISOString()};
    if (tools) body.context = data;
    else body.input = data;
    if (code) {
      const raw = code.value.trim();
      if (!raw) { output.textContent = 'Enter an expression.'; return; }
      body.expression = raw.startsWith('${') ? raw : '${'+raw+'}';
      body.timezone = st.meta.expression_timezone || 'UTC';
      if (tools && expected) body.schema = expected;
      else if (tools && BUILDER_INPUT_TYPES.includes(expectedType)) body.schema = {type:expectedType};
    } else {
      Object.assign(body,{definition:def,node_id});
      if (block.kind==='response') body.template = def.nodes.find(n=>n.node_id===node_id).config;
    }
    const ticket = ++revision;
    output.textContent = 'Evaluating…';
    const r = await api('POST',tools ? studioBase+'preview' : '/api/v1/functions/preview',{body,log:false});
    if (!d.open || ticket!==revision) return;
    if (!r.ok) {
      const err = errorOf(r);
      output.textContent = err.code+' · '+err.message+'\n'+JSON.stringify(err.details,null,2);
      return;
    }
    const v = r.data;
    const target = !code && ['if','case'].includes(block.kind) ? v.value?.target : null;
    if (target) {
      const jump = document.createElement('button');
      jump.className='btn sm';
      jump.textContent='Matched  '+v.value.port+' → '+target;
      jump.onclick=()=>{ d.close(); if (!builderFocusNode(target)) toast('Reached  '+target); };
      output.before(jump);
      jump.dataset.jump='';
    }
    output.textContent = (v.type || typeof v.value)+(v.matches_schema==null ? '' : v.matches_schema ? ' · Schema matches' : ' · Schema mismatch')+
      '\n'+JSON.stringify(v.value,null,2)+(v.schema_errors?.length ? '\n'+JSON.stringify(v.schema_errors,null,2) : '')+
      '\n\n'+(v.instant || body.instant);
  };
}

function studioBoundary(b) {
  const text = {
    response:'Response sent · Remaining steps continue in the background',
    if:'End condition · Branches merge', case:'Branches merge',
    loop:'End loop · Continue', parallel:'Parallel branches · Join', subflow:'End subflow'
  }[b.kind];
  if (!text) return '';
  const lines = [];
  for (const {slot,arr} of builderChildLists(b)) {
    const label = b.cases?.find(c=>'case:'+c.id===slot)?.case_id ||
      b.branches?.find(c=>'branch:'+c.id===slot)?.branch_id || slot;
    lines.push(esc(label)+' → '+(arr.map(x=>esc(x.node_id)+(x.kind==='response' ? ' (response)' : '')).join(' → ') || 'Continue'));
  }
  return `<div class="studio-boundary"><div>${lines.join('<br>')}</div>${text}</div>`;
}

function studioTrace(block) {
  const sample = wb.active?.studioSample;
  if (!sample || sample.modified) return '';
  const execution = sample.execution;
  const hit = execution?.node_id === block.node_id;
  const recorded = sample.context.nodes?.[block.node_id];
  if (!hit && !recorded) return '';
  const label = hit ? [execution.status,execution.scope_key,'Attempt  '+execution.attempt+' '].join(' · ') : 'Output recorded';
  const result = hit ? execution.output : recorded.output;
  const port = ['if','case'].includes(block.kind) ? result?.port : null;
  return `<span class="badge">historical  · ${esc(label)}${port ? ' → '+esc(port) : ''}</span>`;
}

function studioEditDefinition(tab) {
  const {def,warnings} = builderBuild(tab.builder);
  const d = studioDialog('Current workflow · Edit JSON',`
    <p class="hint">Local changes only. If conversion fails, your blocks and input text are preserved.</p>
    <textarea autofocus class="input mono" rows="20" spellcheck="false" aria-label="Current task definition">${esc(JSON.stringify(def,null,2))}</textarea>
    <p class="hint" role="status">${esc(warnings.join(' · '))}</p>
    <button class="btn primary" data-apply>Apply to blocks</button>`);
  d.style.width = 'min(860px,96vw)';
  const field = d.querySelector('textarea');
  d.querySelector('[data-apply]').onclick = () => {
    try {
      const value = JSON.parse(field.value);
      if (equalJson(value,def)) { d.close(); return; }
      const model = builderFromDefinition(value);
      if (warnings.length && !confirm('Generated JSON contains warnings. Uncompiled fields may be lost. Apply anyway?')) return;
      if (tab!==wb.active) return;
      if (value.task_id!==def.task_id) delete tab.studioSample;
      tab.builder = model;
      d.close();
      markBuilderDirty();
      renderBuilderForm();
      updateBuilderPreview();
    } catch(e) {
      d.querySelector('[role=status]').textContent = 'Cannot apply changes. Original blocks preserved.'+e.message;
    }
  };
}
