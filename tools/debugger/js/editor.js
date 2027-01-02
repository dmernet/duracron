'use strict';
function canonical(v){
  if(Array.isArray(v))return v.map(canonical);
  if(v&&typeof v==='object')return Object.fromEntries(Object.keys(v).sort().map(k=>[k,canonical(v[k])]));
  return v;
}
const equalJson=(a,b)=>JSON.stringify(canonical(a))===JSON.stringify(canonical(b));
function problemsFor(d){
  const errors=[];
  if(!d||!Array.isArray(d.nodes)||!Array.isArray(d.edges))return ['Expected nodes and edges arrays'];
  for(const k of ['task_id','version','entry_node_id'])if(!d[k])errors.push('Missing '+k);
  const ids=new Set();
  for(const n of d.nodes){
    if(!n?.node_id||!n.node_type)errors.push('Missing node_id or node_type');
    else if(ids.has(n.node_id))errors.push('Duplicate node_id '+n.node_id);
    else ids.add(n.node_id);
    if(n?.node_type==='method'){
      const c=n.config;
      if(!c?.method_id||!c.method_version)errors.push('Missing method reference in '+n.node_id);
      else if(wb.methods.length&&!wb.methods.some(m=>m.method_id===c.method_id&&m.version===c.method_version))errors.push('Warning: method not loaded '+c.method_id);
    }
  }
  if(!ids.has(d.entry_node_id))errors.push('Missing entry node');
  for(const e of d.edges)if(!ids.has(e?.source)||!ids.has(e?.target))errors.push('Dangling edge '+e?.source+' → '+e?.target);
  return errors;
}
function enhanceJson(ta){
  if(ta.dataset.enhanced)return;
  ta.dataset.enhanced='1';
  const tools=document.createElement('div');
  tools.className='row wrap gap-6 jsonTools';
  tools.innerHTML='<button type="button" class="btn sm">Find</button><button type="button" class="btn sm">Format</button><button type="button" class="btn sm">Fold preview</button><button type="button" class="btn sm">Complete</button><span class="small"></span>';
  const gutter=document.createElement('pre'),wrap=document.createElement('div'),fold=document.createElement('div');
  wrap.className='editorLines';gutter.setAttribute('aria-hidden','true');
  ta.before(tools,wrap,fold);wrap.append(gutter,ta);
  const [find,fmt,previewBtn,suggest]=$$('button',tools);
  const status=$('span',tools);
  const check=()=>{
    gutter.textContent=Array.from({length:ta.value.split('\n').length},(_,i)=>i+1).join('\n');
    gutter.scrollTop=ta.scrollTop;
    try{if(ta.value.trim())JSON.parse(ta.value);status.textContent='';}
    catch(e){
      const pos=Number(e.message.match(/position (\d+)/)?.[1]??ta.value.length);
      const lines=ta.value.slice(0,pos).split('\n');
      status.textContent='Invalid JSON · line '+lines.length+', column '+(lines.at(-1).length+1);
      status.onclick=()=>{ta.focus();ta.setSelectionRange(pos,pos+1);};
    }
  };
  check();ta.addEventListener('input',check);ta.onscroll=()=>gutter.scrollTop=ta.scrollTop;
  const insert=text=>{ta.focus();if(!document.execCommand('insertText',false,text)){ta.setRangeText(text,ta.selectionStart,ta.selectionEnd,'end');ta.dispatchEvent(new Event('input',{bubbles:true}));}};
  fmt.disabled=suggest.disabled=ta.readOnly;
  fmt.onclick=()=>{try{const v=JSON.stringify(JSON.parse(ta.value),null,2);ta.select();insert(v);}catch{check();}};
  find.onclick=()=>{const q=prompt('Find text');if(!q)return;let i=ta.value.indexOf(q,ta.selectionEnd);if(i<0)i=ta.value.indexOf(q);if(i<0)return toast('No matches','warn');ta.focus();ta.setSelectionRange(i,i+q.length);ta.scrollTop=(ta.value.slice(0,i).split('\n').length-2)*parseFloat(getComputedStyle(ta).lineHeight);};
  suggest.onclick=()=>{
    const choices=['task_id','version','entry_node_id','nodes','edges','node_id','node_type','config','method_id','method_version','inputs',...Object.keys(NODE_TYPE_LABELS),...wb.methods.flatMap(m=>[m.method_id,m.version])];
    const select=document.createElement('select');select.className='select sm';select.add(new Option('Choose…',''));
    for(const k of new Set(choices))select.add(new Option(k,k));
    tools.append(select);select.focus();select.onchange=()=>{if(select.value)insert(JSON.stringify(select.value));select.remove();};
  };
  previewBtn.onclick=()=>{
    if(fold.childNodes.length){fold.replaceChildren();wrap.hidden=false;previewBtn.textContent='Fold preview';return;}
    try{
      const tree=(v,key)=>v&&typeof v==='object'?`<details><summary>${esc(key)} · ${Object.keys(v).length}</summary>${Object.entries(v).map(([k,x])=>tree(x,k)).join('')}</details>`:`<div>${esc(key)} · ${esc(JSON.stringify(v))}</div>`;
      fold.innerHTML=tree(JSON.parse(ta.value),'JSON');wrap.hidden=true;previewBtn.textContent='Back to text';
    }catch{check();}
  };
}
new MutationObserver(records=>{
  for(const r of records)for(const el of r.addedNodes)if(el.nodeType===1&&el.isConnected){
    for(const ta of $$('#apiBody,#whBody,#runInput,#nodeTestInputs,#taskJson',el))enhanceJson(ta);
  }
}).observe(document.body,{childList:true,subtree:true});

function draftKey(t){return storageKey('draft',':'+t.id);}
function forgetDraft(t){clearTimeout(t.autosave);writeStore(draftKey(t));t.revision=null;}
function storeDraft(t){
  if(!profile().recovery||!t.dirty||!wb.tabs.includes(t))return;
  const prior=readStore(draftKey(t));
  if((prior?.revision??null)!==(t.revision??null)){
    storageWarning();
    if(confirm('Draft changed in another window. Open your text as a new copy?'))openTab('task',['create',null,null,uid()],{label:'Recovered copy',raw:t.raw});
    return;
  }
  const revision=uid();
  if(writeStore(draftKey(t),{identity:t.identity,baseDefinition:t.base,rawText:t.raw,savedAt:Date.now(),revision}))t.revision=revision;
}
function taskPanel({initialText,title,subtitle,body,onMount}){
  const t=wb.active,root=$('#view');
  root.innerHTML=`<div class="page-head"><div><h2>${esc(title)}</h2><div class="muted">${esc(subtitle)}</div></div><div class="row wrap gap-6"><button class="btn" id="bindings">Bindings</button><button class="btn" id="compareTask">Compare</button><button class="btn primary" id="graphToggle">Graph</button></div></div><div id="taskGraph" hidden></div><div id="taskPanel">${body}</div>`;
  const box=$('#taskPanel'),ta=$('#taskJson'),graph=$('#taskGraph');
  ta.value=initialText;t.base=JSON.parse(initialText);
  const draft=readStore(draftKey(t));
  if(!ta.readOnly && typeof draft?.rawText==='string'){
    t.revision=draft.revision;
    if(!equalJson(t.base,draft.baseDefinition))showDifference(draft.baseDefinition,t.base);
    if(confirm('Recover local draft saved '+new Date(draft.savedAt).toLocaleString()+'?')){
      ta.value=draft.rawText;t.base=draft.baseDefinition;t.dirty=true;
    }else if(confirm('Discard saved recovery data?'))forgetDraft(t);
  }
  if(typeof t.raw==='string'){ta.value=t.raw;t.dirty=true;}
  t.validation=null;
  function validate(){
    let d;
    try{d=JSON.parse(ta.value);t.problems=problemsFor(d);}
    catch(e){t.problems=['Invalid JSON · '+(e.message.match(/line \d+ column \d+/)?.[0]||'check syntax')];}
    if(!wb.tabs.includes(t))return;
    if(!graph.hidden){
      if(t.problems.some(x=>!x.startsWith('Warning'))){
        if(!$('.stale',graph))graph.insertAdjacentHTML('afterbegin','<p class="stale">Stale preview · check Problems</p>');
        graph.inert=true;
      }else {graph.inert=false;drawGraph(graph,d,[],t,ta);}
    }
    renderNetDock();
  }
  ta.addEventListener('input',()=>{
    t.raw=ta.value;t.dirty=true;
    if(profile().recovery===undefined){profile().recovery=confirm('Save local Task recovery data in plaintext? Definitions may contain secrets.');savePrefs();}
    clearTimeout(t.validation);t.validation=setTimeout(validate,300);
    clearTimeout(t.autosave);t.autosave=setTimeout(()=>storeDraft(t),500);tabBar();
  });
  ta.addEventListener('blur',()=>storeDraft(t));
  $('#graphToggle').onclick=e=>{graph.hidden=!graph.hidden;box.hidden=!graph.hidden;e.target.textContent=graph.hidden?'Graph':'Back to Task';validate();};
  $('#compareTask').onclick=()=>{const v=prompt('Compare saved version with version');if(v)openTab('compare',['task',[t.base.task_id,t.base.version],[t.base.task_id,v]],{label:'Version comparison'});};
  $('#bindings').onclick=async()=>{
    const id=t.base.task_id;if(!id)return;
    const lists=await Promise.all(['routes','schedules'].map(type=>fetchAllPages('/'+type+'?task_id='+encodeURIComponent(id))));
    inspect(lists.map((r,i)=>`<h3>${i?'Schedules':'Routes'}</h3>${r.partial?'Partial · Retry via Bindings':''}${r.items.map(x=>`<p>${esc(x.name||x.schedule_id||x.route_id)} @ ${esc(x.task_version||'unbound')}</p>`).join('')||'None'}`).join(''));
  };
  validate();tabBar();onMount(box,()=>closeTab(t.id));
  return {body:box};
}
function showDifference(a,b){
  inspect('<h3>Definition changed</h3>'+jsonBlock(mask(diffJson(a,b)),'tall'));
}
async function checkDraft(t,v){
  if(v.task_id!==t.identity[1]||v.version!==t.identity[2]){toast('Use a new draft to change ID or version','warn');return false;}
  const r=await api('GET',taskPath(t.identity.slice(1)));
  if(r.ok&&r.data.status==='draft'&&equalJson(t.base,r.data.definition))return true;
  showDifference(t.base,r.data?.definition);
  if(confirm('Remote version changed or unavailable. Open as new version?')){
    const version=prompt('New version');
    if(version)openTab('task',['create',null,null,uid()],{label:'New version',raw:JSON.stringify({...v,version},null,2)});
  }
  return false;
}
