/* U22 acceptance at the actual C2 reader/model boundary.
 * Product base B: 6e3103ddbd287e54f11e104f99eb866dd7dd2ea4.
 * An absent resync API is one fail-before class, not many remap reproductions.
 * The desktop and actual-frame companions provide the behavioral fail-before.
 */
'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {createConversation} = require('../static/conversation.js');
const {createConversationReader} = require('../static/conversation-reader.js');
const H = require('./conversation-harness.cjs');
const copy = value => JSON.parse(JSON.stringify(value));
const turn = () => new Promise(resolve => setImmediate(resolve));
const projectionOf = source => source === 'host-stored' ? 'host' : source === 'host-replay' ? 'native' : source;

function sampleRows({source = 'host-stored', rows = 1290, prepare} = {}) {
  const sample = H.makeScaleFixture({source, rows, seed:'u22-acceptance-v1'});
  sample.events.forEach(event => {
    if (source === 'history') {
      const native = event.uuid;
      event.uuid = 'h_aaaaaaaaaaaa_' + event.seq;
      event.aliases = [native];
    }
    event.rowId = event.uuid;
    event.recordRef = 'wire_' + H.SOURCES.indexOf(source) + '_' + event.seq;
  });
  prepare?.(sample);
  return sample;
}

async function setup(t, options = {}) {
  const sample = sampleRows(options), clock = H.makeClock();
  const wire = H.makeReader({fixtures:[sample], clock});
  const reader = createConversationReader({fetch:wire.actor('model','u22-model').fetch});
  const patches = [], hostActions = [], point = {rowId:sample.events[41]?.rowId, part:'prose', offset:0.25};
  const model = createConversation({reader, clock, schedule:turn, anchorHost:{
    capture:() => point,
    restore:value => hostActions.push({type:'restore', value}),
    followToEnd:() => hostActions.push({type:'follow'}),
  }});
  model.subscribe(patch => patches.push(patch));
  const projection = projectionOf(sample.source), binding = {projection, backend:sample.descriptor.backend,
    source:sample.descriptor.backend === 'claude' ? undefined : sample.descriptor.backend,
    sessionKey:sample.sessionKey, key:sample.sessionKey, sessionRef:sample.descriptor.sessionRef,
    scopeRef:sample.descriptor.scopeRef, executionId:sample.descriptor.executionId,
    generation:sample.descriptor.generation, scope:'main'};
  const viewId = projection + ':' + sample.sessionKey + ':main:';
  await model.open({binding, viewId, at:options.at ?? 'first'});
  if (options.full !== false) await model.pageLater({drain:true});
  const f = {sample, wire, reader, clock, model, patches, point, hostActions, binding, viewId,
    data:wire.datasets.get(sample.source), tasks:[]};
  assert.equal(model.snapshot().lastError, null, 'Fixture setup must publish valid source rows');
  assert.ok(model.snapshot().order.length, 'Fixture setup must reach the real model');
  t.after(async () => {
    model.close();
    for (const {request} of [...wire.pending.values()]) wire.release(request.id,{fail:'Fixture cleanup'});
    await turn();
    assertFixture(f);
  });
  return f;
}

function assertFixture(f) {
  const errors = f.wire.requests.filter(request => /FixtureProtocolError|unmodelled fixture route/.test(request.error || ''));
  assert.deepEqual(errors.map(request => ({path:request.path,error:request.error})), [],
    'FixtureProtocolError: a required wire route was not modelled');
}

function owner(f) {
  assert.equal(typeof f.model.resync, 'function',
    'U22 owner API is absent at base: model.resync(reason)');
}

function begin(f, reason = 'fixture service gap') {
  owner(f);
  // Return values are deliberately not the settlement oracle.
  const task = f.model.resync(reason);
  Promise.resolve(task).catch(error => f.tasks.push(error));
}

async function observe(f, predicate, label) {
  for (let i = 0; i < 1500; i++) {
    assertFixture(f);
    if (predicate()) return;
    await turn();
  }
  assert.fail('Fixture observation did not settle: ' + label);
}

async function complete(f) {
  await observe(f, () => f.model.snapshot().renewal === null && !f.model.snapshot().loading,
    'the model renewal completed by observation');
}

function capture(f) {
  const run = f.model.snapshot();
  return {modelId:run.modelId, viewId:run.viewId, bindingRevision:run.bindingRevision, binding:{...run.binding},
    coverage:copy(run.coverage), follow:copy(run.follow), point:run.reading,
    patchAt:f.patches.length, requestAt:f.wire.requests.length,
    rows:run.order.map(key => {
      const row = f.model.lookupRow(key);
      return {key, rowId:row.event.rowId, text:row.event.text, seq:row.seq};
    })};
}

function fresh(f, change) {
  f.wire.renew(f.sample.source);
  if (f.data.descriptor.backend === 'claude') {
    f.data.descriptor.sessionRef += '_fresh';
    f.data.descriptor.scopeRef += '_fresh';
    f.data.descriptor.scopes = [{label:'main',scopeRef:f.data.descriptor.scopeRef}];
  }
  change?.(f.data.events);
  f.data.events.forEach((event, seq) => {
    event.seq = seq;
    event.recordRef = 'fresh_' + f.data.revision + '_' + seq;
  });
}

function retained(f, before, removed = []) {
  const run = f.model.snapshot(), gone = new Set(removed);
  assert.equal(run.modelId, before.modelId);
  assert.equal(run.viewId, before.viewId);
  for (const prior of before.rows) {
    if (gone.has(prior.rowId)) continue;
    const row = f.model.lookupRow(prior.rowId);
    assert.ok(row, 'Surviving row is still resident: ' + prior.rowId);
    assert.equal(row.key, prior.key, 'Surviving model key is unchanged: ' + prior.rowId);
  }
  assert.ok(!f.patches.slice(before.patchAt).some(patch => patch.phase === 'close' ||
    patch.remove.some(row => row.reason === 'close')), 'Renewal never publishes a close');
}

function currentOrder(f) {
  const run = f.model.snapshot(), rows = run.order.map(key => f.model.lookupRow(key));
  assert.equal(new Set(run.order).size, run.order.length, 'Model keys do not double');
  for (let i = 0; i < rows.length; i++) {
    const row = rows[i], source = f.data.events.find(event => event.rowId === row.event.rowId);
    assert.ok(source, 'Every committed row exists in the checked source');
    assert.equal(row.seq, source.seq, 'A survivor takes its fresh position');
    assert.equal(row.event.seq, source.seq, 'Wire and ordered position agree');
    assert.equal(row.event.recordRef, source.recordRef, 'Renewable refs become current');
    if (i) assert.equal(row.seq, rows[i - 1].seq + 1, 'New rows never mount an island');
  }
}

function noTailRead(f, before) {
  const reads = f.wire.requests.slice(before.requestAt).filter(request => request.lane === 'read');
  assert.ok(reads.length, 'Renewal actually rereads through the transport');
  assert.ok(reads.every(request => request.query.fromSeq !== undefined || request.query.cursor),
    'No newest-page read may replace renewal');
}

function holdContinuation(f, id, fields = {}) {
  return f.wire.plan({id, lane:'read', source:f.sample.source, match:request => !!request.query.cursor,
    hold:true, ignoreAbort:true, ...fields});
}

function pending(f, id) {
  return [...f.wire.pending.values()].find(value => value.request.rule === id);
}

test('U22-A01 · renewal belongs to the same model and publishes repair progress', async t => {
  const f = await setup(t), before = capture(f);
  owner(f);
  assert.equal(f.model.snapshot().renewal, null, 'The owner is idle before renewal');
  fresh(f);
  f.wire.plan({id:'binding-progress',path:'/api/conversation/binding',hold:true,ignoreAbort:true});
  begin(f);
  await observe(f, () => pending(f,'binding-progress'), 'the finite binding read is held');
  const progress = f.model.snapshot().renewal;
  assert.ok(progress);
  for (const field of ['oldBinding','desiredCoverage','checkedCoverage','lastError'])
    assert.ok(Object.hasOwn(progress,field), 'Renewal progress carries ' + field);
  assert.deepEqual(progress.oldBinding, before.binding);
  assert.notEqual(progress.desiredCoverage, null);
  retained(f,before);
  f.wire.release('binding-progress');
  await complete(f);
  retained(f,before); currentOrder(f); noTailRead(f,before);
  const versions = f.patches.slice(before.patchAt).map(patch => patch.version);
  assert.ok(versions.length && versions.every((value,i) => !i || value > versions[i - 1]));
});

for (const [id, title, mutate] of [
  ['A03','a positional mismatch remaps surviving rows without reopening', events => {
    [events[41],events[42]] = [events[42],events[41]];
    events[41].text = 'Current words after a positional mismatch.';
  }],
  ['A04','an inserted row joins the retained run contiguously', events => {
    events.splice(41,0,{...copy(events[41]),uuid:'inserted_own_row',rowId:'inserted_own_row',
      recordRef:'inserted_wire',text:'A genuinely new source row.',aliases:[]});
  }],
  ['A05','complete source evidence removes only the deleted resident', events => events.splice(41,1)],
  ['A06','a final row aliases an established own name and keeps its node', events => {
    const original = events[41];
    events[41] = {...original,uuid:'final_native_row',rowId:'final_own_row',
      aliases:[original.rowId],kind:'assistant',partial:false,text:'The final complete source words.'};
  }],
]) test('U22-' + id + ' · ' + title, async t => {
  const f = await setup(t), before = capture(f), removed = id === 'A05' ? [before.rows[41].rowId] : [];
  owner(f); fresh(f,mutate); begin(f); await complete(f);
  retained(f,before,removed); currentOrder(f); noTailRead(f,before);
  assert.deepEqual(f.model.snapshot().follow, before.follow);
  if (id === 'A04') assert.equal(f.model.snapshot().order.length,before.rows.length + 1);
  if (id === 'A06') assert.equal(f.model.lookupRow('final_own_row').key,before.rows[41].key);
  if (removed.length) {
    assert.equal(f.model.lookupRow(removed[0]),undefined);
    assert.deepEqual(f.patches.slice(before.patchAt).flatMap(patch => patch.remove),
      [{rowId:before.rows[41].key,reason:'sourceRemoved'}]);
  }
});

test('U22-A07 · a shared alias alone never merges distinct History parts', async t => {
  const f = await setup(t,{source:'history',rows:6,prepare:sample => {
    for (const event of sample.events.slice(1,3)) event.aliases = ['native_shared_message'];
  }});
  const parts = f.sample.events.slice(1,3), keys = parts.map(event => f.model.lookupRow(event.rowId).key);
  assert.notEqual(keys[0],keys[1]);
  assert.equal(f.model.snapshot().order.length,6);
  for (const event of parts) {
    assert.equal(event.rowId,event.uuid);
    assert.equal(f.model.lookupRow(event.rowId).event.text,event.text);
  }
});

test('U22-A08 · crossed own names retain last-good rows and report the existing 409', async t => {
  const f = await setup(t,{rows:220,full:false}), before = capture(f);
  const a = copy(f.data.events[1]), b = f.data.events[2];
  const crossed = {...a,recordRef:b.recordRef,text:'These words must never replace either resident.'};
  f.wire.plan({lane:'read',reply:{...copy(f.wire.requests.findLast(request => request.reply?.events)?.reply),
    events:[],eventUpdates:[crossed],hasMore:true,rowsAhead:true,nextCursor:f.model.snapshot().next}});
  await f.model.pageLater();
  assert.equal(f.model.snapshot().lastError?.code,409,'Disagreeing own names must return the existing 409');
  assert.equal(f.model.lookupRow(a.rowId).event.text,before.rows[1].text);
  assert.equal(f.model.lookupRow(b.rowId).event.text,before.rows[2].text);
  assert.deepEqual(f.model.snapshot().coverage,before.coverage);
  retained(f,before);
});

test('U22-A09 · the existing conflicting event identity refusal remains atomic', async t => {
  const f = await setup(t,{rows:220,full:false}), before = capture(f);
  const a = f.data.events[1], b = f.data.events[2];
  const collision = {...copy(a),uuid:b.uuid,rowId:a.rowId,recordRef:a.recordRef,text:'A refused identity collision.'};
  f.wire.plan({lane:'read',reply:{...copy(f.wire.requests.findLast(request => request.reply?.events)?.reply),
    events:[],eventUpdates:[collision],hasMore:true,rowsAhead:true,nextCursor:f.model.snapshot().next}});
  await f.model.pageLater();
  assert.equal(f.model.snapshot().lastError?.code,409);
  assert.match(f.model.snapshot().lastError.message,/conflicting event identity/);
  assert.deepEqual(f.model.snapshot().coverage,before.coverage);
  assert.deepEqual(f.model.snapshot().order.map(key => f.model.lookupRow(key).event.text),before.rows.map(row => row.text));
  retained(f,before);
});

test('U22-A10 · an unchecked suffix is not evidence of deletion', async t => {
  const f = await setup(t), before = capture(f);
  owner(f); fresh(f); holdContinuation(f,'unchecked-suffix'); begin(f);
  await observe(f, () => pending(f,'unchecked-suffix'), 'a fresh prefix has been checked');
  retained(f,before);
  const coverage = f.model.snapshot().coverage;
  assert.deepEqual([coverage.lo,coverage.hi],[before.coverage.lo,before.coverage.hi]);
  assert.deepEqual(f.model.snapshot().follow,before.follow);
  assert.ok(f.model.lookupRow(before.rows[900].rowId));
  assert.ok(!f.patches.slice(before.patchAt).flatMap(patch => patch.remove).some(row => row.reason === 'sourceRemoved'));
  f.wire.release('unchecked-suffix',{fail:'Fixture intended continuation failure'});
  await observe(f, () => f.model.snapshot().renewal?.lastError, 'failure remains pending');
  retained(f,before);
});

test('U22-A11 · failure halfway through remapping keeps the entire original readable range', async t => {
  const f = await setup(t), before = capture(f);
  owner(f);
  fresh(f,events => events.splice(41,0,{...copy(events[41]),rowId:'halfway_insert',uuid:'halfway_insert',aliases:[]}));
  holdContinuation(f,'halfway-failure'); begin(f);
  await observe(f, () => pending(f,'halfway-failure'), 'a remapped prefix is followed by a held continuation');
  f.wire.release('halfway-failure',{fail:'Fixture intended halfway read failure'});
  await observe(f, () => f.model.snapshot().renewal?.lastError, 'repair retains its last error');
  retained(f,before);
  assert.ok(f.model.lookupRow(before.rows[0].rowId) && f.model.lookupRow(before.rows.at(-1).rowId));
  await f.clock.advance(30000);
  begin(f,'existing observation opportunity');
  await complete(f); retained(f,before); currentOrder(f); noTailRead(f,before);
});

test('U22-A12 · a held or failed repair read never blanks last-good rows', async t => {
  for (const fault of ['held','502','aborted fetch','malformed JSON']) await t.test(fault, async child => {
    const f = await setup(child), before = capture(f);
    owner(f); fresh(f);
    holdContinuation(f,'last-good',fault === 'malformed JSON' ? {rawText:'{'} : {});
    begin(f);
    await observe(f, () => pending(f,'last-good'), 'the repair continuation is held');
    retained(f,before);
    const coverage = f.model.snapshot().coverage;
    assert.deepEqual([coverage.lo,coverage.hi],[before.coverage.lo,before.coverage.hi]);
    assert.deepEqual(f.model.snapshot().follow,before.follow);
    if (fault === 'held') f.wire.release('last-good');
    else if (fault === '502') f.wire.release('last-good',{status:502,reply:{schemaVersion:1,backend:'claude',
      status:'unavailable',error:'Fixture intended 502'}});
    else if (fault === 'aborted fetch') f.wire.release('last-good',{fail:'Fixture intended aborted fetch'});
    else f.wire.release('last-good');
    if (fault === 'held') await complete(f);
    else await observe(f, () => f.model.snapshot().renewal?.lastError, 'failed repair remains observable');
    retained(f,before);
  });
});

test('U22-A13 · an unchanged continuation stops this repair attempt without a spin', async t => {
  const f = await setup(t), before = capture(f);
  owner(f); fresh(f); holdContinuation(f,'no-progress'); begin(f);
  await observe(f, () => pending(f,'no-progress'), 'the continuation is held before a no-progress reply');
  const request = pending(f,'no-progress').request;
  const oldPage = f.wire.requests.findLast(value => value.lane === 'read' && value.reply?.events);
  f.wire.release('no-progress',{reply:{...copy(oldPage.reply),events:[],eventUpdates:[],hasMore:true,
    rowsAhead:true,nextCursor:request.query.cursor}});
  await observe(f, () => !f.model.snapshot().loading && !!f.model.snapshot().renewal?.lastError,
    'an unchanged continuation settles incomplete');
  const count = f.wire.requests.length;
  for (let i = 0; i < 20; i++) await turn();
  assert.equal(f.wire.requests.length,count,'No read follows the observed stall before another observation');
  retained(f,before);
  await f.clock.advance(30000); begin(f,'existing observation opportunity');
  await complete(f); retained(f,before); currentOrder(f);
});

test('U22-A14 · incomplete checked coverage is never announced as fully repaired', async t => {
  const f = await setup(t), before = capture(f); let pages = 0;
  owner(f); fresh(f);
  f.wire.plan({id:'final-proof',lane:'read',match:request => !request.query.lean && ++pages === 13,
    hold:true,ignoreAbort:true});
  begin(f);
  await observe(f, () => pending(f,'final-proof'), 'the last required proof page is held');
  assert.ok(f.model.snapshot().renewal);
  retained(f,before);
  f.wire.release('final-proof'); await complete(f); retained(f,before); currentOrder(f);
});

test('U22-A24 · an old binding page cannot publish into the renewed state', async t => {
  const f = await setup(t,{rows:240,full:false}), oldBinding = {...f.binding};
  const gate = f.wire.plan({id:'old-page',lane:'read',hold:true,ignoreAbort:true});
  const old = f.model.pageLater();
  await observe(f, () => pending(f,gate), 'an old page is held');
  fresh(f);
  // The explicit-open control proves the existing C3 stale-page fence without
  // adding a legacy resync entry point or a replacement implementation.
  await f.model.open({binding:{...oldBinding,sessionRef:f.data.descriptor.sessionRef,
    scopeRef:f.data.descriptor.scopeRef},viewId:f.viewId,at:'first'});
  const before = capture(f), version = f.model.snapshot().version;
  f.wire.release(gate); await old;
  assert.equal(f.model.snapshot().version,version);
  assert.deepEqual(f.model.snapshot().coverage,before.coverage);
  assert.deepEqual(f.model.snapshot().binding,before.binding);
  retained(f,before);
});

test('U22-A25 · an older renewal reply cannot overwrite a newer renewal', async t => {
  const f = await setup(t,{rows:220,full:false}), original = capture(f);
  owner(f); fresh(f);
  f.wire.plan({id:'repair-one-page',lane:'read',hold:true,ignoreAbort:true});
  begin(f);
  await observe(f, () => pending(f,'repair-one-page'), 'repair one has a parked old response');
  fresh(f);
  f.wire.plan({id:'second-service-gap',lane:'read',reply:{schemaVersion:1,backend:'claude',
    status:'stale-epoch',error:'Fixture handles were reissued again during repair one'},status:409});
  // The second gap enters through an ordinary read, as directed in H2ZSFL.
  // There is no second resync call, replaceBinding shim or source callback.
  const ordinary = f.model.pageLater();
  await observe(f, () => f.wire.requests.some(request => request.rule === 'second-service-gap' && request.deliveredAt),
    'the second ordinary read observes the second service gap');
  await complete(f);
  const repaired = capture(f), version = f.model.snapshot().version;
  f.wire.release('repair-one-page'); await ordinary; await turn();
  assert.equal(f.model.snapshot().version,version);
  assert.deepEqual(f.model.snapshot().binding,repaired.binding);
  assert.deepEqual(f.model.snapshot().coverage,repaired.coverage);
  retained(f,original); currentOrder(f);
});

for (const [id,title,action] of [
  ['A28','a newer First wins over a held mismatching repair', f => f.model.first()],
  ['A29','a newer Latest wins while renewal is pending', f => f.model.latest()],
  ['A30','a newer resident Show wins over a held mismatching repair',
    f => f.model.ensureRow({rowId:f.sample.events[41].rowId})],
]) test('U22-' + id + ' · ' + title, async t => {
  const f = await setup(t), before = capture(f);
  owner(f); fresh(f,events => { [events[41],events[42]] = [events[42],events[41]]; });
  f.wire.plan({id:'old-intent-page',lane:'read',hold:true,ignoreAbort:true});
  begin(f);
  await observe(f, () => pending(f,'old-intent-page'), 'the old repair page is held');
  const navigation = action(f);
  await turn();
  f.wire.release('old-intent-page');
  const landed = await navigation;
  await complete(f);
  assert.equal(landed.outcome,'landed');
  assert.equal(f.model.isCurrentNavigation(landed.navIntent),true,'Renewal cannot supersede the newer navigation witness');
  retained(f,before);
  assert.equal(f.model.snapshot().follow.on,id === 'A29');
});

test('U22-A34 · a generation observation alone is not a new view or epoch', async t => {
  const f = await setup(t,{rows:220,full:false}), before = capture(f);
  const raw = copy(f.wire.requests.findLast(request => request.reply?.events).reply);
  f.wire.plan({lane:'read',reply:{...raw,generation:7,events:[],eventUpdates:[],
    hasMore:true,rowsAhead:true,nextCursor:f.model.snapshot().next}});
  await f.model.pageLater();
  assert.equal(f.model.snapshot().bindingRevision,before.bindingRevision);
  assert.equal(f.model.snapshot().observation.actualView.generation,7);
  assert.equal(f.model.snapshot().epoch,f.sample.epoch);
  retained(f,before);
});

test('U22-A35 · newest residency follows rows ahead rather than metadata exhaustion', async t => {
  const f = await setup(t,{rows:6}), before = capture(f);
  const raw = copy(f.wire.requests.findLast(request => request.reply?.events).reply);
  f.wire.plan({lane:'read',reply:{...raw,events:[],hasMore:true,rowsAhead:false,nextCursor:'metadata_tail'}});
  await f.model.readPage(f.model.snapshot().delta,'delta');
  assert.equal(f.model.snapshot().coverage.newerKnown,false);
  assert.equal(f.model.snapshot().coverage.atEnd,true);
  assert.equal(f.model.snapshot().next,'metadata_tail');
  retained(f,before);
});

test('U22-A36 · metadata continuation drains and Following accepts the next real row', async t => {
  const f = await setup(t,{rows:6}), before = capture(f);
  const raw = copy(f.wire.requests.findLast(request => request.reply?.events).reply);
  const appended = {...copy(f.data.events[5]),seq:6,rowId:'after_metadata',uuid:'after_metadata',
    recordRef:'after_metadata_ref',text:'The next genuine row after metadata.'};
  f.wire.plan({lane:'read',reply:{...raw,events:[],hasMore:true,rowsAhead:false,nextCursor:'metadata_tail'}});
  await f.model.readPage(f.model.snapshot().delta,'delta');
  f.wire.plan({lane:'read',reply:{...raw,events:[],hasMore:false,rowsAhead:false,nextCursor:null,deltaCursor:'after_metadata_delta'}});
  await f.model.latest();
  f.wire.plan({lane:'read',reply:{...raw,events:[appended],hasMore:false,rowsAhead:false,
    nextCursor:null,deltaCursor:'after_next_row'}});
  await f.model.readPage(f.model.snapshot().delta,'delta');
  assert.ok(f.model.lookupRow(appended.rowId));
  assert.equal(f.model.snapshot().follow.on,true);
  retained(f,before);
  assert.ok(f.wire.requests.some(request => request.query.cursor === 'metadata_tail'));
});

test('U22-A49 · several rows sharing one item key keep their own identities during renewal', async t => {
  const key = 'item:claude:cc-44444444-4444-4444-8444-444444444444@native_shared_message';
  const f = await setup(t,{source:'history',prepare:sample => {
    for (const event of sample.events.slice(41,44)) {
      event.aliases = ['native_shared_message'];
      event.star = {...event.star,key};
    }
  }}), before = capture(f), first = f.model.lookupItem(key).key;
  owner(f);
  fresh(f,events => events.splice(40,0,{...copy(events[40]),rowId:'item_span_insert',uuid:'item_span_insert',aliases:[]}));
  begin(f); await complete(f); retained(f,before); currentOrder(f);
  assert.equal(f.model.lookupItem(key).key,first);
  assert.equal(new Set(before.rows.slice(41,44).map(row => f.model.lookupRow(row.rowId).key)).size,3);
  assert.equal(f.wire.mutations.length,0);
});

test('U22-A53 · foreign source and epoch replies cannot become renewed rows', async t => {
  for (const changed of [{backend:'history'},{sessionRef:'foreign_session'},{scopeRef:'foreign_scope'},
    {fileEpoch:'foreign_epoch'}]) await t.test(Object.keys(changed)[0],async child => {
    const f = await setup(child,{rows:220,full:false}), before = capture(f);
    const raw = copy(f.wire.requests.findLast(request => request.reply?.events).reply);
    f.wire.plan({lane:'read',reply:{...raw,...changed,events:f.data.events.slice(100,200)}});
    await f.model.pageLater();
    assert.equal(f.model.snapshot().lastError?.outcome,'changedBinding');
    assert.deepEqual(f.model.snapshot().coverage,before.coverage);
    retained(f,before);
  });
});

test('U22-A54 · survivors shifted across the old edges are relocated, never removed unseen', async t => {
  for (const shape of ['deletion before old lo','surviving tail shifted beyond old hi']) await t.test(shape,async child => {
    const f = await setup(child,{at:100,full:false}), before = capture(f);
    owner(f);
    fresh(f,events => shape === 'deletion before old lo' ? events.splice(20,1) :
      events.splice(150,0,{...copy(events[150]),rowId:'edge_insert',uuid:'edge_insert',aliases:[]}));
    begin(f); await complete(f); retained(f,before); currentOrder(f); noTailRead(f,before);
    for (const prior of before.rows) {
      const source = f.data.events.find(event => event.rowId === prior.rowId);
      assert.equal(f.model.lookupRow(prior.rowId).seq,source.seq);
    }
    assert.ok(!f.patches.slice(before.patchAt).flatMap(patch => patch.remove).length);
  });
});

test('U22-A34 · a generation observation alone is not a new view or epoch · generation-qualified task control', async t => {
  const stamp = 'task:u22-doorbell';
  const f = await setup(t,{rows:220,full:false,prepare:sample => {
    for (const generation of [1,2]) sample.events[generation] = {
      seq:generation,kind:'task',scope:'main',generation,uuid:stamp,rowId:stamp,
      recordRef:'u22_task_record_' + generation,status:'task_notification',calls:[],thinking:[],
      text:'Doorbell task observation in generation ' + generation,time:1792400000 + generation};
  }}), run = f.model.snapshot(), revision = run.bindingRevision, viewId = run.viewId;
  const keys = [1,2].map(generation => f.model.lookupRow('u22_task_record_' + generation).key);
  assert.notEqual(keys[0],keys[1],'The native task stamp remains qualified by its own generation');
  const raw = copy(f.wire.requests.findLast(request => request.reply?.events).reply);
  f.wire.plan({lane:'read',reply:{...raw,generation:7,events:[],eventUpdates:[],
    hasMore:true,rowsAhead:true,nextCursor:run.next}});
  await f.model.pageLater();
  assert.equal(f.model.snapshot().lastError,null);
  assert.equal(f.model.snapshot().bindingRevision,revision);
  assert.equal(f.model.snapshot().viewId,viewId);
  assert.equal(f.model.snapshot().epoch,f.sample.epoch);
  assert.equal(f.model.snapshot().observation.actualView.generation,7);
  assert.equal(f.model.lookupRow(stamp),undefined,'The shared wire stamp cannot address either generation');
  for (const generation of [1,2]) {
    const row = f.model.lookupRow('u22_task_record_' + generation);
    assert.equal(row.key,keys[generation - 1]);
    assert.equal(row.event.generation,generation);
    assert.equal(row.event.rowId,stamp);
    assert.equal(row.event.text,'Doorbell task observation in generation ' + generation);
  }
});
