// Run with node --test console/tests/test_studio.mjs. No live writes.
import {test} from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';

function sandbox(...files) {
  const ctx = vm.createContext({
    state:{devTools:true}, dateLocale:'en-US', location:{hash:''}, URL, URLSearchParams,
    document:{readyState:'loading',addEventListener(){}},
    $:()=>null, toast(){},tabBar(){},esc:String
  });
  const run = code=>vm.runInContext(code,ctx);
  for (const file of files) {
    run(readFileSync(new URL('../js/'+file+'.js',import.meta.url),'utf8'));
  }
  return run;
}

test('expression targets and route round trip',()=>{
  const run=sandbox('console-tasks','console-app');
  assert.equal(run('wrappedExpr("${input.name}")'),'${input.name}');
  assert.equal(run('wrappedExpr("input.name")'),'${input.name}');
  assert.equal(run('expressionTargets(newTaskTemplate()).length'),3);
  assert.equal(run("location.hash='#/tasks/edit/t%2F1/2';parseRoute().taskId"),'t/1');
  assert.equal(run("location.hash='#/runs/run_123?status=active';parseRoute().runId"),'run_123');
});

test('refresh preserves 510 records and drawer pages without exceeding page size',async()=>{
  const run=sandbox('console-runs');
  run(`const sizes=[];
    $=()=>({isConnected:true});renderRunRows=()=>{};
    const request=async(method,path)=>{
      const query=new URLSearchParams(path.split('?')[1]);
      const n=Number(query.get('page_size')), page=Number(query.get('page'));
      sizes.push(n);
      return {ok:true,data:{total:1200,items:Array.from({length:n},(_,i)=>({run_id:(page-1)*n+i}))}};
    };
    runsUI.loadedFilter='all';runsUI.rows=Array(480);`);
  await run('loadRuns(false,true)');
  await run('loadRuns(true)');
  assert.equal(run('new Set(runsUI.rows.map(x=>x.run_id)).size'),510);
  assert.ok(run('Math.max(...sizes)<=500'));
  assert.equal((await run("drawerPages('/nodes',3,100,'run_id')")).data.items.length,300);
});

test('a sorted server draft can be updated and cancelling publication leaves only the draft',async()=>{
  const run=sandbox('console-tasks','console-app');
  run(`const calls=[],def=newTaskTemplate(),ta={value:JSON.stringify(def)};
    const remote=Object.fromEntries(Object.entries(def).reverse());
    const parseJson=s=>({ok:true,value:JSON.parse(s)});
    const fields={'#edText':ta,'#edSave':{},'#edPublish':{},'#edErrors':{}};
    $=key=>fields[key];
    editorFootState=()=>{};editorChrome=()=>{};
    const history={replaceState(){}},confirmDialog=async()=>false;
    document.querySelector=()=>null;
    state.devTools=false;
    Object.assign(editorUI,{original:def,status:'draft',taskId:def.task_id,version:def.version,isNew:false});
    const request=async(method,url)=>{
      calls.push(method+' '+url);
      return {ok:true,data:{status:'draft',definition:remote,versions:[]}};
    };`);
  await run('saveEditor(true)');
  assert.equal(run("calls.filter(x=>x.startsWith('PUT')).length"),1);
  assert.equal(run("calls.some(x=>x.endsWith('/publish'))"),false);
  run("remote.name='someone else';calls.length=0");
  await run('saveEditor(false)');
  assert.equal(run("calls.some(x=>x.startsWith('PUT'))"),false);
});

test('navigation stays Console-native with unique destinations',()=>{
  const run=sandbox('console-more');
  const keys=run("TOOL_GROUPS.flatMap(g=>toolLinks(g).map(([k])=>k)).join(',')").split(',');
  assert.equal(keys.length,new Set(keys).size);
  const labels=keys.map(key=>run('TOOL_PAGES['+JSON.stringify(key)+'].title'));
  assert.equal(labels.length,new Set(labels).size);
  const testers={tester:'Request tester','plugin-builder':'Plugin Builder'};
  keys.forEach((key,i)=>{
    if (testers[key]) assert.equal(labels[i],testers[key]);
    else assert.match(labels[i],/^\S+$/);
  });
  assert.ok(keys.includes('tasks') && keys.includes('runs'));
  assert.equal(run("'builder' in TOOL_PAGES"),false);
  assert.equal(run("Object.values(TOOL_PAGES).some(p=>String(p.href||'').includes('debugger'))"),false);
  assert.equal(run("TOOL_PAGES['plugin-builder'].ext"),true);
  assert.equal(run("TOOL_PAGES['plugin-builder'].href"),'/plugin-builder/');
  assert.equal(run("TOOL_PAGES['plugin-builder'].group"),'Development');
  assert.equal(run("toolUrl('plugin-builder')"),'/plugin-builder/');
  assert.equal(run("'plugin-builder' in NATIVE_MORE_VIEWS"),false);
  assert.equal(run("TOOL_PAGES.skills.ext"),true);
  assert.equal(run("TOOL_PAGES.skills.href"),'/skills/');
  assert.equal(run("'skills' in NATIVE_MORE_VIEWS"),false);
  assert.equal(run("toolUrl('tasks')"),'/console/tasks');
  assert.equal(run("toolUrl('runs')"),'/console/runs');
  assert.equal(run("TOOL_PAGES.functions.group"),'Resources');
  assert.equal(run("Object.values(TOOL_PAGES).find(p=>p.title==='Expressions').group"),'Guides');
});

test('all native destinations round-trip, including old bookmarks',()=>{
  const run=sandbox('console-app','console-more');
  run("Object.assign(location,{protocol:'http:', pathname:'/console/', search:''})");
  assert.equal(run('currentPath()'),'/console/runs');
  for (const key of run('Object.keys(NATIVE_MORE_VIEWS)')) {
    run(`location.hash='#/more/${key}'`);
    const path=run('currentPath()');
    assert.equal(path, run(`toolUrl('${key}')`));
    run(`location.hash='';location.pathname='${path}'`);
    assert.equal(run('parseRoute().sub'),key);
  }
  for (const [old,path] of [['more/tasks','task-versions'],['more/runs','run-search'],['more','all'],['runs?q=x%2By','runs?q=x%2By']]) {
    assert.equal(run(`location.hash='#/${old}';currentPath()`),'/console/'+path);
  }
  assert.equal(run("location.hash='';location.pathname='/console/tasks/edit/a%2Fb/v1';parseRoute().taskId"),'a/b');
  assert.equal(run("location.protocol='file:';routeUrl('/console/tester')"),'#/tester');
});

test('history navigation and unsaved editor protection',async()=>{
  const run=sandbox('console-app');
  run(`Object.assign(location,{pathname:'/console/tasks/new',search:''});
    state.connected=true;state.lastPath=currentPath();
    const history={pushState(a,b,path){location.pathname=path},replaceState(a,b,path){location.pathname=path}};
    const editorUI={saving:false};let dirty=true,allow=false;
    function editorIsDirty(){return dirty}
    async function confirmDialog(){return allow}
    renderRoute=()=>{state.lastPath=currentPath()}`);
  await run("goto('/console/tester')");
  assert.equal(run('location.pathname'),'/console/tasks/new');
  await run("allow=true;goto('/console/tester')");
  assert.equal(run('location.pathname'),'/console/tester');
  await run("location.pathname='/console/tasks/new';goto(currentPath(),true)");
  assert.equal(run('state.lastPath'),'/console/tasks/new');
  await run("allow=false;location.pathname='/console/tester';goto(currentPath(),true)");
  assert.equal(run('location.pathname'),'/console/tasks/new');
});
