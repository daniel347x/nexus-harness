const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {webcrypto} = require('node:crypto');
const read = file => fs.readFileSync(path.join(__dirname,'../static',file),'utf8');
const app = read('app.js');
// Exact production entry bodies, not replacements for them. The surrounding
// desktop IO functions are inert protocol endpoints in this closed Node proof.
const direct = app.slice(app.indexOf('function deliverCoreReply('),app.indexOf('let lastCurrentManager'));
const start = app.indexOf('    deliver(context) {',app.indexOf('globalThis.opcReply?.configure'));
const legacy = 'function desktopReplyHost(context) {' + app.slice(start+'    deliver(context) {'.length,app.indexOf('\n    focus()',start)).replace(/,\s*$/,'');
function fixture(backend) {
  const storage=new Map(),records=new Map(),observations=[],accepted=[],sent=[];
  const target=backend==='claude'?{backend:'claude',executionId:'cc-fixture',uuid:'fixture-uuid',generation:1,targetRef:'fixture-target',role:'Manager',source:'host'}:
    {backend:'opencode',sessionId:'ses_123456789abcABCDEFGHIJKLMN',witness:'a'.repeat(64)};
  const control={ack:false,mismatch:false,stageFails:false};
  const reply=data=>({schemaVersion:1,backend,...data});
  const ctx={console,crypto:webcrypto,AbortController,URLSearchParams,DOMException,setTimeout,clearTimeout,
    localStorage:{getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v)},addEventListener(){},removeEventListener(){},
    isClaudeManager:()=>true,reconnectableManager:()=>false,claudeBusy:()=>false,claudeSteerBlock:()=>false,
    claudeStateThroughGap:async()=>({liveState:{}}),
    claudeEnvelope(data,t){if(data.schemaVersion!==1||data.backend!=='claude'||data.executionId!==t.executionId||data.generation!==t.generation)throw Error('desktop envelope mismatch');return data;},
    claudeRequest:async(url,body)=>{
      observations.push({url,body});
      if(!records.has(body.messageUuid)){records.set(body.messageUuid,body);accepted.push(body);}
      const original=records.get(body.messageUuid);
      return reply({executionId:target.executionId,generation:target.generation,receipt:{
        execution_id:target.executionId,generation:target.generation,message_uuid:body.messageUuid,
        original:control.mismatch?'wrong':original.original,submitted:original.submitted,durable:true,
        acknowledged:control.ack,uncertain:!control.ack}});
    },
    openCodeManagerApi:()=>({validate:async()=>({target})}),
    status(){},state:{},
    drafts:{stage(text){if(control.stageFails)throw Error('inert staging refusal');const d={id:'legacy-'+(accepted.length+1),text};accepted.push(d);return d;},nameOf:id=>id},
    send(id){sent.push(id);return Promise.resolve();},
    sendOpeningOpenCode(){return Promise.resolve();},replySendWaiters:new Set(),
  };
  // app.js's repaint wakes every Reply waiter, exactly as renderTarget() does.
  ctx.renderTarget=()=>{for(const wake of ctx.replySendWaiters)wake();ctx.replySendWaiters.clear();};
  ctx.globalThis=ctx;vm.createContext(ctx);
  vm.runInContext(['refine-core.js','structure-pass.js','opencode-manager.js','composer-core.js','composer.js','composer-delivery.js'].map(read).join('\n;\n'),ctx);
  const request=async(route,body)=>{
    observations.push({url:route,body});
    const id=body.operationId;
    let record=records.get(id);
    if(route==='intent'){
      if(!record){record={operationId:id,kind:'send',intent:body,nativeId:'msg_123456789abcABCDEFGHIJKLMN',state:'prepared',acknowledged:false};records.set(id,record);}
    }else if(route==='send'){
      if(record.state==='prepared'){accepted.push(record);record.state=control.ack?'delivered':'uncertain';record.acknowledged=control.ack;}
    }
    if(control.ack&&record.state!=='prepared'){record.state='delivered';record.acknowledged=true;}
    return reply({...record,...(control.mismatch&&route==='send'?{nativeId:'msg_123456789abcZZZZZZZZZZZZZZ'}:{})});
  };
  ctx.opcOpenCodeManager=Object.freeze({...ctx.opcOpenCodeManager,request});
  vm.runInContext(direct+'\n'+legacy,ctx);
  const core=ctx.opcComposer.get();core.openBox('reply:desktop','reply',null);
  core.register('reply:desktop',{capture:()=>target,send:context=>ctx.deliverCoreReply(context)});
  const id=core.receive('Exact desktop Reply words. 😀',{box:'reply:desktop'}).pill;
  return {ctx,core,id,target,control,accepted,observations,sent,storage};
}
for(const backend of ['claude','opencode']) {
  for (const outcome of ['success', 'failure']) {
    test('desktop Reply '+backend+' waits for the earlier main Send '+outcome+' without changing its synchronous call or promise',async()=>{
      const f=fixture(backend),receiver={},argument={id:'legacy-main'},calls=[];
      let resolve,reject;
      const original=new Promise((yes,no)=>{resolve=yes;reject=no;});
      f.ctx.send=function(...args){calls.push({receiver:this,args});return original;};
      f.ctx.wireReplyAdmission();
      const returned=f.ctx.send.call(receiver,argument,'unchanged');
      assert.equal(returned,original);
      assert.equal(calls.length,1,'the original runs in the same tick');
      assert.equal(calls[0].receiver,receiver);
      assert.equal(calls[0].args[0],argument);
      assert.equal(calls[0].args[1],'unchanged');
      f.control.ack=true;
      f.core.send(f.id);
      const waiting=f.core.state().pills[f.id];
      assert.equal(waiting.phase,'waiting');
      assert.equal(waiting.sendId,null);
      assert.equal(waiting.text,'Exact desktop Reply words. 😀');
      assert.match(f.core.status(f.id),/waits for the earlier Send/);
      assert.equal(f.observations.length,0);
      assert.equal(f.accepted.length,0);
      const before=JSON.parse(f.storage.get('pane_composer_v1')).snapshot.pills.find(p=>p.id===f.id);
      assert.equal(before.sendId,null);
      const answer=outcome==='success'?{exact:'legacy result'}:new Error('inert main failure');
      if(outcome==='success'){resolve(answer);assert.equal(await returned,answer);}
      else {reject(answer);await assert.rejects(returned,error=>error===answer);}
      await f.core.settled();
      assert.equal(f.accepted.length,1);
      assert.equal(f.observations.filter(x=>x.url===(backend==='claude'?'/api/claude/send':'send')).length,1);
      assert.equal(f.core.state().pills[f.id],undefined);
      assert.equal(vm.runInContext('desktopSendCompletion',f.ctx),null);
    });
  }
  test('desktop Reply '+backend+' retains id and words after uncertainty; exact ACK removes only that pill with one semantic delivery',async()=>{
    const f=fixture(backend);f.core.send(f.id);await f.core.settled();
    const failed=f.core.state().pills[f.id];
    assert.equal(failed.phase,'failed');assert.equal(failed.text,'Exact desktop Reply words. 😀');assert.ok(failed.sendId);
    const before=failed.sendId;
    assert.equal(f.accepted.length,1);
    f.control.ack=true;f.core.send(f.id);await f.core.settled();
    assert.equal(f.core.state().pills[f.id],undefined);assert.equal(f.accepted.length,1);
    const ids=f.observations.filter(x=>x.body).map(x=>x.body.messageUuid||x.body.operationId);
    assert.ok(ids.every(id=>id===before));
  });
  test('desktop Reply '+backend+' exact receipt mismatch never clears words and retained id',async()=>{
    const f=fixture(backend);f.control.ack=true;f.control.mismatch=true;
    f.core.send(f.id);await f.core.settled();
    const failed=f.core.state().pills[f.id];
    assert.equal(failed.phase,'failed');assert.equal(failed.text,'Exact desktop Reply words. 😀');assert.ok(failed.sendId);
    const saved=JSON.parse(f.storage.get('pane_composer_v1')).snapshot.pills.find(p=>p.id===f.id);
    assert.equal(saved.sendId,failed.sendId);assert.equal(saved.text,failed.text);
  });
}
for (const ending of ['checked release', 'opening settles']) {
  test('desktop Reply waits while the OpenCode opening owns the page Send and is released once when state.sending clears ('+ending+'), forwarding unchanged',async()=>{
    const f=fixture('opencode'),receiver={},calls=[],flight={operationId:'opening-op'};
    let finish;const opening=new Promise(yes=>{finish=yes;});
    f.ctx.sendOpeningOpenCode=function(...args){calls.push({receiver:this,args});f.ctx.state.sending=flight;return opening;};
    f.ctx.wireReplyAdmission();
    const returned=f.ctx.sendOpeningOpenCode.call(receiver,'ses_123456789abcABCDEFGHIJKLMN','Opening words.');
    assert.equal(returned,opening);
    assert.equal(calls.length,1,'the original runs in the same tick');
    assert.equal(calls[0].receiver,receiver);
    assert.deepEqual(calls[0].args,['ses_123456789abcABCDEFGHIJKLMN','Opening words.']);
    f.control.ack=true;
    const to=JSON.stringify(f.target);
    f.core.send(f.id);
    const waiting=f.core.state().pills[f.id];
    assert.equal(waiting.phase,'waiting');
    assert.equal(waiting.sendId,null);
    assert.equal(waiting.text,'Exact desktop Reply words. 😀');
    assert.match(f.core.status(f.id),/waits for the earlier Send/);
    f.ctx.renderTarget();
    for(let i=0;i<5;i++)await new Promise(r=>setImmediate(r));
    assert.equal(f.core.state().pills[f.id].phase,'waiting','a repaint while the opening still owns the Send releases nothing');
    assert.equal(f.observations.length,0);
    assert.equal(f.accepted.length,0);
    f.ctx.state.sending=false;
    if(ending==='opening settles')finish('opening done');
    f.ctx.renderTarget();
    await f.core.settled();
    assert.equal(f.accepted.length,1);
    assert.equal(f.accepted[0].intent.original,'Exact desktop Reply words. 😀');
    assert.equal(f.accepted[0].intent.target.sessionId,JSON.parse(to).sessionId,'the destination captured at the tap is kept');
    assert.equal(f.observations.filter(x=>x.url==='send').length,1);
    assert.equal(f.core.state().pills[f.id],undefined);
    assert.equal(vm.runInContext('desktopSendCompletion',f.ctx),null);
    if(ending==='checked release')finish('late opening');
    assert.ok(['opening done','late opening'].includes(await returned));
    f.ctx.renderTarget();
    for(let i=0;i<5;i++)await new Promise(r=>setImmediate(r));
    assert.equal(f.accepted.length,1,'released exactly once');
    assert.equal(f.observations.filter(x=>x.url==='send').length,1);
  });
}
test('desktop non-Manager Reply transfers once only after accepted legacy staging; failed staging keeps the core owner',async()=>{
  const f=fixture('opencode'),origin={backend:'opencode',target:{id:'legacy-session'}};
  f.core.register('reply:desktop',{capture:()=>origin,send:context=>f.ctx.desktopReplyHost(context)});
  f.control.stageFails=true;f.core.send(f.id);await f.core.settled();
  const failed=f.core.state().pills[f.id],id=failed.sendId;
  assert.equal(failed.text,'Exact desktop Reply words. 😀');assert.equal(failed.phase,'failed');assert.equal(f.accepted.length,0);assert.equal(f.sent.length,0);
  f.control.stageFails=false;f.core.send(f.id);f.core.send(f.id);await f.core.settled();
  assert.equal(f.accepted.length,1);assert.equal(f.accepted[0].text,'Exact desktop Reply words. 😀');
  assert.equal(f.sent.length,1);assert.equal(f.core.state().pills[f.id],undefined);
  assert.equal(f.core.state().recent[0].sendId,id);
});

for (const backend of ['claude', 'opencode']) {
  test('desktop Reply '+backend+' stays waiting while an unresolved durable main Send holds the slot after HTTP settles, then releases once on renderTarget', async () => {
    const f = fixture(backend);
    let pending = { id: 'unresolved-main' };
    f.ctx.state.backend = 'claude';
    if (backend === 'claude') {
      f.ctx.state.claudeTarget = f.target;
      f.ctx.pendingConversationSend = t => (t && t.executionId === f.target.executionId ? pending : null);
    } else {
      f.ctx.state.ocManagerTarget = f.target;
      f.ctx.openCodeManagerApi = () => ({
        validate: async () => ({ target: f.target }),
        pending: t => (t && t.sessionId === f.target.sessionId ? pending : null),
      });
    }
    f.ctx.wireReplyAdmission();
    f.control.ack = true;
    f.core.send(f.id);
    assert.equal(f.core.state().pills[f.id].phase, 'waiting');
    assert.equal(f.core.state().pills[f.id].sendId, null);
    assert.equal(f.observations.length, 0);
    // Intermediate repaint while still unresolved must re-arm and release nothing.
    f.ctx.renderTarget();
    for (let i = 0; i < 5; i++) await new Promise(r => setImmediate(r));
    assert.equal(f.core.state().pills[f.id].phase, 'waiting');
    assert.equal(f.observations.length, 0);
    assert.equal(f.accepted.length, 0);
    // Settling the unresolved Send and repainting admits the waiting Reply exactly once.
    pending = null;
    f.ctx.renderTarget();
    await f.core.settled();
    assert.equal(f.accepted.length, 1);
    assert.equal(f.core.state().pills[f.id], undefined);
    f.ctx.renderTarget();
    for (let i = 0; i < 5; i++) await new Promise(r => setImmediate(r));
    assert.equal(f.accepted.length, 1);
  });
}

test('desktop Reply adopts an accepted reconnected state.claudeTarget for the same Manager without a second reconnect, while still rejecting unaccepted server drift', async () => {
  const f = fixture('claude');
  const sleeping = { ...f.target, lifecycle: 'sleeping', capabilities: { nativeInput: false, controls: false, reconnect: true } };
  const reconnected = { ...f.target, generation: 2, targetRef: 'reconnected-target', lifecycle: 'live', capabilities: { nativeInput: true, controls: true, reconnect: true } };
  let reconnectCalls = 0;
  f.ctx.isClaudeManager = t => t?.lifecycle === 'live';
  f.ctx.reconnectableManager = t => t?.lifecycle === 'sleeping';
  f.ctx.claudeRequest = async (url, body) => {
    if (url === '/api/claude/reconnect') { reconnectCalls++; throw new Error('unexpected second reconnect'); }
    f.observations.push({ url, body });
    f.accepted.push(body);
    return { schemaVersion: 1, backend: 'claude', executionId: reconnected.executionId, generation: reconnected.generation,
      receipt: { execution_id: reconnected.executionId, generation: reconnected.generation, message_uuid: body.messageUuid,
        original: body.original, submitted: body.submitted, durable: true, acknowledged: true, uncertain: false } };
  };
  f.core.register('reply:desktop', { capture: () => sleeping, send: context => f.ctx.deliverCoreReply(context) });
  // Simulate earlier main Send having reconnected the same Manager before Reply runs.
  f.ctx.state.claudeTarget = reconnected;
  f.core.send(f.id);
  await f.core.settled();
  assert.equal(reconnectCalls, 0);
  assert.equal(f.accepted.length, 1);
  assert.equal(f.accepted[0].generation, 2);
  assert.equal(f.accepted[0].targetRef, 'reconnected-target');
  assert.equal(f.core.state().pills[f.id], undefined);

  // An already-live captured desktop Reply pill keeps its captured generation across a later local state.claudeTarget bump.
  const live = fixture('claude');
  live.ctx.isClaudeManager = t => t?.lifecycle === 'live';
  live.ctx.reconnectableManager = t => t?.lifecycle === 'sleeping';
  live.ctx.claudeRequest = async (url, body) => {
    live.observations.push({ url, body });
    live.accepted.push(body);
    return { schemaVersion: 1, backend: 'claude', executionId: live.target.executionId, generation: body.generation,
      receipt: { execution_id: live.target.executionId, generation: body.generation, message_uuid: body.messageUuid,
        original: body.original, submitted: body.submitted, durable: true, acknowledged: true, uncertain: false } };
  };
  const liveGen1 = { ...live.target, generation: 1, lifecycle: 'live', capabilities: { nativeInput: true, controls: true, reconnect: true } };
  live.core.register('reply:desktop', { capture: () => liveGen1, send: context => live.ctx.deliverCoreReply(context) });
  live.ctx.state.claudeTarget = { ...liveGen1, generation: 2 };
  live.core.send(live.id);
  await live.core.settled();
  assert.equal(live.accepted.length, 1);
  assert.equal(live.accepted[0].generation, 1, 'live captured desktop Reply pill must not adopt a later local generation bump');
  assert.equal(live.core.state().pills[live.id], undefined);

  // Unaccepted server-only generation drift (state.claudeTarget stays gen 1) must still fail loudly.
  const drift = fixture('claude');
  drift.ctx.state.claudeTarget = { ...drift.target };
  drift.ctx.claudeRequest = async (url, body) => ({
    schemaVersion: 1, backend: 'claude', executionId: drift.target.executionId, generation: 2,
    receipt: { execution_id: drift.target.executionId, generation: 2, message_uuid: body.messageUuid,
      original: body.original, submitted: body.submitted, durable: true, acknowledged: true, uncertain: false },
  });
  drift.core.send(drift.id);
  await drift.core.settled();
  assert.equal(drift.core.state().pills[drift.id].phase, 'failed');
  assert.match(drift.core.state().pills[drift.id].note, /desktop envelope mismatch/);
});

test('desktop wireReplyAdmission repaints renderTarget while a core Reply owns sendingNow and exposes coreSending', async () => {
  const f = fixture('claude');
  let finishSend, repaints = [];
  f.ctx.claudeRequest = async (url, body) => {
    await new Promise(r => { finishSend = r; });
    return { schemaVersion: 1, backend: 'claude', executionId: f.target.executionId, generation: f.target.generation,
      receipt: { execution_id: f.target.executionId, generation: f.target.generation, message_uuid: body.messageUuid,
        original: body.original, submitted: body.submitted, durable: true, acknowledged: true, uncertain: false } };
  };
  const baseRender = f.ctx.renderTarget;
  f.ctx.renderTarget = () => {
    repaints.push(vm.runInContext('typeof coreSending === "function" ? coreSending() : null', f.ctx));
    baseRender();
  };
  f.ctx.wireReplyAdmission();
  f.core.send(f.id);
  for (let i = 0; i < 10 && !finishSend; i++) await new Promise(r => setImmediate(r));
  assert.ok(finishSend, 'Reply Send entered transport');
  assert.equal(repaints.at(-1), true, 'renderTarget saw coreSending()===true when Reply entered sendingNow');
  finishSend();
  await f.core.settled();
  assert.equal(repaints.at(-1), false, 'renderTarget saw coreSending()===false after Reply settled');
});

test('desktop Reply claude admission exempts a confirmed queued steer while still holding uncertain, cancelled or non-steer priors', async () => {
  // Confirmed queued steer: Reply enters transport immediately without waiting on renderTarget.
  const queued = fixture('claude');
  queued.ctx.state.backend = 'claude';
  queued.ctx.state.claudeTarget = queued.target;
  queued.ctx.pendingConversationSend = () => ({
    id: 'queued-steer', steer: true, uncertain: false, receipt: { queued: true, cancelled: false },
  });
  queued.ctx.wireReplyAdmission();
  queued.control.ack = true;
  queued.core.send(queued.id);
  await Promise.race([
    queued.core.settled(),
    new Promise((_, reject) => setTimeout(() => reject(new Error('confirmed queued steer parked Reply in admission')), 300)),
  ]);
  assert.equal(queued.accepted.length, 1, 'confirmed queued steer must not block desktop core Reply');
  assert.equal(queued.core.state().pills[queued.id], undefined);

  // Uncertain, cancelled, or non-steer prior must still hold Reply in admission until cleared.
  for (const [label, priorObj] of [
    ['uncertain queued steer', { id: 'u', steer: true, uncertain: true, receipt: { queued: true, cancelled: false } }],
    ['cancelled queued steer', { id: 'c', steer: true, uncertain: false, receipt: { queued: true, cancelled: true } }],
    ['non-steer queued send', { id: 'n', steer: false, uncertain: false, receipt: { queued: true, cancelled: false } }],
  ]) {
    const f = fixture('claude');
    let pending = priorObj;
    f.ctx.state.backend = 'claude';
    f.ctx.state.claudeTarget = f.target;
    f.ctx.pendingConversationSend = () => pending;
    f.ctx.wireReplyAdmission();
    f.control.ack = true;
    f.core.send(f.id);
    for (let i = 0; i < 5; i++) await new Promise(r => setImmediate(r));
    assert.equal(f.core.state().pills[f.id]?.phase, 'waiting', label + ' must keep Reply waiting');
    assert.equal(f.accepted.length, 0, label + ' must not post before settlement');
    pending = null;
    f.ctx.renderTarget();
    await f.core.settled();
    assert.equal(f.accepted.length, 1, label + ' releases once after settlement');
    assert.equal(f.core.state().pills[f.id], undefined);
  }
});
