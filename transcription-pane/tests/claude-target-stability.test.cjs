const test=require('node:test'),assert=require('node:assert/strict');
const {pane}=require('./pane-fixture.cjs');
const U41 = require('./u41-target-fixture.cjs');
const roomPath = t => '/api/v2/sessions/' + encodeURIComponent(t.id);
// These legacy envelopes exercise the still-used history/Refine parser, not selection authority.
const ref=c=>c.repeat(32),uuid='11111111-1111-4111-8111-111111111111';
const target=()=>({schemaVersion:1,backend:'claude',targetRef:ref('T'),storeRef:ref('S'),sessionRef:ref('J'),scopeRef:ref('M'),
  leafRef:ref('L'),fileEpoch:ref('E'),uuid,leafUuid:null,source:'host',scope:'main',title:'Manager',executionId:'cc-'+uuid,
  generation:1,role:'Manager',capabilities:{nativeInput:true,controls:true}});
const envelope=t=>({...t,status:'complete',events:[],branches:[],diagnostics:[],targetInfo:t});
const response=(data,status=200)=>({ok:status<400,status,text:async()=>JSON.stringify(data)});
test('Room selection/reload revalidates the saved session identity without reading changing history',async()=>{
  const f=pane(),record=U41.manager('A'),old=f.api.validatedClaudeTarget(U41.authority(record),record.id);
  f.storage.set(f.api.K.backend,'claude');f.storage.set(f.api.K.claudeTarget,JSON.stringify(old));
  const requests=[];
  f.ctx.fetch=async url=>{requests.push(url);
    if(url===roomPath(record))return response(U41.authority({...record,title:'Renamed Manager',display_name:'Renamed Manager'}));
    throw new Error('unexpected selection request: '+url);};
  await f.api.initializeTargetState();
  assert.deepEqual(requests,[roomPath(record)]);
  assert.equal(f.api.state.claudeTarget.targetRef,record.id);
  assert.equal(f.api.state.claudeTarget.source,'room');
  assert.equal(f.api.state.claudeTarget.title,'Renamed Manager');
  assert.equal(f.api.state.claudeTargetError,null);assert.equal(f.el('send-btn').disabled,false);
  assert.equal(f.api.hostSessionMatches(old,f.api.state.claudeTarget),true);
});
test('legacy history metadata parser names the invalid field rather than a generic native identity error',()=>{
  const f=pane(),t=target();
  for(const [field,change]of [['target reference',{targetRef:ref('X')}],['host generation',{generation:0}],['host role',{role:'manager'}],['host execution ID',{executionId:'cc-other'}]]){
    const data=envelope({...t,...change});assert.throws(()=>f.api.validatedClaudeTarget(data,t.targetRef),new RegExp(field));
  }
  assert.throws(()=>f.api.validatedClaudeTarget({...envelope(t),status:'ambiguous'},t.targetRef),/history status ambiguous/);
  const broken=envelope(t);broken.targetInfo={...t,fileEpoch:'wrong'};
  assert.throws(()=>f.api.validatedClaudeTarget(broken,t.targetRef),/fileEpoch response mismatch/);
});
test('legacy history parser accepts indexing host metadata while native history stays strict',()=>{
  const f=pane(),t=target();
  for(const status of ['indexing']){
    assert.equal(f.api.validatedClaudeTarget({...envelope(t),status},t.targetRef).executionId,t.executionId);
    assert.throws(()=>f.api.validatedClaudeTarget({...envelope({...t,source:'windows-history',leafUuid:uuid}),status},t.targetRef),/history status/);
  }
});
test('host Refine reads fresh leaf context then pins that path while transcript growth leaves Send alone',async()=>{
  const f=pane(),t=target(),context={...t,leafRef:ref('F'),leafUuid:'22222222-2222-4222-8222-222222222222',contextIdentity:ref('C'),
    targetRevision:0,text:'[ASSISTANT]\nfinal prose',bytes:23,turns:1,users:0,readAt:10,status:'stored'};
  context.bytes=Buffer.byteLength(context.text);f.api.state.backend='claude';f.api.state.claudeTarget=t;const frozen=f.api.freezeRefineTarget();
  let changed=false;const requests=[];
  f.ctx.fetch=async url=>{requests.push(url);
    if(url.startsWith('/api/claude/context?'))return response(context);
    const q=new URLSearchParams(url.split('?')[1]);
    assert.equal(q.get('leafRef'),context.leafRef);assert.equal(q.get('fileEpoch'),context.fileEpoch);
    return response(envelope({...t,...(changed?{leafRef:ref('X')}:{leafRef:context.leafRef}),leafUuid:context.leafUuid,contextIdentity:context.contextIdentity}));
  };
  const ctx=await f.api.buildContext(frozen);await f.api.revalidateRefineTarget(frozen,undefined,ctx);
  assert.equal(f.api.state.claudeTarget,t);assert.equal(f.api.isClaudeManager(),true);
  changed=true;await assert.rejects(f.api.revalidateRefineTarget(frozen,undefined,ctx),/source\/path\/epoch changed/);
  assert.ok(requests.every(u=>!u.includes('/send')));
});
test('a live turn moving on never blocks host Refine: the pinned read decides, the boundary row may take its record UUID',async()=>{
  const f=pane(),t=target(),context={...t,leafRef:ref('F'),leafUuid:null,contextIdentity:ref('C'),
    targetRevision:0,text:'[USER]\nquestion',bytes:0,turns:1,users:1,readAt:10,status:'stored'};
  context.bytes=Buffer.byteLength(context.text);f.api.state.backend='claude';f.api.state.claudeTarget=t;const frozen=f.api.freezeRefineTarget();
  let pinned={};
  f.ctx.fetch=async url=>url.startsWith('/api/claude/context?')?response(context):
    response(envelope({...t,leafRef:context.leafRef,leafUuid:context.leafUuid,contextIdentity:context.contextIdentity,...pinned}));
  const ctx=await f.api.buildContext(frozen);
  // The reply in flight at the read finished meanwhile: the frozen path's last row now has a record UUID.
  pinned={leafUuid:'33333333-3333-4333-8333-333333333333'};
  await f.api.revalidateRefineTarget(frozen,undefined,ctx);
  // A different frozen read (or epoch) is still a refusal.
  for(const change of [{contextIdentity:ref('D')},{leafRef:ref('X')}]){
    pinned=change;await assert.rejects(f.api.revalidateRefineTarget(frozen,undefined,ctx),/source\/path\/epoch changed/);
  }
});
test('startup never silently accepts changed Room generation, role or capabilities under a saved session ID',async()=>{
  // [ap:40QKKD] §§5.1, 6.2: purge removes capabilities; a stopped Manager remains resumable.
  for(const patch of [{generation:2},{role:'worker',is_manager:false},
    {state:'closed',live_state:'stopped',ended_by_act:true,purge_state:'purged',process:'gone'}]){
    const f=pane(),record=U41.manager('A'),saved=f.api.validatedClaudeTarget(U41.authority(record),record.id);
    f.storage.set(f.api.K.backend,'claude');f.storage.set(f.api.K.claudeTarget,JSON.stringify(saved));
    f.box.value='Words retained during saved target validation';const requests=[];
    f.ctx.fetch=async url=>{requests.push(url);
      if(url===roomPath(record)){
        const authority=U41.authority({...record,...patch});
        // [ap:40QKKD] §2.2: this local reply carries facts the shared U41 fixture predates.
        Object.assign(authority.session,{live_state:patch.live_state??'running',
          ended_by_act:patch.ended_by_act??false,purge_state:patch.purge_state??null});
        return response(authority);
      }
      throw new Error('unexpected saved target request: '+url);};
    await f.api.initializeTargetState();assert.equal(f.api.state.claudeTarget,null);
    assert.match(f.el('status').textContent,/generation\/role\/capabilities changed/);assert.equal(f.api.state.claudeTargetError,'host session generation/role/capabilities changed; reselect current Manager');
    assert.deepEqual(requests,[roomPath(record)]);
    assert.equal(f.box.value,'Words retained during saved target validation');
    assert.equal(f.storage.get(f.api.K.claudeTarget),JSON.stringify(saved));
  }
});
// U1.1 · Selection authority comes from the recorded Room session (GET /api/v2/sessions/<sid>),
// never from a page of history; Refine's frozen pin is still minted and checked by its own history reads.
const legacyAuthority=t=>({schemaVersion:1,backend:'claude',targetRef:t.targetRef,sessionRef:t.sessionRef,scopeRef:t.scopeRef,
  status:'authority',source:'host',role:t.role,executionId:t.executionId,generation:t.generation,
  targetInfo:{...t,leafRef:null,fileEpoch:null,leafUuid:null,contextIdentity:null,status:'authority'}});
test('U1.1: selecting a Manager reads its encoded Room session only, never a history page, and Send is ready at once',async()=>{
  const f=pane(),t=U41.manager('A'),requests=[];f.api.state.backend='claude';
  const room=U41.authority(t);
  assert.equal(Object.hasOwn(room.session,'capabilities'),false);
  f.ctx.fetch=async (url,options)=>{requests.push(url);
    assert.equal(options.cache,'no-store');assert.equal(options.credentials,'same-origin');
    if(url===roomPath(t))return response(room);
    throw new Error('a selection must not read history: '+url);};
  const accepted=await f.api.acceptClaudeTarget(t.id,f.api.state.targetRevision,()=>true);
  assert.deepEqual(requests,[roomPath(t)]);
  assert.equal(accepted.targetRef,t.id);assert.equal(accepted.source,'room');
  assert.equal(accepted.executionId,t.executionId);assert.equal(accepted.generation,1);assert.equal(f.api.isClaudeManager(),true);
  assert.equal(accepted.role,'Manager');assert.equal(accepted.state,'open');assert.equal(accepted.process,'alive');
  assert.deepEqual(U41.copy(accepted.capabilities),{nativeInput:true,controls:true,reconnect:false});
  for(const k of ['leafRef','fileEpoch','leafUuid','contextIdentity'])assert.equal(Object.hasOwn(accepted,k),false,k);
  assert.equal(f.el('send-btn').disabled,false);assert.equal(f.el('refine-btn').disabled,false);
});
test('legacy authority envelope parser keeps host-only authority distinct from native history',()=>{
  const f=pane(),t=target();
  assert.equal(f.api.validatedClaudeTarget(legacyAuthority(t),t.targetRef).leafRef,null);
  for(const k of ['leafRef','fileEpoch','leafUuid','contextIdentity']){const data=legacyAuthority(t);data.targetInfo[k]=ref('Z');
    assert.throws(()=>f.api.validatedClaudeTarget(data,t.targetRef),/Claude target validation failed/,k);}
  const native=legacyAuthority({...t,source:'native'});assert.throws(()=>f.api.validatedClaudeTarget(native,t.targetRef),/history status authority/);
});
test('U1.1: Room authority failure retains words without a retired target call, history fallback or Send',async()=>{
  const f=pane(),t=U41.manager('A'),requests=[];f.api.state.backend='claude';
  f.box.value='  Unsent words survive unavailable authority 雪.  ';f.api.saveDraft();
  const stored=[...f.storage];
  f.ctx.fetch=async url=>{requests.push(url);
    if(url===roomPath(t))return response({ok:false,error:'Room authority unavailable'},503);
    throw new Error('unexpected authority fallback: '+url);};
  await assert.rejects(f.api.acceptClaudeTarget(t.id,f.api.state.targetRevision,()=>true),/Room authority unavailable/);
  assert.deepEqual(requests,[roomPath(t)]);
  assert.ok(requests.every(url=>!url.startsWith('/api/claude/target')&&!url.includes('/events')&&!url.includes('/context')&&!url.includes('/send')));
  assert.equal(f.api.state.claudeTarget,null);assert.equal(f.api.isClaudeManager(),false);
  assert.equal(f.box.value,'  Unsent words survive unavailable authority 雪.  ');
  assert.deepEqual([...f.storage],stored);
});
test('U1.1: Room session identity and recorded engine must match the requested Manager',()=>{
  const f=pane(),t=U41.manager('A');
  for(const [patch,reason] of [[{id:U41.manager('B',411).id},/session identity mismatch/],
    [{runtime:'opencode'},/recorded engine is not Claude or Antigravity/]]){
    assert.throws(()=>f.api.validatedClaudeTarget(U41.authority({...t,...patch}),t.id),reason);
  }
});
test('U1.1: Refine from an authority-only target still freezes and re-checks its context through the pinned history read',async()=>{
  const f=pane(),t={...target(),leafRef:null,fileEpoch:null,leafUuid:null,contextIdentity:null};
  const context={...t,leafRef:ref('F'),fileEpoch:ref('E'),leafUuid:null,contextIdentity:ref('C'),
    targetRevision:0,text:'[USER]\nquestion',bytes:0,turns:1,users:1,readAt:10,status:'stored'};
  context.bytes=Buffer.byteLength(context.text);f.api.state.backend='claude';f.api.state.claudeTarget=t;const frozen=f.api.freezeRefineTarget();
  const pins=[];let moved=false;
  f.ctx.fetch=async url=>{if(url.startsWith('/api/claude/context?'))return response(context);
    assert.ok(url.startsWith('/api/claude/events?'),url);const q=new URLSearchParams(url.split('?')[1]);pins.push([q.get('leafRef'),q.get('fileEpoch')]);
    return response(envelope({...t,leafRef:context.leafRef,fileEpoch:context.fileEpoch,contextIdentity:moved?ref('D'):context.contextIdentity}));};
  const ctx=await f.api.buildContext(frozen);await f.api.revalidateRefineTarget(frozen,undefined,ctx);
  assert.deepEqual(pins,[[context.leafRef,context.fileEpoch]]);
  moved=true;await assert.rejects(f.api.revalidateRefineTarget(frozen,undefined,ctx),/source\/path\/epoch changed/);
});
// Dan, 2026-11-28: after a pane-server restart a Refine meeting the dead handle stops in plain words,
// keeps the text and starts no automatic recovery, retry or Send.
test('a Refine meeting its Manager\'s expired handle stops with plain words and keeps the text, with no automatic recovery',async()=>{
  const f=pane(),old=target();
  f.api.state.backend='claude';f.api.state.claudeTarget=old;f.box.value='dictated words to refine';
  const calls=[];
  f.ctx.fetch=async url=>{calls.push(url);
    if(url.includes('targetRef='+old.targetRef))return response({schemaVersion:1,backend:'claude',status:'stale',error:'host handle expired; reselect'},409);
    throw new Error('unexpected '+url);};
  assert.equal(await f.api.refine(),'failed');
  assert.match(f.el('status').textContent,/Refine stopped: the Manager’s handle expired after a server restart · reconnect or reselect the Manager, then refine again · text retained/);
  assert.equal(f.box.value,'dictated words to refine');
  assert.equal(f.api.state.claudeTarget,old);
  assert.ok(calls.every(u=>!u.includes('/send')&&!u.includes('/control')));
  assert.ok(calls.every(u=>!u.startsWith('/api/claude/sessions')));
});
test('a Claude read\'s refusal never passes for the provider rejecting the Refine key',async()=>{
  const f=pane(),t=target();f.api.state.backend='claude';f.api.state.claudeTarget=t;f.box.value='words';
  f.ctx.fetch=async url=>{if(url.startsWith('/api/claude/context?'))return response({schemaVersion:1,backend:'claude',status:'origin',error:'same-origin request only'},403);
    throw new Error('unexpected '+url);};
  assert.equal(await f.api.refine(),'failed');
  assert.equal(f.storage.get('refine_anthropic_api_key'),'offline-fixture-not-a-key');
  assert.match(f.el('status').textContent,/refine failed: same-origin request only/);
  assert.equal(f.api.state.claudeTargetError,null,'not a lost target: no recovery');
});
// U41: actual editor/selection boundaries; fixture actors only schedule IO.
const u41TargetRead = (request, t) => request.method === 'GET' && request.url === roomPath(t);
const u41Ack = f => f.messages.map(message => message.data).filter(message => message.type === 'ack');
const u41Outcome = promise => promise.then(value => ({value}), error => ({error}));
test('U41 P1 · late_a_validation_cannot_reinstate_a', async t => {
  for (const answer of ['success', 'rejection']) await t.test(answer, async child => {
    const A = U41.manager('A', 410), B = U41.manager('B', 411);
    const f = U41.editor(child, {records:[A, B]});
    const holdA = f.hold(request => u41TargetRead(request, A));
    const old = u41Outcome(f.api.acceptClaudeTarget(A.targetRef, 0, () => true));
    await holdA.entered;
    assert.equal(f.intent(B, 2), true);
    const revision = f.api.state.targetRevision, choice = f.api.state.pendingTarget;
    const holdB = f.hold(request => u41TargetRead(request, B));
    const newer = u41Outcome(f.api.acceptClaudeTarget(B.targetRef, revision, () => true));
    await holdB.entered;
    const controller = f.api.state.targetValidationAbort, reads = f.requests.length;
    const mismatch = await u41Outcome(f.api.acceptClaudeTarget(A.targetRef, revision, () => true));
    assert.equal(mismatch.error?.superseded, true, 'A mismatched restoration is superseded before another validation is aborted');
    assert.equal(f.requests.length, reads);
    assert.equal(controller.signal.aborted, false);
    if (answer === 'success') holdA.release();
    else holdA.reject(Error('A authority transport failed after the newer press'));
    const displaced = await old;
    assert.equal(displaced.error?.superseded, true);
    assert.equal(displaced.error.message, 'a newer Manager choice won; not applied');
    assert.equal(f.api.state.claudeTarget, null);
    assert.equal(f.api.state.targetRevision, revision);
    assert.equal(f.api.state.pendingTarget, choice);
    assert.equal(f.api.state.claudeTargetError, null);
    assert.equal(f.storage.has(f.api.K.claudeTarget), false);
    holdB.release(); assert.ok((await newer).value);
    assert.equal(f.api.state.claudeTarget.targetRef, B.targetRef);
    assert.equal(f.api.state.pendingTarget, null);
  });
});
test('U41 P1 · the bridge records the choice and retires A without authority', async t => {
  const A = U41.manager('A', 410), B = U41.manager('B', 411);
  const f = U41.editor(t, {records:[A, B]});
  assert.equal(typeof f.ctx.opcTargetIntent, 'function', 'The bridge exists immediately after script evaluation, before main or initialization');
  const bridge = f.ctx.opcTargetIntent;
  for (const bad of [undefined, null, false, 0, 'choice', {},
    {clientId:'', selectionRevision:1, target:U41.intentOf(B)},
    {clientId:'x'.repeat(129), selectionRevision:1, target:U41.intentOf(B)},
    ...[0, -1, 1.5, Number.MAX_SAFE_INTEGER + 1].map(selectionRevision =>
      ({clientId:'frame', selectionRevision, target:U41.intentOf(B)})),
    {clientId:'frame', selectionRevision:1, target:{backend:'claude', targetRef:'short'}},
    {clientId:'frame', selectionRevision:1, target:{backend:'claude', targetRef:'T'.repeat(65)}},
    {clientId:'frame', selectionRevision:1, target:{backend:'opencode', sessionId:'ses_bad!'}},
    {clientId:'frame', selectionRevision:1, target:{backend:'opencode', sessionId:'ses_a'}},
    {clientId:'frame', selectionRevision:1, target:{backend:'opencode', sessionId:'ses_' + 'a'.repeat(65)}},
    {clientId:'frame', selectionRevision:1, target:{backend:'other', targetRef:B.targetRef}}]) {
    const before = [...f.storage], revision = f.api.state.targetRevision;
    assert.doesNotThrow(() => assert.equal(bridge(bad), false));
    assert.equal(f.api.state.pendingTarget, null);
    assert.deepEqual([...f.storage], before); assert.equal(f.api.state.targetRevision, revision);
  }
  for (const target of [{backend:'claude', targetRef:'T'.repeat(24)},
    {backend:'claude', targetRef:'T'.repeat(64)},
    {backend:'opencode', sessionId:'ses_' + 'a'.repeat(8)},
    {backend:'opencode', sessionId:'ses_' + 'a'.repeat(64)}]) {
    const clientId = 'c'.repeat(128), selectionRevision = Number.MAX_SAFE_INTEGER;
    assert.equal(bridge({clientId, selectionRevision, target}), true,
      'The specified upper client and revision bounds and target length boundaries remain usable');
    assert.deepEqual(U41.copy(f.api.state.pendingTarget.target), target);
    assert.equal(bridge({clientId, selectionRevision, target:null}), true);
    assert.equal(f.api.state.pendingTarget, null);
  }
  await f.api.acceptClaudeTarget(A.targetRef, 0, () => true);
  f.box.value = '  Unsent words 雪\nsecond paragraph  '; f.api.saveDraft();
  const stored = [...f.storage], revision = f.api.state.targetRevision, reads = f.requests.length;
  const input = {backend:'claude', targetRef:B.targetRef};
  assert.equal(bridge({clientId:'frame', selectionRevision:3, target:input}), true);
  const choice = f.api.state.pendingTarget;
  assert.deepEqual(U41.copy(choice), {clientId:'frame', selectionRevision:3,
    target:input, failed:null, retry:null});
  assert.notEqual(choice.target, input);
  input.targetRef = A.targetRef;
  assert.equal(choice.target.targetRef, B.targetRef);
  assert.equal(f.api.state.claudeTarget, null); assert.equal(f.api.state.claudeTargetHint, null);
  assert.equal(f.api.state.ocManagerTarget, null); assert.equal(f.api.state.targetRevision, revision);
  assert.deepEqual([...f.storage], stored); assert.equal(f.requests.length, reads);
  assert.deepEqual(u41Ack(f), []); assert.equal(f.box.value, '  Unsent words 雪\nsecond paragraph  ');
  assert.equal(bridge({clientId:'frame', selectionRevision:2, target:U41.intentOf(A)}), false);
  assert.equal(bridge({clientId:'frame', selectionRevision:2, target:null}), false);
  assert.equal(bridge({clientId:'other', selectionRevision:3, target:null}), false);
  assert.equal(f.api.state.pendingTarget, choice);
  assert.equal(bridge({clientId:'frame', selectionRevision:3, target:null}), true);
  assert.equal(choice.failed, 'Target not applied: the selected Manager did not validate');
  assert.equal(f.api.state.pendingTarget, null);
  assert.equal(f.api.state.nativeTargetStatus, choice.failed);
  await f.api.acceptClaudeTarget(A.targetRef, revision, () => true);
  const authority = f.api.state.claudeTarget;
  assert.equal(f.intent(A, 4), true);
  assert.equal(f.api.state.claudeTarget, authority, 'Reselecting the authority Manager records intent without revoking its authority');
  assert.equal(f.intent(null, 4), true);
  const oc = {backend:'opencode', sessionId:'ses_u41reselect001', witness:'a'.repeat(64)};
  f.api.state.ocManagerTarget = oc;
  assert.equal(f.intent(oc, 5), true);
  assert.equal(f.api.state.ocManagerTarget, oc);
});
// T42 ports the P1 piece check's withdrawal and reselect schedules. The real owners run;
// only the existing fixture's transport holds or rejects their reads.
const u41TargetSnapshot = f => ({
  authority:f.api.state.ocManagerTarget ? U41.intentOf(f.api.state.ocManagerTarget) :
    f.api.state.claudeTarget ? U41.intentOf(f.api.state.claudeTarget) : null,
  revision:f.api.state.targetRevision, nativeStatus:f.api.state.nativeTargetStatus,
  targetError:f.api.state.claudeTargetError, status:f.el('status').textContent, words:f.box.value,
});
test('U41 P1 · a withdrawn choice cannot revive a Claude validation begun before it', async t => {
  for (const entry of ['direct acceptance', 'start-up restoration']) {
    await t.test('U41 P1 · Claude ' + entry, async child => {
      const A = U41.manager('A', 410), B = U41.manager('B', 411);
      const f = U41.editor(child, {records:[A, B]});
      f.box.value = '  The words belong to the newer choice 雪.  ';
      if (entry === 'start-up restoration') {
        f.storage.set(f.api.K.backend, 'claude');
        f.storage.set(f.api.K.claudeTarget, JSON.stringify(f.api.validatedClaudeTarget(U41.authority(A),A.id)));
      }
      assert.equal(f.api.state.pendingTarget, null);
      const held = f.hold(request => u41TargetRead(request, A));
      const flight = u41Outcome(entry === 'start-up restoration' ?
        f.api.initializeTargetState() :
        f.api.acceptClaudeTarget(A.targetRef, f.api.state.targetRevision, () => true));
      await held.entered;
      assert.equal(f.intent(B, 2), true);
      const withdrawn = f.api.state.pendingTarget;
      assert.equal(f.intent(null, 2), true);
      assert.equal(withdrawn.failed, 'Target not applied: the selected Manager did not validate');
      const before = u41TargetSnapshot(f);
      assert.equal(before.authority, null);
      assert.equal(before.nativeStatus, withdrawn.failed);
      held.release();
      const result = await flight, after = u41TargetSnapshot(f);
      child.diagnostic(JSON.stringify({entry, backend:'claude', before, after,
        superseded:result.error?.superseded || false}));
      assert.deepEqual(after, before,
        'Withdrawing failed B must not publish A, move targetRevision or replace B’s failure text');
      if (entry === 'direct acceptance') assert.equal(result.error?.superseded, true);
    });
  }
});
test('U41 P1 · withdrawal discards a Claude validation begun under that choice', async t => {
  const A = U41.manager('A', 410), f = U41.editor(t, {records:[A]});
  assert.equal(f.intent(A, 1), true);
  const held = f.hold(request => u41TargetRead(request, A));
  const flight = u41Outcome(f.api.acceptClaudeTarget(A.targetRef, f.api.state.targetRevision, () => true));
  await held.entered;
  assert.equal(f.intent(null, 1), true);
  const before = u41TargetSnapshot(f);
  held.release();
  assert.equal((await flight).error?.superseded, true);
  assert.deepEqual(u41TargetSnapshot(f), before);
});
test('U41 P1 · a newer Claude validation supersedes a rejection under the same pending choice', async t => {
  const A = U41.manager('A', 410), f = U41.editor(t, {records:[A]});
  assert.equal(f.intent(A, 1), true);
  const choice = f.api.state.pendingTarget;
  const olderRead = f.hold(request => u41TargetRead(request, A));
  const older = u41Outcome(f.api.acceptClaudeTarget(A.targetRef, f.api.state.targetRevision, () => true));
  await olderRead.entered;
  const newerRead = f.hold(request => u41TargetRead(request, A));
  const newer = u41Outcome(f.api.acceptClaudeTarget(A.targetRef, f.api.state.targetRevision, () => true));
  await newerRead.entered;
  const controller = f.api.state.targetValidationAbort;
  olderRead.reject(Error('The older authority read failed after its replacement started'));
  const displaced = await older;
  assert.equal(displaced.error?.superseded, true);
  assert.equal(displaced.error.message, 'a newer Manager choice won; not applied');
  assert.equal(f.api.state.pendingTarget, choice);
  assert.equal(f.api.state.targetValidationAbort, controller);
  assert.equal(controller.signal.aborted, false);
  assert.equal(u41TargetSnapshot(f).authority, null);
  newerRead.release();
  assert.ok((await newer).value);
  assert.deepEqual(u41TargetSnapshot(f).authority, U41.intentOf(A));
  assert.equal(f.api.state.pendingTarget, null);
});
test('U41 P1 · ignored bridge calls do not supersede the current Claude validation', async t => {
  const A = U41.manager('A', 410), f = U41.editor(t, {records:[A]});
  assert.equal(f.intent(A, 2), true);
  const held = f.hold(request => u41TargetRead(request, A));
  const flight = u41Outcome(f.api.acceptClaudeTarget(A.targetRef, f.api.state.targetRevision, () => true));
  await held.entered;
  const choice = f.api.state.pendingTarget, epoch = f.api.state.choiceEpoch;
  const controller = f.api.state.targetValidationAbort;
  const before = u41TargetSnapshot(f), requests = f.requests.length, storage = [...f.storage];
  assert.equal(f.intent(A, 1), false);
  assert.equal(f.intent(null, 1), false);
  assert.equal(f.intent(null, 2, 'another-frame'), false);
  assert.equal(f.ctx.opcTargetIntent({clientId:'u41-frame', selectionRevision:3,
    target:{backend:'opencode', sessionId:'not a session'}}), false);
  assert.equal(f.api.state.choiceEpoch, epoch);
  assert.equal(f.api.state.pendingTarget, choice);
  assert.equal(f.api.state.targetValidationAbort, controller);
  assert.equal(controller.signal.aborted, false);
  assert.deepEqual(u41TargetSnapshot(f), before);
  assert.deepEqual([...f.storage], storage);
  assert.equal(f.requests.length, requests);
  held.release();
  assert.ok((await flight).value);
  assert.deepEqual(u41TargetSnapshot(f).authority, U41.intentOf(A));
  assert.equal(f.api.state.pendingTarget, null);
  assert.equal(f.api.state.targetRevision, before.revision + 1);
});
test('U41 P1 · a displaced OpenCode validation cannot abort the chosen Claude validation at entry', async t => {
  const A = {backend:'opencode', sessionId:'ses_piececheckA01',
    witness:'a'.repeat(64), title:'Manager-Session-410'};
  const B = U41.manager('B', 411), f = U41.editor(t, {records:[A, B]});
  assert.equal(f.intent(B, 2), true);
  const held = f.hold(request => u41TargetRead(request, B));
  const chosen = u41Outcome(f.api.acceptClaudeTarget(B.targetRef, f.api.state.targetRevision, () => true));
  await held.entered;
  const choice = f.api.state.pendingTarget, controller = f.api.state.targetValidationAbort;
  const before = u41TargetSnapshot(f), requests = f.requests.length;
  const rejected = await u41Outcome(f.api.acceptOpenCodeManager(A.sessionId, f.api.state.targetRevision - 1, () => true));
  assert.equal(rejected.error?.superseded, true, 'Choice ownership wins before the revision check');
  assert.equal(rejected.error.message, 'a newer Manager choice won; not applied');
  assert.equal(f.api.state.pendingTarget, choice);
  assert.equal(f.api.state.targetValidationAbort, controller);
  assert.equal(controller.signal.aborted, false);
  assert.equal(f.requests.length, requests);
  assert.deepEqual(u41TargetSnapshot(f), before);
  held.release();
  assert.ok((await chosen).value);
  assert.deepEqual(u41TargetSnapshot(f).authority, U41.intentOf(B));
});
test('U41 P2 · a target from an older choice after a newer press is refused as superseded', async t => {
  const A = U41.manager('A', 410), B = U41.manager('B', 411);
  const f = U41.editor(t, {records:[A, B]});
  await f.api.acceptClaudeTarget(A.targetRef, 0, () => true);
  f.box.value = 'Words for the new choice'; f.api.draftChanged();
  assert.equal(f.intent(B, 2), true);
  const choice = f.api.state.pendingTarget, revision = f.api.state.targetRevision;
  const draftRevision = f.api.state.draftRevision, reads = f.requests.length;
  const status = f.el('status').textContent, native = f.api.state.nativeTargetStatus;
  await f.receive(f.targetMessage(A, {automatic:true}));
  assert.deepEqual(u41Ack(f).map(({applied, reason}) => ({applied, reason})),
    [{applied:false, reason:'a newer Manager choice won; not applied'}]);
  assert.equal(f.requests.length, reads); assert.equal(f.api.state.pendingTarget, choice);
  assert.equal(f.api.state.targetRevision, revision); assert.equal(f.api.state.draftRevision, draftRevision);
  assert.equal(f.api.state.claudeTargetError, null); assert.equal(f.api.state.claudeTarget, null);
  assert.equal(f.el('status').textContent, status); assert.equal(f.api.state.nativeTargetStatus, native);
});
