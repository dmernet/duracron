// Run with node --test plugin-builder/tests/test_plugin_builder.mjs.
import {test} from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';

test('standalone plugin builder validates and packages a manifest',()=>{
  const ctx = vm.createContext({
    document:{readyState:'loading',addEventListener(){}},
    window:{}, location:{origin:'http://localhost:8080'}, TextEncoder, Blob,
  });
  const run = code=>vm.runInContext(code,ctx);
  run(readFileSync(new URL('../js/plugin-builder.js',import.meta.url),'utf8'));
  run(`pbUI.identity.plugin_id='demo';pbUI.identity.name='Demo';
    pbUI.methods[0].method_id='demo.query';pbUI.methods[0].description='Query records';`);
  assert.deepEqual(JSON.parse(run('JSON.stringify(pbValidate().errors)')),[]);
  const manifest = JSON.parse(run('JSON.stringify(pbManifest())'));
  assert.equal(manifest.plugin_id,'demo');
  assert.equal(manifest.methods[0].entrypoint,'methods.query:execute');
  assert.equal(manifest.methods[0].idempotency,'execution_id');
  const files = JSON.parse(run('JSON.stringify(Object.keys(pbFiles()))'));
  assert.ok(files.includes('manifest.json'));
  assert.ok(files.includes('methods/query.py'));
  assert.ok(files.includes('__init__.py'));
  assert.equal(run('pbZipName()'),'demo-1.0.0.zip');
  run("pbUI.methods[0].source='def nothing(): pass'");
  assert.ok(run('pbValidate().errors.some(e=>e.includes("execute"))'));
});

test('example ZIP and field targets for multi-method validation', async () => {
  const ctx = vm.createContext({
    document:{readyState:'loading', addEventListener(){}}, TextEncoder, Blob
  });
  const run = code => vm.runInContext(code,ctx);
  run(readFileSync(new URL('../js/plugin-builder.js',import.meta.url),'utf8'));
  run('Object.assign(pbUI,pbStarter())');
  assert.equal(run('pbValidate().errors.length'),0);
  const bytes = await run('pbZip(pbFiles())').arrayBuffer();
  assert.equal(new DataView(bytes).getUint32(0,true),0x04034b50);
  run(`pbUI.methods.push({...pbUI.methods[0],method_id:'demo.module',module:'second',input_schema:'{'})`);
  assert.equal(run('pbValidate().targets[0].field'),'MInput');
  assert.equal(run('pbValidate().targets[0].method'),1);
  run("pbUI.methods[1].module='__init__'");
  assert.equal(run('pbValidate().targets[0].field'),'MMod');
});

test('bundle resources and function exports are packaged and validated together',()=>{
  const ctx = vm.createContext({
    document:{readyState:'loading',addEventListener(){}}, TextEncoder, Blob
  });
  const run = code=>vm.runInContext(code,ctx);
  run(readFileSync(new URL('../js/plugin-builder.js',import.meta.url),'utf8'));
  run('Object.assign(pbUI,pbStarter())');
  assert.equal(run('pbManifest().resources'),undefined);
  assert.equal(run('pbManifest().manifest_version'),undefined);
  run('for (const kind of Object.keys(PB_KINDS)) pbUI.defs.push(pbNewDefinition(kind))');
  assert.equal(run('pbValidate().errors.length'),0);
  const files=JSON.parse(run('JSON.stringify(pbFiles())'));
  const manifest=JSON.parse(files['manifest.json']);
  assert.equal(manifest.manifest_version,2);
  assert.equal(manifest.functions[0].entrypoint,'functions.fn_1:transform');
  assert.match(files['functions/fn_1.py'],/def transform/);
  assert.equal(Object.keys(manifest.resources).length,7);
  const read=kind=>JSON.parse(files[manifest.resources[kind][0]]);
  const task=read('tasks');
  assert.equal(task.nodes[1].config.method_id,manifest.methods[0].method_id);
  for(const kind of ['routes','schedules']){
    assert.equal(read(kind).task_id,task.task_id);
    assert.equal(read(kind).task_version,task.version);
  }
  for(const kind of ['seeds','samples','migrations']) assert.equal(read(kind).schema,read('schemas').key);
  run("pbUI.defs[1].raw='{'");
  assert.equal(run('pbValidate().targets[0].definition'),1);
  run('pbUI.defs.splice(0,2)');
  assert.ok(run("pbValidate().errors.some(e=>e.includes('referenced task'))"));
  run("pbUI.defs[1].source='def wrong(): pass'");
  assert.ok(run("pbValidate().errors.some(e=>e.includes('entrypoint'))"));
});
