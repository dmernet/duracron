import {test} from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';

function builder() {
  const ctx=vm.createContext({document:{readyState:'loading',addEventListener(){}},
    Blob,TextEncoder,TextDecoder,DecompressionStream});
  const run=code=>vm.runInContext(code,ctx);
  for(const file of ['import-zip','plugin-builder']) run(readFileSync(new URL('../js/'+file+'.js',import.meta.url),'utf8'));
  return {run,read:blob=>{ctx.blob=blob;return run('pbReadZip(blob).then(pbFromPackage)')}};
}

for(const name of ['inventory_plugin','duracron_comms','duracron_data']) test('new draft from '+name,async()=>{
  const {run,read}=builder();
  const bytes=readFileSync(new URL('../../console/assets/examples/'+name+'.zip',import.meta.url));
  const draft=await read(new Blob([bytes]));
  assert.notEqual(draft.identity.version,draft.origin.version);
  run('Object.assign(pbUI,'+JSON.stringify(draft)+')');
  assert.equal(run('JSON.stringify(pbValidate().errors)'),'[]');
  if(name==='inventory_plugin') assert.ok(run("pbFiles()['methods/_store.py']"));
  else {
    run("pbSetField('method.source',pbUI.methods[0].source+'\\n# changed')");
    assert.equal(run('pbUI.methods[1].source'),run('pbUI.methods[0].source'));
  }
  const again=await read(run('pbZip(pbFiles())'));
  assert.equal(again.methods.length,draft.methods.length);
  assert.equal(again.methods[0].handler,draft.methods[0].handler);
});

test('round trip all definitions, preserve external references and bump local pins',async()=>{
  const {run,read}=builder();
  run(`Object.assign(pbUI,pbStarter());
    for(const kind of Object.keys(PB_KINDS)) pbUI.defs.push(pbNewDefinition(kind));
    const task=pbDefinition(pbUI.defs[0]);
    task.settings={function_versions:{'text_tools.trim_1':'1.0.0','outside.fn':'1.0.0'}};
    pbUI.defs[0].raw=pbJson(task);`);
  const draft=await read(run('pbZip(pbFiles())'));
  assert.equal(draft.defs.length,8);
  const byKind=k=>JSON.parse(draft.defs.find(d=>d.kind===k).raw);
  assert.equal(byKind('tasks').nodes[1].config.method_version,'1.0.1');
  assert.equal(byKind('tasks').settings.function_versions['outside.fn'],'1.0.0');
  assert.equal(byKind('tasks').settings.function_versions['text_tools.trim_1'],'1.0.1');
  for(const kind of ['routes','schedules']) assert.equal(byKind(kind).task_version,'1.0.1');
  assert.equal(run('pbUI.identity.version'),'1.0.0');
});
test('reject unsafe paths, corrupt data and missing manifest before replacing the draft',async()=>{
  const {run,read}=builder();
  run('Object.assign(pbUI,pbStarter())');
  await assert.rejects(read(run("pbZip({'../bad':'x'})")),/Unsafe/);
  await assert.rejects(read(run("pbZip({'bad':'x'})")),/manifest/);
  const data=new Uint8Array(await run('pbZip(pbFiles())').arrayBuffer());
  data[50]^=1;
  await assert.rejects(read(new Blob([data])),/Corrupt/);
  assert.equal(run('pbUI.identity.plugin_id'),'text_tools');
});
