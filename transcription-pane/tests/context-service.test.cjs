'use strict';
// U31 acceptance: the real service, with parsed route replies at its transport boundary.
// No product fallback is supplied when the new asset is absent at the base.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const root = path.join(__dirname, '../static');
const asset = path.join(root, 'context-service.js');
const read = name => fs.readFileSync(path.join(root, name), 'utf8');
const plain = value => JSON.parse(JSON.stringify(value));
const bytes = text => Buffer.byteLength(text, 'utf8');
const stamp = 1795996800123;
const UUID = '11111111-1111-4111-8111-111111111111';
const ref = c => c.repeat(32);
const whole = () => ({mode:'whole', budgetBytes:51200});
const budgeted = () => ({mode:'budgeted', budgetBytes:5120});
const manager = extra => ({backend:'opencode', sessionId:'ses_u31manager01', witness:'a'.repeat(64), ...extra});
const host = extra => ({backend:'claude', source:'host', targetRef:ref('T'), storeRef:ref('S'),
  sessionRef:ref('J'), scopeRef:ref('M'), leafRef:ref('L'), fileEpoch:ref('E'), leafUuid:null,
  uuid:UUID, executionId:'cc-'+UUID, generation:3, role:'Manager', scope:'main', ...extra});
const native = extra => host({source:'native', executionId:null, generation:null, leafUuid:UUID, ...extra});
const identity = (kind, target) => kind === 'opencode-session'
  ? {backend:kind, sessionId:'ses_u31plain001'}
  : {backend:kind, target:target || (kind === 'claude' ? host() : manager()), targetRevision:7};
function envelope(id, choice=whole(), extra={}) {
  const text = '[USER]\nQuestion 😀\n\n---\n\n[ASSISTANT]\nAnswer 🌈';
  const historyBoundaries = [{id:'u1',end:text.indexOf('\n\n---')},{id:'a1',end:text.length}];
  return {schemaVersion:1, backend:id.backend === 'opencode-session' ? 'opencode' : id.backend,
    ...(id.backend === 'claude' ? {...id.target, status:'stored', targetRevision:id.targetRevision,
      contextIdentity:ref('C')} : id.backend === 'opencode' ? {target:{...id.target},contextHash:'first hash'}
      : {sessionId:id.sessionId}),
    text, bytes:bytes(text), historyMode:choice.mode, historyBoundaries, turns:2, users:1,
    readAt:stamp, exclusions:[{uuid:'excluded',reason:'thinking'}], routeFact:'kept', ...extra};
}
function sandbox(fetcher) {
  const ctx = {URL,URLSearchParams,TextEncoder,TextDecoder,AbortController,Date,
    fetch:fetcher || (async url => {throw new Error('Unexpected real fetch: '+url);})};
  vm.createContext(ctx);
  vm.runInContext(read('opencode-manager.js'),ctx);
  if (fs.existsSync(asset)) vm.runInContext(fs.readFileSync(asset,'utf8'),ctx,{filename:asset});
  return ctx;
}
function service(transports={}, fetcher) {
  const ctx=sandbox(fetcher);
  assert.ok(ctx.opcContextService, 'U31 interface absent: static/context-service.js');
  return {ctx, api:ctx.opcContextService.create(transports)};
}
function recording(answer) {
  const calls=[];
  return {calls, transport:async (url, options) => {
    calls.push({url:String(url),options});
    return typeof answer === 'function' ? answer(url, options, calls.length) : answer;
  }};
}
const query = call => new URL(call.url, 'http://fixture.invalid').searchParams;
const errorMessage = 'Claude context identity/epoch/schema mismatch; original retained';
const ocMessage = 'OpenCode Refine context identity/schema mismatch; original retained';

test('U31-P3 public service surface', () => {
  const {ctx,api}=service();
  assert.equal(ctx.opcContextService.SCHEMA,1);
  assert.ok(Object.isFrozen(ctx.opcContextService));
  assert.ok(Object.isFrozen(api));
  assert.deepEqual(Object.keys(api).sort(),
    ['readAroundTurn','readConversation','readSessionNoteHistory','validateSnapshot','readProgram'].sort());
});

test('Boom program provider is additive, fresh, UTF-8 budgeted and never reads a Manager', async () => {
  const asks=[], notes=[];
  let words='The standing account knows the Echelon pipeline 😀.';
  const {api}=service({program:async body=>{
    asks.push(body);
    return {entries:[{handle:'[ap:ABC123]',title:'Echelon',detail:{summary:{status:'ready',text:words,at:stamp}},
      card:{purpose:{text:'Build the pipeline'},owed:{items:['Choose the next step']}}}]};
  },note:async url=>{notes.push(url);throw new Error('No note read expected');},
  claude:async()=>{throw new Error('Manager read');},opencode:async()=>{throw new Error('Manager read');}});
  const one=await api.readProgram('[ap:ABC123]',whole());
  assert.match(one.text,/Echelon pipeline/);assert.match(one.text,/Choose the next step/);
  assert.deepEqual(plain(one.sourceWitness),{kind:'program',handle:'[ap:ABC123]'});
  words='Newly updated account';
  assert.match((await api.readProgram('[ap:ABC123]',whole())).text,/Newly updated/);
  const small=await api.readProgram('[ap:ABC123]',{mode:'budgeted',budgetBytes:47});
  assert.ok(bytes(small.text)<=47&&!small.text.includes('\ufffd'));
  assert.equal(asks.length,3);assert.equal(notes.length,0);
  assert.equal((await api.readProgram('[ap:ABC123]',{mode:'none'})).text,'');
  assert.equal(asks.length,3);
});

test('Boom program context falls back to its own card, and absence is data rather than a Refine refusal',async()=>{
  const {api}=service({program:async()=>{throw new Error('Bridge unavailable');},
    note:async url=>{assert.equal(url,'/api/program-cards?core=ABC123');return {program:{purpose:{text:'Card-only terms'}}};}});
  assert.match((await api.readProgram('[ap:ABC123]',whole())).text,/Card-only terms/);
  const missing=service({program:async()=>{throw new Error('Unavailable');},note:async()=>{throw new Error('No card');}}).api;
  const result=await missing.readProgram('[ap:ABC123]',whole());
  assert.equal(result.text,'');assert.ok(result.unavailable);
});
for (const kind of ['claude','opencode','opencode-session']) for (const choice of [whole(),budgeted()]) {
  test(`U31-P3 conversation URLs / ${kind} ${choice.mode}`, async () => {
    const id=identity(kind), probe=recording(envelope(id,choice)), signal=new AbortController().signal;
    const {api}=service({claude:probe.transport,opencode:probe.transport});
    const slice=await api.readConversation(id,choice,{signal});
    assert.equal(probe.calls.length,1);
    const call=probe.calls[0], u=new URL(call.url,'http://fixture.invalid'), q=u.searchParams;
    assert.equal(u.pathname,kind === 'claude' ? '/api/claude/context' : '/api/opencode/context');
    assert.equal(q.get('historyMode'),choice.mode);
    assert.equal(q.has('budgetBytes'),choice.mode === 'budgeted');
    if (choice.mode === 'budgeted') assert.equal(q.get('budgetBytes'),String(choice.budgetBytes));
    if (kind === 'claude') {
      assert.equal(q.get('targetRef'),id.target.targetRef);
      assert.equal(q.get('targetRevision'),String(id.targetRevision));
    } else {
      assert.equal(q.get('id'),id.target?.sessionId || id.sessionId);
      assert.equal(q.has('witness'),kind === 'opencode');
      if (kind === 'opencode') assert.equal(q.get('witness'),id.target.witness);
    }
    assert.equal(call.options.signal,signal);
    assert.equal(slice.mode,choice.mode);
  });
}
for (const key of ['storeRef','sessionRef','scopeRef']) {
  test(`U31-P3 host conditional identity keys / ${key}`, async () => {
    const t=host(), id=identity('claude',t), good=envelope(id);
    const p=recording(good), {api}=service({claude:p.transport});
    await api.readConversation(id,whole());
    const minimal={...t}; delete minimal[key];
    await api.readConversation(identity('claude',minimal),whole());
    const bad={...good,[key]:'different'};
    const {api:other}=service({claude:async()=>bad});
    await assert.rejects(other.readConversation(id,whole()),{message:errorMessage});
  });
}
const claudeBad = [
  ['schema',d=>({...d,schemaVersion:2})], ['backend',d=>({...d,backend:'opencode'})],
  ['stored status',d=>({...d,status:'unavailable'})], ['revision',d=>({...d,targetRevision:8})],
  ['target ref',d=>({...d,targetRef:'other'})], ['text type',d=>({...d,text:null})],
  ['UTF-8 bytes',d=>({...d,bytes:d.bytes+1})], ['scope',d=>({...d,scope:'agent:x'})],
  ['negative turns',d=>({...d,turns:-1})], ['unsafe turns',d=>({...d,turns:Number.MAX_SAFE_INTEGER+1})],
  ['fractional users',d=>({...d,users:0.5})], ['users exceed turns',d=>({...d,users:d.turns+1})],
  ['negative read time',d=>({...d,readAt:-1})], ['unsafe read time',d=>({...d,readAt:Number.MAX_SAFE_INTEGER+1})],
  ['host source',d=>({...d,source:'native'})], ['execution',d=>({...d,executionId:'cc-other'})],
  ['generation',d=>({...d,generation:d.generation+1})], ['missing leaf ref',d=>({...d,leafRef:''})],
  ['missing epoch',d=>({...d,fileEpoch:''})], ['missing context identity',d=>({...d,contextIdentity:''})],
  ['leaf UUID shape',d=>({...d,leafUuid:'not a UUID'})],
];
for (const [name,change] of claudeBad) test(`U31-P3 Claude envelope checks / ${name}`,async()=>{
  const id=identity('claude'), {api}=service({claude:async()=>change(envelope(id))});
  await assert.rejects(api.readConversation(id,whole()),{message:errorMessage});
});
test('U31-P3 Claude envelope checks / history mode message',async()=>{
  const id=identity('claude'), {api}=service({claude:async()=>envelope(id,budgeted())});
  await assert.rejects(api.readConversation(id,whole()),
    {message:'Claude context history mode mismatch (budgeted while whole was requested); original retained'});
});
test('U31-P3 Claude envelope checks / budgeted overshoot but whole is uncropped',async()=>{
  const id=identity('claude'), text='x'.repeat(6000), data=envelope(id,budgeted(),{text,bytes:bytes(text)});
  const {api}=service({claude:async()=>data});
  await assert.rejects(api.readConversation(id,budgeted()),{message:errorMessage});
  data.historyMode='whole';
  assert.equal((await api.readConversation(id,whole())).text,text);
});
for (const key of ['storeRef','sessionRef','scopeRef','leafRef','fileEpoch','leafUuid']) {
  test(`U31-P3 native context identity / ${key}`,async()=>{
    const id=identity('claude',native()), data=envelope(id), {api}=service({claude:async()=>({...data,[key]:'different'})});
    await assert.rejects(api.readConversation(id,whole()),{message:errorMessage});
  });
}
test('U31-P3 Claude optional reply facts',async()=>{
  const id=identity('claude'), data=envelope(id);
  for (const key of ['historyMode','scope','turns','users','readAt']) delete data[key];
  const {api}=service({claude:async()=>data});
  const before=Date.now(), slice=await api.readConversation(id,whole()), after=Date.now();
  assert.equal(slice.turns,2);
  assert.equal(slice.users,0);
  assert.ok(slice.readAt>=before && slice.readAt<=after);
  assert.equal(slice.at.getTime(),slice.readAt);
});
for (const [name,hints] of [['absent',undefined],['non-array','not a list'],
  ['malformed entries',[null,17,{id:'odd',end:1.5},{id:'back',end:0}]]]) {
  test(`U31-P3 Claude boundary hints remain advisory / ${name}`,async()=>{
    const id=identity('claude'), data=envelope(id,{mode:'whole'},{historyBoundaries:hints});
    delete data.turns;
    const {api}=service({claude:async()=>data});
    const slice=await api.readConversation(id,whole());
    assert.equal(slice.text,data.text);
    assert.equal(slice.historyBoundaries,hints);
    assert.equal(slice.turns,Array.isArray(hints)?hints.length:0);
    assert.deepEqual(Array.from(slice.proseBlocks),Array.isArray(hints)?hints.map(b=>b?.id):[]);
    assert.deepEqual(Array.from(slice.utf16Ends),Array.isArray(hints)?hints.map(b=>b?.end):[]);
  });
}
const ocBad=[
  ['mode',d=>({...d,historyMode:'budgeted'})],['text',d=>({...d,text:17})],
  ['bytes',d=>({...d,bytes:d.bytes+1})],['boundaries',d=>({...d,historyBoundaries:null})],
];
for (const kind of ['opencode','opencode-session']) {
  for (const [name,change] of ocBad) test(`U31-P3 OpenCode reply checks / ${kind} ${name}`,async()=>{
    const id=identity(kind), {api}=service({opencode:async()=>change(envelope(id))});
    await assert.rejects(api.readConversation(id,whole()),{message:ocMessage});
  });
  test(`U31-P3 OpenCode reply checks / ${kind} target`,async()=>{
    const id=identity(kind), data=envelope(id);
    if (kind === 'opencode') data.target={...data.target,sessionId:'ses_someother01'};
    else data.sessionId='ses_someother01';
    const {api}=service({opencode:async()=>data});
    await assert.rejects(api.readConversation(id,whole()),{message:ocMessage});
  });
}
test('U31-P3 OpenCode comparison is looked up at call time',async()=>{
  const ctx=sandbox(), id=identity('opencode'), data=envelope(id);
  assert.ok(ctx.opcContextService,'U31 interface absent: static/context-service.js');
  const original=ctx.opcOpenCodeManager;
  delete ctx.opcOpenCodeManager;
  const api=ctx.opcContextService.create({opencode:async()=>data});
  ctx.opcOpenCodeManager=original;
  assert.equal((await api.readConversation(id,whole())).text,data.text);
});
for (const [name,id] of [
  ['host',identity('claude')], ['native',identity('claude',native())],
  ['manager',identity('opencode')], ['session',identity('opencode-session')],
]) test(`U31-P3 ContextSlice fields and reply passthrough / ${name}`,async()=>{
  const choice=budgeted(), data=envelope(id,choice), probe=recording(data);
  const {api}=service({claude:probe.transport,opencode:probe.transport});
  const slice=await api.readConversation(id,choice);
  assert.equal(slice.contextSlice,1);
  assert.deepEqual(plain(slice.identity),plain(id));
  assert.equal(slice.subjectItemKey,null);
  assert.equal(slice.backend,id.backend);
  assert.equal(slice.mode,'budgeted'); assert.equal(slice.budget,choice.budgetBytes);
  assert.equal(slice.historyMode,'budgeted');
  assert.equal(slice.turns,2); assert.equal(slice.users,1);
  assert.deepEqual(plain(slice.boundaries),{before:{turns:2,bytes:data.bytes},after:{turns:0,bytes:0}});
  assert.deepEqual(Array.from(slice.proseBlocks),['u1','a1']);
  assert.deepEqual(Array.from(slice.utf16Ends),data.historyBoundaries.map(b=>b.end));
  assert.deepEqual(plain(slice.exclusions),data.exclusions);
  assert.equal(slice.routeFact,'kept'); assert.equal(slice.readAt,stamp); assert.equal(slice.at.getTime(),stamp);
  const w=slice.sourceWitness;
  if (name === 'host') assert.deepEqual(plain(w),{kind:'claude-host',targetRef:data.targetRef,
    executionId:data.executionId,generation:data.generation,leafRef:data.leafRef,fileEpoch:data.fileEpoch,contextIdentity:data.contextIdentity});
  if (name === 'native') assert.deepEqual(plain(w),{kind:'claude-native',targetRef:data.targetRef,
    storeRef:data.storeRef,sessionRef:data.sessionRef,scopeRef:data.scopeRef,leafRef:data.leafRef,fileEpoch:data.fileEpoch,leafUuid:data.leafUuid});
  if (name === 'manager') assert.deepEqual(plain(w),{kind:'opencode-manager',target:data.target});
  if (name === 'session') {
    assert.deepEqual(plain(w),{kind:'opencode-session',sessionId:id.sessionId});
    assert.equal(slice.sid,id.sessionId);
  }
});
test('U31-P3 explicit none makes no read',async()=>{
  let calls=0; const deny=async()=>{calls++;throw new Error('None must not read');};
  const {api}=service({claude:deny,opencode:deny,note:deny});
  const id=identity('claude'), slice=await api.readConversation(id,{mode:'none',budgetBytes:51200});
  assert.equal(calls,0);
  assert.equal(slice.contextSlice,1); assert.equal(slice.subjectItemKey,null);
  assert.equal(slice.mode,'none'); assert.equal(slice.budget,null); assert.equal(slice.historyMode,'none');
  assert.equal(slice.text,''); assert.equal(slice.bytes,0); assert.equal(slice.turns,0); assert.equal(slice.users,0);
  assert.deepEqual(plain(slice.historyBoundaries),[]);
  assert.deepEqual(plain(slice.boundaries),{before:{turns:0,bytes:0},after:{turns:0,bytes:0}});
  assert.deepEqual(plain(slice.sourceWitness),{kind:'none'});
  for (const key of ['proseBlocks','utf16Ends','exclusions']) assert.deepEqual(Array.from(slice[key]),[]);
  assert.equal(slice.at.getTime(),slice.readAt);
});
test('U31-P3 unknown source is explicit',async()=>{
  const {api}=service();
  await assert.rejects(api.readConversation({backend:'other'},whole()),{message:'unknown context source'});
});
test('U31-P3 every conversation read is fresh across instances and tabs',async()=>{
  const id=identity('opencode-session'), calls=[];
  const transport=async()=>{calls.push(calls.length+1);const text='turn '+calls.length;
    return envelope(id,whole(),{text,bytes:bytes(text)});};
  const a=service({opencode:transport}).api,b=service({opencode:transport}).api;
  assert.equal((await a.readConversation(id,whole())).text,'turn 1');
  assert.equal((await a.readConversation(id,whole())).text,'turn 2');
  assert.equal((await b.readConversation(id,whole())).text,'turn 3');
  assert.equal(calls.length,3);
});
for (const first of ['failure','unavailable']) test(`U31-P3 failed and unavailable reads are not remembered / ${first}`,async()=>{
  const id=identity('claude'), error=Object.assign(new Error('offline'),{status:502,code:'read-failure',data:{error:'offline'}});
  const probe=recording((_url,_o,n)=>{
    if (n>1) return envelope(id);
    if (first === 'failure') throw error;
    return envelope(id,whole(),{status:'unavailable'});
  });
  const {api}=service({claude:probe.transport});
  await assert.rejects(api.readConversation(id,whole()),e=>first === 'failure' ? e === error : e.message === errorMessage);
  assert.equal((await api.readConversation(id,whole())).text,envelope(id).text);
  assert.equal(probe.calls.length,2);
});
test('U31-P3 transport error identity is preserved',async()=>{
  for (const kind of ['claude','opencode','opencode-session']) {
    const e=Object.assign(new Error('same error'),{status:409,code:'stale',data:{status:'stale'}});
    const deny=async()=>{throw e;}, {api}=service({claude:deny,opencode:deny});
    await assert.rejects(api.readConversation(identity(kind),whole()),actual=>actual === e);
  }
});
test('U31-P3 inputs are captured before await',async()=>{
  const target=Object.freeze(host()), id=identity('claude',target), choice=whole(), data=envelope(id);
  let release; const p=recording(()=>new Promise(resolve=>{release=()=>resolve(data);}));
  const {api}=service({claude:p.transport}), pending=api.readConversation(id,choice);
  const original=plain(id);
  id.target=host({targetRef:'other'}); id.targetRevision=99; id.backend='opencode'; choice.mode='budgeted';choice.budgetBytes=5;
  release(); const slice=await pending;
  assert.equal(query(p.calls[0]).get('targetRef'),target.targetRef);
  assert.equal(query(p.calls[0]).get('historyMode'),'whole');
  assert.deepEqual(plain(slice.identity),original);
  assert.equal(slice.mode,'whole'); assert.equal(slice.budget,null);
});
test('U31-P3 whole-text hash is not a witness gate',async()=>{
  const id=identity('opencode'), p=recording((_u,_o,n)=>envelope(id,whole(),{contextHash:'hash '+n}));
  const {api}=service({opencode:p.transport});
  const a=await api.readConversation(id,whole()), b=await api.readConversation(id,whole());
  assert.notEqual(a.contextHash,b.contextHash);
  assert.deepEqual(plain(a.sourceWitness),plain(b.sourceWitness));
  assert.equal(JSON.stringify(a.sourceWitness).includes('contextHash'),false);
  assert.equal(p.calls.length,2);
});
test('U31-P3 default transport success options',async()=>{
  const id=identity('opencode-session'), signal=new AbortController().signal, calls=[];
  const {api}=service({},async(url,options)=>{calls.push({url,options});return {ok:true,status:200,json:async()=>envelope(id)};});
  await api.readConversation(id,whole(),{signal});
  assert.equal(calls.length,1);
  assert.equal(calls[0].options.cache,'no-store');
  assert.equal(calls[0].options.credentials,'same-origin');
  assert.equal(calls[0].options.signal,signal);
});
for (const [name,data,message] of [
  ['error',{status:'read-failure',error:'read failed'},'read failed'],
  ['message',{status:'read-failure',message:'try again'},'try again'],
  ['fallback',{status:'read-failure'},'HTTP 502'],
]) test(`U31-P3 default transport HTTP error / ${name}`,async()=>{
  const {api}=service({},async()=>({ok:false,status:502,json:async()=>data}));
  await assert.rejects(api.readConversation(identity('opencode-session'),whole()),e=>{
    assert.equal(e.message,message);assert.equal(e.status,502);assert.equal(e.code,'read-failure');
    assert.equal(e.data,data);return true;
  });
});
test('U31-P3 default transport JSON parse failure',async()=>{
  const {api}=service({},async()=>({ok:true,status:200,json:async()=>{throw new Error('not JSON');}}));
  await assert.rejects(api.readConversation(identity('opencode-session'),whole()),{message:'HTTP 200'});
});
for (const file of ['index.html','m.html','sessions.html']) test(`U31-P3 page loader follows resolver / ${file}`,()=>{
  const scripts=[...read(file).matchAll(/<script\b[^>]*\bsrc=["']([^"']+)["'][^>]*>/gi)].map(m=>m[1]);
  const at=scripts.findIndex(s=>s.replace(/^\//,'') === 'refine-settings.js');
  assert.ok(at>=0,'The real page loads the resolver');
  assert.equal(scripts[at+1],file === 'index.html' ? 'context-service.js' : '/context-service.js');
});

function pinFixture(kind='claude-host') {
  const selected=kind === 'claude-native' ? native() : host();
  const witness=kind === 'claude-native'
    ? {kind,targetRef:selected.targetRef,storeRef:selected.storeRef,sessionRef:selected.sessionRef,
      scopeRef:selected.scopeRef,leafRef:selected.leafRef,fileEpoch:selected.fileEpoch,leafUuid:selected.leafUuid}
    : {kind,targetRef:selected.targetRef,executionId:selected.executionId,generation:selected.generation,
      leafRef:selected.leafRef,fileEpoch:selected.fileEpoch,contextIdentity:ref('C')};
  return {selected,witness,info:{...selected,...witness}};
}
test('U31-P5 host matching pin accepts append',async()=>{
  const f=pinFixture(), signal=new AbortController().signal;
  const p=recording({targetInfo:{...f.info,leafUuid:'33333333-3333-4333-8333-333333333333',turns:100}});
  const {api}=service({claude:p.transport});
  assert.equal(await api.validateSnapshot({sourceWitness:f.witness},f.selected,{signal}),true);
  assert.equal(p.calls.length,1);assert.equal(p.calls[0].options.signal,signal);assert.equal(p.calls[0].options.pin,true);
  assert.deepEqual([...query(p.calls[0])],[['targetRef',f.selected.targetRef],['leafRef',f.witness.leafRef],['fileEpoch',f.witness.fileEpoch]]);
});
for (const code of ['changed-context','stale-generation','stale-epoch','stale','read-failure']) {
  test(`U31-P5 host stale transport codes preserve the error / ${code}`,async()=>{
    const f=pinFixture(), e=Object.assign(new Error('pin read'),{status:code === 'read-failure'?502:409,code,data:{status:code}});
    const {api}=service({claude:async()=>{throw e;}});
    await assert.rejects(api.validateSnapshot({sourceWitness:f.witness},f.selected),actual=>{
      assert.equal(actual,e); assert.equal(actual.stale,code === 'read-failure' ? undefined : true);return true;
    });
  });
}
for (const key of ['source','executionId','generation','uuid','role','scope','leafRef','fileEpoch','contextIdentity']) {
  test(`U31-P5 host identity and pin comparisons / ${key}`,async()=>{
    const f=pinFixture(), {api}=service({claude:async()=>({targetInfo:{...f.info,[key]:'changed'}})});
    await assert.rejects(api.validateSnapshot({sourceWitness:f.witness},f.selected),
      {message:'Claude frozen context changed; text kept',stale:true});
  });
}
for (const status of ['validating','indexing','source-limit']) {
  test(`host pin read of an index still verifying is an honest unknown, not a change / ${status}`,async()=>{
    // What the server answers mid-verification: no pin (leafRef minted for no leaf, no contextIdentity).
    const f=pinFixture(), {api}=service({claude:async()=>({targetInfo:{...f.info,status,leafRef:ref('Z'),contextIdentity:null}})});
    await assert.rejects(api.validateSnapshot({sourceWitness:f.witness},f.selected),e=>{
      assert.equal(e.message,'Claude transcript still being verified; text kept');assert.notEqual(e.stale,true);return true;
    });
  });
  test(`host identity change still wins over an unsettled index / ${status}`,async()=>{
    const f=pinFixture(), {api}=service({claude:async()=>({targetInfo:{...f.info,status,generation:'changed'}})});
    await assert.rejects(api.validateSnapshot({sourceWitness:f.witness},f.selected),
      {message:'Claude frozen context changed; text kept',stale:true});
  });
}
test('host settled pin with a different contextIdentity is still a change',async()=>{
  const f=pinFixture(), {api}=service({claude:async()=>({targetInfo:{...f.info,status:'complete',contextIdentity:ref('D')}})});
  await assert.rejects(api.validateSnapshot({sourceWitness:f.witness},f.selected),
    {message:'Claude frozen context changed; text kept',stale:true});
});
test('U31-P5 host default scope is main',async()=>{
  const f=pinFixture(); delete f.selected.scope;
  const {api}=service({claude:async()=>({targetInfo:f.info})});
  assert.equal(await api.validateSnapshot({sourceWitness:f.witness},f.selected),true);
});
for (const key of ['leafRef','fileEpoch','contextIdentity']) test(`U31-P5 missing host pin makes no read / ${key}`,async()=>{
  const f=pinFixture();delete f.witness[key];const p=recording({targetInfo:f.info}),{api}=service({claude:p.transport});
  await assert.rejects(api.validateSnapshot({sourceWitness:f.witness},f.selected),
    {message:'Claude frozen context pin missing; text kept'});
  assert.equal(p.calls.length,0);
});
test('U31-P5 missing host witness is not stale',async()=>{
  const f=pinFixture(),p=recording({}),{api}=service({claude:p.transport});
  await assert.rejects(api.validateSnapshot({sourceWitness:f.witness},f.selected),e=>{
    assert.equal(e.message,'Claude frozen context witness missing; text kept');assert.notEqual(e.stale,true);return true;
  });
  assert.equal(p.calls.length,1);
});
test('U31-P5 native matching twelve-field witness',async()=>{
  const f=pinFixture('claude-native'), p=recording({targetInfo:f.info}), {api}=service({claude:p.transport});
  assert.equal(await api.validateSnapshot({sourceWitness:f.witness},f.selected),true);
  assert.deepEqual([...query(p.calls[0])],[['targetRef',f.selected.targetRef]]);
  assert.equal(p.calls[0].options.pin,true);
});
for (const key of ['targetRef','storeRef','sessionRef','scopeRef','leafRef','fileEpoch','uuid','leafUuid','scope','source','executionId','generation']) {
  test(`U31-P5 native exact twelve-field witness / ${key}`,async()=>{
    const f=pinFixture('claude-native'),{api}=service({claude:async()=>({targetInfo:{...f.info,[key]:'changed'}})});
    await assert.rejects(api.validateSnapshot({sourceWitness:f.witness},f.selected),
      {message:'Claude source/path/epoch changed; original retained'});
  });
}
test('U31-P5 OpenCode Manager validation is pure and hash independent',async()=>{
  let calls=0;const deny=async()=>{calls++;throw new Error('Pure validation must not read');};
  const {api}=service({claude:deny,opencode:deny,note:deny}), t=manager();
  const slice={text:'old',contextHash:'old hash',sourceWitness:{kind:'opencode-manager',target:t}};
  assert.equal(await api.validateSnapshot(slice,{...t,contextHash:'new hash'}),true);
  await assert.rejects(api.validateSnapshot(slice,{...t,sessionId:'ses_someother01'}),
    {message:'OpenCode Manager witness changed; original retained',stale:true});
  assert.equal(calls,0);
});
for (const kind of ['opencode-session','item','session','none']) test(`U31-P5 session and item identity-only validation / ${kind}`,async()=>{
  let calls=0; const deny=async()=>{calls++;throw new Error('Identity validation must not read');};
  const {api}=service({claude:deny,opencode:deny,note:deny});
  const key=kind === 'item' ? 'itemKey' : kind === 'session' ? 'sessionKey' : 'sessionId';
  const slice={unavailable:'gone',completeness:'preview',sourceWitness:{kind,[key]:'same',conversation:null,completeness:'partial'}};
  assert.equal(await api.validateSnapshot(slice,{[key]:'same',completeness:'full'}),true);
  if (kind === 'opencode-session') assert.equal(await api.validateSnapshot(slice,{id:'same'}),true);
  if (kind !== 'none') await assert.rejects(api.validateSnapshot(slice,{[key]:'other'}),
    {message:kind === 'opencode-session' ? 'OpenCode context target changed; original retained' : 'note context target changed; text kept'});
  assert.equal(calls,0);
});

const itemKey='item:opencode:ses_u31plain001@msg_7';
const sessionKey='session:opencode:ses_u31plain001';
function noteReply(extra={}) {
  const history='[USER]\nBefore 😀',after='[ASSISTANT]\nAfter 🌈';
  return {schemaVersion:1,key:itemKey,kind:'message',item:'The subject',history,after,
    historyTurns:1,historyBytes:bytes(history),afterTurns:1,afterBytes:bytes(after),users:1,
    historyBoundaries:[{id:'u1',end:history.length}],conversation:{backend:'opencode',seq:7},
    completeness:'full',availability:'full',unavailable:null,readAt:stamp,routeFact:'kept',...extra};
}
for (const [name,choice,options] of [
  ['budgeted',budgeted(),{}],['whole',whole(),{}],
  ['ref and subject',budgeted(),{ref:'r1.fresh',whole:true}],
  ['surroundings',budgeted(),{ref:'r2.new',whole:true,surroundings:true}],
]) test(`U31-P7 around-turn query order / ${name}`,async()=>{
  const p=recording(noteReply()),{api}=service({note:p.transport}),signal=new AbortController().signal;
  const slice=await api.readAroundTurn(itemKey,choice,{...options,signal});
  const expected=[['key',itemKey],...(options.ref?[['ref',options.ref]]:[]),
    ...(options.whole?[['subject','whole']]:[]),...(options.surroundings?[['surroundings','whole']]:[]),
    ['historyMode',options.surroundings?'whole':choice.mode],['budgetBytes',String(choice.budgetBytes)]];
  assert.deepEqual([...query(p.calls[0])],expected);
  assert.equal(p.calls[0].options.signal,signal);
  assert.equal(slice.mode,options.surroundings?'whole':choice.mode);
});
test('U31-P7 item slice preserves route facts',async()=>{
  const data=noteReply(),{api}=service({note:async()=>data});
  const s=await api.readAroundTurn(itemKey,budgeted(),{ref:'r1',whole:true});
  assert.equal(s.contextSlice,1);assert.equal(s.subjectItemKey,itemKey);
  assert.deepEqual(plain(s.identity),{kind:'item',itemKey,ref:'r1',whole:true,surroundings:false});
  assert.deepEqual(plain(s.sourceWitness),{kind:'item',itemKey,conversation:data.conversation,completeness:'full'});
  assert.equal(s.mode,'budgeted');assert.equal(s.budget,5120);
  assert.deepEqual(plain(s.boundaries),{before:{turns:1,bytes:data.historyBytes},after:{turns:1,bytes:data.afterBytes}});
  assert.deepEqual(Array.from(s.proseBlocks),['u1']);assert.deepEqual(Array.from(s.utf16Ends),[data.history.length]);
  assert.deepEqual(Array.from(s.exclusions),[]);assert.equal(s.routeFact,'kept');assert.equal(s.item,data.item);
  assert.equal(s.readAt,stamp);assert.equal(s.at.getTime(),stamp);
});
test('U31-P7 unavailable is an honest uncached slice',async()=>{
  const p=recording((_u,_o,n)=>n === 1 ? noteReply({unavailable:'source unavailable',history:'',historyBoundaries:[],
    historyTurns:0,historyBytes:0,after:'',afterTurns:0,afterBytes:0}) : noteReply());
  const {api}=service({note:p.transport}),a=await api.readAroundTurn(itemKey,whole()),b=await api.readAroundTurn(itemKey,whole());
  assert.equal(a.unavailable,'source unavailable');assert.equal(a.contextSlice,1);
  assert.deepEqual(plain(a.exclusions),[{uuid:null,reason:'source unavailable'}]);
  assert.equal(b.history,noteReply().history);assert.equal(p.calls.length,2);
});
for (const [name,status,data] of [['old server',404,{}],['named 404',404,{error:'missing item'}],['outage',502,{error:'offline'}]]) {
  test(`U31-P7 note read errors retain their specified meanings / ${name}`,async()=>{
    const e=Object.assign(new Error(data.error||'HTTP 404'),{status,data});
    const {api}=service({note:async()=>{throw e;}});
    await assert.rejects(api.readAroundTurn(itemKey,whole()),actual=>{
      if (name === 'old server') assert.equal(actual.message,'this pane server is older');
      else assert.equal(actual,e);
      return true;
    });
  });
}
for (const error of [undefined,'route schema failure']) test(`U31-P7 note schema mismatch / ${error?'named':'fallback'}`,async()=>{
  const {api}=service({note:async()=>({schemaVersion:2,...(error?{error}:{})})});
  await assert.rejects(api.readAroundTurn(itemKey,whole()),{message:error||'HTTP 200'});
  await assert.rejects(api.readSessionNoteHistory(sessionKey,whole()),{message:error||'HTTP 200'});
});
for (const choice of [whole(),budgeted()]) test(`U31-P7 session-note query and slice / ${choice.mode}`,async()=>{
  const data=noteReply({kind:'session',key:sessionKey,item:'',after:'',afterTurns:0,afterBytes:0}),
    p=recording(data),{api}=service({note:p.transport});
  const s=await api.readSessionNoteHistory(sessionKey,choice);
  assert.deepEqual([...query(p.calls[0])],[['key',sessionKey],['historyMode',choice.mode],['budgetBytes',String(choice.budgetBytes)]]);
  assert.deepEqual(plain(s.identity),{kind:'session',sessionKey});
  assert.equal(s.subjectItemKey,null);
  assert.deepEqual(plain(s.sourceWitness),{kind:'session',sessionKey,conversation:data.conversation});
  assert.equal(s.history,data.history);assert.equal(s.at.getTime(),stamp);
});
test('U31-P7 repeated item and session jobs read again',async()=>{
  let n=0;const transport=async()=>noteReply({history:'fresh '+(++n)});
  const a=service({note:transport}).api,b=service({note:transport}).api;
  assert.equal((await a.readAroundTurn(itemKey,whole())).history,'fresh 1');
  assert.equal((await a.readAroundTurn(itemKey,whole())).history,'fresh 2');
  assert.equal((await a.readSessionNoteHistory(sessionKey,whole())).history,'fresh 3');
  assert.equal((await b.readSessionNoteHistory(sessionKey,whole())).history,'fresh 4');
});
test('U31-P7 note read captures choice and current ref',async()=>{
  let release; const p=recording((_u,_o,n)=>n === 1 ? new Promise(resolve=>{release=()=>resolve(noteReply());}) : noteReply());
  const {api}=service({note:p.transport}),choice=budgeted(),opts={ref:'r1',whole:true};
  const pending=api.readAroundTurn(itemKey,choice,opts);
  choice.mode='whole';choice.budgetBytes=81920;opts.ref='r2';release();
  const first=await pending;await api.readAroundTurn(itemKey,choice,opts);
  assert.equal(query(p.calls[0]).get('ref'),'r1');assert.equal(query(p.calls[0]).get('budgetBytes'),'5120');
  assert.equal(first.identity.ref,'r1');
  assert.equal(query(p.calls[1]).get('ref'),'r2');assert.equal(query(p.calls[1]).get('budgetBytes'),'81920');
});
