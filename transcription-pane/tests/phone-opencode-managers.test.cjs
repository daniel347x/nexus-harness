// Phone OpenCode Managers: the shared server-journal client and the phone's draft-clear evidence rules, offline.
// Real static/opencode-manager.js and phone static/m.js in a Node VM; a fake pane route family only (no live pane,
// OpenCode, inference, credentials or browser). The UI scenarios are in phone-opencode-managers.html.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const __u13Reader = fs.readFileSync(path.join(__dirname, '../static/conversation-reader.js'), 'utf8');
const __u29Model = fs.readFileSync(path.join(__dirname, '../static/conversation.js'), 'utf8');
const __u23Selection = fs.readFileSync(path.join(__dirname, '../static/conversation-selection.js'), 'utf8');
const {createHash, webcrypto}=require('node:crypto');

const SHARED=fs.readFileSync(path.join(__dirname,'../static/opencode-manager.js'),'utf8');
const PHONE=fs.readFileSync(path.join(__dirname,'../static/m.js'),'utf8');
const REFINE_DEFAULTS=fs.readFileSync(path.join(__dirname,'../static/refine-defaults.js'),'utf8');
const REFINE_CORE=fs.readFileSync(path.join(__dirname,'../static/refine-core.js'),'utf8');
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

// ---- the phone's own rules, loaded from the real m.js with a null DOM and its start() never run.
function phoneRules(server,{storage=new Storage(),dom=false,ownership=false,drafts=false,launching=false}={}){
  const requests=[],elements=new Map(),heldDialogs=[];
  const fetch=async(url,opts={})=>{ requests.push([String(url),opts.method || 'GET',opts.body ? JSON.parse(opts.body) : null]); return server.handle(url,opts); };
  const ctx={console,URL,URLSearchParams,TextEncoder,TextDecoder,AbortController,DOMException,crypto:webcrypto,
    localStorage:storage,fetch,setTimeout,clearTimeout,setInterval:()=>0,clearInterval(){}};
  const element=()=>({value:'',textContent:'',children:[],style:{setProperty(){}},dataset:{},classList:{toggle(){},add(){},remove(){}},
    append(...nodes){this.children.push(...nodes);},replaceChildren(...nodes){this.children=nodes;},setAttribute(){},toggleAttribute(){},
    addEventListener(name,fn){this['on'+name]=fn;},querySelector(){return null;},querySelectorAll(){return [];},setSelectionRange(){},blur(){},
    scrollHeight:100,clientHeight:100,getBoundingClientRect(){return {top:0,bottom:100,height:100};}});
  const el=id=>{if(!elements.has(id))elements.set(id,element());return elements.get(id);};
  // Leg 9: the real page always carries refine-core.js beside m.js (paintComposerWarning reaches it through the
  // draft-clear path), and a document stub with addEventListener needs its removeEventListener counterpart.
  ctx.document={getElementById:id=>dom?el(id):null,addEventListener(){},removeEventListener(){},createElement:element};
  ctx.opcStatusToast={confirmHeldSend:async details=>{heldDialogs.push(details);return true;}};
  ctx.navigator={clipboard:{writeText:async()=>{}}};
  ctx.location={href:'http://pane.test/m',search:'',origin:'http://pane.test'};
  ctx.performance={now:()=>Date.now()};
  vm.createContext(ctx);
  vm.runInContext('globalThis.window=globalThis; window.matchMedia=()=>({matches:false,addEventListener(){},addListener(){}});',ctx);
  vm.runInContext(SHARED,ctx);
  vm.runInContext(ORDER,ctx);
  vm.runInContext(REFINE_CORE,ctx);
  if(drafts){vm.runInContext(fs.readFileSync(path.join(__dirname,'../static/edit-records.js'),'utf8'),ctx);vm.runInContext(fs.readFileSync(path.join(__dirname,'../static/drafts.js'),'utf8'),ctx);}
  // Boot/exposure only: return references to the existing private owners without changing any handler body.
  let source=PHONE.replace(/\nphoneManager\.start\(\);\s*$/,'\n');
  if(ownership){assert.equal(source.split('  return {start:phoneStart,').length,2);source=source.replace('  return {start:phoneStart,','  return {fixture:{opening:phoneSendOpeningOpenCode,send:phoneSend,renderJournals},start:phoneStart,');}
  if(launching)source=source.replace('  return {start:phoneStart,','  return {fixture:{launchNew:phoneLaunchNewBox,launchSub:phoneLaunchNewSub,addedWrite:phoneAddedWrite,ocLaunch},start:phoneStart,');
  vm.runInContext(__u29Model+'\n'+__u13Reader+'\n'+REFINE_DEFAULTS+'\n'+REFINE_SETTINGS+'\n'+CONTEXT_SERVICE+'\n'+__u23Selection+'\n'+source+'\nglobalThis.__phone=phoneManager;',ctx);
  return {ctx,api:ctx.__phone,storage,requests,heldDialogs,el:id=>el('m-'+id)};
}

for(const which of ['new','sub'])for(const result of ['created','failed','uncertain','edited meanwhile'])
test('session-start C8 words on OpenCode '+which+' launch: '+result,async()=>{
  const server=fakePane(),f=phoneRules(server,{dom:true,drafts:true,launching:true});
  f.api.drafts().load('An independent main draft stays here.');
  f.el('draft').value='An independent main draft stays here.';
  f.api.fixture.ocLaunch.models=[{providerID:'openrouter',id:'deepseek/flash'}];
  f.el('new-runtime').value='opencode';f.el('new-oc-model').value='0';f.el('new-oc-variant').value='medium';
  f.el('new-name').value='Manager-Session-356';f.el('new-opening').checked=false;
  f.el('sub-form').dataset.name='Manager-Session-355-a';f.el('sub-text').value='Reason:';
  const words='The complete '+which+' words before launch. 😀\n\nA second paragraph.';
  f.api.fixture.addedWrite(which,words);
  if(result==='failed')server.control.rejectLaunch=true;
  if(result==='uncertain')server.control.unknownLaunch=true;
  // Choosing elsewhere stops adoption on the existing selection rule, exercising openingNotSent without Send.
  server.control.afterLaunch=()=>{
    f.api.state.selectionEpoch++;
    if(result==='edited meanwhile')f.api.fixture.addedWrite(which,'Later words typed while launching.');
  };
  await (which==='new'?f.api.fixture.launchNew():f.api.fixture.launchSub());
  const records=[...f.storage.map].filter(([key])=>key.startsWith('pane_m_v1:drafts:'))
    .map(([,raw])=>JSON.parse(raw)).filter(record=>record.key==='session-start:'+which);
  const latest=records.sort((a,b)=>b.rev-a.rev)[0];
  const expected=result==='created'?'':result==='edited meanwhile'?'Later words typed while launching.':words;
  assert.equal(f.el(which+'-added').value,expected);
  assert.equal(latest?.text,expected);
  assert.equal(server.calls.create,1);
  assert.equal(server.calls.send,0);
  assert.ok(f.api.drafts().list().some(draft=>draft.text==='An independent main draft stays here.'));
  const launch=[...f.storage.map].find(([key])=>key.startsWith('pane_m_v1:manager:opencode:launch:'));
  assert.ok(JSON.parse(launch[1]).opening.includes(words));
  if(result==='created')assert.ok(f.api.drafts().list().some(draft=>draft.text.includes(words)),
    'The existing openingNotSent hand-back still owns the opening after choosing elsewhere');
});

const turn=()=>new Promise(resolve=>setImmediate(resolve));
async function until(fn) { for(let i=0;i<100;i++){if(fn())return;await turn();}throw Error('Named phone ownership event was not reached'); }
for(const ending of ['ACK','transport error']) test('U53 I2 actual phone adapter release opens Send and RA&S before A HTTP finishes; late '+ending+' cannot retire B',async()=>{
  const server=fakePane(),f=phoneRules(server,{dom:true}),target=server.targetFor(SID_A),finishers=new Map();
  f.api.state.target={...target,title:'Offline phone Manager'};f.api.state.selected=SID_A;
  server.control.afterSend=rec=>new Promise((resolve,reject)=>finishers.set(rec.operationId,{resolve,reject}));
  const aText='  Released phone A 😀\nparagraph Ω  ',bText='  Phone B exact words 雪\nparagraph β  ';
  f.el('draft').value=aText;const a=f.api.send();await until(()=>finishers.size===1);
  const first=[...server.ops.values()][0],key=id=>'pane_m_v1:manager:opencode:send:'+SID_A+':'+id;
  assert.equal(f.el('send').disabled,true);assert.equal(f.el('release').children.length,1);
  let finishPoll;server.control.afterReceipt=()=>{server.control.afterReceipt=null;return new Promise(resolve=>{finishPoll=resolve;});};
  const polling=f.api.pollReceipts();await until(()=>finishPoll);
  f.el('release').children[0].onclick();await until(()=>JSON.parse(f.storage.getItem(key(first.operationId))).releasedAt);
  assert.equal(f.el('send').disabled,false,'the actual phone adapter must retire A before its HTTP observation returns');
  assert.equal(f.el('ras-refine').disabled,false);assert.equal(f.el('draft').value,aText);
  f.el('draft').value=bText;f.api.state.draftRevision++;const b=f.api.send();await until(()=>finishers.size===2);
  const second=[...server.ops.values()][1],owner=f.api.state.sending;
  assert.equal(f.el('send').disabled,true);assert.equal(f.el('ras-refine').disabled,true);
  f.el('status').textContent='B owns current progress';finishPoll();await polling;
  assert.equal(f.el('status').textContent,'B owns current progress','late released A poll cannot replace B progress');
  assert.equal(f.api.state.sending,owner);assert.equal(f.el('draft').value,bText);
  if(ending==='ACK')finishers.get(first.operationId).resolve();else finishers.get(first.operationId).reject(Error('Scheduled old A transport loss'));
  await a;
  assert.equal(f.api.state.sending,owner,'A finally cannot retire B');
  assert.equal(f.el('send').disabled,true);assert.equal(f.el('ras-refine').disabled,true);assert.equal(f.el('draft').value,bText);
  const saved=JSON.parse(f.storage.getItem(key(first.operationId)));
  assert.ok(saved.releasedAt);assert.equal(saved.receipt.acknowledged,true);assert.equal(saved.intent.original,aText);assert.equal(saved.intent.submitted,aText.trim());
  const pending=JSON.parse(f.storage.getItem(key(second.operationId)));assert.equal(pending.intent.original,bText);assert.equal(pending.releasedAt,undefined);
  const recovered=new Storage();for(const [key,value] of f.storage.map)recovered.setItem(key,value);
  const reload=phoneRules(server,{dom:true,storage:recovered});reload.api.state.target=target;reload.api.state.selected=SID_A;
  reload.el('draft').value=bText;await reload.api.send();assert.equal(server.calls.send,2,'recovered B only queries; no duplicate POST');
  finishers.get(second.operationId).resolve();await b;
  assert.equal(f.el('draft').value,'');assert.equal(f.el('send').disabled,false);assert.equal(f.el('ras-refine').disabled,false);
  assert.equal(f.el('status').dataset.toast,'quiet');assert.equal(server.calls.send,2);assert.equal(f.heldDialogs.length,1);
});
for(const ending of ['ACK','transport error','journal error']) test('U53 first-message phone release opens both actions before HTTP; late '+ending+' preserves ordinary B owner and progress',async()=>{
  const server=fakePane(),f=phoneRules(server,{dom:true,ownership:true}),target=server.targetFor(SID_A),finishers=new Map();
  f.api.state.target={...target,title:'Offline phone Manager',capabilities:{send:true}};f.api.state.selected=SID_A;
  server.control.afterSend=rec=>new Promise((resolve,reject)=>finishers.set(rec.operationId,{resolve,reject}));
  const opening='  Phone opening A 😀\nexact paragraph Ω  ',main='  Independent phone main 雪\nkeep this β  ',bText='  Ordinary phone B λ\nexact paragraph  ';
  f.el('draft').value=main;f.storage.setItem('pane_m_v1:draft',JSON.stringify({text:main,target:SID_A}));
  const a=f.api.fixture.opening(SID_A,opening);await until(()=>finishers.size===1);
  const first=[...server.ops.values()][0],key=id=>'pane_m_v1:manager:opencode:send:'+SID_A+':'+id;
  assert.equal(f.el('send').disabled,true);assert.equal(f.el('ras-refine').disabled,true);
  assert.equal(JSON.parse(f.storage.getItem(key(first.operationId))).handledAck,true);
  await f.api.pollReceipts();assert.equal(server.calls.receipt,0,'the existing phone poll skips handled opening ACKs; execute still owns its observation');
  f.el('release').children[0].onclick();await until(()=>JSON.parse(f.storage.getItem(key(first.operationId))).releasedAt);
  const released=JSON.parse(f.storage.getItem(key(first.operationId)));
  assert.equal(f.el('send').disabled,false,'first-message phone release must open Send before A HTTP settles');
  assert.equal(f.el('ras-refine').disabled,false,'first-message phone release must open Refine, then Send before A HTTP settles');
  assert.equal(f.el('release').children.length,0);assert.equal(f.el('draft').value,main);assert.equal(JSON.parse(f.storage.getItem('pane_m_v1:draft')).text,main);
  f.el('draft').value=bText;f.api.state.draftRevision++;const b=f.api.send();await until(()=>finishers.size===2);
  const second=[...server.ops.values()][1],owner=f.api.state.sending;assert.equal(owner.operationId,second.operationId);
  assert.equal(f.el('send').disabled,true);assert.equal(f.el('ras-refine').disabled,true);
  f.el('status').textContent='Ordinary phone B owns current progress';assert.equal(f.api.state.sending,owner);
  const set=f.storage.setItem.bind(f.storage);let denied=0;
  if(ending==='journal error')f.storage.setItem=(name,value)=>{if(name===key(first.operationId)&&denied++<2)throw Error('Scheduled A late journal write failure');return set(name,value);};
  if(ending==='transport error')finishers.get(first.operationId).reject(Error('Scheduled first-message A transport loss'));else finishers.get(first.operationId).resolve();
  await a;f.storage.setItem=set;
  assert.equal(f.api.state.sending,owner,'old first-message phone finally cannot retire ordinary B');
  assert.equal(f.el('status').textContent,'Ordinary phone B owns current progress','old first-message response/catch cannot replace B progress');
  assert.equal(f.el('send').disabled,true);assert.equal(f.el('ras-refine').disabled,true);assert.equal(f.el('draft').value,bText);
  // A scheduled journal failure prevents the execute result from being stored. Recover that exact
  // late evidence through the unchanged shared query owner after the real adapter catch has run.
  if(ending==='journal error')await f.ctx.opcOpenCodeManager.create({prefix:'pane_m_v1:manager',storage:f.storage}).poll(JSON.parse(f.storage.getItem(key(first.operationId))));
  const saved=JSON.parse(f.storage.getItem(key(first.operationId))),pending=JSON.parse(f.storage.getItem(key(second.operationId)));
  assert.equal(saved.releasedAt,released.releasedAt);assert.equal(saved.nativeId,first.nativeId);assert.equal(saved.receipt.acknowledged,true);
  assert.equal(saved.intent.original,opening);assert.equal(saved.intent.submitted,opening.trim());assert.equal(saved.opening,true);assert.equal(saved.handledAck,true);
  assert.equal(pending.intent.original,bText);assert.equal(pending.intent.submitted,bText.trim());assert.equal(pending.releasedAt,undefined);
  const recovered=new Storage();for(const [name,value] of f.storage.map)recovered.setItem(name,value);
  const reload=phoneRules(server,{dom:true,storage:recovered});assert.equal(reload.requests.length,0,'reload does not automatically post either operation');
  const client=f.ctx.opcOpenCodeManager.create({prefix:'pane_m_v1:manager',storage:f.storage});await client.execute(saved);assert.equal(server.calls.send,2,'released opening cannot execute again');
  finishers.get(second.operationId).resolve();await b;assert.equal(f.el('draft').value,'');assert.equal(f.el('status').dataset.toast,'quiet');assert.equal(f.heldDialogs.length,1);
  assert.equal(server.calls.send,2);for(const rec of [first,second])assert.equal(f.requests.filter(([url,method,body])=>url==='/api/opencode/send'&&method==='POST'&&body.operationId===rec.operationId).length,1);
  if(ending==='journal error')assert.equal(denied,2,'the scheduled IO failure reaches the real opening catch');
});
test('U53 first-message phone release wakes staged Reply once; old completion keeps main and staged words; reload is manual',async()=>{
  const server=fakePane(),f=phoneRules(server,{dom:true,ownership:true,drafts:true}),target=server.targetFor(SID_A),finishers=new Map();
  f.api.state.target={...target,title:'Offline phone Manager',capabilities:{send:true}};f.api.state.selected=SID_A;
  server.control.afterSend=rec=>new Promise((resolve,reject)=>finishers.set(rec.operationId,{resolve,reject}));
  const main='  Independent main phone words Ω  ',opening='  Opening phone A 😀\nexact words  ',replyText='  Staged phone Reply B 雪\nexact words  ',store=f.api.drafts();
  f.el('draft').value=main;store.load(main);const mainId=store.activeId(),a=f.api.fixture.opening(SID_A,opening);await until(()=>finishers.size===1);
  const first=[...server.ops.values()][0],staged=store.stage(replyText),b=f.api.fixture.send(true,staged.id,true);
  await until(()=>/Reply waiting/.test(store.get(staged.id).note));await f.api.fixture.send(true,staged.id,true);assert.equal(server.calls.send,1);
  const recovered=new Storage();for(const [name,value] of f.storage.map)recovered.setItem(name,value);
  const reload=phoneRules(server,{dom:true,storage:recovered,drafts:true});reload.api.drafts().load('');
  assert.equal(reload.api.drafts().get(staged.id).text,replyText);assert.equal(reload.api.drafts().live(staged.id),null);assert.equal(reload.requests.length,0,'restored Reply is manual, not an automatic Send');
  f.el('release').children[0].onclick();await until(()=>finishers.size===2);
  const second=[...server.ops.values()][1],owner=f.api.state.sending;assert.equal(owner.operationId,second.operationId);
  const key=id=>'pane_m_v1:manager:opencode:send:'+SID_A+':'+id;assert.equal(JSON.parse(f.storage.getItem(key(second.operationId))).draftId,staged.id);
  f.api.fixture.renderJournals();f.api.fixture.renderJournals();await turn();assert.equal(server.calls.send,2,'release/repaints wake this staged Reply once');
  f.el('status').textContent='Staged phone Reply B owns current progress';finishers.get(first.operationId).resolve();await a;
  assert.equal(f.api.state.sending,owner,'old first-message phone finally cannot retire staged Reply B');assert.equal(f.el('status').textContent,'Staged phone Reply B owns current progress');
  assert.equal(f.el('send').disabled,true);assert.equal(f.el('ras-refine').disabled,true);assert.equal(f.el('draft').value,main);assert.equal(store.get(mainId).text,main);assert.equal(store.get(staged.id).text,replyText);
  const saved=JSON.parse(f.storage.getItem(key(first.operationId)));assert.ok(saved.releasedAt);assert.equal(saved.receipt.acknowledged,true);assert.equal(saved.nativeId,first.nativeId);assert.equal(saved.intent.original,opening);
  finishers.get(second.operationId).resolve();await b;assert.equal(store.live(staged.id).mark,'sent');assert.equal(store.get(mainId).text,main);assert.equal(f.el('draft').value,main);assert.equal(server.calls.send,2);
  assert.equal(f.el('status').dataset.toast,'quiet');assert.equal(f.heldDialogs.length,1);
});
test('U53 first-message phone ordinary ACK clears no unrelated main draft',async()=>{
  const server=fakePane(),f=phoneRules(server,{dom:true,ownership:true}),target=server.targetFor(SID_A),main='  Unrelated phone main 雪  ',opening='  Opening phone Ω  ';
  f.api.state.target={...target,capabilities:{send:true}};f.api.state.selected=SID_A;f.el('draft').value=main;
  f.storage.setItem('pane_m_v1:draft',JSON.stringify({text:main,target:SID_A}));await f.api.fixture.opening(SID_A,opening);
  const record=[...f.storage.map].filter(([key])=>key.includes(':opencode:send:')).map(([,value])=>JSON.parse(value))[0];
  assert.equal(record.receipt.acknowledged,true);assert.equal(record.handledAck,true);assert.equal(f.el('draft').value,main);assert.equal(JSON.parse(f.storage.getItem('pane_m_v1:draft')).text,main);
  assert.equal(server.calls.send,1);assert.equal(f.heldDialogs.length,0);
});
for(const ending of ['ACK','transport error']) test('U53 I1 actual native phone owner keeps another tab same-UUID release on late '+ending,async()=>{
  const uuid='11111111-1111-4111-8111-111111111111',target={schemaVersion:1,backend:'claude',source:'host',role:'Manager',uuid,
    executionId:'cc-'+uuid,generation:1,targetRef:'T'.repeat(32),title:'Offline native phone Manager',lifecycle:'live',capabilities:{nativeInput:true,controls:true}};
  let finish;const posts=[],receipts=new Map(),env=x=>({schemaVersion:1,backend:'claude',...target,...x});
  const response=x=>({ok:true,status:200,text:async()=>JSON.stringify(x)});
  const server={handle:async(url,opts={})=>{
    const body=opts.body?JSON.parse(opts.body):null;
    if(url.startsWith('/api/claude/state?'))return response(env({liveState:{native_session_state:'idle',primary_turn_open:false}}));
    if(url.startsWith('/api/claude/receipt?'))return response(env({receipt:receipts.get(new URLSearchParams(url.split('?')[1]).get('messageUuid'))||null}));
    if(url==='/api/claude/send'){
      posts.push(body);const receipt={execution_id:target.executionId,generation:1,message_uuid:body.messageUuid,original:body.original,submitted:body.submitted,durable:true,acknowledged:false,status:'accepted'};
      receipts.set(body.messageUuid,receipt);await new Promise((resolve,reject)=>{finish={resolve,reject};});return response(env({receipt}));
    }
    throw Error('No unmodelled native phone transport: '+url);
  }};
  const a=phoneRules(server,{dom:true}),text='  Same UUID phone original 😀\nparagraph Ω  ';
  a.api.state.target=target;a.api.state.selected=target.executionId;a.el('draft').value=text;
  const sending=a.api.send();await until(()=>finish);const first=posts[0],key='pane_m_v1:send:'+first.messageUuid;
  const b=phoneRules(server,{dom:true,storage:a.storage});b.api.state.target=target;b.api.state.selected=target.executionId;b.el('draft').value=text;
  await b.api.send();assert.equal(posts.length,1,'the second tab restores A and only queries its UUID');
  await b.api.releaseSend(first.messageUuid);const released=JSON.parse(a.storage.getItem(key));assert.equal(released.state,'released');
  if(ending==='ACK'){Object.assign(receipts.get(first.messageUuid),{acknowledged:true,status:'acknowledged'});finish.resolve();}else finish.reject(Error('Scheduled originating phone response loss'));
  await sending;const saved=JSON.parse(a.storage.getItem(key));
  assert.equal(saved.state,'released','late native evidence/catch cannot forget the durable checked disposition');assert.equal(saved.releasedAt,released.releasedAt);
  assert.match(saved.note,/released/i);
  assert.equal(saved.messageUuid,first.messageUuid);assert.equal(saved.original,text);assert.equal(saved.submitted,text.trim());
  if(ending==='ACK')assert.equal(saved.receipt.acknowledged,true);
  assert.equal(a.el('draft').value,text);assert.equal(a.api.state.journals.get(first.messageUuid).state,'released');assert.equal(posts.length,1);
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

test('an exact OpenCode ACK clears only the unchanged same target and the exact persisted original', ()=>{
  const server=fakePane(), {api}=phoneRules(server);
  const target={backend:'opencode',sessionId:SID_A,witness:WITNESS_A};
  const intent={schemaVersion:1,backend:'opencode',operationId:'op-1',kind:'send',target,
    original:'Exact text 雪',submitted:'Exact text 雪',delivery:'steer'};
  const nativeId='msg_'+'a'.repeat(12)+'B'.repeat(14);
  const record={operationId:'op-1',kind:'send',phase:'observed',intent,nativeId,page:'p1',selectionRevision:1,draftRevision:1,
    selectionEpoch:1,selected:SID_A,
    receipt:{schemaVersion:1,backend:'opencode',operationId:'op-1',kind:'send',intent,nativeId,state:'delivered',acknowledged:true}};
  const boot={text:'Exact text 雪',owner:SID_A,draftRevision:1,selectionRevision:1,selectionEpoch:1};
  const snap=extra=>({currentTarget:target,selected:SID_A,page:'p1',selectionRevision:1,draftRevision:1,selectionEpoch:1,
    draftValue:'Exact text 雪',saved:{target:SID_A,text:'Exact text 雪',draftRevision:1},boot,...extra});
  assert.equal(api.rules.ocDraftClearable(record,snap()),true);
  assert.equal(api.rules.ocDraftClearable(record,snap({draftRevision:2,draftValue:'Edited'})),false);
  assert.equal(api.rules.ocDraftClearable(record,snap({selected:SID_B,currentTarget:{backend:'opencode',sessionId:SID_B,witness:WITNESS_B}})),false);
  assert.equal(api.rules.ocDraftClearable(record,snap({currentTarget:{backend:'opencode',sessionId:SID_A,witness:WITNESS_B}})),false);
  assert.equal(api.rules.ocDraftClearable(record,snap({saved:{target:SID_B,text:'Exact text 雪',draftRevision:1}})),false);
  // Reload: only the exact boot-restored draft, unchanged selection and unchanged since boot may clear.
  assert.equal(api.rules.ocDraftClearable(record,snap({page:'p2'})),true);
  assert.equal(api.rules.ocDraftClearable(record,snap({page:'p2',draftValue:'Edited'})),false);
  assert.equal(api.rules.ocDraftClearable(record,snap({page:'p2',selectionEpoch:2})),false);
  assert.equal(api.rules.ocDraftClearable(record,snap({page:'p2',selectionRevision:2})),false);
  assert.equal(api.rules.ocDraftClearable(record,snap({page:'p2',draftRevision:2,draftValue:'Exact text 雪'})),false);
  assert.equal(api.rules.ocDraftClearable(record,snap({page:'p2',saved:{target:SID_A,text:'Exact text 雪',draftRevision:2}})),false);
  assert.equal(api.rules.ocDraftClearable(record,snap({page:'p2',saved:{target:SID_A,text:'Different'}})),false);
  assert.equal(api.rules.ocDraftClearable({...record,receipt:{...record.receipt,state:'conflict',acknowledged:false}},snap()),false);
  assert.equal(api.rules.ocDraftClearable({...record,receipt:{...record.receipt,state:'pending'}},snap()),true);
  assert.equal(api.rules.ocDraftClearable({...record,releasedAt:1},snap()),false);
  const bound={...record,savedDraftToken:'draft-write-A',selectionMarker:'selection-A'};
  const boundSnap=snap({selectionMarker:'selection-A',storedSelectionMarker:'selection-A',saved:{...snap().saved,writer:'p1',revisionToken:'draft-write-A'}});
  assert.equal(api.rules.ocDraftClearable(bound,boundSnap),true);
  assert.equal(api.rules.ocDraftClearable(bound,{...boundSnap,storedSelectionMarker:'other-tab-away-and-back'}),false);
  assert.equal(api.rules.ocDraftClearable(bound,{...boundSnap,saved:{...boundSnap.saved,revisionToken:'other-tab-edit-away-and-back'}}),false);
  assert.equal(api.rules.ocDraftClearable(bound,{...boundSnap,saved:{...boundSnap.saved,writer:'another-active-page'}}),false);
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

// Leg 9 (finding 1, the OpenCode sibling): an exact ACK whose local draft cleanup fails is
// delivered-but-uncleared — never "text retained" — and an ordinary Send of exactly those words asks
// once before any second POST. Nothing is remembered; every tap asks again.
test('Leg 9: an OpenCode ACK whose local clear failed asks before any repeat POST',async()=>{
  const server=fakePane(),fail={originals:false};
  class FlakyStorage extends Storage{
    setItem(k,v){ if(fail.originals&&k==='pane_m_v1:original')throw new DOMException('Fixture originals storage is full','QuotaExceededError'); super.setItem(k,v); }
  }
  const f=phoneRules(server,{dom:true,ownership:true,drafts:true,storage:new FlakyStorage()});
  const target=server.targetFor(SID_A);
  f.api.state.target={...target,title:'Offline phone Manager',capabilities:{send:true}};f.api.state.selected=SID_A;
  const store=f.api.drafts(),words='A complete OpenCode delivered message that this phone cannot clear locally.';
  f.el('draft').value=words;store.load(words);
  const id=store.activeId();
  store.setAlt(id,'The original words the cleanup hands to Last original','original');
  fail.originals=true;
  await f.api.fixture.send();
  const key=rec=>'pane_m_v1:manager:opencode:send:'+SID_A+':'+rec.operationId;
  const saved=()=>[...server.ops.values()].map(rec=>JSON.parse(f.storage.getItem(key(rec)))).filter(Boolean);
  const first=saved().find(rec=>rec.draftId===id);
  assert.ok(first,'the Send journalled its draft');
  assert.equal(first.receipt.acknowledged,true);
  assert.equal(first.handledAck,true);
  assert.ok(first.uncleared&&/hand-off/i.test(first.uncleared.reason),'the record carries the uncleared marker and its reason');
  assert.ok(/could not clear/i.test(first.note)&&!/text retained/i.test(first.note),'never text retained');
  assert.equal(f.el('draft').value,words,'the delivered words still stand in the box');
  assert.equal(store.live(id)?.mark,'sent','the chip shows delivered');
  assert.equal(server.calls.send,1);
  const second=f.api.fixture.send();
  await until(()=>!f.el('composer-question').hidden);
  assert.equal(server.calls.send,1,'no repeat POST while the question is up');
  f.el('question-no').onclick();
  const refused=await second;
  assert.equal(server.calls.send,1,'No sends nothing');
  assert.ok(refused&&refused.alreadyDelivered);
  assert.equal(f.el('draft').value,words);
  const third=f.api.fixture.send();
  await until(()=>!f.el('composer-question').hidden);
  f.el('question-yes').onclick();
  await third;
  assert.equal(server.calls.send,2,'an explicit Yes re-sends exactly once');
  const ops=[...server.ops.values()].filter(rec=>rec.kind==='send');
  assert.notEqual(ops[1].operationId,ops[0].operationId,'as a new operation');
  assert.ok(saved().every(rec=>rec.handledAck));
  assert.equal(server.calls.send,2);
});

// Leg 9 (finding 2, the OpenCode sibling): an execute whose native receipt already acknowledged the
// delivery is never reclassified as an uncertain reply when the local journal write fails after it.
// The same operation keeps being checked; nothing is re-POSTed.
test('Leg 9: an OpenCode ACK followed by a failed local receipt save is delivered, not uncertain',async()=>{
  const server=fakePane(),fail={journalAck:false};
  class FlakyStorage extends Storage{
    setItem(k,v){ if(fail.journalAck&&k.startsWith('pane_m_v1:manager:opencode:send:')&&String(v).includes('"handledAck":true'))throw new DOMException('Fixture OC journal storage is full','QuotaExceededError'); super.setItem(k,v); }
  }
  const f=phoneRules(server,{dom:true,ownership:true,drafts:true,storage:new FlakyStorage()});
  const target=server.targetFor(SID_A);
  f.api.state.target={...target,title:'Offline phone Manager',capabilities:{send:true}};f.api.state.selected=SID_A;
  const store=f.api.drafts(),words='An OpenCode delivered message whose local receipt save then fails.';
  f.el('draft').value=words;store.load(words);
  const id=store.activeId();
  fail.journalAck=true;
  const outcome=await f.api.fixture.send();
  const key=rec=>'pane_m_v1:manager:opencode:send:'+SID_A+':'+rec.operationId;
  const records=()=>[...server.ops.values()].map(rec=>JSON.parse(f.storage.getItem(key(rec)))).filter(Boolean);
  const first=records().find(rec=>rec.draftId===id);
  assert.ok(first&&first.receipt&&first.receipt.acknowledged===true,'the native receipt stays durable');
  assert.ok(first.phase!=='uncertain'&&!first.error,'the delivery is never reclassified as uncertain');
  assert.ok(/delivered/i.test(first.note)&&/could not save the receipt/i.test(first.note),'delivered, with the local save failure');
  assert.equal(server.calls.send,1);
  assert.ok(outcome&&outcome.delivered===true,'the Send answers delivered, not uncertain');
  const receipts=server.calls.receipt;
  await f.api.pollReceipts();
  assert.equal(server.calls.send,1,'the follow-up check never re-POSTs');
  const after=records().find(rec=>rec.draftId===id);
  assert.ok(after&&/could not save the receipt/i.test(after.note),'the durable delivered note stands through the re-check');
  assert.ok(server.calls.receipt===receipts||server.calls.receipt>receipts);
});
