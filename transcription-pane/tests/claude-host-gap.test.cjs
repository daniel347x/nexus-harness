// A Claude host restart seen from the browsers: a required Send or control's read-only preflight waits with no
// elapsed cutoff, a POST is never repeated, and polling stays one fast read. Real static/app.js and static/m.js in a
// Node VM; a fake pane route family only (no live pane, host or browser).
const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const __u13Reader = fs.readFileSync(path.join(__dirname, '../static/conversation-reader.js'), 'utf8');
const __u23Selection = fs.readFileSync(path.join(__dirname, '../static/conversation-selection.js'), 'utf8');
const {webcrypto}=require('node:crypto');
const {pane}=require('./pane-fixture.cjs');
const APP=fs.readFileSync(path.join(__dirname,'../static/app.js'),'utf8');
const PHONE=fs.readFileSync(path.join(__dirname,'../static/m.js'),'utf8');
const REFINE_DEFAULTS=fs.readFileSync(path.join(__dirname,'../static/refine-defaults.js'),'utf8');
const REFINE_SETTINGS=fs.readFileSync(path.join(__dirname,'../static/refine-settings.js'),'utf8');
const SHARED=fs.readFileSync(path.join(__dirname,'../static/opencode-manager.js'),'utf8');
const ref=c=>c.repeat(32);
const uuid='11111111-1111-4111-8111-111111111111';
const settle=async(until,n=400)=>{for(let i=0;i<n&&!until();i++)await new Promise(r=>setImmediate(r));assert.ok(until(),'never settled');};

// The answers both browsers read: a gap while server.gap is positive, then the live Manager.
function fakeServer(env){
  const server={gap:0,hang:false,calls:[],controls:[],status:200,receipts:new Map(),beforeAnswer:null,losePost:false};
  server.response=(data,status=200)=>({ok:status<400,status,text:async()=>JSON.stringify(data)});
  server.fetch=async(url,options)=>{
    const body=options?.body&&JSON.parse(options.body);server.calls.push({url,body});
    if(url.startsWith('/api/claude/state?')){
      if(server.beforeAnswer)server.beforeAnswer();
      if(server.status!==200)return server.response(env({status:'refused',error:'refused by host'}),server.status);
      if(server.hang){server.hang=false;return new Promise((_,reject)=>options.signal.addEventListener('abort',()=>reject(new DOMException('aborted','AbortError'))));}
      if(server.gap>0){server.gap--;return server.response(env({status:'read-failure',error:'host unavailable; retained history is independent'}),502);}
      return server.response(env({source:'host',role:'Manager',lifecycle:'live',capabilities:{nativeInput:true,controls:true},
        liveState:{state:'ready',owner:'live',pending_message_uuids:[],...(server.live||{})}}));
    }
    if(url==='/api/claude/send'){
      const receipt={execution_id:'cc-'+uuid,generation:1,message_uuid:body.messageUuid,original:body.original,submitted:body.submitted,
        durable:true,acknowledged:false,started:false,completed:false,status:'accepted'};
      server.receipts.set(body.messageUuid,receipt);
      if(server.losePost)throw new Error('lost POST response');
      return server.response(env({status:'accepted',receipt}));
    }
    if(url.startsWith('/api/claude/receipt?'))return server.response(env({receipt:server.receipts.get(new URLSearchParams(url.split('?')[1]).get('messageUuid'))||null}));
    if(url==='/api/claude/control')return server.response(env({controlReceipt:{request_id:body.requestId,generation:1,state:'pending',applied:false}}));
    if(url.startsWith('/api/claude/control-receipt?'))return server.response(env({controlReceipt:null}));
    return server.response(env({status:'unavailable',error:'offline fixture '+url}),503);
  };
  server.count=prefix=>server.calls.filter(c=>c.url.startsWith(prefix)).length;
  return server;
}

function desktop(){
  const f=pane(),t={schemaVersion:1,backend:'claude',targetRef:ref('T'),storeRef:ref('S'),sessionRef:ref('J'),scopeRef:ref('M'),
    leafRef:ref('L'),fileEpoch:ref('E'),uuid,leafUuid:null,source:'host',scope:'main',title:'Registered Manager',
    executionId:'cc-'+uuid,generation:1,role:'Manager',capabilities:{nativeInput:true,controls:true}};
  f.api.state.backend='claude';f.api.state.claudeTarget=t;
  const env=body=>({schemaVersion:1,backend:'claude',targetRef:t.targetRef,executionId:t.executionId,generation:t.generation,uuid:t.uuid,...body});
  const server=fakeServer(env),timers=[];
  f.ctx.fetch=server.fetch;
  // The 2 s lap runs at once; an observation budget is only recorded, and fires when the test says so.
  f.ctx.setTimeout=(fn,ms)=>{if(ms===2000)setImmediate(fn);else timers.push({fn,ms});return timers.length;};
  return Object.assign(f,{t,server,timers});
}

test('desktop: a Send pressed in a gap waits with no cutoff, journals only after it, and posts exactly once',async()=>{
  const f=desktop();f.box.value='hello';f.server.gap=500;
  const send=f.api.sendClaude();
  await settle(()=>f.server.gap<490);
  assert.match(f.el('status').textContent,/Waiting for the Claude host · nothing sent yet/);
  assert.equal(f.server.count('/api/claude/send'),0);
  assert.equal(f.api.state.claudeSend??null,null);
  f.server.gap=0;await send;
  assert.equal(f.server.count('/api/claude/send'),1);
  assert.equal(f.server.calls.find(c=>c.url==='/api/claude/send').body.messageUuid,f.api.state.claudeSend.messageUuid);
  assert.equal(f.api.state.claudeSend.receipt.durable,true);
});

test('desktop: an expired preflight read is part of the wait, not a false failure',async()=>{
  const f=desktop();f.box.value='hello';f.server.hang=true;
  const send=f.api.sendClaude();
  await settle(()=>f.timers.some(x=>x.ms===12000));
  f.timers.find(x=>x.ms===12000).fn();
  await send;
  assert.equal(f.server.count('/api/claude/send'),1);
});

test('desktop: changing the draft or the target during the wait cancels with nothing journaled or posted',async()=>{
  for(const change of [f=>{f.box.value='edited';},f=>{f.api.state.targetRevision++;}]){
    const f=desktop();f.box.value='hello';f.server.gap=1e6;
    const send=f.api.sendClaude();
    await settle(()=>f.server.count('/api/claude/state')>3);
    change(f);await send;
    assert.equal(f.server.count('/api/claude/send'),0);
    assert.equal(f.api.state.claudeSend??null,null);
    assert.match(f.el('status').textContent,/not submitted.*changed/);
  }
});

test('desktop: a refusal is not a gap and stops the Send at once',async()=>{
  const f=desktop();f.box.value='hello';f.server.status=409;
  await f.api.sendClaude();
  assert.equal(f.server.count('/api/claude/state'),1);
  assert.equal(f.server.count('/api/claude/send'),0);
});

test('desktop: a POST whose reply is lost is never repeated; only its own receipt answers',async()=>{
  const f=desktop();f.box.value='hello';f.server.losePost=true;
  await f.api.sendClaude();
  assert.equal(f.server.count('/api/claude/send'),1);
  assert.equal(f.api.state.claudeSend.uncertain,true);
  f.server.losePost=false;await f.api.pollClaudeManager();
  assert.equal(f.server.count('/api/claude/send'),1);
  assert.equal(f.server.calls.filter(c=>c.url.startsWith('/api/claude/receipt?')).at(-1).url.includes(f.api.state.claudeSend.messageUuid),true);
  assert.equal(f.api.state.claudeSend.receipt.durable,true);
});

test('desktop: polling stays one fast read per pass in a gap',async()=>{
  const f=desktop();f.server.gap=1e6;
  await f.api.pollClaudeManager();
  assert.equal(f.server.count('/api/claude/state'),1);
});

test('desktop: a control waits, posts once, and a target change cancels it',async()=>{
  const f=desktop();f.server.gap=3;
  await f.api.controlClaude('interrupt');
  assert.equal(f.server.count('/api/claude/control'),1);
  const g=desktop();g.server.gap=1e6;
  const control=g.api.controlClaude('interrupt');
  await settle(()=>g.server.count('/api/claude/state')>3);
  g.api.state.targetRevision++;await control;
  assert.equal(g.server.calls.filter(c=>c.url==='/api/claude/control').length,0);
});

test('desktop: a gap while a reconnected Manager comes up is waited out too',async()=>{
  const f=desktop();f.server.gap=3;
  const ready=await f.api.awaitReconnectedManager(f.t,{targetRef:f.t.targetRef,generation:1,lifecycle:'live',state:'ready',capabilities:{}},()=>{});
  assert.equal(ready.generation,1);
  assert.equal(f.server.count('/api/claude/state'),4);
});

test('the phone tune preflight and the first-message watch survive a gap',()=>{
  assert.match(PHONE,/const data=await stateThroughGap\(t,open\);/);
  assert.match(PHONE,/if \(e\.status === 502 \|\| e\.name === 'AbortError'\) started=Date\.now\(\);/);
});

test('desktop: null sets no browser timer, and every other budget still does',async()=>{
  const f=desktop();
  await f.ctx.claudeRequest('/api/claude/receipt?x=1',undefined,null);
  assert.equal(f.timers.length,0);
  await f.ctx.claudeRequest('/api/claude/receipt?x=1');
  assert.deepEqual(f.timers.map(x=>x.ms),[12000]);
});

test('the unjournaled required POSTs carry no browser timer; journaled Send and control keep their observer',()=>{
  assert.match(APP,/'\/api\/claude\/reconnect', claudeIdentity\(t\), null\)/);
  assert.match(APP,/nativeUuid:launch\.uuid,name,model,effort\}, null\)/);
  assert.match(APP,/'\/api\/claude\/resolve-incident',\{[^}]*\},null\)/);
  assert.match(PHONE,/'\/api\/claude\/reconnect',identity\(t\),\{budget:null\}\)/);
  assert.match(PHONE,/nativeUuid:launch\.uuid,name,model,effort\},\{budget:null\}\)/);
  assert.doesNotMatch(APP,/'\/api\/claude\/send',[^\n]*,null\)/);
  assert.doesNotMatch(PHONE,/'\/api\/claude\/send',[^\n]*budget:null/);
});

function phoneNode(id){
  const node={id:id||'',children:[],dataset:{},attributes:{},style:{setProperty(){},removeProperty(){}},hidden:false,textContent:'',innerHTML:'',value:'',
    classList:{add(){},remove(){},toggle(){},contains(){return false;}},append(){},prepend(){},insertBefore(){},replaceChildren(){},remove(){},
    setAttribute(){},getAttribute(){return null;},removeAttribute(){},toggleAttribute(){},addEventListener(){},removeEventListener(){},dispatchEvent(){},focus(){},blur(){},
    scrollIntoView(){},closest(){return null;},querySelector(){return null;},querySelectorAll(){return [];},getClientRects(){return [];},
    getBoundingClientRect(){return {top:0,bottom:0,height:0};}};
  return node;
}
function phone(){
  const elements=new Map(),el=id=>{if(!elements.has(id))elements.set(id,phoneNode(id));return elements.get(id);},timers=[];
  const row={source:'host',role:'Manager',uuid,executionId:'cc-'+uuid,generation:1,targetRef:ref('T'),title:'Registered Manager',
    lifecycle:'live',capabilities:{nativeInput:true,controls:true}};
  const env=body=>({schemaVersion:1,backend:'claude',targetRef:row.targetRef,executionId:row.executionId,generation:1,uuid,...body});
  const server=fakeServer(env);
  const storage={map:new Map(),get length(){return this.map.size;},key(i){return [...this.map.keys()][i]??null;},
    getItem(k){return this.map.get(k)??null;},setItem(k,v){this.map.set(k,String(v));},removeItem(k){this.map.delete(k);}};
  const ctx={console,URL,URLSearchParams,TextEncoder,TextDecoder,AbortController,DOMException,Response,crypto:webcrypto,localStorage:storage,
    document:{hidden:false,body:phoneNode('body'),documentElement:phoneNode('html'),getElementById:el,createElement:()=>phoneNode(),createTextNode:text=>({textContent:text}),addEventListener(){}},
    innerHeight:800,scrollY:0,scrollTo(){},requestAnimationFrame:()=>0,visualViewport:null,matchMedia:()=>({matches:false,addEventListener(){},addListener(){}}),
    performance:{now:()=>Date.now()},navigator:{clipboard:{writeText:async()=>{}},sendBeacon(){return true;}},
    location:{protocol:'http:',href:'http://pane.test/m',search:'',origin:'http://pane.test'},
    setTimeout:(fn,ms)=>{if(ms===2000)setImmediate(fn);else timers.push({fn,ms});return timers.length;},clearTimeout(){},setInterval:()=>0,clearInterval(){},
    fetch:server.fetch};
  vm.createContext(ctx);
  vm.runInContext('globalThis.window=globalThis;',ctx);
  vm.runInContext(SHARED,ctx);
  vm.runInContext(__u13Reader+'\n'+REFINE_DEFAULTS+'\n'+REFINE_SETTINGS+'\n'+__u23Selection+'\n'+PHONE.replace(/\nphoneManager\.start\(\);\s*$/,'\n')+'\nglobalThis.__phone=phoneManager;',ctx);
  const api=ctx.__phone;
  api.state.target={...row};api.state.selected=row.executionId;
  return {api,el,server,timers,ctx,row};
}

test('phone: a Send pressed in a gap waits with no cutoff, journals only after it, and posts exactly once',async()=>{
  const p=phone();p.el('m-draft').value='hello';p.server.gap=500;
  const send=p.api.send();
  await settle(()=>p.server.gap<490);
  assert.match(p.el('m-status').textContent,/Waiting for the Claude host · nothing sent yet/);
  assert.equal(p.server.count('/api/claude/send'),0);
  p.server.gap=0;await send;
  assert.equal(p.server.count('/api/claude/send'),1);
});

test('phone: an expired preflight read is part of the wait',async()=>{
  const p=phone();p.el('m-draft').value='hello';p.server.hang=true;
  const send=p.api.send();
  await settle(()=>p.timers.some(x=>x.ms===12000));
  p.timers.find(x=>x.ms===12000).fn();
  await send;
  assert.equal(p.server.count('/api/claude/send'),1);
});

test('phone: changing the text or the Manager during the wait cancels with nothing posted',async()=>{
  for(const change of [p=>{p.el('m-draft').value='edited';},p=>{p.api.state.selectionRevision++;}]){
    const p=phone();p.el('m-draft').value='hello';p.server.gap=1e6;
    const send=p.api.send();
    await settle(()=>p.server.count('/api/claude/state')>3);
    change(p);await send;
    assert.equal(p.server.count('/api/claude/send'),0);
    assert.match(p.el('m-status').textContent,/changed; message not sent, draft kept/);
  }
});

test('phone: an Interrupt waits and posts once, and a Manager change cancels it',async()=>{
  const p=phone();p.server.gap=3;p.server.live={state:'running',native_session_state:'running'};
  p.api.state.target.liveState={};
  await p.api.interrupt();
  assert.equal(p.server.count('/api/claude/control'),1);
  const q=phone();q.server.gap=1e6;
  const interrupt=q.api.interrupt();
  await settle(()=>q.server.count('/api/claude/state')>3);
  q.api.state.selectionRevision++;await interrupt;
  assert.equal(q.server.calls.filter(c=>c.url==='/api/claude/control').length,0);
  assert.match(q.el('m-status').textContent,/Interrupt not submitted/);
});
