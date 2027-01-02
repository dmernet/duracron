'use strict';

const wb = {
  profiles: [], tabs: [], active: null, epoch: 0, mount: 0, pending: new Set(),
  writes: new Set(), history: [], forward: [], logs: [], section: 'Network',
  until: 0, recent: [], methods: [], functions: [], functionsLoaded: false, layout: {}, closed: null
};
const uid = () => crypto.randomUUID?.() || Array.from(crypto.getRandomValues(new Uint8Array(16)),(n,i)=>([4,6,8,10].includes(i)?'-':'')+n.toString(16).padStart(2,'0')).join('');
const profile = () => wb.profiles.find(p => p.id === wb.id);
const storageKey = (type, suffix='') => 'dc20:' + type + ':' + wb.id + suffix;
function storageWarning(){
  $('#storageWarning').textContent = 'Local recovery unavailable or damaged. Keep a copy before leaving.';
}
function readStore(k, fallback=null) {
  try { return JSON.parse(localStorage.getItem(k)) ?? fallback; }
  catch { storageWarning(); return fallback; }
}
function writeStore(k,v) {
  try {
    if (v === undefined) localStorage.removeItem(k);
    else localStorage.setItem(k,JSON.stringify(v));
    return localStorage.getItem(k) === (v === undefined ? null : JSON.stringify(v));
  } catch { storageWarning(); return false; }
}
function checkedUrl(s) {
  const u = new URL(s);
  if (!/^https?:$/.test(u.protocol) || u.username || u.password || /[?#]/.test(s)) throw Error('Invalid HTTP(S) instance URL');
  return u.href.replace(/\/+$/,'');
}
function makeProfile(name,url,kind) {
  const baseUrl = checkedUrl(url);
  return {id:uid(), name, baseUrl, kind:kind || (/^(localhost|127\.0\.0\.1|\[::1\])$/.test(new URL(baseUrl).hostname)?'Local':'Production'),rememberToken:false};
}
function loadPrefs(){
  const saved = readStore('dc20:settings');
  const data = saved || readStore(STORAGE_KEY,{});
  if (['dark','light'].includes(data.theme)) state.theme=data.theme;
  else if (typeof matchMedia === 'function' && matchMedia('(prefers-color-scheme: dark)').matches) state.theme='dark';
  if (Number.isFinite(data.autoRefreshMs)) state.autoRefreshMs=Math.max(0,data.autoRefreshMs);
  if (Array.isArray(saved?.profiles)) wb.profiles=saved.profiles.filter(p=>{
    try {return /^[a-f0-9-]{36}$/.test(p.id) && ['Local','Test','Production'].includes(p.kind) && typeof p.name==='string' && checkedUrl(p.baseUrl)===p.baseUrl;} catch{return false;}
  });
  if (!wb.profiles.length) {
    let p;
    try {p=makeProfile('Default',data.baseUrl || state.baseUrl);} catch {storageWarning();p=makeProfile('Default',state.baseUrl);}
    wb.profiles.push(p);
    wb.id=p.id;
    Object.assign(state,{baseUrl:p.baseUrl,rememberToken:!saved && data.rememberToken===true,token:!saved && data.rememberToken===true && typeof data.token==='string'?data.token:''});
    if (savePrefs() && !saved) writeStore(STORAGE_KEY);
  }
  selectProfile(wb.profiles.some(p=>p.id===data.activeProfileId)?data.activeProfileId:wb.profiles[0].id);
}
function savePrefs(){
  const p=profile();
  p.rememberToken=state.rememberToken;
  const ok=writeStore(storageKey('token'),p.rememberToken?state.token:undefined);
  return ok && writeStore('dc20:settings',{schema:1,profiles:wb.profiles,activeProfileId:wb.id,theme:state.theme,autoRefreshMs:state.autoRefreshMs});
}
function selectProfile(id){
  delete state.devTools;
  wb.id=id;
  const p=profile(), token=p.rememberToken===true?readStore(storageKey('token'),''):'';
  state.baseUrl=$('#baseUrl').value=p.baseUrl;
  state.token=$('#adminToken').value=typeof token==='string'?token:'';
  state.rememberToken=$('#rememberToken').checked=!!p.rememberToken;
  const layout=readStore(storageKey('workspace'),{});
  wb.layout=layout.schema===1?{tabs:layout.tabs,activeTabId:layout.activeTabId,inspectorWidth:layout.inspectorWidth,dockHeight:layout.dockHeight,dockOpen:layout.dockOpen}:{};
  wb.tabs=Array.isArray(wb.layout.tabs)?wb.layout.tabs.filter(t=>t && typeof t.id==='string' && /^[a-f0-9-]{36}$/.test(t.id) && Array.isArray(t.identity) && (Object.hasOwn(VIEW_RENDERERS,t.kind)||['task','run','method','plugin','compare'].includes(t.kind))).map(({id,kind,identity,label,scroll,page,sort,widths})=>({id,kind,identity,label,scroll,page,sort,widths})):[];
  wb.active=null;
  state.netOpen=!!wb.layout.dockOpen;
  $('#netdock').classList.toggle('open',state.netOpen);
  sizePanels();
  paintProfiles();
}
function paintProfiles(){
  const p=profile();
  $('#profiles').innerHTML=wb.profiles.map(x=>`<option value="${x.id}" ${x===p?'selected':''}>${esc(x.kind)} · ${esc(x.name)}</option>`).join('');
  $('#server').textContent=p.baseUrl+(state.connected&&!state.conn.readyOk?' · Degraded — reads only':'');
  $('#lock').hidden=p.kind!=='Production';
  showLock();
}
function showLock(){
  $('#lock').textContent=wb.until>Date.now()?'Lock now · '+Math.ceil((wb.until-Date.now())/1000)+'s':'Locked · Unlock';
}
function clearSession(){
  wb.epoch++; wb.mount++; wb.until=0;
  for(const t of wb.tabs)disposeTab(t);
  for(const c of wb.pending)c.abort();
  wb.pending.clear();
  activeModalClose?.(true);
  closeDrawer();
  clearInspector();
  for(const key of ['dbView','drawer','testsCache','tasksCache','tasksDatalist','routesCache','schedulesCache','webhookSelection','currentRefresh','runsSelected','taskFilter','methodsFilter','pluginsFilter','routesFilter']) delete state[key];
  state.runsFilter={status:'',task_id:'',trigger_source:'',run_id:'',page:1,page_size:20};
  Object.assign(state,{reqLog:[],webhookHistory:[],connected:false,reachable:false,conn:{readyChecks:{}},polling:false});
  state.netExpanded.clear();
  Object.assign(wb,{history:[],forward:[],logs:[],methods:[],functions:[],functionsLoaded:false,closed:null,recent:[],active:null,tabs:[],lastRun:null});
  $('#view').replaceChildren();
  $('#dockFilter').value='';
  updateConnUi();updateFootInfo();renderNetDock();
}
function busy(){
  if(!wb.writes.size)return false;
  toast('Wait for the pending change to settle','warn');return true;
}
function switchProfile(id,connect=false){
  if(busy() || !resolveDirty(wb.tabs)){paintProfiles();return false;}
  persistWorkspace();
  clearSession();selectProfile(id);savePrefs();restoreTabs();
  if(connect)testConnection();
  return true;
}
function manageProfile(action){
  const old=profile();
  if(action==='Delete'){
    if(wb.profiles.length===1)return toast('Keep at least one profile','warn');
    const n=wb.tabs.filter(t=>t.dirty||readStore(storageKey('draft',':'+t.id))).length;
    if(!confirm('Delete '+old.name+' and '+n+' local drafts?'))return;
    if(!switchProfile(wb.profiles.find(p=>p!==old).id))return;
    wb.profiles=wb.profiles.filter(p=>p!==old);
    try {for(const k of Object.keys(localStorage))if(k.startsWith('dc20:') && k.split(':')[2]===old.id)writeStore(k);}catch {storageWarning();}
    savePrefs();paintProfiles();return;
  }
  const name=prompt('Profile name',action==='Add'?'':old.name+(action==='Duplicate'?' copy':''))?.trim();
  if(!name)return;
  if(name.length>64||wb.profiles.some(p=>(action!=='Edit'||p!==old)&&p.name.toLowerCase()===name.toLowerCase()))return toast('Choose a unique name (1–64 characters)','warn');
  const url=prompt('Instance URL',action==='Add'?'http://localhost:8000':old.baseUrl);
  if(!url)return;
  try {
    const p=makeProfile(name,url);
    const kind=prompt('Local, Test or Production',old.baseUrl===p.baseUrl?old.kind:p.kind);
    if(!['Local','Test','Production'].includes(kind))return;
    p.kind=kind;
    if(action==='Edit'&&p.baseUrl===old.baseUrl){
      if(busy())return;
      Object.assign(old,{name,kind});wb.until=0;savePrefs();paintProfiles();return;
    }
    if(wb.profiles.some(x=>x.name.toLowerCase()===name.toLowerCase()))return toast('New URL requires a new name','warn');
    wb.profiles.push(p);
    if(!switchProfile(p.id)){wb.profiles.pop();paintProfiles();}
  } catch {toast('Use an absolute HTTP(S) URL without credentials, query or fragment','warn');}
}

function mask(value){
  if(Array.isArray(value))return value.map(mask);
  if(value && typeof value==='object')return Object.fromEntries(Object.entries(value).map(([k,v])=>[k,/password|secret|token|api[-_]?key|authorization|credential|cookie|idempotency[-_]?key/i.test(k)?'***':mask(v)]));
  return value;
}
function preview(raw){
  if(!raw)return null;
  try {
    const text=JSON.stringify(mask(JSON.parse(raw)),null,2);
    const bytes=new TextEncoder().encode(text);
    return bytes.length>32768?new TextDecoder().decode(bytes.slice(0,32700))+'… [truncated]':text;
  } catch{return null;}
}
function cleanEntry(e){
  const path=e.path.split(/[?#]/)[0];
  const privatePath=/\/(secrets?|credentials?|webhooks|debug\/db|artifacts)(\/|$)/i.test(path)||e.custom&&!/^\/(tasks|runs|plugins|methods|routes|schedules)(\/|$)/.test(path);
  const safePath=privatePath?(path.startsWith('/webhooks/')?'/webhooks/[hidden]':'/[private]'):path.slice(0,1024);
  const headers=h=>Object.fromEntries(Object.entries(h||{}).filter(([k])=>/^(content-type|content-length|accept)$/i.test(k)).map(([k,v])=>[k,String(v).slice(0,120)]));
  return {...e,path:safePath,url:safePath,error:null,reqHeaders:headers(e.reqHeaders),resHeaders:headers(e.resHeaders),
    reqBody:privatePath&&!path.startsWith('/webhooks/')?null:preview(e.reqBody),resBody:privatePath?null:preview(e.resBody)};
}
function diagnostic(level,message){
  wb.logs.push({level,message,time:new Date().toLocaleTimeString(),source:wb.active?.kind||'Connection'});
  if(wb.logs.length>200)wb.logs.shift();
  renderNetDock();
}
function policy(method,path,opts={}){
  const custom=!!opts.custom || !!opts.absoluteUrl;
  const management=/^\/(?:healthz|readyz|metrics|methods|tasks|runs|plugins|routes|schedules|debug|api\/v1)(?:[/?]|$)/.test(path)&&!custom && /^\/(?!\/|webhooks(?:\/|$))/.test(path) && !path.split('?')[0].match(/\\|%2e|\/\.\.?(?:\/|$)/i);
  const read=management && (method==='GET'||(method==='POST'&&['/debug/db/query','/api/v1/developer-tools/preview','/api/v1/developer-tools/inspect','/api/v1/developer-tools/validate'].includes(path)));
  return {management,read,blocked:!read&&(!state.connected||!state.conn.readyOk||(profile().kind==='Production'&&Date.now()>=wb.until))};
}
class ExpiredRequest extends Error {}
window.addEventListener('unhandledrejection',e=>{
  if(e.reason instanceof ExpiredRequest)e.preventDefault();
  else diagnostic('Error','Client operation failed');
});
async function request(method,path,opts={}){
  method=method.toUpperCase();
  const {management,read,blocked}=policy(method,path,opts);
  const failure=message=>({ok:false,status:0,error:{code:'BLOCKED',message,details:[]},headers:{},text:''});
  if(blocked){toast('Connect a ready instance and unlock writes first','warn');return failure('Read-only session');}
  const epoch=wb.epoch,mount=wb.mount,tab=wb.active;
  const resource=opts.resourceKey||path;
  const seq=tab?(tab.sequence??=new Map()):null;
  const ticket=uid();
  if(read&&!opts.probe)seq?.set(resource,ticket);
  const key=method+' '+path;
  if(!read && (wb.writes.has(key)||tab.writing))return failure('Request already pending');
  const controller=new AbortController();
  if(read&&!opts.probe)wb.pending.add(controller);
  if(!read){wb.writes.add(key);tab.writing=true;}
  const current=()=>epoch===wb.epoch && (opts.probe || !read || (mount===wb.mount&&seq?.get(resource)===ticket));
  try{
    const res=await transport(method,path,{...opts,auth:management&&opts.auth!==false,controller,current,source:tab?.kind});
    if(!current())throw new ExpiredRequest();
    if(!read && wb.active!==tab){
      wb.writes.delete(key);tab.writing=false;
      await new Promise(resolve=>(tab.deliver??=[]).push(resolve));
      if(epoch!==wb.epoch||wb.active!==tab)throw new ExpiredRequest();
    }
    if(!read && res.network){
      res.error.message='Outcome unknown. Refresh to verify before retrying.';
      toast(res.error.message,'warn');
    }
    if(res.status===401 && management && !opts.probe){
      state.connected=false;state.conn.authOk=false;wb.until=0;updateConnUi();paintProfiles();toast('Check credentials and reconnect','warn');
    }
    if(!res.ok)diagnostic('Error',method+' · '+(res.status||'Network failure'));
    return res;
  }finally{
    wb.pending.delete(controller);
    if(seq?.get(resource)===ticket)seq.delete(resource);
    if(!read&&tab.writing){wb.writes.delete(key);tab.writing=false;}
  }
}

function persistWorkspace(){
  if(!wb.id)return;
  const tabs=wb.tabs.map(({id,kind,identity,label,scroll,db,page,sort,widths})=>({id,kind,identity,label,scroll,page:db?.tablePage||page,sort:db?.sort||sort,widths:db?.widths||widths}));
  writeStore(storageKey('workspace'),{...wb.layout,schema:1,tabs,activeTabId:wb.active?.id,dockOpen:state.netOpen});
}
function restoreTabs(){
  const t=wb.tabs.find(t=>t.id===wb.layout.activeTabId)||wb.tabs[0];
  if(t)activateTab(t.id);else setView('overview');
}
function tabBar(){
  $('#tabstrip').innerHTML=wb.tabs.map(t=>`<span class="wbtab ${t===wb.active?'chosen':''}"><button data-activate="${t.id}">${t.dirty?'● ':''}${esc(t.label)}</button><button data-drop="${t.id}" aria-label="Close tab">×</button></span>`).join('');
  $('#tablist').innerHTML=wb.tabs.map(t=>`<option value="${t.id}" ${t===wb.active?'selected':''}>${esc(t.label)}</option>`).join('');
  const el=$('#tabstrip .chosen');if(el)$('#tabstrip').scrollLeft=Math.max(0,el.offsetLeft-160);
  persistWorkspace();
}
function openTab(kind,identity=[],options={}){
  const found=wb.tabs.find(t=>t.kind===kind&&JSON.stringify(t.identity)===JSON.stringify(identity));
  const tab=found||{id:uid(),kind,identity,label:options.label||NAV_ITEMS.find(x=>x.view===kind)?.label||kind,...options};
  if(!found)wb.tabs.push(tab);
  activateTab(tab.id);
  return tab;
}
function disposeTab(t){
  t.live?.dispose();
  clearTimeout(t.autosave);clearTimeout(t.validation);
  for(const resolve of t.deliver||[])resolve();
  t.deliver=[];t.node=null;
}
function snapshot(t){
  t.scroll=window.scrollY;t.refresh=state.currentRefresh;t.db=state.dbView;t.drawer=state.drawer;
  t.focus=$('#view').contains(document.activeElement)?document.activeElement:null;
  t.node=$('#view');
  if(t.loading||t.kind==='database'&&(t.db?.tableLoading||t.db?.tablesLoading||t.db?.sqlRunning)){
    t.node=null;
    if(t.db){t.db.sqlRunning=false;t.db.tableLoading=false;}
  }
  if(t.kind==='webhooks')t.webhookSelection=state.webhookSelection;
}
function activateTab(id,record=true){
  const t=wb.tabs.find(t=>t.id===id);
  if(!t||t===wb.active)return;
  const old=wb.active;
  if(old){
    if(record){wb.history.push(old.id);wb.forward=[];}
    snapshot(old);
  }
  wb.mount++;
  for(const c of wb.pending)c.abort();
  closeDrawer();clearInspector();
  wb.active=t;wb.recent=[id,...wb.recent.filter(x=>x!==id)];
  state.webhookSelection=t.webhookSelection||null;
  state.view=t.kind;state.currentRefresh=null;state.drawer=t.drawer||null;state.dbView=t.db||null;
  const root=t.node||document.createElement('div');
  root.id='view';root.className='view';
  $('#view').replaceWith(root);
  updateNavActive();tabBar();lastAutoPollAt=Date.now();
  if(!state.connected && t.kind!=='overview'){
    renderNotConnected(root,t.label,'Connect to restore this tab.');t.offline=true;
  }else if(t.node&&!t.offline){
    state.currentRefresh=t.refresh;
    if(t.kind==='run'&&!t.drawer?.loading)loadRunDrawer(true);
    else if(t.refresh && !t.dirty)t.refresh();
  }else mountTab(t,root);
  for(const deliver of t.deliver||[])deliver();
  t.deliver=[];
  t.focus?.focus({preventScroll:true});
  window.scrollTo(0,t.scroll||0);renderNetDock();
}
async function mountTab(t,root){
  t.offline=false;t.loading=true;
  const version=wb.mount;
  try{
    const [a,b,c]=t.identity;
    if(t.kind==='task')await mountTaskEditor({mode:a,taskId:b,version:c});
    else if(t.kind==='run')mountRun(a);
    else if(t.kind==='method')await openMethodDetail(a,b,true);
    else if(t.kind==='plugin')await openPluginDetail(a,b,true);
    else if(t.kind==='compare')await mountCompare(t,root);
    else {
      if(t.kind==='database'){
        const db=ensureDbState();
        if(a)db.db=a;
        if(b)db.selectedTable=b;
        Object.assign(db,{sort:t.sort,widths:t.widths||{},tablePage:t.page||1});
        t.db=db;
      }
      await VIEW_RENDERERS[t.kind]();
    }
  }finally{if(version===wb.mount)t.loading=false;}
}
function resolveDirty(tabs){
  for(const t of tabs.filter(x=>x.dirty)){
    if(t.save && confirm('Save '+t.label+' before closing? Cancel for discard options.')){
      activateTab(t.id);t.save().then(()=>{if(!t.dirty)closeTab(t.id);});return false;
    }
    if(!confirm('Discard unsaved changes to '+t.label+'? Cancel to keep editing.')){
      activateTab(t.id);
      if(!t.save && confirm('Copy unsent text?'))copyText($$('textarea',$('#view')).map(x=>x.value).join('\n'));
      return false;
    }
    forgetDraft(t);t.dirty=false;
  }
  return true;
}
function closeTab(id){
  const t=wb.tabs.find(t=>t.id===id);
  if(t?.live?.reading)t.live.dispose();
  if(t?.writing&&!t?.live?.reading){toast('Wait for this change to finish','warn');return;}
  if(!t||!resolveDirty([t]))return;
  disposeTab(t);
  wb.closed={kind:t.kind,identity:t.identity,label:t.label};
  wb.tabs=wb.tabs.filter(x=>x!==t);
  if(wb.active===t){
    const next=wb.recent.find(x=>wb.tabs.some(y=>y.id===x));
    if(next)activateTab(next);else setView('overview');
  }
  tabBar();renderNetDock();
}
function setView(view){
  if(!Object.hasOwn(VIEW_RENDERERS,view))view='overview';
  const t=wb.tabs.find(t=>t.kind===view);
  if(t)activateTab(t.id);else openTab(view);
}
function renderView(view){
  if(view!==wb.active?.kind)return setView(view);
  const t=wb.active;
  if(t.dirty)return;
  wb.active=null;t.node=null;activateTab(t.id,false);
}
function openTaskEditor({mode='create',taskId=null,version=null}={}){
  openTab('task',[mode,taskId,version,...(['copy','create'].includes(mode)?[uid()]:[])],{label:taskId?mode+' '+taskId+'@'+version:'New Task'});
}
function openRunDrawer(id){openTab('run',[id],{label:'Run '+id});}
function clearInspector(){
  $('#inspect').hidden=true;$('#inspection').replaceChildren();sizePanels();
}
function inspect(html){
  $('#inspect').hidden=false;$('#inspection').innerHTML=html;
  $$('[data-close-drawer]',$('#inspection')).forEach(b=>b.onclick=clearInspector);
  sizePanels();
}
function detailPanel(html,kind,id,v,pin,extra=''){
  const markup=`<div class="row wrap">${extra}${pin?'':'<button class="btn sm" id="pinDetail">Pin</button>'}</div>${html}`;
  if(pin){$('#view').innerHTML=markup;$('[data-close-drawer]',$('#view')).onclick=()=>closeTab(wb.active.id);}
  else {inspect(markup);$('#pinDetail').onclick=()=>openTab(kind,[id,v],{label:id+'@'+v});}
}
function sizePanels(){
  const width=Math.max(300,Math.min(Number(wb.layout.inspectorWidth)||360,560,innerWidth-740));
  const height=Math.max(140,Math.min(Number(wb.layout.dockHeight)||240,innerHeight*.6));
  document.documentElement.style.setProperty('--inspect',width+'px');
  document.documentElement.style.setProperty('--dock',height+'px');
  $('.main').style.marginRight=!$('#inspect').hidden&&innerWidth>=1100?width+'px':'';
  $('.main').style.paddingBottom=(state.netOpen?height+60:70)+'px';
}
function divider(el,key,axis){
  const move=delta=>{wb.layout[key]=(parseFloat(getComputedStyle(document.documentElement).getPropertyValue(axis==='clientX'?'--inspect':'--dock'))||0)-delta;sizePanels();};
  el.tabIndex=0;el.setAttribute('role','separator');
  el.onpointerdown=e=>{el.setPointerCapture(e.pointerId);let start=e[axis];el.onpointermove=ev=>{move(ev[axis]-start);start=ev[axis];};};
  el.onlostpointercapture=()=>{el.onpointermove=null;persistWorkspace();};
  el.onkeydown=e=>{if(e.key.startsWith('Arrow')){e.preventDefault();move(['ArrowDown','ArrowRight'].includes(e.key)?12:-12);persistWorkspace();}};
}
function searchWorkspace(){
  const loaded=[...(state.tasksCache||[]).flatMap(task=>(task.versions||[]).map(v=>[task.task_id+'@'+v.version,()=>openTaskVersion(task.task_id,v.version)])),...$$('[data-open-run]').map(el=>[el.dataset.openRun,()=>openRunDrawer(el.dataset.openRun)])];
  const options=[...loaded,...NAV_ITEMS.filter(n=>n.view).map(n=>[n.label,()=>setView(n.view)]),...wb.tabs.map(t=>[t.label,()=>activateTab(t.id)]),...wb.methods.map(m=>[m.method_id+'@'+m.version,()=>openMethodDetail(m.method_id,m.version)])];
  showModal({title:'Find in workspace',body:'<input id="lookup" class="input" placeholder="run:id · task:id@version · method:id@version"><div id="matches"></div>',onMount(body,close){
    const input=$('#lookup',body);
    input.oninput=()=>{
      const q=input.value.trim(), results=options.filter(([name])=>String(name).toLowerCase().includes(q.toLowerCase()));
      const m=q.match(/^(task|run|method):(.+)$/);
      if(m){
        const i=m[2].lastIndexOf('@'),id=m[2].slice(0,i),v=m[2].slice(i+1);
        if(m[1]==='run')results.unshift([q,()=>openRunDrawer(m[2])]);
        else if(i>0&&v)results.unshift([q,()=>m[1]==='task'?openTaskVersion(id,v):openMethodDetail(id,v)]);
      }
      const list=$('#matches',body);list.textContent=results.length?'':'No matches';
      for(const [label,fn] of results){const b=document.createElement('button');b.className='btn sm';b.textContent=label;b.onclick=()=>{close();fn();};list.append(b);}
    };
    input.onkeydown=e=>{if(e.key==='Enter')$('#matches button',body)?.click();};
    input.oninput();input.focus();
  }});
}
function initWorkspace(){
  $('#profiles').onchange=e=>switchProfile(e.target.value,true);
  $('#manage').onchange=e=>{manageProfile(e.target.value);e.target.selectedIndex=0;};
  $('#lock').onclick=()=>{
    if(Date.now()<wb.until)wb.until=0;
    else if(prompt('Unlock for 10 minutes. Type '+profile().name)===profile().name)wb.until=Date.now()+600000;
    showLock();
  };
  $('#disconnect').onclick=()=>{if(switchProfile(wb.id))diagnostic('Info','Disconnected');};
  $('#tablist').onchange=e=>activateTab(e.target.value);
  $('#tabstrip').onclick=e=>{if(e.target.dataset.activate)activateTab(e.target.dataset.activate);if(e.target.dataset.drop)closeTab(e.target.dataset.drop);};
  $('#tabActions').onchange=e=>{
    const action=e.target.value;e.target.selectedIndex=0;
    if(action==='others'){for(const t of [...wb.tabs])if(t!==wb.active){closeTab(t.id);if(wb.tabs.includes(t))break;}}
    else if(action==='reopen'&&wb.closed)openTab(wb.closed.kind,wb.closed.identity,{label:wb.closed.label});
    else if(['database','api','webhooks'].includes(action))openTab(action,action==='database'?['engine',null,uid()]:[uid()]);
  };
  $('#searchTabs').onclick=searchWorkspace;
  $('#hideInspection').onclick=clearInspector;
  $('#navButton').onclick=()=>$('.sidebar').classList.toggle('visible');
  $('#nav').addEventListener('click',()=>$('.sidebar').classList.remove('visible'));
  for(const [id,from,to] of [['backTab','history','forward'],['nextTab','forward','history']])$('#'+id).onclick=()=>{
    while(wb[from].length){
      const target=wb[from].pop();
      if(wb.tabs.some(t=>t.id===target)&&target!==wb.active.id){wb[to].push(wb.active.id);activateTab(target,false);break;}
    }
  };
  divider($('#sideGrip'),'inspectorWidth','clientX');divider($('#dockGrip'),'dockHeight','clientY');
  window.addEventListener('resize',sizePanels);
  window.addEventListener('pagehide',()=>{if(wb.active)wb.active.scroll=window.scrollY;persistWorkspace();});
  window.addEventListener('beforeunload',e=>{
    for(const t of wb.tabs)if(t.dirty&&t.kind==='task')storeDraft(t);
    persistWorkspace();
    if(wb.writes.size||wb.tabs.some(t=>t.dirty)){e.preventDefault();e.returnValue='';}
  });
  document.addEventListener('keydown',e=>{
    if(e.key==='Escape'&&!activeModalClose)clearInspector();
    if(activeModalClose)return;
    if((e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==='k'){e.preventDefault();searchWorkspace();}
    if((e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==='s'&&wb.active.save){e.preventDefault();wb.active.save();}
  });
  document.addEventListener('input',e=>{
    if(e.target.matches('#apiBody,#apiPath,#whPath,#whHeaders,#apiHeaders,#whBody,#dbSqlInput')){
      wb.active.dirty=true;tabBar();
      if(e.target.id==='apiPath')$('#apiHeaders').value='{}';
      if(e.target.id==='whPath'){$('#whHeaders').value='{}';$('#whIdem').value='';}
    }
  });
  $('#dockSection').onchange=e=>{wb.section=e.target.value;if(!state.netOpen)$('#netToggle').click();renderNetDock();};
  $('#dockFilter').oninput=renderNetDock;$('#background').onchange=renderNetDock;
  $('#netBody').addEventListener('click',e=>{
    const b=e.target.closest('[data-compose],[data-problem],[data-execution]');
    if(!b)return;
    if(b.dataset.problem){
      activateTab(b.dataset.problem);
      const ta=$('#taskJson');
      if(ta){
        if($('#taskPanel').hidden)$('#graphToggle').click();
        ta.focus();
        const value=b.textContent.split(' ').at(-1);
        const i=ta.value.indexOf(JSON.stringify(value));
        if(i>=0)ta.setSelectionRange(i,i+value.length+2);
      }
    }
    if(b.dataset.execution)selectExecution(b.dataset.execution);
    if(b.dataset.compose){
      const item=state.reqLog.find(x=>x.id===Number(b.dataset.compose));
      if(!item)return;
      openTab('api',[uid()]);
      $('#apiMethod').value=item.method;$('#apiPath').value=item.path.includes('[')?'':item.path;
      $('#apiBody').value=item.reqBody||'';$('#apiUseAuth').checked=false;
      $('#apiHeaders').value=JSON.stringify(Object.fromEntries(Object.entries(item.reqHeaders||{}).filter(([k,v])=>k.toLowerCase()==='content-type'&&v.startsWith('application/json'))));
      wb.active.review=true;wb.active.dirty=true;tabBar();toast('Review omitted fields, path and credentials before sending','warn');
    }
  });
  restoreTabs();
}

