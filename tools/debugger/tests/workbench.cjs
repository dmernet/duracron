// Optional Node integration runner: node tests/workbench.cjs (requires linkedom).
const {parseHTML}=require('linkedom');
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
process.chdir(__dirname+'/..');
const {document,window}=parseHTML(fs.readFileSync('index.html','utf8'));
const store=new Map(),calls=[],errors=[];
const localStorage={getItem:k=>store.get(k)??null,setItem:(k,v)=>store.set(k,v),removeItem:k=>store.delete(k)};
const definition=JSON.parse(fs.readFileSync('../examples/tasks/loop_items.json','utf8'));
const db={db:'business',editable:true,table:'items',type:'table',schema_revision:'s',columns:[{name:'id',type:'INTEGER',pk:true},{name:'qty',type:'INTEGER'}],column_names:['id','qty'],rows:[[1,9],[2,2]],edits:[1,2].map(i=>({row_id:String(i),revision:'r',binary:[]})),total:2};
let override;
async function fake(url,opts){
  const path=new URL(url).pathname;
  calls.push({url,...opts});
  if(override){const res=await override(path,opts);if(res)return res;}
  let data={items:[],total:0};
  if(path==='/debug/db/tables')data={tables:[{name:'items',type:'table',rows:2}],editable:url.endsWith('business')};
  if(path==='/debug/db/tables/items')data=db;
  if(path.startsWith('/tasks/')&&path.includes('/versions/'))data={status:'draft',definition};
  if(path==='/runs/one')data={run_id:'one',task_id:definition.task_id,task_version:definition.version,status:'success'};
  if(path==='/runs/one/nodes')data={items:[{execution_id:'e',node_id:'start',status:'success',attempt:1}],total:1};
  return Response.json({data,success:true,error:null});
}
const noop=()=>{};
window.HTMLTextAreaElement.prototype.select=noop;window.scrollTo=noop;window.HTMLElement.prototype.scrollTo=noop;
window.HTMLElement.prototype.scrollIntoView=noop;
const ctx=vm.createContext({window,document,localStorage,console,fetch:fake,crypto,URL,URLSearchParams,Blob,Response,AbortController,TextEncoder,TextDecoder,Event:window.Event,MutationObserver:window.MutationObserver,requestAnimationFrame:fn=>fn(),setTimeout,clearTimeout,setInterval:noop,clearInterval,innerWidth:1440,innerHeight:900,confirm:()=>false,prompt:()=>null,navigator:{},performance,structuredClone});
const run=s=>vm.runInContext(s,ctx),wait=()=>new Promise(r=>setTimeout(r,20));
process.on('unhandledRejection',e=>{if(e.constructor.name!=='ExpiredRequest'){console.error(e);errors.push(e);}});
let count=0;
function check(ok,label){assert.ok(ok,label);console.log('PASS',label);count++;}
(async()=>{
  store.set('duracron_debug_console',JSON.stringify({baseUrl:'http://localhost:8000',rememberToken:true,token:'fake',theme:'light'}));
  for(const el of document.querySelectorAll('script[src]'))vm.runInContext(fs.readFileSync(el.getAttribute('src'),'utf8'),ctx,{filename:el.getAttribute('src')});
  if(!run('wb.active'))document.dispatchEvent(new window.Event('DOMContentLoaded'));
  check(run("state.token==='fake'&&wb.profiles.length===1&&state.theme==='light'"),'A01 legacy migration');
  await run('testConnection()');await wait();
  check(run('state.connected')&&calls[0].headers.Authorization===undefined&&calls[2].headers.Authorization==='Bearer fake','A01 probes and authorization');
  run("profile().kind='Production'");
  const before=calls.length;
  await run("Promise.all([request('GET','/webhooks/x'),request('POST','/debug/db/business/edit'),request('GET','/tasks',{custom:true}),request('POST','/debug/db/query')])");
  check(calls.length===before+1,'A03 locked request policy');
  run("profile().kind='Local'");
  for(const view of run('Object.keys(VIEW_RENDERERS)')){
    run('setView('+JSON.stringify(view)+')');await wait();
    check(run("document.querySelectorAll('#view').length===1&&$('#view').children.length>0"),'sidebar '+view);
  }
  run("openTaskEditor({mode:'create'})");await wait();
  run("$('#taskJson').value='{';$('#taskJson').dispatchEvent(new Event('input',{bubbles:true}));");
  const id=run('wb.active.id');
  for(let i=0;i<20;i++){run("setView('tasks')");await wait();run("activateTab('"+id+"')");}
  check(run("$('#taskJson').value==='{'&&wb.active.dirty"),'A04 retained invalid buffer over 20 switches');
  run("openRunDrawer('one')");await wait();
  run("document.querySelector('[data-run-tab=graph]').click()");
  check(run("document.querySelectorAll('#runGraph [data-node]').length")===definition.nodes.length,'B01 run graph');
  for(const f of ['parallel_fanout','if_case_routing','loop_items','subflow_parent']){
    const data=JSON.parse(fs.readFileSync('../examples/tasks/'+f+'.json','utf8'));
    check(run('graphPositions('+JSON.stringify(data)+').size')===data.nodes.length,'B01 '+f);
  }
  run("setView('database');$('[data-db-select=business]').click()");await wait();
  run("$('[data-sort=\"1\"]').click()");
  check(run("$('[data-db-row]').dataset.rowIndex==='1'"),'C02 original index after sorting');
  run("editCell($('[data-cell]'));$('[data-cell] textarea').value='5';$('[data-cell] button').click()");await wait();
  const inline=calls.find(c=>c.url.includes('/debug/db/business/tables/items/rows/2'));
  check(inline&&inline.method==='PATCH'&&JSON.parse(inline.body).revision==='r','C02 mutation uses original row id');
  check(run("!!$('[data-db-edit=\"delete\"]')&&!!$('[data-db-edit=\"rename_table\"]')&&!!$('[data-db-edit=\"drop_table\"]')&&!!$('[data-db-edit=\"add_column\"]')"),'C03 database business mode exposes table and row actions');
  run("document.querySelector('[data-db-subtab=schema]').click()");
  check(run("!!document.querySelector('[data-db-edit=\"edit_column\"]')&&!!document.querySelector('[data-db-edit=\"drop_column\"]')"),'C03 database schema tab exposes column actions');
  run("document.querySelector('[data-db-edit=\"drop_column\"]').click()");await wait();
  run("document.querySelector('#modalRoot [data-ok]').click()");await wait();await wait();
  check(calls.some(c=>c.method==='DELETE'&&c.url.endsWith('/debug/db/business/tables/items/columns/qty?schema_revision=s')),'C03 column drop uses schema_revision');
  run("document.querySelector('[data-db-subtab=data]').click()");
  for(let i=0;i<20&&!run("!!document.querySelector('[data-db-edit=\"delete\"]')");i++)await wait();
  run("document.querySelector('[data-db-edit=\"delete\"]').click()");await wait();
  run("document.querySelector('#modalRoot [data-ok]').click()");await wait();await wait();
  check(calls.some(c=>c.method==='DELETE'&&c.url.endsWith('/debug/db/business/tables/items/rows/2?revision=r')),'C03 database row delete uses REST endpoint');
  check(run("!JSON.stringify(mask({a:{API_Key:'hidden'},token:'hidden'})).includes('hidden')"),'A08 recursive masking');
  check(run("diffJson({a:0,b:false,c:null},{a:1,b:true}).length===3"),'B04 distinct falsy values');
  const unlocked=run('profile().kind="Production";wb.until=Date.now()+2000;!policy("POST","/tasks").blocked');
  check(unlocked&&run('wb.until=Date.now()-1;policy("POST","/tasks").blocked'),'A03 unlock expiry');
  run('profile().kind="Local"');
  let finish;
  override=async path=>path==='/tasks'?new Promise(resolve=>finish=resolve):null;
  const owner=run('wb.active.id');
  const pending=run("request('POST','/tasks',{body:{}})");
  check(!(await run("request('POST','/tasks',{body:{}})")).ok&&run('!switchProfile(wb.id)'),'A07 double submit and profile switch blocked');
  run("setView('methods')");
  finish(Response.json({ok:true}));await wait();
  check(run("state.view==='methods'&&!wb.writes.size"),'A07 view another tab during write');
  run('activateTab("'+owner+'")');check((await pending).ok,'A07 result returned to originating tab');
  const page=Array.from({length:100},(_,i)=>({execution_id:'e'+i,node_id:'loop',scope_key:String(i),attempt:1}));
  let pages=0;
  override=async()=>Response.json({items:pages++? [{execution_id:'last'}]:page,total:101});
  const full=await run("fetchAllPages('/runs/one/nodes')");
  check(full.items.length===101&&!full.partial,'B02 101 executions across pages');
  override=async()=>Response.json({items:page,total:201});
  check((await run("fetchAllPages('/runs/one/nodes')")).partial,'B02 repeated page detection');
  pages=0;override=async()=>pages++?new Response('',{status:503}):Response.json({items:page,total:101});
  const partial=await run("fetchAllPages('/runs/one/nodes')");
  check(partial.partial&&partial.items.length===100,'B02 partial data retained');
  override=null;
  run("openTaskEditor({mode:'edit',taskId:'loop_items',version:'1.0.0'})");await wait();
  run("profile().recovery=true;$('#taskJson').value='{';$('#taskJson').dispatchEvent(new Event('input',{bubbles:true}));storeDraft(wb.active)");
  check(run("readStore(draftKey(wb.active)).rawText==='{'"),'A05 invalid draft recovery');
  run("$('#taskJson').value=JSON.stringify(wb.active.base);wb.active.base={}");
  const first=calls.length;
  await run('wb.active.save()');
  check(!calls.slice(first).some(c=>c.method==='PUT'),'A05 conflicting PUT suppressed');
  const original=localStorage.setItem;
  localStorage.setItem=()=>{throw Error('quota');};
  check(!run("writeStore('fixture',{})")&&run("!!$('#storageWarning').textContent"),'A06 quota warning');
  localStorage.setItem=original;
  run("setView('database')");
  override=async p=>p==='/debug/db/business/tables/items/rows/2'?Response.json({error:{message:'stale'}},{status:409}):null;
  run("editCell($('[data-cell]'));$('[data-cell] textarea').value='17';$('[data-cell] button').click()");await wait();
  check(run("$('[data-cell] textarea').value==='17'&&!!$('[data-cell] [role=alert] button')"),'C02 conflict retains proposed value');
  override=async()=>new Response('',{status:403});
  await run("request('GET','/api/v1/stats')");
  check(run("state.connected"),'C04 feature 403 stays local');
  override=async()=>new Response('',{status:401});
  await run("request('GET','/tasks')");
  check(run("!state.connected"),'C04 management 401 disconnects');
  const priorMethods=run('wb.methods');
  override=null;run("state.connected=true;state.reachable=true;state.token='fake';state.conn.readyOk=true;state.conn.authOk=true");
  run("setView('docs')");await wait();await wait();
  check(run("state.view==='docs'&&!!document.getElementById('doc-block-method')&&!!document.getElementById('doc-method-core-log')&&!!document.getElementById('doc-method-core-http-request')"),'D01 Node Docs renders block and method entries');
  run("openNodeDocs('doc-method-core-log')");await wait();
  check(run("state.view==='docs'&&document.querySelector('.docs-toc a[data-doc-link=\"doc-method-core-log\"]').classList.contains('active')"),'D01 Node Docs anchor navigation marks active entry');
  run("openTab('builder',[uid()],{builder:builderTemplateLog(),label:'Test Build'})");await wait();await wait();
  run("wb.methods=[{method_id:'core.log',version:'1.0.0',status:'available',name:'Log',description:'Write a structured log line',side_effect:false,timeout:5,input_schema:{type:'object',required:['message'],properties:{message:{type:'string'}}},output_schema:{type:'object'}}];renderBuilderForm();updateBuilderPreview();");
  check(run("!!document.querySelector('#builderHelp')&&!!document.querySelector('#builderHelpBody')&&document.querySelector('#builderHelpToggle').textContent==='Hide help'"),'D02 Task Builder renders node help panel');
  run("document.querySelector('#builderHelpToggle').click()");
  check(run("document.querySelector('.builder-layout').classList.contains('help-collapsed')&&document.querySelector('#builderHelp').hidden===true&&document.querySelector('#builderHelpToggle').textContent==='Show help'"),'D02 help panel collapses and hides');
  run("document.querySelector('#builderHelpToggle').click()");await wait();
  check(run("!document.querySelector('.builder-layout').classList.contains('help-collapsed')&&document.querySelector('#builderHelp').hidden===false"),'D02 help panel reopens');
  run("(()=>{const el=document.querySelector('#builderForm .builder-step .builder-nodeid');el.dispatchEvent(new window.Event('focusin',{bubbles:true}));})()");
  check(run("document.querySelector('#builderHelpSub').textContent.includes('core.log')&&!!document.querySelector('#builderHelpBody #doc-method-core-log')&&document.querySelector('#builderForm .builder-step').classList.contains('help-active')"),'D02 focusing a node jumps help panel to its docs');
  check(run("!!document.querySelector('[data-action=\"test-node\"]')&&!document.querySelector('[data-action=\"test-node\"]').disabled"),'D02 method block exposes enabled Test node action');
  run("document.querySelector('[data-action=\"test-node\"]').click()");await wait();
  check(run("!!document.querySelector('#builderNodeTestInputs')&&document.querySelector('#builderNodeTestInputs').value.includes('input.message')&&document.querySelector('#builderNodeTestContext').value.includes('message')"),'D02 builder node test prefills inputs and context');
  let savedDraft=false, nodeTestBody=null;
  override=async(path,opts)=>{
    if(path==='/tasks'&&opts.method==='POST'){savedDraft=true;return Response.json({success:true,error:null,data:{task_id:'my_log_task',version:'1.0.0'}});}
    if(path==='/api/v1/tasks/my_log_task/versions/1.0.0/nodes/log/test'){nodeTestBody=JSON.parse(opts.body);return Response.json({success:true,error:null,data:{status:'success',output:{logged:true,message:'hi',level:'info'},duration_ms:2,logs:[]}});}
    return null;
  };
  run("document.querySelector('#builderNodeTestRun').click()");
  for(let i=0;i<40&&!run("document.querySelector('#builderNodeTestMsg')?.textContent.includes('Node test result')");i++)await wait();
  check(savedDraft&&nodeTestBody&&nodeTestBody.inputs.message.$ref==='input.message'&&nodeTestBody.context.input.message==='','D02 builder node test saves draft and calls engine with inputs and context');
  check(run("document.querySelector('#builderNodeTestMsg').textContent.includes('Node test result: success')&&!!document.querySelector('#builderNodeTestResult .json')"),'D02 builder node test shows result');
  override=null;
  run("document.querySelector('#modalRoot [data-cancel]')?.click()");
  run('wb.methods='+JSON.stringify(priorMethods));
  // D03 — Functions reference page
  const fnItems=[
    {function_id:'string.trim',provider_id:'core',provider_type:'builtin',provider_version:'1.0.0',version:'1.0.0',status:'available',signature:'string.trim(text)',parameters:[{name:'text',schema:{type:'string'}}],return_schema:{type:'string'},errors:['FUNCTION_ARGUMENT_INVALID'],examples:[{args:['  hi  '],result:'hi'}]},
    {function_id:'acme.slugify',provider_id:'acme',provider_type:'plugin',provider_version:'1.2.0',version:'1.0.0',status:'available',signature:'acme.slugify(text)',parameters:[{name:'text',schema:{type:'string'}}],return_schema:{type:'string'},errors:[],examples:[{args:['Hello World'],result:'hello-world'}]}
  ];
  let fnPreviewBody=null;
  override=async(path,opts)=>{
    if(path==='/api/v1/functions'&&opts.method==='GET')return Response.json({success:true,error:null,data:{items:fnItems,total:fnItems.length}});
    if(path==='/api/v1/functions/preview'&&opts.method==='POST'){fnPreviewBody=JSON.parse(opts.body);return Response.json({success:true,error:null,data:{value:'hi'}});}
    return null;
  };
  run("setView('overview');openFunctionsPage('doc-fn-string-trim')");await wait();
  for(let i=0;i<30&&!run("document.querySelectorAll('[data-fn-entry]').length>0&&!!document.querySelector('#doc-fn-string-trim .fn-signature')&&document.querySelector('#doc-fn-string-trim .fn-signature').textContent.includes('string.trim(text)')");i++)await wait();
  check(run("state.view==='functions'&&wb.functionsLoaded===true&&document.querySelectorAll('[data-fn-entry]').length===87"),'D03 Functions page renders 86 built-ins and discovered plugin functions');
  check(run("!!document.getElementById('doc-fn-string-trim')&&!!document.querySelector('#doc-fn-string-trim [data-fn-try]')&&document.querySelector('#doc-fn-string-trim .fn-signature').textContent.includes('string.trim(text)')"),'D03 built-in function entry shows signature and Try it');
  check(run("!!document.getElementById('doc-fn-acme-slugify')&&!document.querySelector('#doc-fn-acme-slugify [data-fn-try]')&&document.getElementById('doc-fn-acme-slugify').textContent.includes('acme@1.2.0')&&!document.getElementById('functionsTocPluginGroup').hidden&&document.querySelectorAll('#functionsTocPlugin a').length===1"),'D03 plugin function renders without Try it and joins TOC');
  check(run("document.querySelector('.docs-toc a[data-doc-link=\"doc-fn-string-trim\"]').classList.contains('active')"),'D03 opening with anchor highlights TOC entry');
  run("(()=>{const s=document.querySelector('#functionsSearch');s.value='slugify';s.dispatchEvent(new window.Event('input',{bubbles:true}));})()");
  check(run("Array.from(document.querySelectorAll('[data-fn-entry]')).filter(el=>!el.hidden).length===1&&document.getElementById('functionsSearchStatus').textContent==='1 matching function'&&document.getElementById('doc-fn-string-trim').hidden===true"),'D03 search filters entries and updates match count');
  run("(()=>{const s=document.querySelector('#functionsSearch');s.value='';s.dispatchEvent(new window.Event('input',{bubbles:true}));})()");
  run("document.querySelector('#doc-fn-string-trim [data-fn-try]').click()");
  for(let i=0;i<20&&!run("document.querySelector('#doc-fn-string-trim [data-fn-result]').textContent.includes('value')");i++)await wait();
  check(fnPreviewBody&&fnPreviewBody.expression==='${string.trim("  hi  ")}'&&fnPreviewBody.timezone==='UTC'&&fnPreviewBody.instant==='1970-01-01T00:00:00+00:00'&&run("document.querySelector('#doc-fn-string-trim [data-fn-result]').textContent==='value  \"hi\"'"),'D03 Try it previews the descriptor example');
  override=null;
  // D04 — Task Builder dc1 expressions and functions
  run("openTab('builder',[uid()],{builder:builderTemplateLog(),label:'DC1 Build'})");await wait();await wait();
  run("wb.methods=[{method_id:'core.log',version:'1.0.0',status:'available',name:'Log',description:'Write a structured log line',side_effect:false,timeout:5,input_schema:{type:'object',required:['message'],properties:{message:{type:'string'}}},output_schema:{type:'object'}}];renderBuilderForm();updateBuilderPreview();");
  check(run("!!document.querySelector('[data-meta-check=\"dc1\"]')&&!document.querySelector('[data-meta-check=\"dc1\"]').checked&&!document.querySelector('#bfExprClock')"),'D04 Task info starts with dc1 disabled');
  run("(()=>{const el=document.querySelector('[data-meta-check=\"dc1\"]');el.checked=true;el.dispatchEvent(new window.Event('change',{bubbles:true}));})()");
  check(run("builderCurrent().meta.dc1===true&&!!document.querySelector('#bfExprTz')&&!!document.querySelector('#bfExprClock')"),'D04 enabling dc1 reveals timezone and clock');
  run("(()=>{const el=document.querySelector('#bfExprClock');const opts=Array.from(el.options);opts.forEach(o=>o.removeAttribute('selected'));opts[1].setAttribute('selected','');el.dispatchEvent(new window.Event('change',{bubbles:true}));})()");
  run("(()=>{const el=document.querySelector('#bfExprTz');el.value='Asia/Shanghai';el.dispatchEvent(new window.Event('input',{bubbles:true}));})()");
  check(run("builderCurrent().meta.expression_clock==='node_start'&&builderCurrent().meta.expression_timezone==='Asia/Shanghai'"),'D04 expression clock and timezone inputs update Task info');
  run("(()=>{const el=document.querySelector('#builderForm .builder-step [data-prop=\"mode\"]');const opts=Array.from(el.options);opts.forEach(o=>o.removeAttribute('selected'));opts[2].setAttribute('selected','');el.dispatchEvent(new window.Event('change',{bubbles:true}));})()");
  check(run("builderCurrent().blocks[0].inputs[0].mode==='expr'&&!!document.querySelector('#builderForm .builder-step input[data-prop=\"expr\"]')"),'D04 method input switches to ƒ Expression');
  run("(()=>{const el=document.querySelector('#builderForm .builder-step input[data-prop=\"expr\"]');el.value='string.trim(input.name)';el.dispatchEvent(new window.Event('input',{bubbles:true}));})()");
  const built=run("(()=>{const r=builderBuild(builderCurrent());const log=r.def.nodes.find(n=>n.node_id==='log');return {warnings:r.warnings,settings:r.def.settings,inputs:log.config.inputs,summary:builderBlockSummaryHtml(builderCurrent().blocks[0])};})()");
  check(built.settings.expression_language==='dc1'&&built.settings.expression_timezone==='Asia/Shanghai'&&built.settings.expression_clock==='node_start'&&built.inputs.message==='${string.trim(input.name)}'&&built.inputs.data.$ref==='input'&&built.warnings.length===0,'D04 builder emits dc1 settings and expression input');
  check(built.summary.includes('1 expr')&&built.summary.includes('1 $ref'),'D04 method summary counts expression and reference inputs');
  run("(()=>{const el=document.querySelector('#builderForm .builder-step input[data-prop=\"expr\"]');el.value='string.bogus(input.name';el.dispatchEvent(new window.Event('input',{bubbles:true}));})()");
  const probe=run("builderBuild(builderCurrent()).warnings");
  check(probe.some(w=>w.includes('unknown function \"string.bogus\"'))&&probe.some(w=>w.includes('unbalanced brackets')),'D04 builder flags unknown functions and unbalanced expressions');
  run("(()=>{const el=document.querySelector('#builderForm .builder-step input[data-prop=\"expr\"]');el.value='string.trim(input.name)';el.dispatchEvent(new window.Event('input',{bubbles:true}));})()");
  run("document.querySelector('[data-action=\"test-node\"]').click()");await wait();
  check(run("document.querySelector('#builderNodeTestInputs').value.includes('${string.trim(input.name)}')"),'D04 node test prefills dc1 expression inputs');
  run("document.querySelector('#modalRoot [data-cancel]')?.click()");
  const flow=run("(()=>{const st={meta:{task_id:'dc1_flow',name:'DC1 flow',version:'1.0.0',timeout:60,triggers:['api'],dc1:true},inputs:[],blocks:[builderIfBlock({node_id:'check',conditionMode:'expr',conditionExpr:'input.amount > 100'}),builderCaseBlock({node_id:'bucket',expressionMode:'expr',expressionExpr:'string.toLowerCase(input.kind)',cases:[builderCaseRow({case_id:'vip',operator:'eq',valueMode:'json',valueJson:'\"vip\"'})]}),builderLoopBlock({node_id:'each',collectionMode:'expr',collectionExpr:\"string.split(input.csv, ',')\",body:[builderMethodBlock({node_id:'log_item',method_id:'core.log',method_version:'1.0.0',inputs:[builderRow('message','string',true,'literal','x','')]})]})],end:{mode:'auto',rows:[]}};const r=builderBuild(st);const byId={};r.def.nodes.forEach(n=>byId[n.node_id]=n);return {ifExpr:byId.check.config.expression,caseExpr:byId.bucket.config.expression,loopColl:byId.each.config.collection,warnings:r.warnings};})()");
  check(flow.ifExpr==='${input.amount > 100}'&&flow.caseExpr==='${string.toLowerCase(input.kind)}'&&flow.loopColl==="${string.split(input.csv, ',')}"&&flow.warnings.length===0,'D04 If, Case and Loop accept ƒ Expression values');
  const round=run("(()=>{const def={task_id:'dc1_round',name:'DC1 round',version:'1.0.0',input_schema:{type:'object',properties:{name:{type:'string'}},required:['name']},output_schema:{},entry_node_id:'start',trigger_types:['api'],settings:{timeout:30,expression_language:'dc1',expression_timezone:'Asia/Shanghai',expression_clock:'node_start'},nodes:[{node_id:'start',node_type:'start',config:{}},{node_id:'log',node_type:'method',name:'Log it',config:{method_id:'core.log',method_version:'1.0.0',inputs:{message:'${string.toUpperCase(input.name)}',data:{$ref:'input'}}}},{node_id:'end',node_type:'end',config:{}}],edges:[{source:'start',source_port:'out',target:'log',target_port:'in'},{source:'log',source_port:'out',target:'end',target_port:'in'}]};const st=builderFromDefinition(def);const rebuilt=builderBuild(st).def;return {same:equalJson(rebuilt,def),blockMode:st.blocks[0].inputs[0].mode,blockExpr:st.blocks[0].inputs[0].expr,row1:st.blocks[0].inputs[1].mode,dc1:st.meta.dc1,tz:st.meta.expression_timezone,clock:st.meta.expression_clock};})()");
  check(round.same&&round.blockMode==='expr'&&round.blockExpr==='string.toUpperCase(input.name)'&&round.row1==='ref'&&round.dc1===true&&round.tz==='Asia/Shanghai'&&round.clock==='node_start','D04 builder restores dc1 definitions with expression values');
  // D05 — Node Test captured context chain and loop test
  override=null;
  run("(()=>{const st={meta:{task_id:'chain_task',name:'Chain',version:'1.0.0',timeout:60,triggers:['api']},inputs:[],blocks:[builderMethodBlock({node_id:'query',method_id:'core.db_query',method_version:'1.0.0',inputs:[builderRow('sql','string',true,'literal','SELECT id, name FROM items',''),builderRow('params','array',false,'literal','[]','')]}),builderLoopBlock({node_id:'each',collectionMode:'ref',collectionRef:'nodes.query.output.rows',body:[builderMethodBlock({node_id:'log_row',method_id:'core.log',method_version:'1.0.0',inputs:[builderRow('message','string',true,'ref','','loop.item.name')]})]}),builderMethodBlock({node_id:'after',method_id:'core.log',method_version:'1.0.0',inputs:[builderRow('message','string',true,'ref','','nodes.each.output.items')]})],end:{mode:'auto',rows:[]}};openTab('builder',[uid()],{builder:st,label:'Chain Build'});})()");
  await wait();await wait();
  run("wb.methods=[{method_id:'core.db_query',version:'1.0.0',status:'available',name:'DB Query',description:'Run SELECT',side_effect:false,timeout:10,input_schema:{type:'object',required:['sql'],properties:{sql:{type:'string'},params:{type:'array'}}},output_schema:{type:'object'}},{method_id:'core.log',version:'1.0.0',status:'available',name:'Log',description:'Write log',side_effect:false,timeout:5,input_schema:{type:'object',required:['message'],properties:{message:{type:'string'}}},output_schema:{type:'object'}}];renderBuilderForm();updateBuilderPreview();");
  let queryCalls=[],logRowCalls=[],draftPosts=0;
  override=async(path,opts)=>{
    if(path==='/tasks'&&opts.method==='POST'){draftPosts++;return Response.json({success:true,error:null,data:{task_id:'chain_task',version:'1.0.0'}});}
    if(path==='/api/v1/tasks/chain_task/versions/1.0.0/nodes/query/test'){queryCalls.push(JSON.parse(opts.body));return Response.json({success:true,error:null,data:{status:'success',output:{rows:[{id:1,name:'alice'},{id:2,name:'bob'}],row_count:2,columns:['id','name']},duration_ms:1,logs:[]}});}
    if(path==='/api/v1/tasks/chain_task/versions/1.0.0/nodes/log_row/test'){const body=JSON.parse(opts.body);logRowCalls.push(body);return Response.json({success:true,error:null,data:{status:'success',output:{logged:true,message:body.context.loop.item.name},duration_ms:1,logs:[]}});}
    return null;
  };
  run("(()=>{const id=builderCurrent().blocks[0].id;document.querySelector('.builder-step[data-block-id=\"'+id+'\"] [data-action=\"test-node\"]').click();})()");await wait();
  run("document.querySelector('#builderNodeTestRun').click()");
  for(let i=0;i<60&&!run("document.querySelector('#builderNodeTestMsg')?.textContent.includes('Node test result')");i++)await wait();
  check(queryCalls.length===1&&run("builderCurrent().testCtx.nodes.query.output.rows.length===2&&document.querySelector('#builderNodeTestContext').value.includes('\"query\"')&&document.querySelector('#builderNodeTestCaptured').textContent.includes('nodes.query.output')&&document.querySelector('#builderNodeTestMsg').textContent.includes('Output saved as')"),'D05 successful node test captures output into context for later tests');
  run("document.querySelector('#modalRoot [data-cancel]')?.click()");
  run("(()=>{const id=builderCurrent().blocks[1].body[0].id;document.querySelector('.builder-step[data-block-id=\"'+id+'\"] [data-action=\"test-node\"]').click();})()");await wait();
  check(run("!!document.querySelector('#builderNodeTestLoopRow')&&document.querySelectorAll('#builderNodeTestLoopRow option').length===2&&JSON.parse(document.querySelector('#builderNodeTestContext').value).loop.item.name==='alice'&&JSON.parse(document.querySelector('#builderNodeTestContext').value).loop.index===0&&document.querySelector('#builderNodeTestLoopHint').textContent.includes('nodes.query.output.rows')"),'D05 loop body node test prefills loop.item from captured collection rows');
  run("(()=>{const sel=document.querySelector('#builderNodeTestLoopRow');Array.from(sel.options).forEach(o=>o.removeAttribute('selected'));sel.options[1].setAttribute('selected','');sel.dispatchEvent(new window.Event('change',{bubbles:true}));})()");
  check(run("(()=>{const c=JSON.parse(document.querySelector('#builderNodeTestContext').value);return c.loop.item.name==='bob'&&c.loop.index===1&&document.querySelector('#builderNodeTestLoopIndex').value==='1';})()"),'D05 choosing a loop row rewrites loop.item and loop.index in Context JSON');
  run("document.querySelector('#modalRoot [data-cancel]')?.click()");
  run("(()=>{const id=builderCurrent().blocks[2].id;document.querySelector('.builder-step[data-block-id=\"'+id+'\"] [data-action=\"test-node\"]').click();})()");await wait();
  check(run("(()=>{const cap=document.querySelector('#builderNodeTestCaptured').textContent;return cap.includes('nodes.each.output is referenced')&&cap.includes('Test loop on that loop block');})()"),'D05 missing upstream loop output is flagged with guidance');
  run("document.querySelector('#modalRoot [data-cancel]')?.click()");
  run("(()=>{const id=builderCurrent().blocks[1].id;document.querySelector('.builder-step[data-block-id=\"'+id+'\"] [data-action=\"test-loop\"]').click();})()");await wait();
  check(run("!!document.querySelector('#builderLoopTestRun')&&document.querySelector('#builderLoopTestRun').textContent.includes('Run 2 iteration(s)')&&document.querySelector('#modalRoot').textContent.includes('nodes.query.output.rows')"),'D05 loop test modal resolves collection rows from captured output');
  run("document.querySelector('#builderLoopTestRun').click()");
  for(let i=0;i<80&&!run("document.querySelector('#builderLoopTestMsg')?.textContent.includes('Loop test result')");i++)await wait();
  const loopOut=run("builderCurrent().testCtx.nodes.each.output");
  check(draftPosts===1&&logRowCalls.length===2&&logRowCalls[0].context.loop.item.name==='alice'&&logRowCalls[0].context.loop.index===0&&logRowCalls[1].context.loop.item.name==='bob'&&logRowCalls[1].context.loop.index===1&&logRowCalls[0].context.nodes.query.output.rows.length===2&&logRowCalls[1].context.nodes.query.output.rows.length===2,'D05 loop test runs the body once per row with loop.item/index and upstream context');
  check(loopOut&&loopOut.count===2&&loopOut.items.length===2&&loopOut.items[0].message==='alice'&&loopOut.items[1].message==='bob'&&loopOut.iterations[1].item.name==='bob'&&loopOut.iterations[0].nodes.log_row.output.message==='alice'&&run("document.querySelector('#builderLoopTestMsg').textContent.includes('Loop test result: success')&&!!document.querySelector('#builderLoopTestResult .json')"),'D05 loop test captures aggregate loop output for downstream tests');
  run("document.querySelector('#modalRoot [data-cancel]')?.click()");
  run("(()=>{const id=builderCurrent().blocks[2].id;document.querySelector('.builder-step[data-block-id=\"'+id+'\"] [data-action=\"test-node\"]').click();})()");await wait();
  check(run("(()=>{const c=JSON.parse(document.querySelector('#builderNodeTestContext').value);const cap=document.querySelector('#builderNodeTestCaptured').textContent;return c.nodes.each.output.count===2&&c.nodes.each.output.items.length===2&&cap.includes('nodes.each.output')&&cap.includes('nodes.query.output')&&!cap.includes('is referenced but');})()"),'D05 downstream node test context includes captured loop output automatically');
  run("document.querySelector('[data-test-capture-clear=\"query\"]').click()");
  check(run("(()=>{const c=JSON.parse(document.querySelector('#builderNodeTestContext').value);const cap=document.querySelector('#builderNodeTestCaptured').textContent;return builderCurrent().testCtx.nodes.query===undefined&&!('query' in c.nodes)&&c.nodes.each.output.count===2&&!cap.includes('nodes.query.output');})()"),'D05 clearing one captured output updates state, Context JSON and captured list');
  run("document.querySelector('#modalRoot [data-cancel]')?.click()");
  override=null;
  run('wb.methods='+JSON.stringify(priorMethods));
  let release;
  override=async path=>path==='/runs/slow'?new Promise(resolve=>release=resolve):null;
  const slow=run("request('GET','/runs/slow').catch(e=>e.constructor.name)");
  ctx.confirm=()=>true;run("wb.tabs.forEach(t=>t.dirty=false);wb.profiles.push(makeProfile('B','https://example.invalid/prefix'));switchProfile(wb.profiles.at(-1).id)");
  release(Response.json({secret:'late'}));
  check(await slow==='ExpiredRequest'&&run("!state.token&&!state.reqLog.length"),'A02 delayed response isolation');
  const savedMethods=run('wb.methods');
  run("wb.methods=[{method_id:'p',version:'1.0.0',status:'available',name:'P'},{method_id:'p',version:'2.0.0',status:'disabled',name:'P'},{method_id:'q',version:'1.0.0',status:'disabled',name:'Q'}]");
  check(run("builderAvailableMethodIds().join(',')==='p'&&builderAvailableVersions('p').join(',')==='1.0.0'"),'F03 builder exposes only available methods');
  run('wb.methods='+JSON.stringify(savedMethods));
  check(run("buildTaskVersionSelectHtml([{task_id:'t',versions:[{version:'1.0.0',status:'published'},{version:'2.0.0',status:'draft'}]}],null,null).html.includes('t@1.0.0')&&!buildTaskVersionSelectHtml([{task_id:'t',versions:[{version:'1.0.0',status:'published'},{version:'2.0.0',status:'draft'}]}],null,null).html.includes('t@2.0.0')"),'F05 binding dropdown hides draft');
  await wait();assert.equal(errors.length,0);
  console.log(count+' passed, 0 failed');
})().catch(e=>{console.error(e);process.exitCode=1;});
