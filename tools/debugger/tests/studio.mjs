// Run with node --test debugger/tests/studio.mjs. Builder studio tests, no live writes.
import {test} from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';

function sandbox(...files) {
  const ctx = vm.createContext({
    wb:{active:{kind:'builder'},methods:[]}, state:{devTools:true},
    dateLocale:'en-US', location:{hash:''}, URLSearchParams,
    document:{readyState:'loading',addEventListener(){}},
    $:()=>null, toast(){},tabBar(){},esc:String
  });
  const run = code=>vm.runInContext(code,ctx);
  for (const file of files) {
    run(readFileSync(new URL('../js/'+file+'.js',import.meta.url),'utf8'));
  }
  return run;
}
const builder = ()=>sandbox('views-builder','builder-studio');

test('all templates compile with a trace and folding never changes the definition',()=>{
  const run=builder();
  run('wb.active.studioSample={context:{input:{},nodes:{}},run_id:"r"}');
  for(const key of run('Object.keys(BUILDER_TEMPLATES)')) {
    run(`wb.active.builder=BUILDER_TEMPLATES.${key}.build()`);
    const before=run('JSON.stringify(builderBuild(builderCurrent()).def)');
    run('builderWalkBlocks(builderCurrent().blocks,b=>{b.collapsed=true;studioBoundary(b);studioTrace(b)})');
    assert.equal(run('JSON.stringify(builderBuild(builderCurrent()).def)'),before,key);
  }
});

test('undo restores nested blocks and references without persisting a sample',()=>{
  const run=builder();
  run(`wb.active.builder=builderTemplateLoop(); const st=builderCurrent();
    st.testCtx={nodes:{node:{output:"private"}}};
    renderBuilderForm=()=>{};updateBuilderPreview=()=>studioRecord();studioRecord();`);
  const def=run('JSON.stringify(builderBuild(st).def)');
  run('st.blocks.push(st.blocks[0].body.pop());studioRecord();studioRestore(wb.active,true)');
  assert.equal(run('JSON.stringify(builderBuild(builderCurrent()).def)'),def);
  assert.equal(run('JSON.stringify(wb.active.studioHistory).includes("private")'),false);
  run('studioRestore(wb.active,false)');
  assert.equal(run('builderCurrent().blocks.length'),2);
});

test('historical execution is version scoped and captured outputs override recorded outputs',async()=>{
  const run=builder();
  run(`wb.active.builder=builderTemplateLog(); wb.active.source='t@1';
    renderBuilderForm=()=>{};updateBuilderPreview=()=>{};
    const sample={task_id:'t',version:'2',context:{input:{message:'old'},nodes:{log:{output:4}}},
      clocks:{run_start:'2027-01-01T00:00:00Z'}};
    const api=async()=>({ok:true,data:sample})`);
  await run("builderHistorySample('r','e')");
  assert.equal(run('wb.active.studioSample'),undefined);
  run("sample.version='1'");
  await run("builderHistorySample('r','e')");
  assert.equal(run('studioInstant(wb.active)'),'2027-01-01T00:00:00Z');
  assert.equal(run('builderTestContext(builderCurrent()).input.message'),'old');
  run("builderCaptureTestOutput(builderCurrent(),'log',42)");
  assert.equal(run('builderTestContext(builderCurrent()).nodes.log.output'),42);
  assert.equal(run('sample.context.nodes.log.output'),4);
});

test('node preview only posts inspect and preview and pins a sample outside the definition',async()=>{
  const run=builder();
  run(`wb.active.builder=builderTemplateLog();
    document.createElement=()=>({});
    const calls=[], els={},dialog={open:true,querySelector(s){
      if (['[data-code]','[data-jump]'].includes(s)) return null;
      return els[s]??={querySelectorAll:()=>[],replaceChildren(){},append(){}};
    }};
    studioDialog=()=>dialog;
    const api=async(method,url,{body})=>{
      calls.push({url,body});
      return {ok:true,data:{references:[],used_references:[],type:'object',value:{message:'sku'}}};
    };
    const before=JSON.stringify(builderBuild(wb.active.builder).def);
    studioPreview(builderCurrent(),builderCurrent().blocks[0]);
    els['[data-context]'].value=JSON.stringify({input:{message:'sku'}});
    els['[data-instant]'].value='2027-01-01T08:00:00+08:00';`);
  await run("els['[data-run]'].onclick()");
  assert.equal(run('calls.map(x=>x.url.split("/").pop()).join(",")'),'inspect,preview');
  assert.equal(run('calls[1].body.node_id'),'log');
  assert.equal(run('calls[1].body.context.input.message'),'sku');
  run("els['[data-pin]'].onclick()");
  assert.equal(run('studioInstant(wb.active)'),'2027-01-01T08:00:00+08:00');
  assert.ok(run("before===JSON.stringify(builderBuild(wb.active.builder).def)"));
});
