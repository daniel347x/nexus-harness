// Phone OpenCode Managers: the shared server-journal client, and the phone's own Send and launch adapters
// (the shared composer and its retained ids), offline. Real static/opencode-manager.js, composer-family files
// and phone static/m.js in a Node VM; a fake pane route family only (no live pane, OpenCode, inference,
// credentials or browser). The UI scenarios are in phone-opencode-managers.html.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const __u13Reader = fs.readFileSync(path.join(__dirname, '../static/conversation-reader.js'), 'utf8');
const __u29Model = (fs.existsSync(path.join(__dirname, '../static/conversation.js')) ? fs.readFileSync(path.join(__dirname, '../static/conversation.js'), 'utf8') : '');
const __u23Selection = (fs.existsSync(path.join(__dirname, '../static/conversation-selection.js')) ? fs.readFileSync(path.join(__dirname, '../static/conversation-selection.js'), 'utf8') : '');
const {createHash, randomUUID, webcrypto}=require('node:crypto');

const SHARED=fs.readFileSync(path.join(__dirname,'../static/opencode-manager.js'),'utf8');
const PHONE=fs.readFileSync(path.join(__dirname,'../static/m.js'),'utf8');
const REFINE_DEFAULTS=fs.readFileSync(path.join(__dirname,'../static/refine-defaults.js'),'utf8');
const REFINE_CORE=fs.readFileSync(path.join(__dirname,'../static/refine-core.js'),'utf8');
const STRUCTURE_PASS = fs.readFileSync(path.join(__dirname, '../static/structure-pass.js'), 'utf8');
const DICTATION = fs.readFileSync(path.join(__dirname, '../static/dictation.js'), 'utf8');
const COMPOSER_CORE = fs.readFileSync(path.join(__dirname, '../static/composer-core.js'), 'utf8');
const COMPOSER = fs.readFileSync(path.join(__dirname, '../static/composer.js'), 'utf8');
const COMPOSER_VIEW = fs.readFileSync(path.join(__dirname, '../static/composer-view.js'), 'utf8');
const PHONE_COMPOSER = fs.readFileSync(path.join(__dirname, '../static/phone-composer.js'), 'utf8');
const COMPOSER_DELIVERY = fs.readFileSync(path.join(__dirname, '../static/composer-delivery.js'), 'utf8');
const REFINE_SETTINGS=fs.readFileSync(path.join(__dirname,'../static/refine-settings.js'),'utf8');
const CONTEXT_SERVICE=fs.readFileSync(path.join(__dirname,'../static/context-service.js'),'utf8');
const ORDER=fs.readFileSync(path.join(__dirname,'../static/manager-order.js'),'utf8');
const SID_A='ses_'+'a'.repeat(12)+'A'.repeat(14);
const SID_B='ses_'+'b'.repeat(12)+'B'.repeat(14);
const WITNESS_A='a'.repeat(64), WITNESS_B='b'.repeat(64), WITNESS_C='c'.repeat(64);
const ALNUM='ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789';

class Storage {
  constructor(){ this.map=new Map(); }
  get length(){ return this.map.size; }
  key(i){ return [...this.map.keys()][i] ?? null; }
  getItem(k){ return this.map.has(k) ? this.map.get(k) : null; }
  setItem(k,v){ this.map.set(k,String(v)); }
  removeItem(k){ this.map.delete(k); }
}

const reply=(status,data)=>({ok:status < 400,status,json:async()=>data});
const envelope=values=>({schemaVersion:1,backend:'opencode',...values});
const hash=parts=>createHash('sha256').update(JSON.stringify(parts)).digest('hex');

function fakePane(){
  const ops=new Map(), sessions=new Map(), messages=new Map();
  let seq=0;
  const calls={intent:0,send:0,receipt:0,create:0,model:0,interrupt:0,context:0,manager:0};
  const control={lossSend:false,lossLaunch:false,conflictNext:false,busy:false};
  const id=kind=>{ seq++; const time=String(seq).padStart(12,'0'); const tail=String(seq).padStart(14,'A').split('').map((c,i)=>ALNUM[(seq*7+i)%ALNUM.length]).join('');
    return (kind==='launch' ? 'ses_' : 'msg_')+time+tail; };
  const addSession=(sid,title='Manager',extra={})=>{
    const s={id:sid,title,agent:extra.agent || 'manager',model:extra.model || {providerID:'openrouter',id:'deepseek/flash',variant:'medium'},
      location:{directory:'/w/manager-sessions'},time:{created:1700000000000+seq},...extra};
    sessions.set(sid,s); return s;
  };
  const targetFor=sid=>{ const s=sessions.get(sid); return {backend:'opencode',sessionId:sid,witness:hash([sid,s.time.created,s.location.directory])}; };
  const box=sid=>{ if(!messages.has(sid)) messages.set(sid,{inbox:[],history:[]}); return messages.get(sid); };
  const prompt=(sid,item)=>{ const b=box(sid); (control.busy ? b.inbox : b.history).push(item); };
  const findItem=(sid,mid)=>{ const b=box(sid), pending=b.inbox.find(i=>i.id===mid), delivered=b.history.find(i=>i.id===mid);
    return pending ? ['pending',pending] : delivered ? ['delivered',delivered] : null; };
  const matches=(found,rec)=>{ const item=found[1], intent=rec.intent;
    return item.id===rec.nativeId && item.sessionID===intent.target.sessionId && item.type==='user' &&
      (item.payload?.text ?? item.text)===intent.submitted; };
  const enrich=rec=>{
    if(!rec) return null;
    if(rec.kind==='send'){
      if(rec.state==='prepared') return rec;
      const found=findItem(rec.intent.target.sessionId,rec.nativeId);
      if(!found){ if(!rec.acknowledged) rec.state='uncertain'; return rec; }
      if(!matches(found,rec)){ rec.state='conflict'; rec.acknowledged=false; rec.detail='Native id has a different body/target/type'; return rec; }
      rec.state=found[0]; rec.acknowledged=true; rec.detail='Exact native '+found[0]+' evidence'; return rec;
    }
    if(rec.kind==='launch'){
      const s=sessions.get(rec.nativeId); if(!s) return rec;
      if(s.agent===rec.intent.agent && JSON.stringify(s.model)===JSON.stringify(rec.intent.model) &&
         s.location.directory==='/w/manager-sessions' && s.title===rec.intent.name){
        rec.state='created'; rec.acknowledged=true; rec.target=targetFor(s.id);
      } else rec.state='conflict';
      return rec;
    }
    if(rec.intent.operation==='set_model'){
      const s=sessions.get(rec.intent.target.sessionId); if(!s) return rec;
      rec.readback=s.model; rec.acknowledged=JSON.stringify(s.model)===JSON.stringify(rec.intent.model);
      rec.state=rec.acknowledged ? 'applied' : 'uncertain'; return rec;
    }
    return rec;
  };
  const handle=async(url,options={})=>{
    const u=new URL(String(url),'http://pane.test'), route=u.pathname.replace('/api/opencode','');
    const q=Object.fromEntries(u.searchParams), body=options.body ? JSON.parse(options.body) : null;
    const prior=body?.operationId ? ops.get(body.operationId) : null;
    if(route==='/intent' && options.method==='POST'){
      calls.intent++;
      if(prior){ if(JSON.stringify(prior.intent)!==JSON.stringify(body)) return reply(409,envelope({error:'conflict'})); return reply(200,envelope(prior)); }
      if(!['send','launch','control'].includes(body.kind)) return reply(400,envelope({error:'kind'}));
      if(body.kind!=='launch' && !(body.target && /^[a-f0-9]{64}$/.test(body.target.witness || ''))) return reply(400,envelope({error:'target'}));
      const rec={operationId:body.operationId,intent:body,kind:body.kind,state:'prepared',
        nativeId:body.kind==='control' ? null : id(body.kind),acceptedAt:1,acknowledged:false};
      ops.set(body.operationId,rec); return reply(200,envelope(rec));
    }
    if(route==='/send' && options.method==='POST'){
      if(!prior || prior.kind!=='send') return reply(404,envelope({error:'missing'}));
      if(prior.state!=='prepared') return reply(200,envelope(enrich(prior)));
      calls.send++; prior.state='accepted';
      const text=control.conflictNext ? 'A different body' : prior.intent.submitted;
      control.conflictNext=false;
      prompt(prior.intent.target.sessionId,{id:prior.nativeId,sessionID:prior.intent.target.sessionId,type:'user',
        delivery:prior.intent.delivery,text,payload:{text}});
      if(control.afterSend) await control.afterSend(prior);
      if(control.lossSend){ control.lossSend=false; return reply(503,envelope({error:'lost reply'})); }
      return reply(200,envelope(enrich(prior)));
    }
    if(route==='/launch-manager' && options.method==='POST'){
      if(!prior || prior.kind!=='launch') return reply(404,envelope({error:'missing'}));
      if(prior.state!=='prepared') return reply(200,envelope(enrich(prior)));
      calls.create++;
      if(control.rejectLaunch){prior.state='failed';return reply(200,envelope(prior));}
      if(control.unknownLaunch)return reply(502,envelope({error:'Fixture launch reply lost before creation was observed'}));
      addSession(prior.nativeId,prior.intent.name,{agent:prior.intent.agent,model:prior.intent.model});
      if(control.afterLaunch)await control.afterLaunch(prior);
      if(control.lossLaunch){ control.lossLaunch=false; prior.state='uncertain'; return reply(503,envelope({error:'lost reply'})); }
      return reply(200,envelope(enrich(prior)));
    }
    if(route==='/control' && options.method==='POST'){
      if(!prior || prior.kind!=='control') return reply(404,envelope({error:'missing'}));
      if(prior.state!=='prepared') return reply(200,envelope(enrich(prior)));
      const s=sessions.get(prior.intent.target.sessionId); if(!s) return reply(409,envelope({error:'not-manager'}));
      if(prior.intent.operation==='set_model'){ calls.model++; s.model=prior.intent.model; }
      else { calls.interrupt++; prior.state='accepted'; prior.interrupted=true; prior.repliedAt=2; }
      return reply(200,envelope(enrich(prior)));
    }
    if(route==='/receipt'){
      calls.receipt++;
      const rec=ops.get(q.operationId);
      if(control.afterReceipt) await control.afterReceipt(rec);
      return rec ? reply(200,envelope(enrich(rec))) : reply(404,envelope({error:'missing'}));
    }
    if(route==='/manager'){
      calls.manager++;
      const s=sessions.get(q.id); if(!s) return reply(409,envelope({error:'not-manager'}));
      return reply(200,envelope({target:targetFor(s.id),sessionId:s.id,title:s.title,agent:s.agent,model:s.model,
        directory:s.location.directory,createdAt:s.time.created,busy:false,observedAt:1700000001,
        capabilities:{send:true,control:true,context:true},
        context:{status:'measured',basis:'input + cache read + cache write + output + reasoning',usedTokens:1234,window:872000,measuredAt:1699999999}}));
    }
    if(route==='/manager-models'){
      const s=sessions.get(q.id); if(!s) return reply(409,envelope({error:'not-manager'}));
      return reply(200,envelope({target:targetFor(s.id),models:[
        {providerID:'openrouter',id:'deepseek/flash',name:'Flash',variants:{low:{},medium:{},max:{}},limit:{context:872000},enabled:true}]}));
    }
    if(route==='/launch-defaults') return reply(200,envelope({models:[
      {providerID:'openrouter',id:'deepseek/flash',name:'Flash',variants:{low:{},medium:{},max:{}},limit:{context:872000},enabled:true}],
      agents:['manager','manager-gpt'],agent:'manager',mcp:[{name:'workflowy',status:'connected'}],sent:false}));
    if(route==='/context'){
      calls.context++;
      const s=sessions.get(q.id); if(!s) return reply(409,envelope({error:'not-manager'}));
      const text='[USER] one\n\n---\n\n[ASSISTANT] two', mode=q.historyMode || 'whole';
      return reply(200,envelope({target:targetFor(s.id),text,bytes:Buffer.byteLength(text,'utf8'),historyMode:mode,users:1,
        historyBoundaries:[{id:'m1',end:9},{id:'m2',end:text.length}],contextHash:'x'}));
    }
    if(route==='/programs') return reply(200,envelope({status:'complete',sessions:[],observedAt:1700000001}));
    return reply(404,envelope({error:'unknown '+route}));
  };
  addSession(SID_A,'Manager A');
  return {handle,calls,control,ops,sessions,messages,addSession,targetFor};
}

function clientFor(server){
  const storage=new Storage(), requests=[];
  const fetch=async(url,opts={})=>{ requests.push([String(url),opts.method || 'GET']); return server.handle(url,opts); };
  const ctx={console,URL,URLSearchParams,TextEncoder,TextDecoder,AbortController,DOMException,crypto:webcrypto,
    localStorage:storage,fetch,setTimeout,clearTimeout,setInterval:()=>0,clearInterval(){}};
  vm.createContext(ctx);
  vm.runInContext(CONTEXT_SERVICE+'\n'+SHARED,ctx);
  return {client:ctx.opcOpenCodeManager.create({prefix:'pane_m_v1:manager',storage,fetch}),storage,requests};
}

const witness=server=>server.targetFor(SID_A).witness;
const sendFields=(server,text='Hello exactly.',target=server.targetFor(SID_A))=>({target,original:text,submitted:text.trim(),delivery:'steer'});
const localWitness=(sid,extra={})=>({page:'page-1',selectionRevision:1,draftRevision:1,selected:sid,backend:'opencode',sessionId:sid,...extra});

test('the shared client saves the full intent before one POST; a lost reply only polls that operation', async()=>{
  const server=fakePane(), {client,storage}=clientFor(server);
  const original='Dictated original with snow 雪 and no crop ✓';
  const record=await client.begin('send',sendFields(server,original),localWitness(SID_A));
  assert.equal(server.calls.intent,1);
  assert.equal(server.calls.send,0);
  const saved=JSON.parse(storage.getItem('pane_m_v1:manager:opencode:send:'+SID_A+':'+record.operationId));
  assert.equal(saved.intent.original,original);
  assert.equal(saved.intent.submitted,original.trim());
  assert.match(record.nativeId,/^msg_[a-f0-9]{12}[A-Za-z0-9]{14}$/);
  server.control.lossSend=true;
  const lost=await client.execute(record);
  assert.equal(server.calls.send,1);          // one upstream POST only
  assert.ok(server.calls.receipt>0);          // the loss was queried on the same operation
  assert.equal(lost.intent.original,original);
  assert.equal(lost.receipt.state,'delivered');
  assert.equal(client.acknowledged(lost),true);
});

test('a first admission with a different body is a visible conflict, never acknowledged', async()=>{
  const server=fakePane(), {client}=clientFor(server);
  server.control.conflictNext=true;
  const record=await client.begin('send',sendFields(server,'Mine'),localWitness(SID_A));
  const out=await client.execute(record);
  assert.equal(out.receipt.state,'conflict');
  assert.equal(client.acknowledged(out),false);
  assert.match(out.receipt.detail,/different/i);
});

test('a busy Manager keeps the native steer pending; release retains the original and clears the hold', async()=>{
  const server=fakePane(), {client,storage}=clientFor(server);
  server.control.busy=true;
  const record=await client.begin('send',sendFields(server,'Steering now'),localWitness(SID_A));
  const out=await client.execute(record);
  assert.equal(out.receipt.state,'pending');
  assert.equal(out.receipt.acknowledged,true); // the exact inbox item is durable evidence
  assert.equal(client.acknowledged(out),true);
  const released=client.release(out);
  assert.ok(released.releasedAt);
  assert.equal(client.pending(server.targetFor(SID_A)),null);
  assert.equal(JSON.parse(storage.getItem('pane_m_v1:manager:opencode:send:'+SID_A+':'+record.operationId)).intent.original,'Steering now');
});

test('journal slots are target-qualified: A can neither hold nor satisfy B, and a lost launch keeps one session id', async()=>{
  const server=fakePane(), {client}=clientFor(server);
  server.addSession(SID_B,'Manager B');
  const targetA=server.targetFor(SID_A), targetB=server.targetFor(SID_B);
  const a=await client.begin('send',sendFields(server,'A text',targetA),localWitness(SID_A));
  const b=await client.begin('send',sendFields(server,'B text',targetB),localWitness(SID_B,{selectionRevision:2,draftRevision:2}));
  assert.equal(client.pending(targetA).operationId,a.operationId);
  assert.equal(client.pending(targetB).operationId,b.operationId);
  assert.equal(client.entries('send',targetA).length,1);
  assert.equal(client.entries('send',targetA)[0].operationId,a.operationId);

  server.control.lossLaunch=true;
  const fields={name:'Manager-Session-501',agent:'manager',model:{providerID:'openrouter',id:'deepseek/flash',variant:'medium'}};
  const intent=await client.begin('launch',fields,{page:'page-1',selectionRevision:1,draftRevision:0,selected:null});
  const created=await client.execute(intent);
  assert.equal(server.calls.create,1);
  assert.equal(created.receipt.state,'created');
  assert.equal(client.acknowledged(created),true);
  assert.equal(created.nativeId,intent.nativeId);
  await client.execute(intent); // a repeated execute reads the receipt; it never creates again
  assert.equal(server.calls.create,1);
});

test('model and interrupt setters have one intent each and their receipts never repeat the native request', async()=>{
  const server=fakePane(), {client}=clientFor(server);
  const model=await client.begin('control',{target:server.targetFor(SID_A),operation:'set_model',model:{providerID:'openrouter',id:'deepseek/flash',variant:'max'}},
    localWitness(SID_A));
  const applied=await client.execute(model);
  assert.equal(applied.receipt.state,'applied');
  assert.equal(applied.receipt.acknowledged,true);
  assert.deepEqual(applied.receipt.readback,{providerID:'openrouter',id:'deepseek/flash',variant:'max'});
  const before=server.calls.model;
  await client.execute(model);
  assert.equal(server.calls.model,before);
  const stop=await client.begin('control',{target:server.targetFor(SID_A),operation:'interrupt',model:null},localWitness(SID_A));
  const stopped=await client.execute(stop);
  assert.equal(stopped.receipt.interrupted,true);
  const interrupts=server.calls.interrupt;
  await client.execute(stop);
  assert.equal(server.calls.interrupt,interrupts);
});

test('guarded Refine context carries whole or explicit budgeted history and exact target identity', async()=>{
  const server=fakePane(), {client}=clientFor(server);
  const whole=await client.context(server.targetFor(SID_A),'whole',51200);
  assert.equal(whole.historyMode,'whole');
  assert.ok(whole.text.includes('[USER]'));
  assert.equal(whole.bytes,new TextEncoder().encode(whole.text).length);
  assert.equal(whole.turns,2);
  const budgeted=await client.context(server.targetFor(SID_A),'budgeted',51200);
  assert.equal(budgeted.historyMode,'budgeted');
  await assert.rejects(()=>client.context({...server.targetFor(SID_A),witness:WITNESS_C},'whole',51200));
});

// ---- the phone's own adapter rules, loaded from the real m.js with its start() never run. The page's one
// composer is opcComposer.get(); views are mounted on this file's inert DOM as the page mounts them. Every
// observation is the public page/composer state, the saved core snapshot, or the fake server's exact intent and
// POST record. The fixture only strips start() and reads the public phoneManager: no deleted private owner is
// exposed and no product function body is changed.
function phoneRules(server,{storage=new Storage(),dom=false}={}){
  const requests=[],elements=new Map(),heldDialogs=[];
  const fetch=async(url,opts={})=>{ requests.push([String(url),opts.method || 'GET',opts.body ? JSON.parse(opts.body) : null]); return server.handle(url,opts); };
  const ctx={console,URL,URLSearchParams,TextEncoder,TextDecoder,AbortController,DOMException,crypto:webcrypto,
    localStorage:storage,fetch,setTimeout,clearTimeout,setInterval:()=>0,clearInterval(){}};
  const element=()=>({_attrs:{},value:'',textContent:'',checked:false,hidden:false,disabled:false,readOnly:false,children:[],parentNode:null,
    get firstChild(){return this.children[0] || null;},get lastChild(){return this.children[this.children.length-1] || null;},
    style:{setProperty(){},removeProperty(){}},dataset:{},classList:{toggle(){},add(){},remove(){},contains(){return false;}},
    append(...nodes){this.children.push(...nodes);},appendChild(node){this.children.push(node);return node;},
    replaceChildren(...nodes){this.children=nodes;},insertBefore(node){this.children.push(node);return node;},remove(){},
    setAttribute(k,v){this._attrs[k]=String(v);},getAttribute(k){return Object.prototype.hasOwnProperty.call(this._attrs,k)?this._attrs[k]:null;},removeAttribute(k){delete this._attrs[k];},toggleAttribute(){},
     addEventListener(name,fn){this['on'+name]=fn;},removeEventListener(){},
     querySelector(selector){return selector.startsWith('.')?this.children.find(n=>String(n.className||'').split(' ').includes(selector.slice(1)))||null:null;},querySelectorAll(){return [];},
    setSelectionRange(){},blur(){},focus(){},scrollIntoView(){},closest(){return null;},
    scrollHeight:100,clientHeight:100,offsetWidth:0,offsetLeft:0,scrollTop:0,scrollLeft:0,scrollWidth:0,
    getBoundingClientRect(){return {top:0,bottom:100,height:100};}});
  const el=id=>{if(!elements.has(id))elements.set(id,element());return elements.get(id);};
  ctx.document={hidden:false,getElementById:id=>dom?el(id):null,addEventListener(){},removeEventListener(){},createElement:element};
  ctx.opcStatusToast={confirmHeldSend:async details=>{heldDialogs.push(details);return true;}};
  ctx.navigator={clipboard:{writeText:async()=>{}}};
  ctx.location={href:'http://pane.test/m',search:'',origin:'http://pane.test'};
  ctx.performance={now:()=>Date.now()};
  vm.createContext(ctx);
  vm.runInContext('globalThis.window=globalThis; window.matchMedia=()=>({matches:false,addEventListener(){},addListener(){}});',ctx);
  vm.runInContext(SHARED+'\n'+ORDER+'\n'+REFINE_CORE,ctx);
  vm.runInContext(__u29Model+'\n'+__u13Reader+'\n'+REFINE_DEFAULTS+'\n'+REFINE_SETTINGS+'\n'+CONTEXT_SERVICE+'\n'+__u23Selection+'\n'+STRUCTURE_PASS+'\n'+DICTATION+'\n'+COMPOSER_CORE+'\n'+COMPOSER+'\n'+COMPOSER_VIEW+'\n'+PHONE_COMPOSER+'\n'+COMPOSER_DELIVERY+'\n'+
    PHONE.replace(/\nphoneManager\.start\(\);\s*$/,'\n')+'\nglobalThis.__phone=phoneManager;',ctx);
  const composer=ctx.opcComposer.get();
  // The real box view on this file's inert DOM: its textarea is the box as Dan sees it (a chip strip is
  // passed only where a case reads it).
  function mount(box,{textarea,strip,status}={}){
    const options={composer,box,textarea:el('m-'+textarea),document:ctx.document,notice:()=>{}};
    if(strip)options.strip=el('m-'+strip);
    if(status)options.status=el('m-'+status);
    return ctx.opcComposerView.mount(options);
  }
  return {ctx,api:ctx.__phone,composer,storage,requests,heldDialogs,el:id=>el('m-'+id),mount};
}

const turn=()=>new Promise(resolve=>setImmediate(resolve));
async function until(fn) { for(let i=0;i<100;i++){if(fn())return;await turn();}throw Error('Named phone ownership event was not reached'); }
const mainTarget=(server,sid=SID_A)=>({...server.targetFor(sid),title:'Offline phone Manager'});
// The ordinary phone page: its one composer, the real main box view on the inert DOM, and a validated Manager.
function phoneSendBox(server,storage){
  const f=phoneRules(server,{dom:true,...(storage ? {storage} : {})});
  f.mount('main',{textarea:'draft'});
  f.api.state.target=mainTarget(server);
  f.api.state.selected=SID_A;
  return f;
}
// Dan types in the shown main pill through the mounted box, as the page's input event does.
function typeMain(f,text){ f.el('draft').value=text;f.el('draft').oninput();return f.composer.state().shown.main; }
const sendPosts=(f)=>f.requests.filter(([url,method])=>url==='/api/opencode/send'&&method==='POST');
const intentPosts=(f)=>f.requests.filter(([url,method])=>url==='/api/opencode/intent'&&method==='POST');
const savedSnapshot=f=>JSON.parse(f.storage.getItem('pane_composer_v1')).snapshot;

function nativeLaunchBox() {
  const base=fakePane(),bodies=[],native=new Map(),control={refuse:true};
  const response=(data,status=200)=>({ok:status<400,status,text:async()=>JSON.stringify({schemaVersion:1,backend:'claude',...data}),json:async()=>data});
  const server={...base,handle:async(url,options={})=>{
    if(url==='/api/claude/launch-defaults')return response({defaults:{name:'Manager-Session-356',model:'claude-opus-5-5',effort:'xhigh'}});
    if(url.startsWith('/api/claude/sessions'))return response({sessions:[],hasMore:false,status:'complete'});
    if(url==='/api/claude/launch-manager'){
      const body=JSON.parse(options.body);bodies.push(body);
      if(control.refuse)return response({status:'refused',error:'fixture host refused the launch'},409);
      const already=native.has(body.nativeUuid);
      if(!already)native.set(body.nativeUuid,body);
      return response({uuid:body.nativeUuid,executionId:'cc-'+body.nativeUuid,alreadyLaunched:already,sent:false});
    }
    return base.handle(url,options);
  }};
  const f=phoneRules(server,{dom:true});
  f.el('new-runtime').value='claude';f.el('new-name').value='Manager-Session-356';
  f.el('new-model').value='claude-opus-5-5';f.el('new-effort').value='xhigh';f.el('new-opening').checked=false;
  return {...f,bodies,native,control};
}

test('phoneLaunchManager: refused Start retries the identical retained nativeUuid; a fresh pill starts with a different UUID',async()=>{
  const f=nativeLaunchBox();await f.api.openNewManager();
  f.el('new-opening').checked=false;
  f.composer.type(f.composer.state().shown.new,'Exact opening paragraphs.');
  await f.api.launchManager();
  const failed=Object.values(f.composer.state().pills).find(p=>p.box==='new'&&p.phase==='failed');
  assert.ok(failed.sendId);assert.equal(f.bodies.length,1);assert.equal(f.native.size,0);
  const first=f.bodies[0];f.control.refuse=false;await f.api.launchManager();
  assert.equal(f.bodies.length,2);assert.deepEqual(f.bodies[1],first);
  assert.equal(f.bodies[1].nativeUuid,failed.sendId);assert.equal(f.native.size,1);
  f.el('new-name').value='Manager-Session-357';await f.api.openNewManager();
  f.el('new-opening').checked=false;
  f.composer.type(f.composer.state().shown.new,'A genuinely new opening.');
  await f.api.launchManager();
  assert.equal(f.bodies.length,3);assert.notEqual(f.bodies[2].nativeUuid,first.nativeUuid);assert.equal(f.native.size,2);
  assert.equal(f.requests.filter(([url,method])=>/\/api\/(?:claude|opencode)\/send/.test(url)&&method==='POST').length,0);
});

test('phoneLaunchManager: changing a failed pill’s launch choices mints a new UUID without changing its words',async()=>{
  const f=nativeLaunchBox();await f.api.openNewManager();
  f.el('new-opening').checked=false;
  const id=f.composer.state().shown.new;f.composer.type(id,'Words stay while the model changes.');await f.api.launchManager();
  f.el('new-model').value='claude-sonnet-5-5';f.control.refuse=false;await f.api.launchManager();
  assert.equal(f.bodies.length,2);assert.notEqual(f.bodies[0].nativeUuid,f.bodies[1].nativeUuid);
  assert.equal(f.bodies[1].model,'claude-sonnet-5-5');assert.equal(f.native.size,1);
  assert.equal(f.api.state.launch?.opening,'Words stay while the model changes.');
});

for(const which of ['new','sub'])for(const result of ['created','failed','uncertain','edited meanwhile'])
test('session-start words on an OpenCode '+which+' launch: '+result,async()=>{
  const server=fakePane(),f=phoneRules(server,{dom:true}),core=f.composer;
  // Dan's own main words stand in the main box the whole time.
  const mainWords='An independent main draft stays here.';
  core.type(core.state().shown.main,mainWords);
  // The real page loads the OpenCode catalog through openNewManager/openNewSub (never a private launch object).
  f.el('new-runtime').value='opencode';
  if(which==='new')await f.api.openNewManager();
  else await f.api.openNewSub();
  await until(()=>f.el('new-oc-model').children.length>0);
  f.el('new-oc-model').value='0';
  if(which==='new'){
    f.el('new-name').value='Manager-Session-356';
    f.el('new-opening').checked=false;      // Dan's paragraphs alone are the opening
  }else{
    f.el('sub-form').dataset.name='Manager-Session-355-a';
    f.el('sub-text').value='Reason:';
  }
  const words='The complete '+which+' words before launch. 😀\n\nA second paragraph.';
  core.type(core.state().shown[which],words);
  f.mount(which,{textarea:which+'-added'});
  assert.equal(f.el(which+'-added').value,words,'the launch box shows the words it will carry');
  if(result==='failed')server.control.rejectLaunch=true;
  if(result==='uncertain')server.control.unknownLaunch=true;
  let later=null;
  server.control.afterLaunch=()=>{
    // Choosing elsewhere stops adoption on the existing selection rule, exercising openingNotSent without Send.
    f.api.state.selectionEpoch++;
    if(result==='edited meanwhile'){
      // Editing a frozen input opens a fresh pill through the ordinary core/open-box rule; the launch pill
      // keeps its own exact words and the later words are never cleared by the earlier acknowledgement.
      core.openBox(which,which,null);
      later=core.state().shown[which];
      core.type(later,'Later words typed while launching.');
    }
  };
  await (which==='new'?f.api.launchManager():f.api.launchNewSub());
  const launch=[...f.storage.map].filter(([key])=>key.startsWith('pane_m_v1:composer-operations:opencode:launch:')).map(([,raw])=>JSON.parse(raw))[0];
  assert.ok(launch,'the accepted launch intent is retained');
  assert.ok(launch.opening.includes(words),'the launch holds the exact words as its opening');
  assert.equal(launch.intent.name,which==='new'?'Manager-Session-356':'Manager-Session-355-a');
  assert.equal(server.calls.intent,1);
  assert.equal(server.calls.create,1);
  assert.equal(server.calls.send,0,'a launch never sends its opening as a message here');
  const pills=core.state().pills,ordered=core.state().order[which].map(id=>pills[id]).filter(Boolean);
  const kept=ordered.filter(p=>p.text);
  const snapshot=savedSnapshot(f);
  if(result==='created'){
    assert.equal(kept.length,0,'the launch pill clears only once the launch holds its opening');
    assert.ok(core.state().order.main.map(id=>pills[id]).some(p=>p.text.includes(words)),
      'the held opening is handed to a main pill, unsent');
  }else if(result==='edited meanwhile'){
    assert.equal(kept.length,1);
    assert.equal(kept[0].text,'Later words typed while launching.');
    assert.equal(core.state().shown[which],later,'the later words own the box now');
    assert.equal(f.el(which+'-added').value,'Later words typed while launching.');
    assert.equal(snapshot.pills.find(p=>p.id===later)?.text,'Later words typed while launching.');
    assert.ok(core.state().order.main.map(id=>pills[id]).some(p=>p.text.includes(words)),
      'the held opening still reaches a main pill and the later words are not on the launch pill');
    assert.equal(ordered.filter(p=>p.text===words).length,0);
  }else{
    assert.equal(kept.length,1,'the failed or unconfirmed launch keeps its exact words on the retained pill');
    assert.equal(kept[0].text,words);
    assert.equal(kept[0].phase,'failed');
    assert.equal(snapshot.pills.find(p=>p.id===kept[0].id)?.text,words,'the saved core snapshot keeps the words');
    if(result==='failed'){
      assert.equal(f.api.state.launch,null);
      assert.equal(f.el(which+'-added').value,words,'the reopened form shows the failed pill and its kept words');
    }else{
      assert.equal(f.api.state.launch?.phase,'waiting','the uncertain launch watch stays');
      assert.equal(f.el(which+'-added').value,words);
      const created=server.calls.create;
      await (which==='new'?f.api.launchManager():f.api.launchNewSub());
      assert.equal(server.calls.create,created,'a repeated Start only checks the same retained launch; it never creates again');
      assert.equal(server.calls.intent,1);
      assert.equal(server.calls.send,0);
    }
  }
  // Dan's independent main words are untouched in the core and in its saved snapshot; no old draft store exists.
  assert.equal(core.state().order.main.map(id=>pills[id]).filter(p=>p.text===mainWords).length,1);
  assert.equal(savedSnapshot(f).pills.filter(p=>p.text===mainWords).length,1);
  assert.equal([...f.storage.map.keys()].some(key=>key==='pane_m_v1:draft'||key.startsWith('pane_m_v1:drafts:')),false);
});

for(const ending of ['ACK','transport error'])
test('U53 I2 one core Send slot: B waits for A and a late first completion cannot retire it; late '+ending,async()=>{
  const server=fakePane(),f=phoneSendBox(server),core=f.composer,finishers=new Map();
  server.control.afterSend=rec=>new Promise((resolve,reject)=>finishers.set(rec.operationId,{resolve,reject}));
  const aText='  Released phone A 😀\nparagraph Ω  ',bText='  Phone B exact words 雪\nparagraph β  ';
  const aPill=typeMain(f,aText),a=f.api.send();
  await until(()=>finishers.size===1);
  const first=[...server.ops.values()][0];
  assert.equal(server.calls.intent,1);
  assert.equal(server.calls.send,1);
  assert.deepEqual([first.intent.target.sessionId,first.intent.original,first.intent.submitted],[SID_A,aText,aText.trim()]);
  assert.match(first.nativeId,/^msg_[a-f0-9]{12}[A-Za-z0-9]{14}$/);
  assert.equal(core.state().pills[aPill].sendId,first.operationId,'the pill holds the retained operation id');
  assert.equal(core.state().pills[aPill].to.sessionId,SID_A);
  assert.equal(core.state().pills[aPill].to.title,'Offline phone Manager');
  assert.equal(core.state().sendingNow,aPill);
  // The main box is usable while A is on its way: a fresh pill, never a frozen box (the Release UI is gone).
  const bPill=core.state().shown.main;
  assert.notEqual(bPill,aPill);
  assert.equal(f.el('draft').value,'');
  assert.equal(f.el('draft').readOnly,false);
  typeMain(f,bText);
  const b=f.api.send();
  await turn();
  // B is held in the one core Send slot: no intent, no POST, no second native message.
  assert.equal(core.state().pills[bPill].phase,'waiting');
  assert.equal(core.state().pills[bPill].text,bText);
  assert.match(core.status(bPill),/one at a time/);
  assert.equal(core.state().sendingNow,aPill);
  assert.equal(server.calls.intent,1);
  assert.equal(server.calls.send,1);
  assert.equal(server.ops.size,1);
  // A's late completion frees the slot and starts B automatically; it can neither retire B nor take B's words.
  if(ending==='ACK')finishers.get(first.operationId).resolve();
  else finishers.get(first.operationId).reject(Error('Scheduled old A transport loss'));
  await a;
  await until(()=>finishers.size===2);
  assert.equal(core.state().sendingNow,bPill,'a late first completion cannot retire the second core Send');
  assert.equal(core.state().pills[bPill].phase,'sending');
  if(ending==='ACK')assert.equal(core.state().pills[aPill],undefined);
  else {
    const left=core.state().pills[aPill];
    assert.equal(left.phase,'failed');
    assert.equal(left.text,aText);
    assert.equal(left.sendId,first.operationId);
  }
  const second=[...server.ops.values()][1];
  assert.equal(second.intent.original,bText);
  assert.equal(second.intent.target.sessionId,SID_A);
  assert.equal(server.calls.send,2);
  // A reload restores B's exact words and retained id but starts no work at all.
  const recovered=new Storage();
  for(const [key,value] of f.storage.map)recovered.setItem(key,value);
  const reload=phoneRules(server,{dom:true,storage:recovered});
  assert.equal(reload.requests.length,0,'a reload posts nothing by itself');
  const restored=reload.composer.state().pills[bPill];
  assert.equal(restored.text,bText);
  assert.equal(restored.sendId,second.operationId);
  assert.equal(restored.to.sessionId,SID_A);
  assert.equal(restored.phase,'failed');
  assert.match(restored.note,/may have arrived|same saved id/);
  // A later explicit retry uses that retained id and the captured destination, never the newly chosen Manager.
  server.addSession(SID_B,'Manager B');
  reload.api.state.target=mainTarget(server,SID_B);
  reload.api.state.selected=SID_B;
  reload.mount('main',{textarea:'draft'});
  reload.composer.tapPill(bPill);
  assert.equal(reload.el('draft').value,bText);
  await reload.api.send();
  assert.equal(server.calls.send,2,'the retained-id retry observes the one delivery; it never POSTs a second message');
  const retry=intentPosts(reload).at(-1)[2];
  assert.equal(retry.operationId,second.operationId);
  assert.equal(retry.target.sessionId,SID_A);
  assert.equal(retry.original,bText);
  assert.equal(reload.composer.state().pills[bPill],undefined);
  assert.equal(server.messages.get(SID_A).history.filter(m=>m.payload.text===bText.trim()).length,1);
  // The original tab's held observation still answers with that same delivery and adds nothing.
  finishers.get(second.operationId).resolve();
  await b;
  assert.equal(server.calls.send,2);
  assert.equal(server.ops.size,2);
});

for(const ending of ['ACK','transport error','snapshot error'])
test('U53 a launch opening handed to the core owns the one Send slot before its HTTP finishes; late '+ending+' keeps main and B',async()=>{
  const server=fakePane(),f=phoneSendBox(server),core=f.composer,finishers=new Map();
  server.control.afterSend=rec=>new Promise((resolve,reject)=>finishers.set(rec.operationId,{resolve,reject}));
  const main='  Independent phone main 雪\nkeep this β  ',opening='  Opening phone A 😀\nexact words  ',bText='  Ordinary phone B λ\nexact paragraph  ';
  const mainPill=typeMain(f,main);
  // The launch opening is handed to the same core, exactly as postOpening does, with its retained Send id.
  const openingSendId=randomUUID();
  const staged=core.receive(opening,{box:'main',to:mainTarget(server),send:true,sendId:openingSendId});
  const aPill=staged.pill;
  await until(()=>finishers.size===1);
  const first=[...server.ops.values()][0];
  assert.equal(first.operationId,openingSendId,'the retained opening id is the Send id');
  assert.deepEqual([first.intent.target.sessionId,first.intent.original,first.intent.submitted],[SID_A,opening,opening.trim()]);
  assert.equal(core.state().sendingNow,aPill);
  assert.equal(core.state().pills[mainPill].text,main,'the opening never overwrites Dan’s main words');
  assert.equal(f.el('draft').value,main,'Dan’s box still shows his own words');
  // A new pill is the ordinary way to say B; it waits in the one slot.
  core.plus('main');
  const bPill=core.state().shown.main;
  assert.notEqual(bPill,mainPill);
  typeMain(f,bText);
  const b=f.api.send();
  await turn();
  assert.equal(core.state().sendingNow,aPill);
  assert.equal(core.state().pills[bPill].phase,'waiting');
  assert.equal(server.calls.send,1);
  const aSettled=until(()=>{const p=core.state().pills[aPill];return !p||p.phase==='failed';});
  const set=f.storage.setItem.bind(f.storage);
  let denied=0;
  if(ending==='snapshot error')
    f.storage.setItem=(key,value)=>{if(key==='pane_composer_v1'&&denied<1){denied++;throw new Error('Scheduled A late snapshot failure');}return set(key,value);};
  if(ending==='transport error')finishers.get(first.operationId).reject(Error('Scheduled first-message A transport loss'));
  else finishers.get(first.operationId).resolve();
  await aSettled;
  f.storage.setItem=set;
  // A's late completion starts B; it cannot retire B, and nothing reclassifies A's own outcome.
  assert.equal(core.state().sendingNow,bPill);
  assert.equal(core.state().pills[bPill].phase,'sending');
  assert.equal(core.state().pills[mainPill].text,main);
  if(ending==='transport error'){
    const left=core.state().pills[aPill];
    assert.equal(left.phase,'failed');
    assert.equal(left.text,opening);
  }else assert.equal(core.state().pills[aPill],undefined);
  assert.equal(server.calls.send,2);
  if(ending==='snapshot error'){
    assert.equal(denied,1);
    assert.match(f.el('status').textContent,/could not be saved for reload/);
  }
  const second=[...server.ops.values()][1];
  assert.equal(second.intent.original,bText);
  assert.equal(second.intent.target.sessionId,SID_A);
  finishers.get(second.operationId).resolve();
  await b;
  assert.equal(core.state().sendingNow,null);
  assert.equal(core.state().pills[bPill],undefined);
  assert.equal(core.state().pills[mainPill].text,main,'B’s acknowledgement clears only B’s pill');
  assert.equal(server.calls.send,2);
  assert.equal(f.heldDialogs.length,0,'no retry or held-send question is ever asked');
  for(const record of [first,second])
    assert.equal(sendPosts(f).filter(([, ,body])=>body.operationId===record.operationId).length,1,'one POST per operation id');
  // A reload is manual, and Dan's independent main words survive it.
  const recovered=new Storage();
  for(const [key,value] of f.storage.map)recovered.setItem(key,value);
  const reload=phoneRules(server,{dom:true,storage:recovered});
  assert.equal(reload.requests.length,0,'a reload starts nothing');
  assert.ok(Object.values(reload.composer.state().pills).some(p=>p.text===main));
});

test('one tab owns the core snapshot: a second tab restores the retained id and cannot deliver the same message twice',async()=>{
  const server=fakePane(),f=phoneSendBox(server),core=f.composer,finishers=new Map();
  server.control.afterSend=rec=>new Promise((resolve,reject)=>finishers.set(rec.operationId,{resolve,reject}));
  const text='  Same original phone 😀\nparagraph Ω  ';
  const aPill=typeMain(f,text),sending=f.api.send();
  await until(()=>finishers.size===1);
  const first=[...server.ops.values()][0];
  // The same browser storage sees a second tab open while the first POST is still held.
  const b=phoneRules(server,{dom:true,storage:f.storage});
  assert.equal(b.requests.length,0,'opening a second tab posts nothing');
  const restored=b.composer.state().pills[aPill];
  assert.equal(restored.phase,'failed');
  assert.equal(restored.text,text);
  assert.equal(restored.sendId,first.operationId);
  assert.equal(restored.to.sessionId,SID_A);
  // Its explicit Send re-presents the same retained id: one native message, never two.
  b.mount('main',{textarea:'draft'});
  b.composer.tapPill(aPill);
  assert.equal(b.el('draft').value,text);
  await b.api.send();
  assert.equal(server.calls.send,1);
  assert.equal(server.ops.size,1);
  assert.equal(server.messages.get(SID_A).history.filter(m=>m.payload.text===text.trim()).length,1);
  assert.equal(b.composer.state().pills[aPill],undefined);
  const retry=b.requests.filter(([url,method])=>url==='/api/opencode/intent'&&method==='POST').at(-1)[2];
  assert.equal(retry.operationId,first.operationId);
  assert.equal(retry.original,text);
  assert.equal(retry.target.sessionId,SID_A);
  // The first tab is no longer the owner: its late completion cannot reach the stored snapshot or post again.
  const storedOwner=JSON.parse(f.storage.getItem('pane_composer_v1')).owner;
  finishers.get(first.operationId).resolve();
  await turn();await turn();
  assert.equal(f.composer.state().owner,false);
  assert.equal(JSON.parse(f.storage.getItem('pane_composer_v1')).owner,storedOwner,'the non-owner tab never overwrites the stored snapshot');
  assert.equal(server.calls.send,1);
  assert.equal(sendPosts(f).length,1);
});

test('an OpenCode acknowledgement removes exactly its own pill, never the words typed after it',async()=>{
  const server=fakePane(),f=phoneSendBox(server),core=f.composer,finishers=new Map();
  server.control.afterSend=rec=>new Promise((resolve,reject)=>finishers.set(rec.operationId,{resolve,reject}));
  const exact='Exact text 雪',later='Later words 雪';
  const first=typeMain(f,exact),sending=f.api.send();
  await until(()=>finishers.size===1);
  const second=core.state().shown.main;
  assert.notEqual(second,first);
  assert.match(core.type(first,'Changed while sending').refused,/sending/);
  assert.equal(core.state().pills[first].text,exact,'a frozen Send keeps its exact words');
  typeMain(f,later);
  assert.equal(core.state().pills[second].text,later);
  assert.equal(core.state().pills[second].sendId,null);
  finishers.get([...server.ops.values()][0].operationId).resolve();
  await sending;
  assert.equal(core.state().pills[first],undefined);
  assert.equal(core.state().pills[second].text,later);
  assert.equal(core.state().pills[second].phase,'writing');
  assert.equal(f.el('draft').value,later);
});

test('a different body under the first native id is a visible conflict; the words and the retained id stay, and only one body is ever delivered',async()=>{
  const server=fakePane(),f=phoneSendBox(server),core=f.composer;
  server.control.conflictNext=true;
  const id=typeMain(f,'Mine');
  await f.api.send();
  const record=[...server.ops.values()][0];
  assert.equal(record.state,'conflict');
  const pill=core.state().pills[id];
  assert.equal(pill.phase,'failed');
  assert.equal(pill.text,'Mine');
  assert.equal(pill.sendId,record.operationId);
  assert.match(pill.note,/different body/i);
  assert.equal(server.calls.send,1);
  const history=server.messages.get(SID_A).history;
  assert.equal(history.length,1);
  assert.equal(history[0].payload.text,'A different body','the native id carried a different body, never ours');
  // The user's next Send of that pill re-presents the same id: one more POST, no second delivery.
  core.tapPill(id);
  await f.api.send();
  assert.equal(server.calls.send,1);
  assert.equal(server.ops.size,1);
  assert.equal(sendPosts(f).length,2);
  const after=core.state().pills[id];
  assert.equal(after.phase,'failed');
  assert.equal(after.text,'Mine');
  assert.equal(after.sendId,record.operationId);
});

test('a selection save retries only a failed snapshot and preserves the acknowledged writing pill through reload',async()=>{
  const server=fakePane(),f=phoneSendBox(server),key='pane_composer_v1';
  server.addSession(SID_B,'Manager B');
  f.api.state.managers=[SID_A,SID_B].map(id=>({...mainTarget(server,id),id,kind:'manager',manager:true}));
  const sent=typeMain(f,'Storage failure keeps me.'),durable=f.storage.getItem(key);
  const set=f.storage.setItem.bind(f.storage);
  f.storage.setItem=(name,value)=>{if(name===key)throw new Error('Inert snapshot failure');return set(name,value);};
  await f.api.send();
  assert.equal(server.calls.send,1);
  assert.equal(f.composer.state().pills[sent],undefined);
  const shown=f.composer.state().shown.main;
  assert.equal(f.el('draft').value,'');
  assert.equal(f.storage.getItem(key),durable);
  assert.ok(f.composer.storageError());
  const stale=f.ctx.ComposerCore.fromSnapshot(JSON.parse(durable).snapshot);
  assert.notEqual(stale.shown.main,shown,'without a recovery save the later reload changes the shown pill');
  assert.equal(stale.pills[stale.shown.main].text,'Storage failure keeps me.','this is the tune sequence’s stale durable text');
  let writes=0;
  f.storage.setItem=(name,value)=>{if(name===key)writes++;return set(name,value);};
  await f.api.selectManager(SID_B);
  assert.equal(f.composer.state().shown.main,shown);
  assert.equal(f.composer.storageError(),null);
  assert.equal(writes,1,'the failed save is retried without another Send');
  const recovered=f.storage.getItem(key);
  await f.api.selectManager(SID_A);
  assert.equal(f.storage.getItem(key),recovered,'healthy unchanged selection remains write-free');
  const reload=phoneSendBox(server,f.storage);
  assert.equal(reload.composer.state().shown.main,shown);
  assert.equal(reload.el('draft').value,'');
  assert.equal(reload.composer.state().pills[shown].phase,'writing');
  assert.equal(reload.composer.state().pills[sent],undefined);
  assert.equal(server.calls.send,1);
});

test('the accepted storage-failure limitation: a Send acknowledged while every write fails clears in memory, reload restores the old words without an id, and the next Send is a new message',async()=>{
  const server=fakePane(),fail={on:false};
  class FailingStorage extends Storage{
    setItem(key,value){ if(fail.on&&key==='pane_composer_v1')throw new Error('Fixture composer storage is full'); super.setItem(key,value); }
  }
  const f=phoneSendBox(server,new FailingStorage()),core=f.composer;
  const words='A complete OpenCode delivered message that this phone cannot clear locally.';
  const id=typeMain(f,words);
  fail.on=true;   // every write fails from here through the acknowledgement
  const out=await f.api.send();
  const first=[...server.ops.values()][0];
  assert.equal(server.calls.send,1);
  assert.equal(out.acknowledged,true,'the Send answers delivered');
  assert.equal(core.state().pills[id],undefined,'the acknowledged pill is cleared in memory');
  assert.equal(core.state().recent[0].sendId,first.operationId);
  assert.equal(f.el('draft').value,'');
  assert.match(f.el('status').textContent,/could not be saved for reload/);
  // The durable snapshot is still the pre-Send words: the id and the cleared pill never reached it.
  const kept=savedSnapshot(f).pills.find(p=>p.text===words);
  assert.ok(kept,'the durable snapshot still holds Dan’s words');
  assert.equal(kept.sendId,null);
  assert.equal(kept.phase,'writing');
  fail.on=false;
  const recovered=new Storage();
  for(const [key,value] of f.storage.map)recovered.setItem(key,value);
  const reload=phoneRules(server,{dom:true,storage:recovered});
  assert.equal(reload.requests.length,0,'reload starts no work');
  const restored=reload.composer.state().pills[id];
  assert.equal(restored.text,words);
  assert.equal(restored.sendId,null);
  assert.equal(restored.phase,'writing');
  // The accepted limitation: the next explicit Send mints a different id and delivers the same words again.
  reload.api.state.target=mainTarget(server);
  reload.api.state.selected=SID_A;
  reload.mount('main',{textarea:'draft'});
  reload.composer.tapPill(id);
  reload.el('draft').oninput();
  await reload.api.send();
  const replay=[...server.ops.values()][1];
  assert.notEqual(replay.operationId,first.operationId,'one message per id, so this is a new message');
  assert.equal(replay.intent.original,words);
  assert.equal(server.calls.send,2);
  assert.equal(reload.heldDialogs.length,0,'no retry question is asked');
  assert.deepEqual([...f.storage.map.keys()],['pane_composer_v1'],'one core words store; no old journal or originals key');
});

test('an acknowledged Send is delivered, never reclassified uncertain, when its local snapshot save fails after the native acknowledgement',async()=>{
  const server=fakePane(),fail={on:false};
  class FailingStorage extends Storage{
    setItem(key,value){ if(fail.on&&key==='pane_composer_v1')throw new Error('Fixture composer storage is full'); super.setItem(key,value); }
  }
  const f=phoneSendBox(server,new FailingStorage()),core=f.composer;
  const words='An OpenCode delivered message whose local snapshot save then fails.';
  const id=typeMain(f,words);
  server.control.afterSend=()=>{fail.on=true;};   // the acknowledgement snapshot is the failing write
  const out=await f.api.send();
  const first=[...server.ops.values()][0];
  assert.equal(out.acknowledged,true,'delivered');
  assert.equal(out.uncertain,undefined,'never uncertain');
  assert.equal(out.reason,undefined);
  assert.equal(core.state().pills[id],undefined);
  assert.equal(core.state().recent[0].sendId,first.operationId);
  assert.equal(server.calls.send,1);
  fail.on=false;
  const stamp=f.requests.length,receipts=server.calls.receipt;
  await turn();await turn();
  assert.equal(f.requests.length,stamp,'nothing re-checks or re-POSTs an acknowledged Send');
  assert.equal(server.calls.receipt,receipts);
  assert.equal(server.calls.send,1);
  assert.match(f.el('status').textContent,/could not be saved for reload/);
});

test('the phone keys a target by backend + native id and never forges Claude execution/generation fields', ()=>{
  const server=fakePane(), {api}=phoneRules(server);
  assert.equal(api.rules.backendOf({source:'host',role:'Manager',executionId:'cc-x'}),'claude');
  assert.equal(api.rules.backendOf({backend:'opencode',sessionId:SID_A}),'opencode');
  assert.equal(api.rules.mid({executionId:'cc-x'}),'cc-x');
  assert.equal(api.rules.mid({backend:'opencode',sessionId:SID_A}),SID_A);
  const target=api.rules.ocTarget({backend:'opencode',sessionId:SID_A,witness:WITNESS_A});
  assert.equal(target.backend,'opencode');
  assert.equal(target.sessionId,SID_A);
  assert.equal(target.witness,WITNESS_A);
  assert.equal(api.rules.ocTarget({executionId:'cc-x'}),null);
  assert.equal(api.rules.createdMs({backend:'opencode',createdAt:1700000000}),1700000000000);
  assert.equal(api.rules.createdMs({backend:'opencode',createdAt:1700000000000}),1700000000000);
  assert.equal(api.rules.createdMs({backend:'claude',createdAt:'2023-11-14T22:13:20Z'}),1700000000000);
});

// The chip strip sorts with the desktop's Manager Sessions comparator (manager-order.js): by Manager-Session number,
// highest first, each primary followed by its sub-sessions (the newest primary is always the leftmost chip), Claude and
// OpenCode together; a live chip never moves ahead.
test('the Manager chips: by Manager-Session number, each primary before its sub-sessions, both backends, liveness ignored', ()=>{
  const server=fakePane(), {api}=phoneRules(server);
  const U=n=>String(n).padStart(8,'0')+'-0000-4000-8000-000000000000';
  const claude=(n,name,{live=false,createdAt})=>({backend:'claude',source:'host',role:'Manager',uuid:U(n),executionId:'cc-'+U(n),generation:1,
    targetRef:'target-'+n,sessionLabel:name,title:name || U(n),createdAt,lifecycle:live?'live':'sleeping',
    capabilities:live?{nativeInput:true,controls:true,reconnect:true}:{nativeInput:false,controls:false,reconnect:true}});
  const oc=(tail,title,createdAt)=>({backend:'opencode',id:'ses_mgr'+tail.padEnd(12,'0'),sessionId:'ses_mgr'+tail.padEnd(12,'0'),kind:'manager',manager:true,title,createdAt});
  const rows=[claude(1,'Manager-Session-216',{live:true,createdAt:1792900000}),oc('217e','Manager-Session-217-e',1793019043),
    claude(2,'Manager-Session-218',{live:true,createdAt:1793021400}),claude(3,'Manager-Session-217-a',{createdAt:1793011800}),
    oc('216a','Manager-Session-216-a',1792972587),claude(4,'Manager-Session-217',{live:true,createdAt:1792985400}),
    claude(5,'Manager-Session-218-a',{live:true,createdAt:1793021700}),oc('216b','Manager-Session-216-b',1792977368),
    claude(6,null,{live:true,createdAt:1792009516}),oc('157a','Manager Session 157-a Setup',1791585648)];
  const sorted=[...rows].sort(api.rules.managerOrder).map(r=>(r.backend==='opencode'?'oc ':'cc ')+(r.sessionLabel || r.title));
  assert.deepEqual(sorted,['cc Manager-Session-218','cc Manager-Session-218-a','cc Manager-Session-217',
    'cc Manager-Session-217-a','oc Manager-Session-217-e','cc Manager-Session-216','oc Manager-Session-216-a','oc Manager-Session-216-b',
    'oc Manager Session 157-a Setup','cc '+U(6)]);
  // ↳ New sub-session reads the same names: the newest primary 218 already has 218-a, so 218-b.
  const ctxOrder=api.rules.managerNames && rows.map(api.rules.managerNames);
  assert.equal(phoneRules(server).ctx.opcManagerOrder.nextSub(ctxOrder).name,'Manager-Session-218-b');
});

test('control evidence distinguishes applied, pending and a one-shot interrupt; no-context is an explicit choice', ()=>{
  const server=fakePane(), {api,storage}=phoneRules(server);
  assert.equal(api.rules.ocControlSettled({intent:{operation:'set_model'},receipt:{state:'applied'}}),true);
  assert.equal(api.rules.ocControlSettled({intent:{operation:'set_model'},receipt:{state:'accepted'}}),false);
  assert.equal(api.rules.ocControlSettled({intent:{operation:'interrupt'},receipt:{state:'accepted',interrupted:false}}),true);
  assert.equal(api.rules.ocControlSettled({intent:{operation:'interrupt'},receipt:{state:'uncertain'}}),false);
  assert.match(api.rules.ocControlNote({intent:{operation:'set_model',model:{providerID:'p',id:'m'}},
    receipt:{state:'applied',readback:{providerID:'p',id:'m',variant:'high'}}}),/applied and verified.*future calls/);
  storage.setItem('pane_m_v1:no_context','true');
  assert.equal(api.rules.noContext(),true);
  storage.setItem('pane_m_v1:no_context','false');
  assert.equal(api.rules.noContext(),false);
});

test('phone launch Start closes the box synchronously with aria-expanded=false, hands refused openings to a main pill, and stays open when crypto.randomUUID is unavailable', async () => {
  const f = nativeLaunchBox();
  f.mount('main', {textarea: 'draft'});
  f.composer.type(f.composer.state().shown.main, 'Phone crisis draft.');
  await f.api.openNewManager();
  f.el('new-opening').checked = false;
  f.composer.type(f.composer.state().shown.new, 'Hello, Manager-Session-356.');
  assert.equal(f.el('new-form').hidden, false);
  assert.equal(f.el('new').getAttribute('aria-expanded'), 'true');
  const pending = f.api.launchManager();
  assert.equal(f.el('new-form').hidden, true, 'accepted Start closes the form synchronously');
  assert.equal(f.el('new').getAttribute('aria-expanded'), 'false', 'accepted Start updates aria-expanded synchronously');
  await pending;
  assert.equal(f.el('new-form').hidden, false, 'immediate refusal reopens the form');
  assert.ok(f.composer.state().order.main.some(id => f.composer.state().pills[id]?.text === 'Hello, Manager-Session-356.'),
    'immediate refusal hands the unsent opening to a Sendable main pill');
  assert.equal(f.el('draft').value, 'Phone crisis draft.');

  // Missing crypto.randomUUID launches nothing and keeps both forms and words open without throwing.
  const prevCrypto = f.ctx.crypto;
  f.ctx.crypto = {};
  const beforeBodies = f.bodies.length;
  f.el('new-name').value = 'Manager-Session-950';
  f.el('sub-text').value = 'Original sub opening.';
  await f.api.launchManager();
  assert.equal(f.el('new-form').hidden, false, 'missing randomUUID keeps ＋ form open');
  assert.equal(f.el('new-name').value, 'Manager-Session-950');
  assert.equal(f.el('sub-text').value, 'Original sub opening.');
  assert.equal(f.bodies.length, beforeBodies);
  assert.equal(f.api.state.launch, null);
  f.ctx.crypto = prevCrypto;
});

test('phoneLoadManagers passive inventory poll never downgrades a newer bound generation for the same Manager, while still advancing forward', async () => {
  const base = fakePane();
  const uuid = '11111111-1111-4111-8111-111111111111';
  const rowBase = {
    source: 'host', backend: 'claude', role: 'Manager', scope: 'main',
    uuid, executionId: 'cc-' + uuid, targetRef: 'inert-target', title: 'Manager-Session-400',
    lifecycle: 'live', capabilities: {send: true, nativeInput: true, controls: true, reconnect: true},
  };
  let listedGen = 1;
  const response = (data, status = 200) => ({ok: status < 400, status, text: async () => JSON.stringify(data), json: async () => data});
  const server = {...base, handle: async (url, options) => {
    if (String(url).startsWith('/api/claude/sessions'))
      return response({schemaVersion: 1, backend: 'claude', status: 'complete', hasMore: false, sessions: [{...rowBase, generation: listedGen}]});
    return base.handle(url, options);
  }};
  const f = phoneRules(server, {dom: true});
  f.api.state.selected = rowBase.executionId;
  f.api.bindManager({...rowBase, generation: 2});
  assert.equal(f.api.state.target.generation, 2);
  await f.api.loadManagers();
  assert.equal(f.api.state.claudeListError, null);
  assert.equal(f.el('list-status').textContent, '');
  assert.equal(f.api.state.target.generation, 2, 'stale generation 1 poll must not revert bound generation 2');
  listedGen = 3;
  await f.api.loadManagers();
  assert.equal(f.api.state.target.generation, 3, 'newer generation 3 from inventory still advances forward');
});

test('quotaShade selects ChatGPT family from typed providerID only, never from model-string prefixes', () => {
  const f = phoneRules(fakePane(), {dom: true});
  const future = Date.now() / 1000 + 86400;
  f.api.state.usage = {
    now: Date.now() / 1000, receivedAt: Date.now(), ageSeconds: 5,
    chatgpt: {ok: true, stale: false, windows: [{label: 'weekly', kind: 'weekly', scope: 'account', percent: 80, resets_at: future}]},
  };
  const sid = 'ses_' + 'q'.repeat(26);
  const fromObject = f.api.quotaShade({backend: 'opencode', sessionId: sid, model: {providerID: 'openai', id: 'gpt-6.1'}});
  assert.equal(fromObject?.family, 'chatgpt');
  assert.equal(fromObject?.weekly, 0.5);
  const fromProgramsRow = f.api.quotaShade({backend: 'opencode', sessionId: sid, model: 'openai/gpt-6.1-sol#xhigh', providerID: 'openai'});
  assert.equal(fromProgramsRow?.family, 'chatgpt');
  assert.equal(fromProgramsRow?.weekly, 0.5);
  // Bare model string without typed providerID never matches via /^openai\//.
  assert.equal(f.api.quotaShade({backend: 'opencode', sessionId: sid, model: 'openai/gpt-6.1-sol#xhigh'}), null);
  // Model object providerID overrides any stale row-level providerID and never parses id prefixes.
  assert.equal(f.api.quotaShade({backend: 'opencode', sessionId: sid, providerID: 'openai', model: {providerID: 'openrouter', id: 'openai/gpt-6.1'}}), null);
  assert.equal(f.api.quotaShade({backend: 'opencode', sessionId: sid, model: 'deepseek/v4', providerID: 'deepseek'}), null);
  assert.equal(f.api.quotaShade({backend: 'opencode', sessionId: sid}), null);
});

test('quotaShade matches the weekly window by typed kind and scope only, never by label prose', () => {
  const f = phoneRules(fakePane(), {dom: true});
  const now = Date.now() / 1000, future = now + 86400;
  const claudeRow = {backend: 'claude', executionId: 'cc-11111111-1111-4111-8111-111111111111', account: {label: 'personal'}};
  const gptRow = {backend: 'opencode', sessionId: 'ses_' + 'w'.repeat(26), providerID: 'openai'};

  // Relabelled weekly_all and seven_day still shade Claude; unkinded or scoped "weekly" label does not.
  for (const kind of ['weekly_all', 'seven_day']) {
    f.api.state.usage = {now, receivedAt: Date.now(), ageSeconds: 5, claude: {ok: true, account: {label: 'personal'},
      windows: [{label: 'Renamed allowance', kind, percent: 80, resets_at: future}]}};
    assert.deepEqual({...f.api.quotaShade(claudeRow)}, {family: 'claude', weekly: 0.5});
  }
  f.api.state.usage = {now, receivedAt: Date.now(), ageSeconds: 5, claude: {ok: true, account: {label: 'personal'},
    windows: [{label: 'weekly', percent: 90, resets_at: future}, {label: 'weekly', kind: 'weekly_scoped', scope: 'model', percent: 90, resets_at: future}]}};
  assert.equal(f.api.quotaShade(claudeRow), null);

  // Relabelled account-scoped ChatGPT weekly shades; model-scoped or unkinded "weekly" label does not.
  f.api.state.usage = {now, receivedAt: Date.now(), ageSeconds: 5, chatgpt: {ok: true, stale: false,
    windows: [{label: 'weekly', kind: 'weekly', scope: 'model', percent: 95, resets_at: future},
              {label: 'Plan cap', kind: 'weekly', scope: 'account', percent: 80, resets_at: future}]}};
  assert.deepEqual({...f.api.quotaShade(gptRow)}, {family: 'chatgpt', weekly: 0.5});

  f.api.state.usage = {now, receivedAt: Date.now(), ageSeconds: 5, chatgpt: {ok: true, stale: false,
    windows: [{label: 'weekly', percent: 90, resets_at: future}, {label: 'weekly', kind: 'weekly', scope: 'model', percent: 95, resets_at: future}]}};
  assert.equal(f.api.quotaShade(gptRow), null);
});

test('phone OpenCode New Manager and ↳ Sub-session forward typed managerSession when present and omit it when absent', async () => {
  const base = fakePane();
  let launchDefaults = {name: 'Manager-Session-364', managerSession: '364', model: 'claude-opus-5-5', effort: 'xhigh'};
  const response = (data, status = 200) => ({ok: status < 400, status, text: async () => JSON.stringify(data), json: async () => data});
  const server = {...base, handle: async (url, options = {}) => {
    if (url === '/api/claude/launch-defaults') return response({schemaVersion: 1, backend: 'claude', ...launchDefaults});
    if (url === '/api/claude/first-messages') return response({schemaVersion: 1, backend: 'claude', manager: 'Hi Manager-Session-{N}', subSession: 'Hi sub-session {N}-{letter}', defaults: {}, custom: {}});
    return base.handle(url, options);
  }};
  const f = phoneRules(server, {dom: true});
  f.el('new-runtime').value = 'opencode';

  // 1) Primary New Manager forwards typed managerSession even when Dan customizes the display title.
  await f.api.openNewManager();
  await until(() => f.el('new-oc-model').children.length > 0);
  f.el('new-oc-model').value = '0';
  f.el('new-opening').checked = false;
  assert.equal(f.el('new-name').value, 'Manager-Session-364');
  assert.equal(f.el('new-form').dataset.managerSession, '364');
  f.el('new-name').value = 'Custom phone OpenCode';
  f.composer.type(f.composer.state().shown.new, 'Primary opening words.');
  await f.api.launchManager();
  await until(() => f.api.state.launch === null);
  const launchIntents = () => intentPosts(f).map(([, , body]) => body).filter(b => b.kind === 'launch');
  assert.equal(launchIntents().length, 1);
  assert.equal(launchIntents()[0].name, 'Custom phone OpenCode');
  assert.equal(launchIntents()[0].managerSession, '364');
  assert.equal(f.el('new-form').dataset.managerSession, '');

  // 2) Opening ↳ Sub-session after New Manager forwards sub-session id ('363-a'), never primary's '364'.
  await f.api.openNewManager();
  assert.equal(f.el('new-form').dataset.managerSession, '364');
  f.api.state.managers = [{id: SID_A, sessionId: SID_A, backend: 'opencode', kind: 'manager', manager: true, role: 'Manager', title: 'Manager-Session-363'}];
  await f.api.openNewSub();
  assert.equal(f.el('sub-form').dataset.managerSession, '363-a');
  f.composer.type(f.composer.state().shown.sub, 'Sub-session reason.');
  await f.api.launchNewSub();
  await until(() => f.api.state.launch === null);
  assert.equal(launchIntents().length, 2);
  assert.equal(launchIntents()[1].name, 'Manager-Session-363-a');
  assert.equal(launchIntents()[1].managerSession, '363-a');

  // 3) Absent managerSession omits the field completely from begin('launch', ...).
  launchDefaults = {name: 'Ad-hoc phone OpenCode', model: 'claude-opus-5-5', effort: 'xhigh'};
  f.el('new-name').value = '';
  f.el('new-form').dataset.managerSession = '';
  await f.api.openNewManager();
  f.el('new-opening').checked = false;
  f.composer.type(f.composer.state().shown.new, 'No number opening.');
  await f.api.launchManager();
  await until(() => f.api.state.launch === null);
  assert.equal(launchIntents().length, 3);
  assert.equal(launchIntents()[2].name, 'Ad-hoc phone OpenCode');
  assert.equal(Object.prototype.hasOwnProperty.call(launchIntents()[2], 'managerSession'), false);
});
