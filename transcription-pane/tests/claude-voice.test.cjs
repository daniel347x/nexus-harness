const test = require('node:test');
const assert = require('node:assert/strict');
const {pane, streamResponse, messageEvents} = require('./pane-fixture.cjs');
const ref = c => c.repeat(32);
const wire = data => ({ok:true,text:async()=>JSON.stringify(data)});
function native(options={}) {
  const f = pane(options), t = {schemaVersion:1,backend:'claude',targetRef:ref('A'),storeRef:ref('S'),
    sessionRef:ref('J'),scopeRef:ref('M'),leafRef:ref('L'),fileEpoch:ref('E'),
    uuid:'11111111-1111-4111-8111-111111111111',leafUuid:'22222222-2222-4222-8222-222222222222',
    scope:'main',title:'Synthetic history',source:'windows-history',bindingRef:null};
  f.api.state.backend='claude'; f.api.state.claudeTarget=t;
  const local = [], providers = [];
  let context='[USER]\nFunction load_rows [ap:ABC123]\n\n---\n\n[ASSISTANT]\nProse only 😀',
    result='cleaned dictation', readHook=null, providerHook=null;
  f.ctx.fetch=async(url,opts)=>{
    if (url.startsWith('/api/claude/')) {
      local.push(url); if(readHook) return readHook(url,opts);
      if(url.startsWith('/api/claude/context?')) {
        const q=new URL(url,'http://fixture').searchParams;
        return wire({...t,status:'stored',targetRevision:Number(q.get('targetRevision')),text:context,
          bytes:Buffer.byteLength(context),turns:2,users:1,readAt:Date.now()});
      }
      if(url.startsWith('/api/claude/events?')) return wire({...t,status:'complete',events:[],targetInfo:t});
      throw new Error('no native input route allowed');
    }
    assert.ok(url.startsWith('https://'),url); providers.push(JSON.parse(opts.body));
    if(providerHook) return providerHook(url,opts);
    return streamResponse(messageEvents({content:[{type:'text',text:result}],stop_reason:'end_turn'}));
  };
  return {...f,t,local,providers,setRead(fn){readHook=fn;},setProvider(fn){providerHook=fn;},
    setContext(text){context=text;},setResult(text){result=text;}};
}
const tick = async predicate => {for(let i=0;i<50&&!predicate();i++) await Promise.resolve(); assert.ok(predicate());};

test('native Refine uses reader exact main prose, freezes identity, verifies full untrimmed original and preserves independent provider',async()=>{
  const f=native(); f.box.value='  before\n\ndictation 😀\nafter  '; f.box.selectionStart=10; f.box.selectionEnd=23;
  f.setResult('refined selection'); const original=f.box.value;
  await f.api.refine();
  assert.equal(f.api.readOriginals()[0].text,original);
  assert.equal(f.providers.length,1); const submitted=f.providers[0].messages[0].content;
  assert.ok(submitted.includes('Function load_rows [ap:ABC123]')); assert.ok(submitted.includes(original.substring(10,23)));
  assert.equal(f.box.value,original.substring(0,10)+'refined selection'+original.substring(23));
  assert.equal(f.api.state.draftRevision,1); assert.equal(f.local.filter(u=>u.includes('/events?')).length,3);
  assert.equal(f.storage.get('pane_backend_v1'),undefined); assert.equal(f.storage.get('refine_provider'),'anthropic');
  assert.match(f.el('status').textContent,/refined ✓/); assert.match(f.el('cache-info').textContent,/—/);
});

test('required native context HTTP/malformed/budget/identity/epoch/count/limit failures NEVER call provider or silently omit context',async()=>{
  for(const mode of ['http','malformed','budget','identity','epoch','bytes','oversize']) {
    const f=native(); f.box.value=' full original '; const original=f.box.value;
    if(mode==='budget') f.storage.set('pane_context_kb','401');
    f.setRead(async url=>{
      if(url.includes('/events?')) return wire({...f.t,status:'complete',targetInfo:f.t}); // only the required context fails
      if(mode==='http') return {ok:false,status:502,text:async()=>JSON.stringify({error:'outage'})};
      if(mode==='malformed') return {ok:true,text:async()=>'{'};
      if(mode==='oversize') return {ok:true,text:async()=> 'x'.repeat(8*1024*1024+1)};
      const ctx={...f.t,status:'stored',targetRevision:0,text:'prose',bytes:5,turns:1,users:1,readAt:Date.now()};
      if(mode==='identity') ctx.sessionRef=ref('X'); if(mode==='epoch') ctx.fileEpoch=ref('X'); if(mode==='bytes') ctx.bytes=0;
      return wire(ctx);
    });
    await f.api.refine(); assert.equal(f.providers.length,0,mode); assert.equal(f.box.value,original,mode);
    assert.equal(f.api.readOriginals()[0].text,original); assert.match(f.el('status').textContent,/failed/);
  }
});

test('explicit no-conversation-context works without a live binding and is distinct from an outage',async()=>{
  const f=native(); f.api.state.claudeTarget=null; f.storage.set('pane_claude_no_context_v1','true'); f.box.value='dictation';
  f.setRead(()=>{throw new Error('contextless has no implicit source');}); await f.api.refine();
  assert.equal(f.providers.length,1); assert.equal(f.local.length,0); assert.equal(f.box.value,'cleaned dictation');
  assert.doesNotMatch(f.providers[0].messages[0].content,/Function load_rows/);
  f.api.renderTarget(); assert.match(f.el('ctx-info').textContent,/explicit choice/);
  assert.equal(f.el('send-btn').disabled,true); // subscription input remains unqualified
});

test('context fetch A→B→A and full source-identity mutation during awaits cannot request a provider',async()=>{
  for(const mode of ['revision','source','scope','page']) {
    const f=native(); f.box.value='retained'; let release;
    f.setRead(url=>url.includes('/context?')?new Promise(resolve=>{release=resolve;}):wire({...f.t,status:'complete',targetInfo:f.t}));
    const pending=f.api.refine(); await tick(()=>release);
    if(mode==='revision') {f.api.invalidateTarget(); f.api.invalidateTarget();}
    if(mode==='source') f.api.state.claudeTarget={...f.t,fileEpoch:ref('X')};
    if(mode==='scope') f.api.state.claudeTarget={...f.t,leafRef:ref('X')};
    if(mode==='page') f.api.state.pageEpoch='new page';
    release(wire({...f.t,status:'stored',targetRevision:0,text:'prose',bytes:5,turns:1,users:1,readAt:Date.now()}));
    await pending; assert.equal(f.providers.length,0,mode); assert.equal(f.box.value,'retained',mode);
  }
});

test('native source replacement after context but before provider and after inference refuses old epoch',async()=>{
  for(const phase of ['before','after']) {
    const f=native(); f.box.value='full draft'; let events=0;
    const context={...f.t,status:'stored',targetRevision:0,text:'prose',bytes:5,turns:1,users:1,readAt:Date.now()};
    f.setRead(async url=>url.includes('/context?')?wire(context):
      (++events === (phase==='before'?1:2) ? {ok:false,status:409,text:async()=>JSON.stringify({error:'FileEpoch replacement'})} : wire({...f.t,status:'complete',targetInfo:f.t})));
    await f.api.refine(); assert.equal(f.providers.length,phase==='before'?0:1); assert.equal(f.box.value,'full draft');
    assert.equal(f.copies.includes('cleaned dictation'),false); assert.match(f.el('status').textContent,/failed/);
  }
});

test('source replacement inside the actual result-clipboard await is checked again before draft application',async()=>{
  const f=native(); f.box.value='original full'; let replaced=false;
  f.ctx.navigator.clipboard.writeText=async text=>{f.copies.push(text);if(text==='cleaned dictation')replaced=true;};
  const ctx={...f.t,status:'stored',targetRevision:0,text:'prose',bytes:5,turns:1,users:1,readAt:Date.now()};
  f.setRead(async url=>url.includes('/context?')?wire(ctx):replaced?
    {ok:false,status:409,text:async()=>JSON.stringify({error:'source replaced during clipboard'})}:wire({...f.t,status:'complete',targetInfo:f.t}));
  await f.api.refine();assert.equal(f.providers.length,1);assert.equal(f.box.value,'original full');
  assert.match(f.el('status').textContent,/failed/);assert.equal(f.api.readOriginals()[0].text,'original full');
});

test('pending native provider versus draft edit-away/back, restore, retarget-away/back and page reload cannot apply or copy stale output',async()=>{
  for(const mode of ['draft','restore','target','page','context-choice']) {
    const f=native(); f.box.value='original full'; let release;
    f.setProvider(()=>new Promise(resolve=>{release=resolve;})); const pending=f.api.refine(); await tick(()=>release);
    if(mode==='draft'||mode==='restore') {f.box.value='other'; f.api.draftChanged(); f.box.value='original full'; f.api.draftChanged();}
    if(mode==='target') {f.api.invalidateTarget(); f.api.invalidateTarget();}
    if(mode==='page') f.api.state.pageEpoch='replacement';
    if(mode==='context-choice') f.storage.set('pane_claude_no_context_v1','true');
    release(streamResponse(messageEvents({content:[{type:'text',text:'stale output'}],stop_reason:'end_turn'})));
    await pending; assert.equal(f.box.value,'original full',mode); assert.equal(f.copies.includes('stale output'),false,mode);
  }
});

test('native original storage failure blocks BEFORE context/provider; clipboard denial does not lose full backup',async()=>{
  const bad=native(); bad.box.value='original'; bad.failWrites(); await bad.api.refine();
  assert.equal(bad.local.length,0); assert.equal(bad.providers.length,0); assert.equal(bad.box.value,'original');
  const good=native({clipboardFails:true}); good.box.value='original'; await good.api.refine();
  assert.equal(good.box.value,'cleaned dictation'); assert.equal(good.api.readOriginals()[0].text,'original');
  assert.match(good.el('status').textContent,/clipboard unavailable/);
});

test('full 25K and 200K multiline Unicode transcription is not context-budget cropped; all SSE text blocks retained',async()=>{
  for(const size of [25000,200000]) {
    const f=native(), text='dictated 😀\n\n'.repeat(Math.ceil(size/14))+'TAIL'; f.box.value=text;
    f.setProvider(()=>streamResponse(messageEvents({content:[{type:'text',text:'first\n'},{type:'text',text:'second 😀'}],stop_reason:'end_turn'})));
    await f.api.refine(); assert.equal(f.api.readOriginals()[0].text,text); assert.ok(f.providers[0].messages[0].content.includes(text));
    assert.equal(f.box.value,'first\nsecond 😀');
  }
});

test('native missing/limit/incomplete/canceled provider output preserves original with no partial result clipboard',async()=>{
  for(const reason of ['max_tokens',null,'tool_use']) {
    const f=native(); f.box.value='retained';
    f.setProvider(()=>streamResponse(messageEvents({content:[{type:'text',text:'partial'}],stop_reason:reason})));
    await f.api.refine(); assert.equal(f.box.value,'retained'); assert.equal(f.copies.includes('partial'),false);
  }
  const f=native(); f.box.value='retained'; f.setProvider((_url,opts)=>{f.api.state.refineAbort.abort(); return streamResponse(messageEvents({content:[{type:'text',text:'partial'}],stop_reason:'end_turn'}));});
  await f.api.refine(); assert.equal(f.box.value,'retained'); assert.equal(f.copies.includes('partial'),false);
});

test('native context view uses exact reader text and cannot reuse cached context after outage',async()=>{
  const f=native(); const ctx=await f.api.refreshContext(); assert.equal(f.api.state.ctx.text,ctx.text);
  f.setRead(()=>{throw new Error('outage');}); await f.api.refreshContext(); assert.equal(f.api.state.ctx,null);
  assert.match(f.el('ctx-info').textContent,/Context blocked/); assert.match(f.el('cache-info').textContent,/—/);
});

test('native Refine status timer restores capability rather than old U2 unconditional disable',async()=>{
  const f=native(), callbacks=[]; f.ctx.setTimeout=(fn,ms)=>{if(ms===2000)callbacks.push(fn);return 1;};
  f.box.value='original'; await f.api.refine();assert.equal(callbacks.length,1);callbacks[0]();
  assert.equal(f.el('refine-btn').disabled,false);assert.equal(f.el('send-btn').disabled,true);
});

// These are isolated qualified STATE doubles, never a production capability grant.
function delivery(options={}) {
  const f=native(options); f.t.source='native';
  const binding={schemaVersion:1,backend:'claude',binding:'valid',bindingRef:'generation-A',identity:{session:f.t.uuid},
    ownership:'released',activity:'idle-candidate',arm:'none',delivery:'none',control:'none',activityRevision:7,controlRevision:2,evidenceSequence:5,evidenceRevision:2,
    capabilities:{nativeInput:true,productionQualified:true},unresolved:null};
  const posts=[]; let sendHook=null, armHook=null, readHook=null, controlHook=null, outcome=null;
  const response=data=>({ok:true,text:async()=>JSON.stringify(data)});
  const result=(body,state='pending',extra={})=>({schemaVersion:1,backend:'claude',deliveryId:body.deliveryId,
    operationHash:body.operationHash,generation:body.bindingRef,state,reason:'fixture '+state,
    identity:{storeRef:f.t.storeRef,sessionRef:f.t.sessionRef,targetRef:f.t.targetRef,fileEpoch:f.t.fileEpoch,
      session:f.t.uuid,scope:'main',bindingRef:body.bindingRef,targetRevision:body.targetRevision},
    evidence:state==='confirmed'?{recordRef:'new-record',uuid:'new-uuid',offset:42,hash:'a'.repeat(64),textHash:body.operationHash,
      fileEpoch:f.t.fileEpoch,generation:body.bindingRef,promptSequence:8}:null,...extra});
  const controlResult=(body,status='pending',effective=null)=>({schemaVersion:1,backend:'claude',requestId:body.requestId,
    operationHash:body.operationHash,generation:body.bindingRef,status,reason:'native control '+status,
    identity:{storeRef:f.t.storeRef,sessionRef:f.t.sessionRef,targetRef:f.t.targetRef,fileEpoch:f.t.fileEpoch,
      session:f.t.uuid,scope:'main',bindingRef:body.bindingRef,targetRevision:body.targetRevision},
    requested:{[body.kind]:body.value},effective,supported:true,persistence:'disclosed native default effect',
    evidenceRevision:effective?4:null,evidence:effective?{generation:body.bindingRef,sequence:9,kind:'PostModelSwitch'}:null});
  f.setRead(async(url,opts)=>{
    if(url==='/api/claude/binding') return response(binding);
    if(url.startsWith('/api/claude/events?')) return response({...f.t,status:'complete',targetInfo:f.t});
    if(url.startsWith('/api/claude/delivery?')) {
      if(readHook)return readHook(url); if(!outcome)throw new Error('lost journal / outage'); return response(outcome);
    }
    const body=JSON.parse(opts.body); posts.push({url,body});
    if(url==='/api/claude/arm') {
      if(armHook)await armHook(body);
      return response({schemaVersion:1,backend:'claude',...body,armId:'one-arm',activityRevision:8,
        state:{...binding,ownership:'owned',activityRevision:8},operation:body.operation});
    }
    if(url==='/api/claude/release') {binding.ownership='released';return response(binding);}
    if(url==='/api/claude/send') {
      if(sendHook)return sendHook(body,result);
      outcome=result(body); binding.unresolved=outcome; return response(outcome);
    }
    if(url==='/api/claude/control'){
      if(controlHook)return controlHook(body,controlResult);
      binding.controlState=controlResult(body);binding.unresolved=binding.controlState;return response(binding.controlState);
    }
    throw new Error('no arbitrary route '+url);
  });
  f.api.state.nativeBinding=binding;
  return {...f,binding,posts,result,response,controlResult,setSend(fn){sendHook=fn;},setArm(fn){armHook=fn;},setReadStatus(fn){readHook=fn;},setControl(fn){controlHook=fn;},
    accept(extra={}){const body=posts.find(p=>p.url==='/api/claude/send').body;outcome=result(body,'confirmed',extra);binding.unresolved=null;return outcome;},
    setOutcome(data){outcome=data;}};
}
const turn = async predicate=>{for(let i=0;i<100&&!predicate();i++)await new Promise(setImmediate);assert.ok(predicate());};

test('native Arm&Send persists full original/receipt before input; HTTP200 pending never clears or changes last-sent',async()=>{
  const f=delivery();f.box.value='  prose 😀\n\n$ `quote` ; tail  ';f.storage.set('pane_last_sent','previous');
  let checked=false;f.setSend(async(body,result)=>{
    const saved=JSON.parse(f.storage.get('pane_claude_receipt_v1'));
    assert.equal(saved.full,f.box.value);assert.equal(saved.state,'pending');assert.equal(saved.deliveryId,body.deliveryId);
    assert.equal(f.api.readOriginals()[0].text,f.box.value);checked=true;return f.response(result(body));
  });
  await f.api.send();assert.ok(checked);assert.equal(f.posts.filter(p=>p.url.endsWith('/send')).length,1);
  assert.equal(f.box.value,'  prose 😀\n\n$ `quote` ; tail  ');assert.equal(f.storage.get('pane_last_sent'),'previous');
  assert.equal(f.api.state.sending,false);assert.equal(f.api.state.nativeReceipt.state,'pending');
  assert.equal(f.posts[0].body.operation.kind,'send');assert.equal(f.posts[1].body.activityRevision,8);
  assert.match(f.el('status').textContent,/pending/);
});

function controls(options={}) {
  const f=delivery(options);f.binding.capabilities.nativeControls={model:['claude-opus-5-5','claude-sonnet-5','claude-haiku-4-5'],effort:['low','medium','high','xhigh','max']};
  f.binding.requested={model:'claude-opus-5-5',effort:'xhigh'};f.binding.effective={model:'claude-haiku-4-5',effort:null};
  f.el('native-model').value='claude-sonnet-5';f.el('native-effort').value='xhigh';f.el('native-control-consent').checked=true;
  return f;
}
test('already-effective effort is disabled and never creates a request or applied receipt; model unchanged',async()=>{
  const f=controls();f.binding.effective.effort='xhigh';f.api.renderTarget();
  assert.equal(f.el('native-effort-apply').disabled,true);assert.match(f.el('native-effort-support').textContent,/already effective.*not an applied receipt/);
  await f.api.controlNative('effort');assert.equal(f.posts.length,0);assert.equal(f.api.state.nativeControlReceipt,null);
  f.binding.effective.model=f.el('native-model').value;f.api.renderTarget();assert.equal(f.el('native-model-apply').disabled,false);
});
test('fresh same-effort observation or authoritative no-op refusal never becomes applied or strands Send',async()=>{
  const fresh=controls(),read=fresh.ctx.fetch;fresh.ctx.fetch=(url,opts)=>{if(url==='/api/claude/binding')fresh.binding.effective.effort='xhigh';return read(url,opts);};
  await fresh.api.controlNative('effort');assert.equal(fresh.posts.length,0);assert.equal(fresh.api.state.nativeControlReceipt,null);
  const refused=controls();refused.setControl(()=>new Response(JSON.stringify({schemaVersion:1,backend:'claude',status:'no-op',error:'effort already effective; zero input'}),{status:409}));
  await refused.api.controlNative('effort');assert.equal(refused.api.state.nativeControlReceipt.status,'error');assert.equal(refused.api.state.nativeControlReceipt.evidence,undefined);
  refused.box.value='next ordinary Send';await refused.api.send();assert.equal(refused.posts.filter(p=>p.url.endsWith('/send')).length,1);
  assert.doesNotMatch(refused.el('native-control-state').textContent,/acknowledged effective/);
});

test('isolated N3 attempt is visibly test-only, requires server capability, and cannot be enabled by a local scope label alone',async()=>{
  const f=delivery();f.box.value='small native test Reply in at most 128 tokens.';
  f.binding.capabilities={nativeInput:false,productionQualified:false,qualificationScope:'isolated-N3-attempt'};
  await f.api.send();assert.equal(f.posts.length,0);
  f.binding.capabilities.nativeInput=true;f.binding.capabilities.qualificationScope='unknown';
  await f.api.send();assert.equal(f.posts.length,0);
  f.binding.capabilities.qualificationScope='isolated-N3-attempt';
  await f.api.send();assert.equal(f.posts.filter(p=>p.url.endsWith('/send')).length,1);
  f.api.renderTarget();assert.match(f.el('native-state').textContent,/ISOLATED N3 TEST ONLY/);
  assert.equal(f.box.value,'small native test Reply in at most 128 tokens.');
});
test('native controls disclose persistent default effects, require actual per-operation consent/support and never contaminate Refine/OpenCode',async()=>{
  for(const mode of ['consent','model','support','max']) {
    const f=controls();f.box.value='dictation';
    if(mode==='consent')f.el('native-control-consent').checked=false;
    if(mode==='model')f.el('native-model').value='bad\n/model anything';
    if(mode==='support')f.binding.capabilities.nativeControls.model=[];
    if(mode==='max')f.el('native-effort').value='max';
    f.api.renderTarget();await f.api.controlNative(mode==='max'?'effort':'model');assert.equal(f.posts.length,0,mode);
    assert.equal(f.box.value,'dictation');assert.match(f.el('native-effective').textContent,/unknown \(not Default\)/);
  }
  const f=controls();f.api.renderTarget();assert.match(f.el('native-model-persistence').textContent,/USER model default/);
  assert.match(f.el('native-effort-persistence').textContent,/PER-MODEL/);assert.match(f.el('native-requested').textContent,/not ACK/);
  const before=JSON.stringify([...f.storage]);f.box.value='draft';await f.api.controlNative('model');
  const arm=f.posts[0].body,body=f.posts[1].body;
  assert.equal(arm.value,'claude-sonnet-5');assert.equal(arm.persistenceConsent,true);assert.deepEqual(Object.keys(arm.operation).sort(),['kind','operationHash','operationId']);
  assert.equal(body.requestId,arm.operation.operationId);assert.equal(body.operationHash,await f.api.nativeHash(JSON.stringify({kind:'model',persistenceConsent:true,value:'claude-sonnet-5'})));
  assert.equal(f.api.state.nativeControlReceipt.status,'pending');assert.equal(f.box.value,'draft');assert.equal(JSON.stringify([...f.storage].filter(([k])=>!k.startsWith('pane_claude_control'))),before);
  assert.equal(f.el('native-control-consent').checked,false);assert.match(f.el('native-effective').textContent,/claude-haiku-4-5/);
});

test('prior/request-echo control telemetry is not ACK; new correlated effective applied/fallback evidence is distinct and idempotent value still needs evidence',async()=>{
  for(const mode of ['prior','missing','generation','applied','fallback']){
    const f=controls();await f.api.controlNative('effort');const body=f.posts.find(p=>p.url.endsWith('/control')).body;
    const data=f.controlResult(body,mode==='fallback'?'fallback':'applied',{model:'claude-opus-5-5',effort:mode==='fallback'?'high':'xhigh'});
    if(mode==='prior')data.evidence.sequence=5;if(mode==='missing')data.evidence=null;if(mode==='generation')data.evidence.generation='other';
    f.binding.controlState=data;f.binding.unresolved=null;await f.api.pollNativeDelivery(true);
    assert.equal(f.api.state.nativeControlReceipt.status,['applied','fallback'].includes(mode)?mode:'pending',mode);
    if(['prior','missing','generation'].includes(mode))assert.match(f.api.state.nativeReadError,/evidence/);
    assert.equal(f.posts.filter(p=>p.url.endsWith('/control')).length,1);
  }
});

test('control dialog/lost HTTP stays globally unresolved, Release does not repeat/abandon, and control and Send serialize',async()=>{
  const f=controls();f.box.value='draft';f.setControl(()=>{throw new Error('cache-warning dialog / HTTP lost');});
  await f.api.controlNative('model');assert.equal(f.api.state.nativeControlReceipt.status,'blocked');
  await f.api.releaseNativeInput();await f.api.send();f.el('native-control-consent').checked=true;await f.api.controlNative('effort');
  assert.equal(f.posts.filter(p=>p.url.endsWith('/control')).length,1);assert.equal(f.posts.filter(p=>p.url.endsWith('/send')).length,0);
  assert.equal(f.box.value,'draft');
  const race=controls();race.box.value='draft';let release;race.setArm(()=>new Promise(r=>release=r));const pending=race.api.controlNative('model');
  await turn(()=>release);await race.api.send();race.el('native-control-consent').checked=false;release();await pending;
  assert.equal(race.posts.filter(p=>p.url.endsWith('/control')).length,0);assert.equal(race.posts.filter(p=>p.url.endsWith('/send')).length,0);
  assert.equal(race.posts.filter(p=>p.url.endsWith('/release')).length,1);
});

test('control reload is GET-only status recovery, no persisted live consent/arm and no requested-as-effective or generation transfer',async()=>{
  const storage=new Map(),f=controls({storage});await f.api.controlNative('model');const body=f.posts.find(p=>p.url.endsWith('/control')).body,pendingStorage=new Map(storage);
  const reload=controls({storage});reload.el('native-control-consent').checked=false;reload.binding.controlState=f.controlResult(body,'applied',{model:'claude-sonnet-5',effort:'high'});
  await reload.api.initializeNativeDelivery();assert.equal(reload.posts.length,0);assert.equal(reload.api.state.nativeControlReceipt.status,'applied');assert.equal(reload.el('native-control-consent').checked,false);
  assert.equal(reload.api.state.nativeArm,null);assert.equal(reload.api.state.backend,'claude');
  const wrong=controls({storage:pendingStorage});wrong.binding.controlState=f.controlResult(body,'applied',{model:'claude-sonnet-5',effort:'high'});wrong.binding.controlState.generation='new-generation';
  await wrong.api.initializeNativeDelivery();assert.equal(wrong.api.state.nativeControlReceipt.status,'pending');assert.match(wrong.api.state.nativeReadError,/mismatch/);
});

test('control local receipt quota/corruption blocks before Arm; max requires separately fixture-qualified actual persistence disclosure',async()=>{
  const f=controls();const save=f.ctx.localStorage.setItem;f.ctx.localStorage.setItem=(k,v)=>{if(k==='pane_claude_control_receipt_v1')throw new Error('quota');save(k,v);};
  await f.api.controlNative('model');assert.equal(f.posts.length,0);assert.ok(f.api.state.nativeStorageError);
  const corrupt=controls();corrupt.storage.set('pane_claude_control_receipt_v1','broken');await corrupt.api.initializeNativeDelivery();assert.ok(corrupt.api.state.nativeStorageError);
  const max=controls();max.el('native-effort').value='max';assert.equal(max.api.nativeControlSupported('effort','max'),false);
  max.binding.capabilities.maxPersistence='Qualified fixture: max session-only on this build/account';assert.equal(max.api.nativeControlSupported('effort','max'),true);
  await max.api.controlNative('effort');assert.equal(max.posts.find(p=>p.url.endsWith('/control')).body.value,'max');
});

test('successful Send receipt polling cannot erase a corrupt control receipt or silently restore native input authority',async()=>{
  const storage=new Map(),f=controls({storage});f.box.value='original';await f.api.send();const outcome=f.accept();
  storage.set('pane_claude_control_receipt_v1','{corrupt-control');
  const reload=controls({storage});reload.setOutcome(outcome);await reload.api.initializeNativeDelivery();
  assert.ok(reload.api.state.nativeStorageError);assert.equal(reload.api.state.nativeReceipt.state,'confirmed');
  await reload.api.send();assert.equal(reload.posts.length,0);assert.match(reload.api.state.nativeStorageError,/control receipt corrupt/);
});

test('only NEW provenance-bearing identity-matched confirmed receipt clears exact unchanged draft and saves intended last-sent',async()=>{
  const f=delivery();f.box.value='  original\n\n😀tail  ';await f.api.send();f.accept();await f.api.pollNativeDelivery(true);
  assert.equal(f.box.value,'');assert.equal(f.storage.get('pane_draft'),'');assert.equal(f.storage.get('pane_last_sent'),'original\n\n😀tail');
  assert.equal(f.api.readOriginals()[0].text,'  original\n\n😀tail  ');assert.equal(f.api.state.nativeReceipt.handled,true);
  assert.match(f.el('status').textContent,/accepted.*unchanged draft cleared/);
});

test('confirmation inside edit-away/back, whitespace-only edit, restore, retarget-away/back, page and active-submission windows keeps current draft',async()=>{
  for(const mode of ['draft','trim','restore','target','page','active']){
    const f=delivery();f.box.value=' original ';await f.api.send();let resolve;
    f.setReadStatus(()=>new Promise(r=>resolve=r));const pending=f.api.pollNativeDelivery(true);await turn(()=>resolve);
    if(mode==='draft'||mode==='restore'){f.box.value='other';f.api.draftChanged();f.box.value=' original ';f.api.draftChanged();}
    if(mode==='trim')f.box.value='original';
    if(mode==='target'){f.api.invalidateTarget();f.api.invalidateTarget();}
    if(mode==='page')f.api.state.pageEpoch='new-page';if(mode==='active')f.api.state.activeNativeSubmission='new-operation';
    const current=f.box.value;resolve(f.response(f.accept()));await pending;
    assert.equal(f.box.value,current,mode);assert.equal(f.storage.get('pane_last_sent'),'original',mode);
    assert.match(f.el('status').textContent,/current draft retained/,mode);
  }
});

test('native confirmation versus result-clipboard await rechecks all clear guards and never steals focus',async()=>{
  const f=delivery();f.box.value='draft';await f.api.send();let release,focused=0;
  f.box.focus=()=>focused++;f.ctx.navigator.clipboard.writeText=()=>new Promise(r=>release=r);
  f.accept();const pending=f.api.pollNativeDelivery(true);await turn(()=>release);
  f.box.value='changed while copying';f.api.draftChanged();release();await pending;
  assert.equal(f.box.value,'changed while copying');assert.equal(focused,0);assert.match(f.el('status').textContent,/retained/);
});

test('lost native POST/confirmation outage survives reload as uncertainty; status is GET-only and new IDs globally blocked across backend/target',async()=>{
  const storage=new Map(),f=delivery({storage});f.box.value='original';
  f.setSend(()=>{throw new Error('HTTP lost after possible input');});await f.api.send();
  assert.equal(f.api.state.nativeReceipt.state,'uncertain');const id=f.api.state.nativeReceipt.deliveryId;
  f.api.state.backend='opencode';f.api.invalidateTarget();f.api.state.backend='claude';await f.api.send();
  assert.equal(f.posts.filter(p=>p.url.endsWith('/send')).length,1);assert.equal(f.api.state.nativeReceipt.deliveryId,id);
  const reload=delivery({storage});reload.box.value='original';await reload.api.initializeNativeDelivery();
  assert.equal(reload.api.state.nativeReceipt.state,'uncertain');assert.equal(reload.api.state.activeNativeSubmission,null);
  assert.equal(reload.posts.length,0);assert.equal(reload.box.value,'original');await reload.api.send();assert.equal(reload.posts.length,0);
});

test('reload late confirmed receipt saves last-sent but cannot clear the reloaded equal-byte draft or replay POST',async()=>{
  const storage=new Map(),f=delivery({storage});f.box.value='original';await f.api.send();const outcome=f.accept();
  const reload=delivery({storage});reload.box.value='original';reload.setOutcome(outcome);await reload.api.initializeNativeDelivery();
  assert.equal(reload.box.value,'original');assert.equal(reload.storage.get('pane_last_sent'),'original');assert.equal(reload.posts.length,0);
});

test('wrong generation/path/epoch/hash/target revision and missing record/provenance cannot acknowledge native input',async()=>{
  for(const mode of ['generation','epoch','hash','target','evidence','watermark']){
    const f=delivery();f.box.value='original';await f.api.send();const outcome=f.accept();
    if(mode==='generation')outcome.generation='other';if(mode==='epoch')outcome.identity.fileEpoch=ref('X');
    if(mode==='hash')outcome.operationHash='b'.repeat(64);if(mode==='target')outcome.identity.targetRevision++;
    if(mode==='evidence')outcome.evidence=null;if(mode==='watermark')outcome.evidence.promptSequence=0;
    await f.api.pollNativeDelivery(true);assert.equal(f.box.value,'original',mode);
    assert.equal(f.storage.get('pane_last_sent'),undefined,mode);assert.equal(f.api.state.nativeReceipt.state,'pending',mode);
    assert.match(f.api.state.nativeReadError,/mismatch|evidence/);
  }
});

test('native untrimmed reserved/control/invalid-Unicode prose is refused before storage/hash/network; shell metacharacters and large multiline tail stay literal',async()=>{
  for(const text of [' /command',' !shell','\rvalid','valid\r','\x1b valid','valid\x00','\x85valid','bad\ud800']){
    const f=delivery();f.box.value=text;await f.api.send();assert.equal(f.posts.length,0);assert.equal(f.local.length,0);
    assert.equal(f.box.value,text);assert.equal(f.storage.get('pane_originals_v1'),undefined);
  }
  for(const size of [25000,200000]){
    const f=delivery(),text=' 😀\n\n$ ` ; quote '.repeat(Math.ceil(size/16))+'TAIL';f.box.value=text;
    await f.api.send();const body=f.posts.find(p=>p.url.endsWith('/send')).body;
    assert.equal(body.text,text.trim());assert.equal(body.operationHash,await f.api.nativeHash(text.trim()));
    assert.equal(f.api.readOriginals()[0].text,text);
  }
});

test('native original/receipt quota and failed readback blocks operation creation; corrupt receipt blocks recovery without freeing identity',async()=>{
  for(const key of ['pane_originals_v1','pane_claude_receipt_v1']){
    const f=delivery();f.box.value='original';const save=f.ctx.localStorage.setItem;
    f.ctx.localStorage.setItem=(k,v)=>{if(k===key)throw new Error('quota');save(k,v);};await f.api.send();
    assert.equal(f.posts.length,0);assert.equal(f.box.value,'original');
  }
  const bad=delivery();bad.storage.set('pane_claude_receipt_v1','{broken');await bad.api.initializeNativeDelivery();
  bad.box.value='retained';await bad.api.send();assert.equal(bad.posts.length,0);assert.ok(bad.api.state.nativeStorageError);
  const verify=delivery();verify.box.value='original';const get=verify.ctx.localStorage.getItem;
  verify.ctx.localStorage.getItem=k=>k==='pane_claude_receipt_v1'?null:get(k);await verify.api.send();assert.equal(verify.posts.length,0);
});

test('draft/target activity inside Arm await consumes local authority and releases without native Send or stored live arm',async()=>{
  const f=delivery();f.box.value='original';let release;f.setArm(()=>new Promise(r=>release=r));
  const pending=f.api.send();await turn(()=>release);f.api.draftChanged();f.api.draftChanged();release();await pending;
  assert.equal(f.posts.filter(p=>p.url.endsWith('/send')).length,0);assert.equal(f.posts.filter(p=>p.url.endsWith('/release')).length,1);
  assert.equal(f.api.state.nativeArm,null);assert.equal(JSON.parse(f.storage.get('pane_claude_receipt_v1')).armId,undefined);
});

test('pending native Send permits independent Refine/recovery and late runtime failure remains accepted, never retryable',async()=>{
  const f=delivery();f.box.value='original';await f.api.send();assert.equal(f.api.state.sending,false);
  // Explicit no-context keeps this independence proof on the existing inert provider.
  f.storage.set('pane_claude_no_context_v1','true');await f.api.refine();assert.equal(f.box.value,'cleaned dictation');
  f.accept({runtimeError:'native API failed after accepted record'});await f.api.pollNativeDelivery(true);
  assert.equal(f.box.value,'cleaned dictation');assert.equal(f.api.state.nativeReceipt.state,'confirmed');
  assert.match(f.el('status').textContent,/accepted.*API failed/);assert.equal(f.posts.filter(p=>p.url.endsWith('/send')).length,1);
});

test('native clear persistence/clipboard failure warns without undoing accepted receipt or duplicating application',async()=>{
  const f=delivery({clipboardFails:true});f.box.value='original';await f.api.send();const save=f.ctx.localStorage.setItem;
  f.ctx.localStorage.setItem=(k,v)=>{if(k==='pane_draft')throw new Error('quota');save(k,v);};f.accept();await f.api.pollNativeDelivery(true);
  assert.equal(f.box.value,'');assert.equal(f.api.state.nativeReceipt.state,'confirmed');assert.equal(f.api.state.nativeReceipt.handled,true);
  assert.match(f.el('status').textContent,/clipboard unavailable.*reload may restore/);
  f.box.value='new draft';await f.api.pollNativeDelivery(true);assert.equal(f.box.value,'new draft');
});

test('known not-sent retains original and permits ONLY a deliberate fresh operation; server-global operation blocks a browser with no local receipt',async()=>{
  const f=delivery();f.box.value='original';f.setSend((body,result)=>f.response(result(body,'not-sent')));await f.api.send();
  const first=f.api.state.nativeReceipt.deliveryId;assert.equal(f.box.value,'original');assert.equal(f.storage.get('pane_last_sent'),undefined);
  await f.api.send();assert.notEqual(f.api.state.nativeReceipt.deliveryId,first);assert.equal(f.posts.filter(p=>p.url.endsWith('/send')).length,2);
  const other=delivery();other.box.value='another draft';other.binding.unresolved={requestId:'control-pending',status:'pending'};
  other.api.renderTarget();assert.equal(other.el('send-btn').disabled,true);await other.api.send();assert.equal(other.posts.length,0);
});

test('native release disarms but never abandons receipt; overlapping release/status reads cannot repeat input',async()=>{
  const f=delivery();f.box.value='original';await f.api.send();const id=f.api.state.nativeReceipt.deliveryId;
  await f.api.releaseNativeInput();assert.equal(f.api.state.nativeReceipt.deliveryId,id);assert.equal(f.api.state.nativeReceipt.state,'pending');
  assert.equal(f.posts.filter(p=>p.url.endsWith('/release')).length,1);assert.equal(f.api.state.nativeBinding.ownership,'released');
  let resolve;f.setReadStatus(()=>new Promise(r=>resolve=r));const one=f.api.pollNativeDelivery(true);await turn(()=>resolve);
  const before=f.local.length;await f.api.pollNativeDelivery(true);assert.equal(f.local.length,before);
  resolve(f.response(f.result(f.posts.find(p=>p.url.endsWith('/send')).body)));await one;
  assert.equal(f.posts.filter(p=>p.url.endsWith('/send')).length,1);assert.equal(f.box.value,'original');
});

test('native known blocked or unqualified state cannot be overridden by Send/attended assertion; canceled assertion has zero input',async()=>{
  for(const mode of ['gate','permission','dialog','busy','unknown','dead','identity','cancel']){
    const f=delivery();f.box.value='retained';
    if(mode==='gate')f.binding.capabilities.productionQualified=false;
    else if(mode==='identity')f.binding.identity.session='other-UUID';
    else if(mode==='cancel')f.ctx.confirm=()=>false;
    else f.binding.activity=mode;
    await f.api.send();assert.equal(f.posts.length,0,mode);assert.equal(f.box.value,'retained',mode);
    assert.equal(f.storage.get('pane_originals_v1'),undefined,mode);
  }
});
