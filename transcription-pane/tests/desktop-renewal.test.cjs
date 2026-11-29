/* U22 acceptance on the actual desktop shell, reader, model and presenter.
 * The VM DOM, the actual shell modules, the fixture and its observation oracles are in
 * u23-desktop-fixture.cjs, which registers no tests; its conditional bootstrap loads the actual
 * conversation-selection.js bytes when that asset exists and the unchanged base shell when it does not.
 */
'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const H = require('./conversation-harness.cjs');
const {copy,task,asset,shared,SOURCES,makeSample,makeDOM,fixture,assertFixture,capture,fresh,pathFor,held,fire,gap,complete,retained,noTail,currentOrder,diagnose,holdNext,pendingRenewal,noCompletion,retainedSpan,retryAtPoll,unchangedView,residentShow,projectionOf,bindingFailure,bindingReads} = require('./u23-desktop-fixture.cjs');


for (const [id,title,change] of [
  ['A03','a positional mismatch remaps surviving rows without reopening', events => {
    [events[41],events[42]] = [events[42],events[41]];
    events[41].text = 'Current words after the source order changed.';
  }],
  ['A04','an inserted row joins the retained run contiguously', events =>
    events.splice(41,0,{...copy(events[41]),rowId:'desktop_insert',uuid:'desktop_insert',aliases:[]})],
  ['A05','complete source evidence removes only the deleted resident', events => events.splice(41,1)],
  ['A06','a final row aliases an established own name and keeps its node', events => {
    const prior = events[41];
    events[41] = {...prior,rowId:'desktop_final',uuid:'desktop_final_native',aliases:[prior.rowId],
      kind:'assistant',partial:false,text:'Final complete words from the source.'};
  }],
]) test('U22-' + id + ' · ' + title,async t => {
  const f = await fixture(t), before = capture(f), removed = id === 'A05' ? [before.rows[41].rowId] : [];
  fresh(f,change); await gap(f); await complete(f); diagnose(t,f,before);
  retained(f,before,removed); noTail(f,before); currentOrder(f);
  assert.deepEqual(structuredClone(f.model.snapshot().follow),before.follow);
  if (removed.length) assert.deepEqual(copy(f.patches.slice(before.patchAt).flatMap(patch => patch.remove)),
    [{rowId:before.rows[41].key,reason:'sourceRemoved'}]);
  if (id === 'A06') assert.equal(f.model.lookupRow('desktop_final').key,before.rows[41].key);
});

test('U22-A19 · renewal succeeds while the sidebar inventory is unavailable',async t => {
  for (const source of SOURCES) await t.test(source,async child => {
    const f = await fixture(child,{source}), before = capture(f);
    f.inventory('unavailable'); fresh(f); await gap(f); await complete(f); diagnose(child,f,before);
    retained(f,before); noTail(f,before); currentOrder(f);
    assert.deepEqual(structuredClone(f.model.snapshot().follow),before.follow);
  });
});

test('U22-A21 · renewal uses one positional start followed by its continuation cursors',async t => {
  for (const source of SOURCES) await t.test(source,async child => {
    const f = await fixture(child,{source}), before = capture(f), oldEpoch = f.model.snapshot().epoch;
    fresh(f);
    await gap(f,() => {
      for (let i = 0; i < 26; i++) f.wire.plan({lane:'read',path:pathFor(f),short:50,
        match:request => request.query.fileEpoch !== oldEpoch});
    });
    await complete(f); diagnose(child,f,before); retained(f,before); noTail(f,before);
    const pages = f.requests.slice(before.requestAt).filter(record => record.path === pathFor(f) && record.status === 200);
    assert.equal(pages.filter(record => record.query.fromSeq !== undefined).length,1);
    assert.equal(pages[0].query.fromSeq,String(before.coverage.lo));
    assert.ok(pages.slice(1).every((record,index) => record.query.cursor === pages[index].reply.nextCursor &&
      record.query.fileEpoch === f.data.epoch),'Continuations belong to this one fresh traversal');
  });
});

test('U22-A27 · a departed Reconnect for A cannot reopen or retarget B',async t => {
  const f = await fixture(t,{rows:220});
  await f.api.list(); await f.pump();
  const was = capture(f), expectedB = f.api.identityOf(f.peer.descriptor);
  assert.ok(Array.from(f.api.state.inventory).some(row => f.api.identityOf(row) === was.viewId),
    'Fixture precondition: A is in the actual sidebar inventory before Reconnect');
  // Route-agnostic: Reconnect's first acquisition read is the sidebar list at the base and the
  // exact binding after P8. Both are held; whichever the shell actually asks is released below.
  f.wire.plan({id:'departed-reconnect-list',path:'/api/claude/sessions',
    match:request => request.query.role !== 'Manager',hold:true,ignoreAbort:true});
  f.wire.plan({id:'departed-reconnect-binding',path:'/api/conversation/binding',hold:true,ignoreAbort:true});
  fire(f,f.api.reconnect());
  await f.observe(() => held(f,'departed-reconnect-list') || held(f,'departed-reconnect-binding'),
    'Reconnect for A is waiting on its first acquisition read');
  await f.api.browse(copy(f.peer.descriptor),null,null,{readOnly:true}); await f.pump();
  const b = capture(f);
  assert.equal(b.viewId,expectedB,'Fixture precondition: B is selected while A awaits its first acquisition read');
  for (const id of ['departed-reconnect-list','departed-reconnect-binding']) if (held(f,id)) f.wire.release(id);
  await f.pump(30);
  diagnose(t,f,was);
  assert.equal(f.model.snapshot().viewId,b.viewId,'A departed Reconnect must not reopen A over B');
  assert.deepEqual(structuredClone(f.model.snapshot().binding),b.binding);
  retained(f,b);
  assert.equal(f.el('history-viewport').scrollTop,b.scroll);
  assert.ok(!f.messages.slice(b.messageAt).some(message => /target|use-target/.test(message.type || '')),
    'No departed Reconnect may retarget the parent editor');
});


test('U22-A08 · crossed own names retain last-good rows and report the existing 409',async t => {
  const f = await fixture(t), before = capture(f);
  const oldOtherName = f.model.lookupRow(before.rows[2].key).event.recordRef;
  fresh(f);
  f.data.events[1].recordRef = oldOtherName;
  f.data.events[1].text = 'These crossed-name words must not replace either resident.';
  await gap(f);
  await f.observe(() => !f.model.snapshot().loading &&
    (f.model.snapshot().lastError || f.model.snapshot().epoch === f.data.epoch),
  'the crossed own-name page reached the actual renewal path');
  await f.pump(20);
  diagnose(t,f,before);
  assert.equal(f.model.snapshot().lastError?.code,409,'Disagreeing own names report the existing 409');
  retained(f,before);
  assert.deepEqual(Array.from(f.model.snapshot().order,key => f.model.lookupRow(key).event.text),
    before.rows.map(row => row.text),'A conflicting page commits no body change');
  assert.deepEqual(structuredClone(f.model.snapshot().coverage),before.coverage);
});

test('U22-A10 · an unchecked suffix is not evidence of deletion',async t => {
  const f = await fixture(t), before = capture(f);
  fresh(f);
  await gap(f,() => holdNext(f,'unchecked-desktop-suffix'));
  await f.observe(() => held(f,'unchecked-desktop-suffix'),'a matching fresh prefix precedes the unchecked suffix');
  retained(f,before);
  retainedSpan(f,before);
  assert.ok(f.model.lookupRow(before.rows[900].rowId));
  assert.ok(!f.patches.slice(before.patchAt).flatMap(patch => patch.remove).some(row => row.reason === 'sourceRemoved'));
  pendingRenewal(f); noCompletion(f);
  f.wire.release('unchecked-desktop-suffix',{fail:'Fixture intended continuation failure'});
  await f.pump(20);
  retained(f,before); retainedSpan(f,before); pendingRenewal(f); noCompletion(f);
  if (Object.hasOwn(f.model.snapshot(),'renewal'))assert.ok(f.model.snapshot().renewal.lastError);
  diagnose(t,f,before);
});

test('U22-A11 · failure halfway through remapping keeps the entire original readable range',async t => {
  const f = await fixture(t), before = capture(f);
  fresh(f,events => events.splice(41,0,{...copy(events[41]),rowId:'desktop_halfway_insert',
    uuid:'desktop_halfway_insert',aliases:[],text:'An inserted source row before the interrupted suffix.'}));
  await gap(f,() => holdNext(f,'remapped-desktop-halfway'));
  await f.observe(() => held(f,'remapped-desktop-halfway') || f.counts.close > before.counts.close,
    'a remapped prefix reached its continuation or the old destructive fallback');
  diagnose(t,f,before);
  retained(f,before);
  f.wire.release('remapped-desktop-halfway',{fail:'Fixture intended halfway read failure'});
  await f.pump(20);
  retained(f,before); pendingRenewal(f); noCompletion(f);
  assert.ok(f.model.lookupRow(before.rows[0].rowId) && f.model.lookupRow(before.rows.at(-1).rowId));
  if (Object.hasOwn(f.model.snapshot(),'renewal'))assert.ok(f.model.snapshot().renewal.lastError);
  await retryAtPoll(f); await complete(f);
  retained(f,before); currentOrder(f); noTail(f,before);
});

test('U22-A12 · a held or failed repair read never blanks last-good rows',async t => {
  for (const fault of ['held','502','aborted fetch','malformed JSON']) await t.test(fault,async child => {
    const f = await fixture(child), before = capture(f);
    fresh(f);
    await gap(f,() => holdNext(f,'last-good-desktop',fault === 'malformed JSON' ? {rawText:'{'} : {}));
    await f.observe(() => held(f,'last-good-desktop'),'the actual repair continuation is held');
    retained(f,before); pendingRenewal(f); noCompletion(f);
    retainedSpan(f,before);
    if (fault === '502') f.wire.release('last-good-desktop',{status:502,reply:{schemaVersion:1,backend:'claude',
      status:'unavailable',error:'Fixture intended 502'}});
    else if (fault === 'aborted fetch') f.wire.release('last-good-desktop',{fail:'Fixture intended aborted fetch'});
    else f.wire.release('last-good-desktop');
    await f.pump(20);
    retained(f,before); retainedSpan(f,before);
    if (fault !== 'held') {
      pendingRenewal(f); noCompletion(f);
      if (Object.hasOwn(f.model.snapshot(),'renewal'))assert.ok(f.model.snapshot().renewal.lastError);
      await retryAtPoll(f);
    }
    await complete(f);
    retained(f,before); currentOrder(f); noTail(f,before);
    assert.equal(f.el('history-viewport').scrollTop,before.scroll);
    diagnose(child,f,before);
  });
});

test('U22-A13 · an unchanged continuation stops this repair attempt without a spin',async t => {
  const f = await fixture(t), before = capture(f);
  fresh(f);
  await gap(f,() => holdNext(f,'desktop-no-progress'));
  await f.observe(() => held(f,'desktop-no-progress'),'the continuation is held before its no-progress answer');
  const gate = held(f,'desktop-no-progress').request;
  const prefix = f.requests.findLast(record => record.path === pathFor(f) && record.reply?.events?.length);
  const at = f.requests.length;
  f.wire.release('desktop-no-progress',{reply:{...copy(prefix.reply),events:[],eventUpdates:[],
    hasMore:true,rowsAhead:true,nextCursor:gate.query.cursor}});
  await f.pump(30);
  diagnose(t,f,before);
  assert.equal(f.requests.slice(at).filter(record => record.path === pathFor(f)).length,0,
    'No further repair read follows the observed unchanged continuation before another poll');
  retained(f,before); pendingRenewal(f); noCompletion(f);
  await retryAtPoll(f); await complete(f);
  retained(f,before); currentOrder(f);
});

test('U22-A14 · incomplete checked coverage is never announced as fully repaired',async t => {
  const f = await fixture(t), before = capture(f);
  fresh(f);
  let reads = 0;
  await gap(f,() => f.wire.plan({id:'desktop-final-proof',lane:'read',path:pathFor(f),
    match:request => !request.query.lean && ++reads === 13,hold:true,ignoreAbort:true}));
  await f.observe(() => held(f,'desktop-final-proof'),'the final required proof page is held');
  retained(f,before); pendingRenewal(f); noCompletion(f);
  if (Object.hasOwn(f.model.snapshot(),'renewal')) {
    const progress = f.model.snapshot().renewal;
    assert.notDeepEqual(structuredClone(progress.checkedCoverage),structuredClone(progress.desiredCoverage));
  }
  f.wire.release('desktop-final-proof');
  await complete(f);
  retained(f,before); currentOrder(f); noTail(f,before);
  diagnose(t,f,before);
});


test('U22-A15 · a missing History binding keeps the loaded archive and says missing',async t => {
  for (const historyOpenCode of [false,true]) await t.test(historyOpenCode ? 'OpenCode archive key' : 'Claude archive key',async child => {
    const f = await fixture(child,{source:'history',historyOpenCode}), before = capture(f);
    fresh(f);
    const missingArchive = (record,reply) => {
      if (record.path === pathFor(f) && Array.isArray(reply?.events))
        return {...reply,status:'complete',events:[],hasMore:false,nextCursor:null,deltaCursor:null,fileEpoch:null};
    };
    f.transforms.push(missingArchive);
    await gap(f,() => f.wire.plan({path:'/api/conversation/binding',status:404,
      reply:bindingFailure('missing','Fixture archive is missing for this permanent key')}));
    await f.pump(20);
    diagnose(child,f,before);
    retained(f,before); retainedSpan(f,before); pendingRenewal(f); noCompletion(f);
    assert.ok(bindingReads(f,before).length,'History asks the exact binding owner, not an empty page');
    assert.match(f.el('history-status').textContent + '\n' + f.el('history-edge').textContent,/missing|not.*available|not.*found/i);
    f.transforms.splice(f.transforms.indexOf(missingArchive),1);
    await retryAtPoll(f); await complete(f); retained(f,before); currentOrder(f);
  });
});

test('U22-A16 · an unavailable binding retains rows and retries at the existing poll',async t => {
  for (const source of ['host-stored','host-replay']) await t.test(source,async child => {
    const f = await fixture(child,{source}), before = capture(f);
    f.inventory('unavailable'); fresh(f);
    await gap(f,() => f.wire.plan({path:'/api/conversation/binding',status:503,
      reply:bindingFailure('unavailable','Fixture exact source is temporarily unavailable')}));
    retained(f,before); retainedSpan(f,before); pendingRenewal(f); noCompletion(f);
    assert.equal(f.model.snapshot().epoch,before.epoch,'Unavailable is not an empty new epoch');
    if (Object.hasOwn(f.model.snapshot(),'renewal'))assert.ok(f.model.snapshot().renewal.lastError);
    await retryAtPoll(f); await complete(f);
    retained(f,before); retainedSpan(f,before); currentOrder(f);
    assert.ok(bindingReads(f,before).some(record => record.reply?.outcome === 'ok'));
    diagnose(child,f,before);
  });
});

test('U22-A17 · a changed binding answer renews again without changing the view',async t => {
  for (const source of SOURCES) await t.test(source,async child => {
    const f = await fixture(child,{source}), before = capture(f);
    f.inventory('unavailable'); fresh(f);
    await gap(f,() => f.wire.plan({path:'/api/conversation/binding',status:409,
      reply:bindingFailure('changedBinding','Fixture handles changed again during exact acquisition')}));
    retained(f,before); retainedSpan(f,before); noCompletion(f);
    const first = bindingReads(f,before);
    diagnose(child,f,before);
    assert.ok(first.some(record => record.reply?.outcome === 'changedBinding'),
      'Every projection observes changedBinding through the same exact funnel');
    pendingRenewal(f);
    await retryAtPoll(f); await complete(f);
    retained(f,before); retainedSpan(f,before); currentOrder(f); noTail(f,before);
    assert.ok(bindingReads(f,before).some(record => record.reply?.outcome === 'ok'));
  });
});

const bindingCells = [
    {name:'host · pane reset',source:'host-stored',status:'stale'},
    {name:'host · stored to replay',source:'host-stored',status:'reload-required',representation:true},
    {name:'host · stale generation',source:'host-stored',status:'stale-generation',generation:2},
    {name:'native · rebuilt index',source:'host-replay',status:'changed-index'},
    {name:'opencode · topology',source:'opencode',status:'gap'},
    {name:'history · Claude body epoch',source:'history',status:'stale-epoch'},
    {name:'history · OpenCode body epoch',source:'history',historyOpenCode:true,status:'stale-epoch'},
    {name:'host · actual changedBinding identity refusal',source:'host-stored',mismatch:true},
];
async function checkBindingCell(child,cell,scope) {
      const f = await fixture(child,{...cell,scope,rows:220}), before = capture(f);
      const initial = f.requests.findLast(record => record.path === pathFor(f) && record.reply?.events)?.reply;
      f.inventory('unavailable');
      fresh(f,null,{generation:cell.generation});
      if (cell.representation) f.transforms.push((record,reply) => {
        if (record.path === pathFor(f) && reply?.events) return {...reply,rowSource:'fallback'};
      });
      f.wire.plan({id:'qualified-trigger',path:pathFor(f),status:cell.mismatch ? 200 : 409,
        reply:cell.mismatch ? {...copy(initial),sessionRef:'fixture_expired_identity',events:[],eventUpdates:[]} :
          {schemaVersion:1,backend:f.data.descriptor.backend,status:cell.status,error:'Fixture qualified service gap'}});
      await f.api.page(f.api.state.delta || {fromSeq:before.coverage.lo},'delta');
      assert.equal(f.model.snapshot().lastError?.outcome,'changedBinding','The real reader classifies this trigger');
      retained(f,before);
      fire(f,f.api.resync()); await complete(f);
      diagnose(child,f,before);
      retained(f,before); retainedSpan(f,before); noTail(f,before);
      const reads = bindingReads(f,before);
      assert.ok(reads.length,'Every projection renews through GET /api/conversation/binding');
      assert.ok(reads.every(record => record.method === 'GET' && record.query.projection === projectionOf(cell.source) &&
        record.query.sessionKey === f.sample.sessionKey && record.query.scope === scope),
      'Exact permanent identity and semantic scope qualify every binding request');
      const pages = f.requests.slice(f.requests.indexOf(reads[0]) + 1)
        .filter(record => record.path === pathFor(f) && record.status === 200);
      const binding = reads.findLast(record => record.reply?.outcome === 'ok').reply.binding;
      assert.ok(pages.length);
      if (cell.source === 'history') {
        assert.ok(pages.every(record => record.query.key === f.sample.sessionKey));
        assert.ok(pages[0].query.fileEpoch === undefined || pages[0].query.fileEpoch === f.data.epoch);
      } else if (cell.source === 'opencode') assert.ok(pages.every(record => record.query.id === binding.sessionRef));
      else assert.ok(pages.every(record => record.query.sessionRef === binding.sessionRef && record.query.scopeRef === binding.scopeRef));
}
for (const cell of bindingCells) for (const scope of ['main',...(['host-stored','host-replay'].includes(cell.source) ? ['named branch'] : [])])
  test('U22-A18 · every projection reacquires the exact permanent identity through C2 · ' + cell.name + ' · ' + scope,
    child => checkBindingCell(child,cell,scope));

test('U22-A22 · position-less resident rows never trigger a fresh-tail reset',async t => {
  const onPhase = (phase,detail) => console.error('U22-A22 phase: ' + phase,detail === undefined ? '' : JSON.stringify(detail));
  const f = await fixture(t,{positionless:true,onPhase}), before = capture(f);
  assert.ok(before.rows.length && before.rows.every(row => row.seq === null),'The compatibility fixture has no positions');
  fresh(f); await gap(f); await f.pump(20);
  diagnose(t,f,before);
  onPhase('checking every original survivor and mounted node');
  retained(f,before); retainedSpan(f,before); noCompletion(f);
  onPhase('the original survivor and mounted-node oracle passed');
  assert.doesNotMatch(f.el('sessions-notice').textContent,/Reloaded/i);
  assert.ok(!f.requests.slice(before.requestAt).some(record => record.path === pathFor(f) &&
    record.status === 200 && record.query.fromSeq === undefined && !record.query.cursor),
  'Position-less compatibility never invents a newest-page recovery');
});

test('U22-A23 · desktop renewal reaches one model owner without a second read traversal',async t => {
  const f = await fixture(t), before = capture(f);
  f.inventory('unavailable'); fresh(f);
  await gap(f,() => f.wire.plan({path:'/api/conversation/binding',status:503,
    reply:bindingFailure('unavailable','Fixture first owner acquisition is unavailable')}));
  diagnose(t,f,before);
  assert.ok(f.counts.resync > before.counts.resync,'The desktop delegates automatic renewal to model.resync');
  retained(f,before); pendingRenewal(f); noCompletion(f);
  await retryAtPoll(f); await complete(f);
  retained(f,before); noTail(f,before);
  const pages = f.requests.slice(before.requestAt).filter(record => record.path === pathFor(f) && record.status === 200);
  assert.equal(pages.filter(record => record.query.fromSeq !== undefined).length,1,'Only one successful repair traversal publishes');
  const versions = f.patches.slice(before.patchAt).map(patch => patch.version);
  assert.ok(versions.every((version,index) => !index || version > versions[index - 1]));
});


test('U22-A24 · an old binding page cannot publish into the renewed state',async t => {
  const f = await fixture(t,{rows:220}), old = capture(f);
  f.wire.plan({id:'desktop-old-binding-page',path:pathFor(f),lane:'read',hold:true,ignoreAbort:true});
  const reading = f.api.page(f.api.state.delta,'delta');
  await f.observe(() => held(f,'desktop-old-binding-page'),'an old page snapshot is parked');
  fresh(f);
  // A deliberate Reconnect is an existing real binding replacement control,
  // not a compatibility implementation of the missing model renewal owner.
  await f.api.reconnect(); await f.pump();
  const current = capture(f), version = f.model.snapshot().version;
  assert.notEqual(current.epoch,old.epoch);
  f.wire.release('desktop-old-binding-page'); await reading; await f.pump();
  unchangedView(f,current,version);
  diagnose(t,f,current);
});

test('U22-A26 · renewal for A cannot touch B after a binding or page await',async t => {
  for (const boundary of ['binding','page']) await t.test(boundary,async child => {
    const f = await fixture(child,{rows:220});
    await f.api.list();
    const a = capture(f);
    fresh(f);
    await gap(f,() => {
      if (boundary === 'binding') f.wire.plan({id:'departed-renewal',path:'/api/conversation/binding',hold:true,ignoreAbort:true});
      if (boundary === 'page') f.wire.plan({id:'departed-renewal',path:pathFor(f),lane:'read',
        match:request => request.query.fromSeq !== undefined,hold:true,ignoreAbort:true});
    });
    await f.observe(() => held(f,'departed-renewal'),'A is held at its actual ' + boundary + ' await');
    await f.api.browse(copy(f.peer.descriptor),null,null,{readOnly:true}); await f.pump();
    const b = capture(f), version = f.model.snapshot().version;
    assert.notEqual(b.viewId,a.viewId,'Fixture precondition: B really replaced A before release');
    f.wire.release('departed-renewal'); await f.pump(30);
    unchangedView(f,b,version);
    diagnose(child,f,b);
  });
});

test('U22-A27 · a departed Reconnect for A cannot reopen or retarget B · held page return control',async t => {
  const f = await fixture(t,{rows:220});
  await f.api.list();
  f.wire.plan({id:'departed-reconnect-page',path:pathFor(f),lane:'read',hold:true,ignoreAbort:true});
  const reconnecting = f.api.reconnect();
  await f.observe(() => held(f,'departed-reconnect-page'),'Reconnect for A has reached its held actual page');
  await f.api.browse(copy(f.peer.descriptor),null,null,{readOnly:true}); await f.pump();
  const b = capture(f), version = f.model.snapshot().version;
  f.wire.release('departed-reconnect-page'); await reconnecting; await f.pump();
  unchangedView(f,b,version);
  diagnose(t,f,b);
});


for (const [id,title,action] of [
  ['A28','a newer First wins over a held mismatching repair',f => f.api.toFirst()],
  ['A29','a newer Latest wins while renewal is pending',f => f.api.latest()],
  ['A30','a newer resident Show wins over a held mismatching repair',f => f.api.showTurn(residentShow(f,211))],
]) test('U22-' + id + ' · ' + title,async t => {
  const f = await fixture(t), before = capture(f);
  fresh(f,events => { [events[41],events[42]] = [events[42],events[41]]; });
  await gap(f,() => f.wire.plan({id:'desktop-held-old-intent',path:pathFor(f),lane:'read',
    match:request => request.query.fromSeq !== undefined,hold:true,ignoreAbort:true}));
  await f.observe(() => held(f,'desktop-held-old-intent'),'an old mismatching repair page is held');
  const navigation = action(f);
  await f.pump(2);
  const chosen = {scroll:f.el('history-viewport').scrollTop,point:f.model.snapshot().reading};
  f.wire.release('desktop-held-old-intent');
  const result = await navigation;
  await complete(f);
  diagnose(t,f,before);
  if (id === 'A29') assert.equal(result?.outcome,'landed','Latest is not ignored while a renewal is pending');
  retained(f,before); noTail(f,before);
  assert.equal(f.model.snapshot().follow.on,id === 'A29');
  if (id !== 'A29') {
    assert.equal(f.el('history-viewport').scrollTop,chosen.scroll,'The newer destination keeps its reading place');
    assert.deepEqual(f.model.snapshot().reading,chosen.point);
  }
});

test('U22-A31 · a newer reading scroll is not undone by renewal',async t => {
  const f = await fixture(t), before = capture(f);
  fresh(f,events => { [events[41],events[42]] = [events[42],events[41]]; });
  await gap(f,() => f.wire.plan({id:'desktop-held-scroll',path:pathFor(f),lane:'read',
    match:request => request.query.fromSeq !== undefined,hold:true,ignoreAbort:true}));
  await f.observe(() => held(f,'desktop-held-scroll'),'the earlier reading intent has a held repair page');
  const viewport = f.el('history-viewport');
  viewport.dispatchEvent({type:'wheel'});
  viewport.scrollTop = 7600;
  viewport.dispatchEvent({type:'scroll'});
  const chosen = {scroll:viewport.scrollTop,point:structuredClone(f.model.snapshot().reading)};
  assert.ok(chosen.point?.rowId,'The actual scroll handler records a newer semantic point');
  f.wire.release('desktop-held-scroll'); await complete(f);
  diagnose(t,f,before);
  retained(f,before);
  assert.equal(viewport.scrollTop,chosen.scroll);
  assert.deepEqual(structuredClone(f.model.snapshot().reading),chosen.point);
  assert.equal(f.model.snapshot().follow.on,false);
});

test('U22-A32 · renewal adopts the fresh descriptor facts the binding reply carries',async t => {
  for (const role of ['Manager','unknown']) await t.test(role,async child => {
    const f = await fixture(child,{rows:220,prepare:sample => {
      sample.descriptor.role = role; sample.descriptor.displayRole = role.toLowerCase();
      sample.descriptor.program = null; sample.descriptor.roleSource = 'host';
    }}), before = capture(f);
    fresh(f);
    f.data.descriptor.title = 'Fresh recorded title after exact binding renewal';
    f.data.descriptor.roleSource = 'registry';
    f.data.descriptor.program = role === 'unknown' ? null : 'ABC123';
    const expected = H.makeBindingReply(f.data,{projection:'host',sessionKey:f.sample.sessionKey,scope:'main'}).descriptor;
    f.inventory('unavailable'); await gap(f); await complete(f);
    diagnose(child,f,before);
    const session = f.api.state.session, descriptor = f.model.snapshot().descriptor || session.descriptor || session;
    assert.equal(descriptor.title,expected.title,'The fresh exact descriptor replaces the stale row title');
    assert.equal(descriptor.label ?? session.sessionLabel,expected.label);
    assert.equal(descriptor.program,expected.program);
    assert.deepEqual(copy(descriptor.roleFacts || session.roleFacts || {role:session.role,provenance:session.roleSource,
      isManager:f.api.managerConversation(session),isMain:f.api.state.scope.label === 'main'}),expected.roleFacts);
    assert.equal(f.model.snapshot().viewId,before.viewId);
    retained(f,before);
    assert.ok(!f.requests.slice(before.requestAt).some(record => /\/(?:target|send|reconnect)$/.test(record.path)));
    assert.ok(!f.messages.slice(before.messageAt).some(message => /target|use-target/.test(message.type || '')));
  });
});

test('U22-A33 · a carried host generation is fresh without becoming Send authority',async t => {
  const f = await fixture(t,{rows:220}), before = capture(f);
  f.inventory('unavailable'); fresh(f,null,{generation:2});
  await gap(f); await complete(f);
  diagnose(t,f,before);
  assert.equal(f.api.state.session.generation,2,'The carried host generation replaces its stale display fact');
  assert.equal(f.api.state.session.executionId,f.data.descriptor.executionId);
  assert.equal(f.model.snapshot().binding.sessionRef,f.data.descriptor.sessionRef);
  assert.equal(f.model.snapshot().epoch,f.data.epoch);
  retained(f,before);
  assert.ok(!f.requests.slice(before.requestAt).some(record => /\/(?:target|send|reconnect|context)$/.test(record.path)),
    'A generation observation does not validate or change Send authority');
  assert.ok(!f.messages.slice(before.messageAt).some(message => /target|use-target/.test(message.type || '')));
});

function oneMetadataContinuation(f) {
  let pending = true, issued = null;
  f.transforms.push((record,reply) => {
    if (pending && record.path === pathFor(f) && reply?.events?.at(-1)?.seq === f.data.events.length - 1) {
      pending = false; issued = reply.deltaCursor;
      assert.ok(issued,'The metadata fixture uses a real issued continuation, not invented cursor grammar');
      return {...reply,hasMore:true,rowsAhead:false,nextCursor:issued};
    }
  });
  return () => issued;
}

test('U22-A35 · newest residency follows rows ahead rather than metadata exhaustion',async t => {
  const f = await fixture(t), before = capture(f);
  fresh(f); const metadata = oneMetadataContinuation(f);
  await gap(f); await complete(f);
  const run = f.model.snapshot();
  assert.ok(metadata());
  assert.equal(run.coverage.newerKnown,false);
  assert.equal(run.coverage.atEnd,true);
  assert.equal(run.next,metadata(),'The metadata continuation remains separately drainable');
  retained(f,before); noTail(f,before);
  diagnose(t,f,before);
});

test('U22-A36 · metadata continuation drains and Following accepts the next real row',async t => {
  const f = await fixture(t);
  f.api.setFollow(true,{byScroll:true});
  const before = capture(f);
  fresh(f); const metadata = oneMetadataContinuation(f);
  await gap(f); await complete(f);
  assert.ok(metadata());
  await f.api.latest();
  assert.ok(f.requests.slice(before.requestAt).some(record => record.query.cursor === metadata()),
    'Latest drains the actual metadata cursor, not a newest-page rebind');
  const last = {...copy(f.data.events[1281]),seq:f.data.events.length,rowId:'desktop_after_metadata',
    uuid:'desktop_after_metadata',recordRef:'desktop_after_metadata_ref',text:'The next real row after metadata.'};
  last.star = {...last.star,key:'item:' + f.sample.sessionKey + '@desktop_after_metadata'};
  f.data.events.push(last);
  await f.api.page(f.api.state.delta,'delta');
  assert.ok(f.model.lookupRow(last.rowId));
  assert.equal(f.model.snapshot().follow.on,true);
  retained(f,before); noTail(f,before);
  diagnose(t,f,before);
});

test('U22-A37 · terminal History remains retained without a delta or live rebind',async t => {
  for (const historyOpenCode of [false,true]) await t.test(historyOpenCode ? 'OpenCode archive key' : 'Claude archive key',async child => {
    const f = await fixture(child,{source:'history',historyOpenCode,rows:220}), before = capture(f);
    fresh(f); await gap(f); await complete(f);
    retained(f,before);
    assert.equal(f.model.snapshot().delta,null);
    assert.equal(f.model.snapshot().coverage.atEnd,true);
    const at = f.requests.length;
    await f.api.latest();
    retained(f,before);
    assert.equal(f.requests.slice(at).filter(record => record.path.endsWith('/events')).length,0);
    assert.equal(f.model.snapshot().follow.on,true);
    assert.ok(f.requests.slice(before.requestAt).every(record => record.method === 'GET' &&
      (record.path === '/api/conversation/binding' || record.path === '/api/history/events')));
    assert.equal(f.wire.mutations.length,0);
    diagnose(child,f,before);
  });
});

test('U22-A38 · pure renewal makes no mark journal draft process provider or Send action',async t => {
  for (const source of SOURCES) await t.test(source,async child => {
    const f = await fixture(child,{source,rows:220}), before = capture(f);
    const facts = {marks:copy([...f.wire.marks]),library:copy(f.wire.library),mutations:f.wire.mutations.length};
    fresh(f); await gap(f); await complete(f);
    retained(f,before); retainedSpan(f,before);
    assert.ok(f.requests.slice(before.requestAt).every(record => record.method === 'GET'));
    assert.ok(!f.requests.slice(before.requestAt).some(record =>
      /\/(?:send|reconnect|interrupt|control|launch|target|context)$/.test(record.path) || record.path.includes('/__fixture__/refine')));
    assert.deepEqual(copy([...f.wire.marks]),facts.marks);
    assert.deepEqual(copy(f.wire.library),facts.library);
    assert.equal(f.wire.mutations.length,facts.mutations);
    assert.ok(!f.messages.slice(before.messageAt).some(message => /target|use-target|send|refine/i.test(message.type || '')));
    diagnose(child,f,before);
  });
});

test('U22-A49 · several rows sharing one item key keep their own identities during renewal',async t => {
  let itemKey;
  const f = await fixture(t,{source:'history',prepare:sample => {
    itemKey = 'item:' + sample.sessionKey + '@native_shared_message';
    for (const event of sample.events.slice(41,44)) {
      event.aliases = ['native_shared_message']; event.star = {...event.star,key:itemKey};
    }
  }}), before = capture(f), first = f.model.lookupItem(itemKey).key;
  fresh(f,events => events.splice(40,0,{...copy(events[40]),rowId:'desktop_item_span_insert',
    uuid:'desktop_item_span_insert',aliases:[]}));
  await gap(f); await complete(f);
  diagnose(t,f,before);
  retained(f,before); currentOrder(f);
  assert.equal(f.model.lookupItem(itemKey).key,first);
  assert.equal(new Set(before.rows.slice(41,44).map(row => f.model.lookupRow(row.rowId).key)).size,3);
  assert.equal(f.wire.mutations.length,0);
});

test('U22-A54 · survivors shifted across the old edges are relocated, never removed unseen',async t => {
  for (const shape of ['deletion before old lo','surviving tail shifted beyond old hi']) await t.test(shape,async child => {
    const f = await fixture(child,{full:false}), before = capture(f);
    assert.ok(before.coverage.lo > 0,'The fixture starts with a nonzero resident head');
    fresh(f,events => shape === 'deletion before old lo' ? events.splice(20,1) :
      events.splice(before.coverage.lo + 50,0,{...copy(events[before.coverage.lo + 50]),
        rowId:'desktop_edge_insert',uuid:'desktop_edge_insert',aliases:[]}));
    await gap(f); await complete(f);
    diagnose(child,f,before);
    retained(f,before); currentOrder(f); noTail(f,before);
    for (const prior of before.rows)
      assert.equal(f.model.lookupRow(prior.rowId).seq,f.data.events.find(event => event.rowId === prior.rowId).seq);
    assert.ok(!f.patches.slice(before.patchAt).flatMap(patch => patch.remove).length);
  });
});

// WO-1 covers the excluded task stamp and the producer's UUID-less row classes.
// The latter already have the positional path; their green arms are controls,
// not fail-before witnesses for the native task defect.
const wo1OwnNameCases = [
  {name:'native task',kind:'task',uuid:'task:u22-wo1-doorbell',status:'task_notification'},
  {name:'unfinished assistant stream',kind:'assistant',uuid:null,status:'partial',partial:true},
  {name:'user without a native UUID',kind:'user',uuid:null,status:'stored'},
  {name:'settled assistant without a native UUID',kind:'assistant',uuid:null,status:'stored'},
  {name:'result receipt without a native UUID',kind:'result',uuid:null,status:'result-receipt; task acceptance unjudged',
    receipt:{subtype:'success',is_error:false,task_acceptance:'unjudged'}},
];

function wo1Restart(f) {
  // A pane restart reissues handles, not the host's durable epoch or generation.
  f.wire.restart(f.sample.source);
  const descriptor = f.data.descriptor;
  descriptor.sessionRef += '_wo1_restart';
  descriptor.scopeRef += '_wo1_restart';
  descriptor.scopes = descriptor.scopes.map(scope => ({...scope,scopeRef:scope.scopeRef + '_wo1_restart'}));
  descriptor.storeRef = 'wo1_restarted_store_ref'.padEnd(32,'s');
  for (const event of f.data.events) {
    event.recordRef = 'wo1_restarted_record_' + event.seq;
    for (const call of event.calls) call.callRef = 'wo1_restarted_call_' + event.seq + '_' + call.block;
  }
}

function wo1MetadataTail(f) {
  // claude_live.py:2700-2737: 201 diagnostics produce a newest-row page,
  // then two metadata-only pages, with rowsAhead false and distinct cursors.
  // The harness issues each cursor at the real source end; only wire facts change.
  const pages = [100,100,1].map((count,page) => Array.from({length:count},(_,index) => ({
    cursor:'wo1_diagnostic_' + (page * 100 + index),status:'Fixture retained diagnostic',generation:1})));
  const continuations = new Set(), reads = [];
  let page = 0;
  f.transforms.push((record,reply) => {
    if (record.path !== pathFor(f) || !Array.isArray(reply?.events)) return;
    const first = reply.events.at(-1)?.seq === f.data.events.length - 1;
    if (!first && !continuations.has(record.query.cursor)) return;
    if (!first) { page++; reads.push(record.query.cursor); }
    assert.ok(page < pages.length,'Fixture metadata has exactly the prepared three pages');
    const more = page < pages.length - 1, next = more ? reply.deltaCursor : null;
    if (more) {
      assert.ok(next && !continuations.has(next),'Fixture metadata uses distinct issued source-end cursors');
      continuations.add(next);
    }
    return {...reply,events:first ? reply.events : [],eventUpdates:[],summaryUpdates:[],
      diagnostics:pages[page],incidents:[],rowSource:'host',rowsAhead:false,hasMore:more,
      nextCursor:next,indexingContinuation:null};
  });
  return {reads,continuations};
}

async function wo1ResidentWitness(t,cell,metadataOnly) {
  const seq = 450, oldRef = 'wo1_original_resident_record';
  const text = 'The same resident ' + cell.name + ' after a pane-server restart.';
  const f = await fixture(t,{source:'host-stored',rows:531,full:false,prepare:sample => {
    sample.events[seq] = {seq,kind:cell.kind,scope:'main',generation:1,uuid:cell.uuid,rowId:cell.uuid,
      recordRef:oldRef,status:cell.status,partial:cell.partial === true,calls:[],thinking:[],
      text,textBytes:Buffer.byteLength(text),time:1792400000 + seq,source:'host',
      ...(cell.receipt && {receipt:copy(cell.receipt)})};
  }}), before = capture(f), original = f.model.lookupRow(oldRef);
  assert.equal(f.data.events.length,531,'Fixture precondition: the host source has 531 rows');
  assert.equal(before.rows.length,100,'Fixture precondition: only the newest 100 host rows are loaded');
  assert.deepEqual([before.coverage.lo,before.coverage.hi],[431,530]);
  assert.ok(original && original.seq === seq,'Fixture precondition: the named row is resident');
  const node = f.api.state.rows.get(original.key)?.node;
  assert.ok(node && f.el('history-events').contains(node),'Fixture precondition: its presenter node is mounted');
  const oldReferences = f.data.events.map(event => ({recordRef:event.recordRef,
    calls:event.calls.map(call => call.callRef)}));
  const oldDescriptor = copy(f.data.descriptor);
  wo1Restart(f);
  assert.equal(f.data.epoch,before.epoch,'Fixture precondition: the durable host epoch survives the pane restart');
  assert.equal(f.data.descriptor.generation,oldDescriptor.generation);
  for (const field of ['sessionRef','scopeRef','targetRef','storeRef'])
    assert.notEqual(f.data.descriptor[field],oldDescriptor[field],'Fixture reissues ' + field);
  for (const event of f.data.events) {
    assert.notEqual(event.recordRef,oldReferences[event.seq].recordRef,'Fixture reissues every record reference');
    event.calls.forEach((call,index) => assert.notEqual(call.callRef,oldReferences[event.seq].calls[index],
      'Fixture reissues every call reference'));
  }
  const metadata = metadataOnly ? wo1MetadataTail(f) : null;
  await gap(f);
  // Observe either an actual commit or the attempt's reported failure. There is
  // no elapsed-time postcondition, forced retry or promise-return oracle.
  await f.observe(() => {
    const run = f.model.snapshot();
    return run.renewal?.lastError || (run.renewal === null &&
      run.binding.sessionRef === f.data.descriptor.sessionRef);
  },'the WO-1 renewal attempt committed or reported its failure');
  const run = f.model.snapshot(), current = Array.from(run.order,key => f.model.lookupRow(key))
    .find(row => row.seq === seq);
  const reads = f.requests.slice(before.requestAt).filter(record => record.path === pathFor(f) && record.status === 200);
  const below = reads.filter(record => (record.query.fromSeq !== undefined &&
    Number(record.query.fromSeq) < before.coverage.lo) ||
    record.reply?.events?.some(event => event.seq < before.coverage.lo));
  const removals = f.patches.slice(before.patchAt).flatMap(patch => patch.remove);
  t.diagnostic(JSON.stringify({case:cell.name,metadataOnly,oldLow:before.coverage.lo,
    renewalCommitted:run.renewal === null,
    renewalError:run.renewal?.lastError?.message ?? null,
    sameRecord:current === original,sameNode:f.api.state.rows.get(current?.key)?.node === node,
    removals,reads:reads.map(record => ({query:record.query,rows:record.reply.events.length,
      hasMore:record.reply.hasMore,rowsAhead:record.reply.rowsAhead})),
    belowOldLow:below.length,metadataReads:metadata?.reads.length ?? 0}));
  if (metadataOnly) {
    assert.equal(run.renewal,null,
      '(iv) Every resident is located, so renewal commits without traversing metadata-only pages');
    assert.equal(metadata.reads.length,0,'(iv) Located residents require no metadata-only page read');
  }
  assert.equal(below.length,0,'(iii) A located survivor triggers no renewal read below the old low position');
  assert.deepEqual(copy(removals),[],'(i) Surviving residents receive no remove entry');
  assert.strictEqual(current,original,'(ii) The surviving row keeps the same record object');
  assert.strictEqual(f.api.state.rows.get(current.key)?.node,node,'(ii) The surviving row keeps the same mounted node');
  assert.ok(f.el('history-events').contains(node),'(ii) That same node remains mounted');
  assert.equal(run.renewal,null,'The survivor renewal commits');
}

for (const cell of wo1OwnNameCases) for (const metadataOnly of [false,true])
  test('U22-WO-1 · ' + cell.name + ' survives reissued references · ' +
    (metadataOnly ? 'two metadata-only tail pages' : 'complete row tail'),
  t => wo1ResidentWitness(t,cell,metadataOnly));

// WO-2 exercises the host's native activity sidecar, not task-shaped primary rows.
// Activity keys and after anchors are process-local; agent call IDs are not.
function wo2PageActivity(reply,onePage) {
  const slots = onePage ? [{seq:440,agent:0},{seq:510,agent:1}] :
    [{seq:null,agent:0},{seq:10,agent:0},{seq:510,agent:1}];
  const subagentActivity = [];
  for (const slot of slots) {
    const turn = slot.seq === null ? null : reply.events.find(event => event.seq === slot.seq);
    if (slot.seq === null ? reply.events[0]?.seq !== 0 : !turn) continue;
    subagentActivity.push({
      key:'wo2_native_record_' + reply.sessionRef + '_' + (slot.seq ?? 'before_first'),
      after:turn?.recordRef ?? null,agent:'wo2_agent_call_' + slot.agent,
      ordinal:slot.seq === null ? 0 : slot.seq * 2 + 1,generation:1,type:'task',
      time:1792400000 + (slot.seq ?? -1),status:slot.agent ? 'task_notification' : 'task_started',
      taskType:'local_agent',taskStatus:slot.agent ? 'completed' : 'running',
      description:'Native helper work near ' + (slot.seq === null ? 'the source start' : 'turn ' + slot.seq),
      summary:slot.agent ? 'The native helper completed its work.' : null,
    });
  }
  const subagents = [0,1].map(index => ({
    agent:'wo2_agent_call_' + index,generation:1,index,agentId:'wo2_child_' + index,
    description:'Native helper ' + index + ' at ' + reply.sessionRef,
    subagentType:'manager-quick',state:index ? 'completed' : 'running',
    started:1792400000 + index,finished:index ? 1792400511 : null,
  }));
  return {subagentActivity,subagents};
}

function wo2AssertMounted(f,entries,labels,label) {
  const host = f.el('history-events'), run = f.model.snapshot();
  for (const entry of entries) {
    const after = entry.after ?? '', activityRun = f.api.state.runs.get(after);
    assert.ok(activityRun && host.contains(activityRun.node),label + ': each activity run is mounted');
    const group = activityRun.groups.get(entry.agent), item = group?.entries.get(entry.key);
    assert.ok(group && activityRun.node.contains(group.node),label + ': the agent group is in its run');
    assert.ok(item && group.body.contains(item.node),label + ': the exact activity entry is in its group');
    assert.equal(group.summary.children[1].textContent,labels.get(entry.agent).description,
      label + ': the mounted group uses this attempt\'s agent label');
    if (entry.after === null) {
      const first = f.api.state.rows.get(run.order[0]).node;
      assert.strictEqual(activityRun.node.nextSibling,first,label + ': source-start activity precedes the first turn');
    } else {
      const anchor = f.model.lookupRow(entry.after), node = f.api.state.rows.get(anchor?.key)?.node;
      assert.ok(node && host.children.indexOf(node) < host.children.indexOf(activityRun.node),
        label + ': the run follows its resident turn');
      // Every chosen anchor is a user turn immediately followed by an assistant turn.
      const next = f.model.lookupRow(f.data.events[anchor.seq + 1].recordRef);
      assert.strictEqual(activityRun.node.nextSibling,f.api.state.rows.get(next.key).node,
        label + ': the run stays between its turn and the next primary turn');
    }
  }
}

async function wo2Fixture(t,{onePage = false,activity = true} = {}) {
  const f = await fixture(t,{source:'host-stored',rows:531,full:!onePage});
  f.transforms.push((record,reply) => {
    if (record.path !== pathFor(f) || !Array.isArray(reply?.events)) return;
    return {...reply,rowSource:'host',...(activity ? wo2PageActivity(reply,onePage) :
      {subagentActivity:[],subagents:[]})};
  });
  // Ordinary reads establish the same shell-owned activity that the renewal must adopt.
  // The no-activity control makes these identical reads before its own restart.
  for (const fromSeq of onePage ? [431] : [0,500]) await f.api.page({fromSeq},'older');
  await f.pump(3);
  const run = f.model.snapshot();
  assert.equal(f.data.events.length,531,'Fixture precondition: the host source has 531 rows');
  assert.equal(run.order.length,onePage ? 100 : 531,'Fixture precondition: the intended span is resident');
  assert.deepEqual([run.coverage.lo,run.coverage.hi],onePage ? [431,530] : [0,530]);
  if (!onePage) assert.ok(new Set(f.requests.filter(record => record.path === pathFor(f) &&
    record.status === 200 && record.reply?.events?.length).map(record => record.reply.events[0].seq)).size >= 3,
  'Fixture precondition: at least three host pages were loaded');
  if (activity) {
    assert.equal(f.api.state.subagentActivity.size,onePage ? 2 : 3,
      'Fixture precondition: ordinary pages accumulate all native activity entries');
    wo2AssertMounted(f,[...f.api.state.subagentActivity.values()],f.api.state.agents,'Ordinary page precondition');
  }
  return f;
}

function wo2Restart(f) {
  // Unlike WO-1's single-restart fixture, this also supports a second reissue
  // while the first attempt is pending; every attempt gets distinct references.
  const prior = copy(f.data.descriptor), references = f.data.events.map(event => ({
    recordRef:event.recordRef,calls:event.calls.map(call => call.callRef)})), epoch = f.data.epoch;
  f.wire.restart(f.sample.source);
  const descriptor = f.data.descriptor, suffix = '_wo2_' + f.data.revision;
  descriptor.sessionRef += suffix; descriptor.scopeRef += suffix;
  descriptor.scopes = descriptor.scopes.map(scope => ({...scope,scopeRef:scope.scopeRef + suffix}));
  descriptor.storeRef = ('wo2_store_' + f.data.revision).padEnd(32,'s');
  for (const event of f.data.events) {
    event.recordRef = 'wo2_record_' + f.data.revision + '_' + event.seq;
    for (const call of event.calls) call.callRef = 'wo2_call_' + f.data.revision + '_' + event.seq + '_' + call.block;
    assert.notEqual(event.recordRef,references[event.seq].recordRef,'Fixture reissues every primary record reference');
    event.calls.forEach((call,index) => assert.notEqual(call.callRef,references[event.seq].calls[index],
      'Fixture reissues every primary call reference'));
  }
  for (const field of ['sessionRef','scopeRef','targetRef','storeRef'])
    assert.notEqual(descriptor[field],prior[field],'Fixture reissues ' + field);
  assert.equal(f.data.epoch,epoch,'The host\'s durable epoch survives a pane-only restart');
  assert.equal(descriptor.generation,prior.generation,'The host generation survives a pane-only restart');
  return descriptor.sessionRef;
}

function wo2ActivityState(f) {
  return {entries:copy([...f.api.state.subagentActivity]),agents:copy([...f.api.state.agents]),
    runs:[...f.api.state.runs].map(([after,run]) => ({after,node:run.node,
      groups:[...run.groups].map(([agent,group]) => ({agent,node:group.node,
        entries:[...group.entries].map(([key,item]) => ({key,node:item.node}))}))}))};
}

function wo2UnchangedActivity(f,prior,label) {
  assert.deepEqual(copy([...f.api.state.subagentActivity]),prior.entries,label + ': no activity is adopted');
  assert.deepEqual(copy([...f.api.state.agents]),prior.agents,label + ': no agent label is adopted');
  assert.deepEqual([...f.api.state.runs.keys()],prior.runs.map(run => run.after),label + ': the old runs stay');
  for (const run of prior.runs) {
    const current = f.api.state.runs.get(run.after);
    assert.strictEqual(current.node,run.node,label + ': the shown run is unchanged');
    assert.ok(f.el('history-events').contains(run.node),label + ': the old run remains mounted');
    for (const group of run.groups) {
      const shown = current.groups.get(group.agent);
      assert.strictEqual(shown?.node,group.node,label + ': the shown group is unchanged');
      for (const item of group.entries) {
        assert.strictEqual(shown.entries.get(item.key)?.node,item.node,label + ': the shown entry is unchanged');
        assert.ok(group.node.contains(item.node),label + ': the old entry remains mounted');
      }
    }
  }
}

function wo2ReadTrace(f,before) {
  const reads = f.requests.slice(before.requestAt).filter(record =>
    record.path === '/api/conversation/binding' || record.path.endsWith('/events'));
  // Cursor tokens are opaque. Compare their actual predecessor links, not their spelling.
  return reads.map(record => {
    const {cursor,...query} = record.query;
    return {path:record.path,method:record.method,status:record.status,query,
      cursorFrom:cursor ? reads.findIndex(prior => prior.reply?.nextCursor === cursor ||
        prior.reply?.deltaCursor === cursor) : null,
      positions:record.reply?.events?.map(event => event.seq) ?? null};
  });
}

for (const onePage of [false,true])
  test('U22-WO-2 · every renewal page keeps its native activity · ' +
    (onePage ? 'one-page preserved control' : 'several pages and the source start'),async t => {
    const control = await wo2Fixture(t,{onePage,activity:false}), controlBefore = capture(control);
    wo2Restart(control); await gap(control); await complete(control);
    const ordinaryReads = wo2ReadTrace(control,controlBefore);
    const f = await wo2Fixture(t,{onePage}), before = capture(f), old = wo2ActivityState(f);
    wo2Restart(f); await gap(f); await complete(f);
    const run = f.model.snapshot(), pages = f.requests.slice(before.requestAt).filter(record =>
      record.path === pathFor(f) && record.status === 200 && Array.isArray(record.reply?.events));
    const residentRefs = new Set(Array.from(run.order,key => f.model.lookupRow(key).event.recordRef));
    const expected = new Map(), labels = new Map();
    for (const page of pages) {
      for (const entry of page.reply.subagentActivity)
        if (residentRefs.has(entry.after) || (entry.after === null && run.coverage.atStart)) expected.set(entry.key,entry);
      for (const agent of page.reply.subagents) labels.set(agent.agent,agent);
    }
    const commits = f.patches.slice(before.patchAt).filter(patch => patch.phase === 'rows' && patch.mode === 'renewal');
    t.diagnostic(JSON.stringify({case:onePage ? 'One page' : 'Several pages',
      sourceEntries:pages.map(page => ({positions:[page.reply.events[0]?.seq,page.reply.events.at(-1)?.seq],
        keys:page.reply.subagentActivity.map(entry => entry.key)})),
      expectedKeys:[...expected.keys()],actualKeys:[...f.api.state.subagentActivity.keys()],
      mountedRuns:[...f.api.state.runs.keys()],renewalCommits:commits.length,
      readsEqualWithoutActivity:JSON.stringify(wo2ReadTrace(f,before)) === JSON.stringify(ordinaryReads)}));
    assert.equal(commits.length,1,'(iv) The shell adopts activity from one renewal commit');
    assert.deepEqual(wo2ReadTrace(f,before),ordinaryReads,
      '(iv) Native activity adds no page, desktop read, newest-page read or second traversal');
    assert.ok(old.entries.every(([key]) => !f.api.state.subagentActivity.has(key)),
      '(iii) No activity key from the old binding remains after the commit');
    assert.ok([...f.api.state.subagentActivity.values()].every(entry => entry.after === null || residentRefs.has(entry.after)),
      '(iii) Every non-null activity anchor belongs to the fresh committed span');
    assert.equal(expected.size,onePage ? 2 : 3,'Fixture precondition: the committing pages returned all intended activity');
    assert.ok(pages[0].reply.subagentActivity.length && pages.at(-1).reply.subagentActivity.length,
      'Fixture precondition: the first and last renewal pages both carry native activity');
    const first = pages[0].reply.subagentActivity.find(entry => entry.after !== null);
    assert.deepEqual(copy(f.api.state.subagentActivity.get(first.key) ?? null),copy(first),
      '(i) The first renewal page\'s native activity survives the commit');
    assert.deepEqual([...f.api.state.subagentActivity.keys()].sort(),[...expected.keys()].sort(),
      '(i) The commit retains exactly the activity returned for its committed span, including the source start');
    for (const [key,entry] of expected)
      assert.deepEqual(copy(f.api.state.subagentActivity.get(key)),copy(entry),'(i) Each entry keeps its returned key and facts');
    for (const [agent,info] of labels)
      assert.deepEqual(copy(f.api.state.agents.get(agent)),copy(info),'(i) The committing attempt supplies the agent labels');
    // WO-2 promises ordinary placement, not preservation of activity-node identity (F1b).
    wo2AssertMounted(f,[...expected.values()],labels,'(ii) Committed native activity');
  });

test('U22-WO-2 · pending and failed attempts keep the old activity and mounted groups',async t => {
  const f = await wo2Fixture(t), before = capture(f), old = wo2ActivityState(f);
  wo2Restart(f);
  await gap(f,() => holdNext(f,'wo2-failed-second-page'));
  await f.observe(() => held(f,'wo2-failed-second-page'),'the second renewal page is held after a fresh activity prefix');
  assert.ok(f.requests.slice(before.requestAt).some(record => record.status === 200 &&
    record.path === pathFor(f) && record.reply?.subagentActivity?.length),
  'Fixture precondition: the pending attempt already returned native activity');
  pendingRenewal(f); wo2UnchangedActivity(f,old,'(iv) Pending attempt');
  f.wire.release('wo2-failed-second-page',{fail:'Fixture intended second-page failure'});
  await f.observe(() => f.model.snapshot().renewal?.lastError,'the second-page failure remains pending');
  wo2UnchangedActivity(f,old,'(iv) Failed attempt');
  assert.equal(f.patches.slice(before.patchAt).filter(patch => patch.phase === 'rows' && patch.mode === 'renewal').length,0,
    '(iv) A failed attempt publishes no activity commit');
});

test('U22-WO-2 · a cancelled attempt cannot adopt its staged or late activity',async t => {
  const f = await wo2Fixture(t), before = capture(f), old = wo2ActivityState(f);
  wo2Restart(f);
  await gap(f,() => holdNext(f,'wo2-cancelled-second-page'));
  await f.observe(() => held(f,'wo2-cancelled-second-page'),'the cancellable attempt has a held second page');
  wo2UnchangedActivity(f,old,'(iv) Before cancellation');
  // C3's existing same-view binding replacement cancels renewal without a shell reset.
  f.model.replaceBinding({...before.binding});
  assert.equal(f.model.snapshot().renewal,null,'Fixture precondition: the existing owner cancelled this attempt');
  f.wire.release('wo2-cancelled-second-page'); await f.pump(20);
  wo2UnchangedActivity(f,old,'(iv) Cancelled attempt and its late page');
  assert.equal(f.patches.slice(before.patchAt).filter(patch => patch.phase === 'rows' && patch.mode === 'renewal').length,0,
    '(iv) A cancelled attempt publishes no activity commit');
});

test('U22-WO-2 · a superseded attempt adopts nothing before or after the one current commit',async t => {
  const f = await wo2Fixture(t), before = capture(f), old = wo2ActivityState(f);
  const supersededRef = wo2Restart(f);
  await gap(f,() => holdNext(f,'wo2-superseded-second-page'));
  await f.observe(() => held(f,'wo2-superseded-second-page'),'attempt one has returned its prefix and parked its second page');
  wo2UnchangedActivity(f,old,'(iv) First pending attempt');
  const currentRef = wo2Restart(f);
  f.wire.plan({id:'wo2-second-service-gap',path:pathFor(f),lane:'read',status:409,
    reply:{schemaVersion:1,backend:'claude',status:'stale-epoch',
      error:'Fixture handles were reissued again while native activity was staged'}});
  holdNext(f,'wo2-current-second-page',{match:request => !!request.query.cursor && request.query.sessionRef === currentRef});
  await f.api.page(f.api.state.delta,'delta');
  await f.observe(() => held(f,'wo2-current-second-page'),'the second service gap starts the replacement attempt');
  wo2UnchangedActivity(f,old,'(iv) Superseded prefix and current pending prefix');
  f.wire.release('wo2-current-second-page'); await complete(f);
  assert.equal(f.model.snapshot().binding.sessionRef,currentRef,'Only the current attempt commits');
  assert.equal(f.patches.slice(before.patchAt).filter(patch => patch.phase === 'rows' && patch.mode === 'renewal').length,1,
    '(iv) The superseded attempt contributes no commit');
  const supersededKeys = new Set(f.requests.slice(before.requestAt).filter(record => record.reply?.sessionRef === supersededRef)
    .flatMap(record => record.reply.subagentActivity || []).map(entry => entry.key));
  assert.ok([...f.api.state.subagentActivity.keys()].every(key => !supersededKeys.has(key)),
    '(iv) No superseded activity enters the current store');
  const committed = wo2ActivityState(f), version = f.model.snapshot().version;
  assert.ok(committed.entries.length,'Fixture precondition: the current commit adopted native activity');
  f.wire.release('wo2-superseded-second-page'); await f.pump(20);
  assert.equal(f.model.snapshot().version,version,'(iv) The late superseded page publishes nothing');
  wo2UnchangedActivity(f,committed,'(iv) Late superseded page after the current commit');
});
