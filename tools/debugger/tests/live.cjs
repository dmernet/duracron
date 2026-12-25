const {chromium} = require('playwright');
(async()=>{const browser=await chromium.launch({channel:"chrome",headless:true});try{
const page=await browser.newPage();const errors=[];
page.on('pageerror',e=>errors.push(e.message));
const dir='file://'+process.cwd()+'/tools/debugger/';
await page.goto(dir+'tests/fixture.html');await page.waitForFunction(()=>document.querySelector('#result').textContent.includes('failed'));
const report = await page.locator('#result').textContent();
console.log(report);
if (!/\b0 failed/.test(report)) throw Error(report);
await page.goto(dir+'index.html');
console.log(await page.evaluate(async()=>{
const panel=document.createElement('div'),tab={};
const reader=liveReader(panel,tab);
const data=new TextEncoder().encode('id: 1\nevent: delta\ndata: {"text":"🌍"}\n\nid: 2\nevent: done\ndata: {}\n\n');
const stream=new ReadableStream({start(c){for(const b of data)c.enqueue(Uint8Array.of(b));c.close()}});
await reader.consume(new Response(stream),'sse','temporary',new AbortController(),1);
if(!panel.textContent.includes('🌍')||!panel.textContent.includes('Closed'))throw Error(panel.textContent);
state.connected=true;
const orig=api;
try {
  api=async (method,path,options)=>{
    if (path==='/api/v1/functions/preview') {
      const body=options.body;
      if (body.timezone!=='Asia/Shanghai'||!body.expression.startsWith('${now()')) throw Error('Incorrect sample');
      return {ok:true,data:{value:'2024-02-01'}};
    }
    return {ok:true,data:{items:[],total:0}};
  };
  viewMethods(document.querySelector('#view'));
  await document.querySelector('#functionsShow').onclick();
  await document.querySelector('#dcTry').onclick();
  if(!document.querySelector('#dcResult').textContent.includes('2024-02-01'))throw Error('Missing preview');
} finally {api=orig;state.connected=false;}
return [panel.textContent,responseTask('sse').nodes[3].config.method_id,bundlePreviewHtml({items:[{kind:'schema',key:'demo',action:'create',indexes:[]}]}).length]
}));
await page.evaluate(async examples=>{
  for(const example of examples)builderFromDefinition(example);
  for(const [key,t] of Object.entries(BUILDER_TEMPLATES)){
    const def=builderBuild(t.build()).def;
    try {builderFromDefinition(def);} catch(e){throw Error(key+' '+e.message);}
  }
  const source=builderBuild(builderTemplateLog()).def;
  let rejected=false;
  try {builderFromDefinition({...source,extra:true});} catch {rejected=true;}
  if(!rejected)throw Error('Lost extra fields');
  const calls=[];
  let saved;
  state.connected=true;
  wb.methods=[{method_id:'test.lookup',version:'2.0.0',name:'Lookup',description:'Find records',
    input_schema:{properties:{query:{type:'string'}},required:['query']}}];
  fetchAllPages=async()=>({res:{ok:true},items:wb.methods});
  api=async(method,path,opts)=>{
    calls.push(method);
    if(method==='GET')return {ok:true,data:{status:'draft',definition:saved}};
    saved=opts.body;
    return {ok:true};
  };
  openTab('builder');
  await Promise.resolve();
  document.querySelector('[data-find-method=""]').click();
  const search=document.querySelector('.modal-body input');
  search.value='records 2.0';
  search.dispatchEvent(new Event('input'));
  document.querySelector('[data-pick]').click();
  const step=builderCurrent().blocks.at(-1);
  if(step.method_id!=='test.lookup'||!step.inputs[0].required)throw Error('Method picker');
  await builderSave(false);
  await builderSave(false);
  if(calls.join()!=='POST,GET,PUT')throw Error(calls);
  await openSavedBuilder(saved.task_id,saved.version);
  if(!equalJson(builderBuild(builderCurrent()).def,saved)||!wb.active.base)throw Error('Draft import');
  useMethodInBuilder(wb.methods[0]);
  document.querySelector('[data-destination="new"]').click();
  if(builderCurrent().blocks.length!==1 || builderCurrent().blocks[0].method_version!=='2.0.0')throw Error('Method handoff');
  document.querySelector('.task-help').click();
  if(!document.querySelector('.task-tip:popover-open'))throw Error('Missing help');
},['loop_items','step_data_passing'].map(id=>JSON.parse(require('node:fs').readFileSync('examples/tasks/'+id+'.json','utf8'))));
if(errors.length)throw Error(errors.join(' / '));
}finally{await browser.close()}})().catch(e=>{console.error(e);process.exit(1)})
