/* Read a plugin as a template. Never extract to disk or execute its code. */
'use strict';

function pbRequire(ok, message) {
  if (!ok) throw new Error(message);
}

async function pbReadZip(blob) {
  pbRequire(blob.size >= 22 && blob.size <= 50*1024*1024, 'Choose a ZIP file up to 50 MiB.');
  const bytes = new Uint8Array(await blob.arrayBuffer());
  const view = new DataView(bytes.buffer);
  const u16 = i=>view.getUint16(i,true), u32 = i=>view.getUint32(i,true);
  const decoder = new TextDecoder('utf-8',{fatal:true});
  let end = bytes.length-22;
  while (end>=Math.max(0,bytes.length-65557) && (u32(end)!==0x06054b50 || end+22+u16(end+20)!==bytes.length)) end--;
  pbRequire(end>=Math.max(0,bytes.length-65557) && !u32(end+4), 'Invalid or multi-part ZIP.');
  const count = u16(end+10), start = u32(end+16);
  pbRequire(count && count<=2000 && count===u16(end+8) && start+u32(end+12)===end, 'Invalid ZIP directory or too many entries.');
  const entries = new Map();
  let pos=start, total=0;
  for (let i=0;i<count;i++) {
    pbRequire(pos+46<=end && u32(pos)===0x02014b50, 'Invalid ZIP entry.');
    const method=u16(pos+10), packed=u32(pos+20), size=u32(pos+24), length=u16(pos+28), offset=u32(pos+42);
    const path=decoder.decode(bytes.subarray(pos+46,pos+46+length));
    const dir=path.endsWith('/');
    pbRequire(length<=1024 && !/[\\:\x00-\x1f]/.test(path) &&
      path.replace(/\/$/,'').split('/').every(k=>k && !['.','..','__proto__','constructor','prototype'].includes(k)), 'Unsafe ZIP path.');
    pbRequire(!(u16(pos+8)&1) && (u16(pos+40)&0xf000)!==0xa000 && [0,8].includes(method), 'Use unencrypted Store or Deflate entries without symlinks.');
    pbRequire(offset+30<=start && u32(offset)===0x04034b50 && u16(offset+8)===method && !(u16(offset+6)&1) &&
      decoder.decode(bytes.subarray(offset+30,offset+30+u16(offset+26)))===path,'Inconsistent ZIP headers.');
    const data=offset+30+u16(offset+26)+u16(offset+28);
    total+=size;
    pbRequire(data+packed<=start && total<=50*1024*1024 && !entries.has(path),'Duplicate, truncated or oversized ZIP contents (50 MiB limit).');
    if (!dir && !path.startsWith('__MACOSX/') && !path.endsWith('.DS_Store')) {
      entries.set(path,{method,packed,size,data,crc:u32(pos+16)});
    }
    pos+=46+length+u16(pos+30)+u16(pos+32);
  }
  pbRequire(pos===end,'Incomplete ZIP directory.');
  const roots=[...entries.keys()].filter(p=>/^([^/]+\/)?manifest\.json$/.test(p));
  pbRequire(roots.length===1,'Expected one manifest.json at the root or inside one plugin folder.');
  const prefix=roots[0].slice(0,-'manifest.json'.length);
  const files = new Map();
  for (const [path,entry] of entries) {
    pbRequire(path.startsWith(prefix),'The ZIP contains multiple package roots.');
    const {method,packed,size,data,crc}=entry;
    const input=bytes.subarray(data,data+packed);
    let content=input;
    if (method===8) {
      const stream=new Blob([input]).stream().pipeThrough(new DecompressionStream('deflate-raw'));
      const reader=stream.getReader();
      content=new Uint8Array(size);
      let written=0;
      while (true) {
        const {done,value}=await reader.read();
        if (done) break;
        if (written+value.length>size) { await reader.cancel(); throw new Error('Incorrect ZIP entry size.'); }
        content.set(value,written);
        written+=value.length;
      }
      pbRequire(written===size,'Incomplete compressed file.');
    }
    pbRequire(content.length===size && pbCrc32(content)===crc,'Corrupt ZIP entry: '+path);
    if (/(^|\/)__pycache__\/|\.pyc$/.test(path)) continue;
    try { files.set(path.slice(prefix.length),decoder.decode(content)); }
    catch { throw new Error('Only UTF-8 text files can be used in a draft. Unsupported file: '+path); }
  }
  return files;
}

function pbNextVersion(version) {
  pbRequire(typeof version==='string' && PB_SEMVER.test(version),'Expected a version like 1.0.0.');
  const [major,minor,patch]=version.split('.');
  return [major,minor,String(BigInt(patch)+1n)].join('.');
}

function pbRemapTask(task, versions) {
  const visit = nodes=>{
    if (!Array.isArray(nodes)) return;
    for (const node of nodes) {
      const c=node?.config;
      if (!pbObject(c)) continue;
      if (node.node_type==='method') c.method_version=versions.methods.get(c.method_id+'@'+c.method_version) ?? c.method_version;
      if (node.node_type==='subflow') c.task_version=versions.tasks.get(c.task_id+'@'+c.task_version) ?? c.task_version;
      visit(c.nodes);
      for (const branch of Array.isArray(c.branches)?c.branches:[]) visit(branch?.nodes);
    }
  };
  visit(task.nodes);
  const pins=task.settings?.function_versions;
  if (pbObject(pins)) for (const [id,v] of Object.entries(pins)) pins[id]=versions.functions.get(id+'@'+v) ?? v;
}

function pbFromPackage(files) {
  const used=new Set();
  function read(path) {
    pbRequire(typeof path==='string' && files.has(path),'Missing package file: '+path);
    used.add(path);
    return files.get(path);
  }
  function json(path) {
    const text=read(path);
    try { const data=JSON.parse(text); if (pbObject(data)) return data; } catch {}
    throw new Error('Expected a JSON object in '+path);
  }
  const man=json('manifest.json');
  pbRequire(typeof man.plugin_id==='string' && PB_PLUGIN_RE.test(man.plugin_id) && typeof man.name==='string','Invalid plugin ID or name.');
  pbRequire([1,2].includes(man.manifest_version??1) && (man.entrypoint??'__init__.py')==='__init__.py','Only revision 1 or 2 plugins with an __init__.py entrypoint are supported.');
  const methods=man.methods??[], functions=man.functions??[], resources=man.resources??{};
  pbRequire(Array.isArray(methods) && Array.isArray(functions) && (methods.length || functions.length) && pbObject(resources),'Invalid exports or resources.');
  const draft=JSON.parse(pbBlank);
  const versions={methods:new Map(),functions:new Map(),tasks:new Map()};
  function upgrade(kind,id,version) {
    const key=id+'@'+version;
    pbRequire(typeof id==='string' && id && !versions[kind].has(key),'Invalid or duplicate export: '+key);
    const next=pbNextVersion(version);
    versions[kind].set(key,next);
    return next;
  }
  draft.identity={plugin_id:man.plugin_id,name:man.name,version:pbNextVersion(man.version),
    description:String(man.description??''),engine_api_version:String(man.engine_api_version??'^1.0'),
    requirements:files.has('requirements.txt')?read('requirements.txt'):''};
  if (methods.length) draft.methods=methods.map((m,i)=>{
    const match=/^methods\.([A-Za-z_]\w*):([A-Za-z_]\w*)$/.exec(m?.entrypoint);
    pbRequire(match,'Unsupported method entrypoint: '+m?.entrypoint);
    const [,module,handler]=match;
    const source=read('methods/'+module+'.py');
    pbRequire(new RegExp('^def\\s+'+handler+'\\s*\\(','m').test(source),'Missing Python definition for '+m.entrypoint);
    return {...pbNewMethod(i),module,handler,source,imported:true,
      method_id:m.method_id,version:upgrade('methods',m.method_id,m.version),
      name:String(m.name??''),description:String(m.description??''),timeout:Number(m.timeout??30),
      max_attempts:Number(m.retry_policy?.max_attempts??1),delay_seconds:Number(m.retry_policy?.delay_seconds??0),
      side_effect:!!m.side_effect,idempotency:String(m.idempotency??'none'),
      input_schema:pbJson(m.input_schema??{}),output_schema:pbJson(m.output_schema??{})};
  });
  for (const f of functions) {
    const match=/^functions\.([A-Za-z_]\w*):([A-Za-z_]\w*)$/.exec(f?.entrypoint);
    pbRequire(match,'Unsupported function entrypoint: '+f?.entrypoint);
    const source=read('functions/'+match[1]+'.py');
    f.version=upgrade('functions',f.function_id,f.version);
    const slot=draft.defs.length+1;
    f.entrypoint='functions.fn_'+slot+':'+match[2];
    draft.defs.push({kind:'functions',slot,source,raw:pbJson(f)});
  }
  const docs=[];
  for (const [kind,paths] of Object.entries(resources)) {
    pbRequire(Object.hasOwn(PB_KINDS,kind) && kind!=='functions' && Array.isArray(paths),'Unsupported resource group: '+kind);
    paths.forEach((path,i)=>{
      pbRequire(typeof path==='string' && path.startsWith('resources/'+kind+'/') && path.endsWith('.json') && !used.has(path),'Invalid resource path: '+path);
      const doc=json(path);
      if (kind==='tasks') doc.version=upgrade(kind,doc.task_id,doc.version);
      docs.push({kind,slot:i+1,doc});
    });
  }
  for (const {kind,slot,doc} of docs) {
    if (kind==='tasks') pbRemapTask(doc,versions);
    if (kind==='routes' || kind==='schedules') doc.task_version=versions.tasks.get(doc.task_id+'@'+doc.task_version) ?? doc.task_version;
    draft.defs.push({kind,slot,raw:pbJson(doc)});
  }
  const extras={};
  for (const [path,text] of files) {
    if (used.has(path)) continue;
    pbRequire(!/^functions\/fn_\d+\.py$/.test(path) && !/^resources\/[^/]+\/\d+\.json$/.test(path),'Auxiliary file conflicts with a generated path: '+path);
    extras[path]=text;
  }
  draft.origin={id:man.plugin_id,version:man.version,extras,methodCount:methods.length};
  return draft;
}

function pbBindImport(root) {
  const input=$('#pbArchive',root);
  const button=$('#pbImport',root);
  button.onclick=()=>input.click();
  input.onchange=async()=>{
    const file=input.files[0];
    input.value='';
    if (!file) return;
    button.disabled=true;
    button.textContent='Reading ZIP…';
    try {
      const draft=pbFromPackage(await pbReadZip(file));
      const {id,version,extras,methodCount}=draft.origin;
      const summary=Object.entries(PB_KINDS).map(([kind,label])=>[label,draft.defs.filter(d=>d.kind===kind).length])
        .filter(([,count])=>count).map(([label,count])=>label+' × '+count);
      summary.unshift('Method × '+methodCount);
      if (!button.isConnected) return;
      openModal({
        title:'Create a new draft from ZIP',
        body:`<div class="pb-import"><p>${esc(file.name)}</p>
          <b>${esc(id)} · ${esc(version)} → ${esc(draft.identity.version)}</b>
          <p>${esc(summary.join(' · '))}</p>
          <p>Plugin, method, function and task patch versions increase together. Review references before packaging.</p>
          ${!methodCount?'<p>This package only exports functions. Complete the blank method before packaging.</p>':''}
          <details><summary>Supporting files (${Object.keys(extras).length})</summary>${Object.keys(extras).map(name=>`<div class="mono">${esc(name)}</div>`).join('')}</details>
          <p>This replaces the current draft in this tab. The original ZIP stays unchanged. No files are uploaded or executed.</p></div>`,
        footer:'<button class="btn" data-cancel>Cancel</button><button class="btn primary" data-create>Create draft</button>',
        onMount(modal,close) {
          $('[data-cancel]',modal).onclick=close;
          $('[data-create]',modal).onclick=()=>{
            close();
            Object.assign(pbUI,draft,{step:'plugin',tab:'settings'});
            renderPluginBuilderView(root);
            toast('New draft created');
          };
        }
      });
    } catch (err) {
      openModal({title:'Could not read plugin ZIP',body:`<p class="pb-import">${esc(err.message)} Your current draft is unchanged.</p>`});
    } finally {
      button.disabled=false;
      button.textContent='New from ZIP';
    }
  };
}
