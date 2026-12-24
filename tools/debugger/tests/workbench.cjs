// Optional Node integration runner: node tests/workbench.cjs (requires linkedom).
const {parseHTML}=require('linkedom');
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
process.chdir(__dirname+'/..');
const {document,window}=parseHTML(fs.readFileSync('index.html','utf8'));
const store=new Map(),calls=[],errors=[];
const localStorage={getItem:k=>store.get(k)??null,setItem:(k,v)=>store.set(k,v),removeItem:k=>store.delete(k)};
const definition=JSON.parse(fs.readFileSync('../../examples/tasks/loop_items.json','utf8'));
const db={db:'business',editable:true,table:'items',type:'table',columns:[{name:'id',type:'INTEGER',pk:true},{name:'qty',type:'INTEGER'}],column_names:['id','qty'],rows:[[1,9],[2,2]],edits:[1,2].map(i=>({row_id:String(i),revision:'r',binary:[]})),total:2};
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
    const data=JSON.parse(fs.readFileSync('../../examples/tasks/'+f+'.json','utf8'));
    check(run('graphPositions('+JSON.stringify(data)+').size')===data.nodes.length,'B01 '+f);
  }
  run("setView('database');$('[data-db-select=business]').click()");await wait();
  run("$('[data-sort=\"1\"]').click()");
  check(run("$('[data-db-row]').dataset.rowIndex==='1'"),'C02 original index after sorting');
  run("editCell($('[data-cell]'));$('[data-cell] textarea').value='5';$('[data-cell] button').click()");await wait();
  check(JSON.parse(calls.find(c=>c.url.endsWith('/business/edit')).body).row_id==='2','C02 mutation uses original row id');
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
  override=async p=>p==='/debug/db/business/edit'?Response.json({error:{message:'stale'}},{status:409}):null;
  run("editCell($('[data-cell]'));$('[data-cell] textarea').value='17';$('[data-cell] button').click()");await wait();
  check(run("$('[data-cell] textarea').value==='17'&&!!$('[data-cell] [role=alert] button')"),'C02 conflict retains proposed value');
  override=async()=>new Response('',{status:403});
  await run("request('GET','/api/v1/stats')");
  check(run("state.connected"),'C04 feature 403 stays local');
  override=async()=>new Response('',{status:401});
  await run("request('GET','/tasks')");
  check(run("!state.connected"),'C04 management 401 disconnects');
  let release;
  override=async path=>path==='/runs/slow'?new Promise(resolve=>release=resolve):null;
  const slow=run("request('GET','/runs/slow').catch(e=>e.constructor.name)");
  ctx.confirm=()=>true;run("wb.tabs.forEach(t=>t.dirty=false);wb.profiles.push(makeProfile('B','https://example.invalid/prefix'));switchProfile(wb.profiles.at(-1).id)");
  release(Response.json({secret:'late'}));
  check(await slow==='ExpiredRequest'&&run("!state.token&&!state.reqLog.length"),'A02 delayed response isolation');
  await wait();assert.equal(errors.length,0);
  console.log(count+' passed, 0 failed');
})().catch(e=>{console.error(e);process.exitCode=1;});
