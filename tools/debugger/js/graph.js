'use strict';
const taskPath=([id,v])=>'/tasks/'+encodeURIComponent(id)+'/versions/'+encodeURIComponent(v);
function graphPositions(d){
  const depth=new Map([[d.entry_node_id,0]]),queue=[d.entry_node_id];
  for(const id of queue)for(const e of d.edges)if(e.source===id&&!depth.has(e.target)){
    depth.set(e.target,depth.get(id)+1);queue.push(e.target);
  }
  const last=Math.max(...depth.values())+1,counts=new Map();
  return new Map(d.nodes.map(n=>{
    const level=depth.get(n.node_id)??last,index=counts.get(level)||0;
    counts.set(level,index+1);
    return [n.node_id,{x:32+level*270,y:70+index*126}];
  }));
}
function drawGraph(root,d,attempts,t,ta){
  const pos=graphPositions(d),points=[...pos.values()];
  const width=Math.max(300,...points.map(p=>p.x+245)),height=Math.max(240,...points.map(p=>p.y+120));
  const edges=d.edges.map((e,i)=>{
    const a=pos.get(e.source),b=pos.get(e.target);
    if(!a||!b)return '';
    const x=a.x+188,y=a.y+40,end=b.y+40;
    const path=b.x>a.x?`M${x} ${y} C${x+45} ${y} ${b.x-45} ${end} ${b.x} ${end}`:`M${x} ${y} h20 V${15+i%5*7} H${b.x-20} V${end} H${b.x}`;
    return `<path d="${path}" marker-end="url(#arrow)" fill="none" stroke="var(--muted)"/><text x="${x+6}" y="${y-6-(i%3)*13}">${esc(e.source_port||'')}</text>`;
  }).join('');
  const nodes=d.nodes.map((n,i)=>{
    const {x,y}=pos.get(n.node_id);
    const rows=attempts.filter(a=>a.node_id===n.node_id);
    const counts=new Map();
    for(const r of rows)counts.set(r.status,(counts.get(r.status)||0)+1);
    const status=Array.from(counts,([k,v])=>k+' ×'+v).join(' · ')||(ta?'':'No execution recorded');
    const color=counts.has('failed')?'var(--red)':rows.length?'var(--accent-2)':'var(--accent)';
    const label=n.node_type+(n.node_type==='subflow'?' · '+n.config?.task_id:'');
    return `<g data-node="${i}" transform="translate(${x},${y})"><title>${esc(n.node_id+' '+label+' '+status)}</title><rect width="188" height="80" rx="10" fill="var(--panel-2)" stroke="${color}"/><text x="12" y="21" font-weight="bold">${esc(n.node_id.slice(0,23))}</text><text x="12" y="44">${esc(label.slice(0,24))}</text><text x="12" y="65" style="fill:${color}">${esc(status.slice(0,25))}</text></g>`;
  }).join('');
  root.innerHTML=`<div class="row gap-6 wrap"><button class="btn sm">−</button><button class="btn sm">+</button><button class="btn sm">Fit</button><button class="btn sm">Reset</button><input class="input" style="width:160px" placeholder="Find node ID"><select class="select" style="width:180px" aria-label="Select node"><option value="">Nodes</option>${d.nodes.map((n,i)=>`<option value="${i}">${esc(n.node_id)}</option>`).join('')}</select></div><div class="canvas"><svg width="${width}" height="${height}" viewBox="0 0 ${width} ${height}"><defs><marker id="arrow" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto"><path d="M0 0L8 4L0 8Z" fill="var(--muted)"/></marker></defs>${edges}${nodes}</svg></div>`;
  const canvas=$('.canvas',root),svg=$('svg',root);
  const scale=z=>{t.zoom=Math.max(.25,Math.min(2,z));svg.setAttribute('width',width*t.zoom);svg.setAttribute('height',height*t.zoom);};
  scale(t.zoom||1);canvas.scrollTo(t.left||0,t.top||0);
  canvas.onscroll=()=>{t.left=canvas.scrollLeft;t.top=canvas.scrollTop;};
  $$('button',root).forEach((b,i)=>b.onclick=()=>{scale([t.zoom-.15,t.zoom+.15,Math.min(canvas.clientWidth/width,canvas.clientHeight/height),1][i]);if(i>1)canvas.scrollTo(0,0);});
  canvas.onpointerdown=e=>{
    if(e.target.closest('[data-node]'))return;
    canvas.setPointerCapture(e.pointerId);
    canvas.onpointermove=v=>canvas.scrollBy(-v.movementX,-v.movementY);
    canvas.onlostpointercapture=()=>canvas.onpointermove=null;
  };
  function select(i){
    const n=d.nodes[i];if(!n)return;
    if(root.id==='builderGraph' && builderFocusNode(n.node_id))return;
    const c=n.config||{};
    inspect(`<h3>${esc(n.node_id)}</h3><div class="row wrap gap-6"><button class="btn sm" id="copyNode">Copy ID</button>${ta?'<button class="btn sm" id="sourceNode">Go to JSON</button>':''}${c.method_id&&c.method_version?'<button class="btn sm" id="methodLink">Method</button>':''}${n.node_type==='subflow'&&c.task_id&&c.task_version?'<button class="btn sm" id="childTask">Subflow</button>':''}</div>${jsonBlock(c,'short')}<div id="attemptInfo"></div>`);
    $('#copyNode').onclick=()=>copyText(n.node_id);
    if($('#sourceNode'))$('#sourceNode').onclick=()=>{
      $('#graphToggle').click();
      if($('#jsonEditorWrap').classList.contains('hidden'))$('#toggleTaskViewBtn')?.click();
      const j=ta.value.indexOf(JSON.stringify(n.node_id),ta.value.indexOf('"nodes"'));
      ta.focus();if(j>=0)ta.setSelectionRange(j,j+n.node_id.length+2);
    };
    if($('#methodLink'))$('#methodLink').onclick=()=>openMethodDetail(c.method_id,c.method_version);
    if($('#childTask'))$('#childTask').onclick=()=>openTaskVersion(c.task_id,c.task_version);
    if(!ta)selectExecution(n.node_id,true);
  }
  svg.onclick=e=>{const node=e.target.closest('[data-node]');if(node)select(node.dataset.node);};
  $('select',root).onchange=e=>select(e.target.value);
  $('input',root).onkeydown=e=>{
    if(e.key==='Enter'){
      const i=d.nodes.findIndex(n=>n.node_id===e.target.value);
      if(i<0)return toast('Node not found','warn');
      $('[data-node="'+i+'"]',root).scrollIntoView({block:'nearest',inline:'center'});select(i);
    }
  };
}
function selectExecution(id,byNode=false){
  const data=state.drawer?.data;if(!data)return;
  const all=data.nodes.items,exact=!byNode&&all.find(x=>x.execution_id===id);
  const rows=all.filter(x=>x.node_id===(exact?.node_id||id)).sort((a,b)=>String(a.created_at).localeCompare(String(b.created_at))||String(a.execution_id).localeCompare(String(b.execution_id)));
  if(!byNode||!$('#attemptInfo'))inspect('<div id="attemptInfo"></div>');
  const target=$('#attemptInfo');
  if(!rows.length){target.textContent='No execution recorded';return;}
  const selected=exact||rows.filter(x=>x.status==='failed').at(-1)||rows.at(-1);
  state.drawer.selected=selected.execution_id;
  const scopes=new Map();
  for(const row of rows)scopes.set(row.scope_key,row);
  const events=data.events.items.filter(x=>x.execution_id?x.execution_id===selected.execution_id:x.node_id===selected.node_id);
  target.innerHTML=`<h3>${esc(selected.node_id)} · Attempts</h3>${Array.from(scopes,([scope,last])=>`<h4>${esc(scope||'root')} · latest ${esc(last.status)}</h4>${rows.filter(x=>x.scope_key===scope).map(x=>`<button class="btn sm ${x===selected?'primary':''}" data-execution="${esc(x.execution_id)}">#${esc(x.attempt)} ${esc(x.status)}</button>`).join('')}`).join('')}${jsonBlock({...selected,elapsed_ms:elapsed(selected),input:Object.hasOwn(selected,'input')?selected.input:'Unavailable',output:Object.hasOwn(selected,'output')?selected.output:'Unavailable'},'tall')}${jsonBlock(events,'short')}`;
  $$('[data-execution]',target).forEach(b=>b.onclick=()=>selectExecution(b.dataset.execution));
}
function elapsed(r){
  const end=r.completed_at||r.finished_at;
  if(!r.started_at||(!end&&r.status!=='running'))return 'Unavailable';
  return (end?Date.parse(end):Date.now())-Date.parse(r.started_at);
}
function diffJson(a,b,path='',all=false){
  if(equalJson(a,b))return all?[{path,status:'same',value:a}]:[];
  if(a&&b&&typeof a==='object'&&typeof b==='object'&&Array.isArray(a)===Array.isArray(b)){
    const out=[];
    if(Array.isArray(a)&&['/nodes','/edges','/attempts'].includes(path)){
      function index(values){
        const counts=new Map();
        return Object.fromEntries(values.map(x=>{
          const key=JSON.stringify(path==='/nodes'?x.node_id:path==='/edges'?[x.source,x.source_port,x.target]:[x.node_id,x.scope_key,x.attempt]);
          const i=counts.get(key)||0;counts.set(key,i+1);
          return [key+'#'+i,x];
        }));
      }
      a=index(a);b=index(b);
      if(!equalJson(Object.keys(a),Object.keys(b)))out.push({path,status:'order or membership',left:Object.keys(a),right:Object.keys(b)});
    }
    for(const k of new Set([...Object.keys(a),...Object.keys(b)])){
      const p=path+'/'+k;
      if(!Object.hasOwn(a,k))out.push({path:p,status:'added',right:b[k]});
      else if(!Object.hasOwn(b,k))out.push({path:p,status:'removed',left:a[k]});
      else out.push(...diffJson(a[k],b[k],p,all));
    }
    return out;
  }
  return [{path,status:'changed',left:a,right:b,...(path.endsWith('/elapsed_ms')&&Number.isFinite(a)&&Number.isFinite(b)?{delta_ms:b-a}:{})}];
}
async function mountCompare(t,root){
  const [kind,left,right]=t.identity;
  async function get(key){
    const path=kind==='task'?taskPath(key):'/runs/'+encodeURIComponent(key);
    const res=await api('GET',path);
    if(!res.ok)throw Error('Comparison input unavailable');
    if(kind==='task')return res.data.definition;
    const rows=await fetchAllPages(path+'/nodes');
    if(rows.partial)throw Error('Partial execution data. Retry after refresh.');
    const groups=new Map(),ambiguous=[],attempts=[];
    for(const x of rows.items){
      const k=JSON.stringify([x.node_id,x.scope_key,x.attempt]);
      if(!groups.has(k))groups.set(k,[]);
      groups.get(k).push({...x,elapsed_ms:elapsed(x)});
    }
    for(const group of groups.values())(group.length===1?attempts:ambiguous).push(...group);
    return {...res.data,elapsed_ms:elapsed(res.data),attempts,ambiguous};
  }
  try{
    let [a,b]=await Promise.all([get(left),get(right)]);
    if(!a||!b||!a.task_id||a.task_id!==b.task_id)throw Error('Select two saved versions or Runs of the same Task');
    root.innerHTML='<div class="row gap-6"><button class="btn">Swap</button><label><input type="checkbox" checked> Differences only</label><button class="btn">Copy sanitized diff</button></div><h3></h3><div class="result"></div>';
    const [swap,copy]=$$('button',root);
    function paint(){
      $('h3',root).textContent=t.identity.slice(1).join(' → ');
      const left=mask(a),right=mask(b),ambiguous=[];
      if(kind==='run'){
        for(const [side,obj] of [['left',left],['right',right]]){
          if(obj.ambiguous.length)ambiguous.push({side,status:'ambiguous attempts',items:obj.ambiguous});
          delete obj.ambiguous;
        }
      }
      const diff=[...ambiguous,...diffJson(left,right,'',!$('input',root).checked)];
      $('.result',root).innerHTML=jsonBlock(diff,'bare');copy.onclick=()=>copyText(JSON.stringify(diff,null,2));
    }
    swap.onclick=()=>{[a,b]=[b,a];t.identity=[kind,t.identity[2],t.identity[1]];persistWorkspace();paint();};
    $('input',root).onchange=paint;paint();
  }catch(e){
    if(e instanceof ExpiredRequest)return;
    root.textContent=e.message+' ';
    const retry=document.createElement('button');retry.className='btn';retry.textContent='Retry';retry.onclick=()=>mountCompare(t,root);root.append(retry);
  }
}
