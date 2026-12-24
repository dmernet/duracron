'use strict';
// Isolated fixture. No real storage or network accesses.
(async function(){
  let passed=0,failed=0,now=1000;
  const calls=[];
  const clock=Date.now;
  Date.now=()=>now;
  function check(ok,message){
    const line=document.createElement('li');
    line.textContent=(ok?'PASS ':'FAIL ')+message;
    if(ok)passed++;else failed++;
    $('ol').append(line);
  }
  try{
    const storage=new Map();
    Object.defineProperty(window,'localStorage',{value:{
      getItem:k=>storage.get(k),setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)
    }});
    wb.profiles=[makeProfile('Fixture','https://fixture.invalid/base')];
    wb.id=profileForTest().id;
    function profileForTest(){return wb.profiles[0];}
    wb.active={kind:'fixture'};state.baseUrl=profile().baseUrl;
    state.connected=true;state.conn.readyOk=true;state.token='demo';
    let release;
    window.fetch=async(url,options)=>{
      calls.push({url,options});
      if(url.endsWith('/slow'))return new Promise(resolve=>release=resolve);
      return Response.json({items:[],total:0});
    };
    check(policy('GET','/webhooks/example').blocked,'Production blocks GET Webhooks');
    wb.until=now+600000;
    check(!policy('POST','/tasks').blocked,'Unlock permits changes');
    now+=600001;
    check(policy('POST','/tasks').blocked,'Lock expires at dispatch');
    await request('GET','/tasks?foo=private');
    check(calls[0].url==='https://fixture.invalid/base/tasks?foo=private','Path prefix preserved');
    check(!JSON.stringify(state.reqLog).includes('private'),'Query values omitted');
    const slow=request('GET','/runs/slow').catch(e=>e instanceof ExpiredRequest);
    wb.mount++;release(Response.json({items:[]}));
    check(await slow,'Delayed response invalidated');
    check(!JSON.stringify(mask({nested:[{API_Key:'abc'}]})).includes('abc'),'Nested keys masked');
    check(pageRows([[null],[5],[1]],{},{col:0,dir:1})[0].idx===2,'Original row index preserved');
    check(diffJson({x:null,y:0},{y:false}).length===2,'Missing, null, zero and false differ');
    check(graphPositions({entry_node_id:'a',nodes:[{node_id:'a'},{node_id:'b'}],edges:[{source:'a',target:'b'},{source:'b',target:'a'}]}).size===2,'Cycle terminates');
    localStorage.setItem=()=>{throw Error('quota');};
    check(!writeStore('test',{})&&!!$('#storageWarning').textContent,'Quota failure is visible');
  }catch(error){check(false,error.stack||error.message);}
  finally{Date.now=clock;$('#result').textContent=passed+' passed, '+failed+' failed';}
})();
