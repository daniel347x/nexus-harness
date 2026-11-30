const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
// conversation-selection.js: not executed here (source-text assertions only)
const {createConversation, DEFAULT_LIMITS} = require('../static/conversation.js');
const optionalRowAsset = path.join(__dirname, '../static/conversation-row.js'); if (fs.existsSync(optionalRowAsset)) require(optionalRowAsset);
const {createConversationReader} = require('../static/conversation-reader.js');
const {SOURCES, makeScaleFixture, makeReader, makeClock, bytes} = require('./conversation-harness.cjs');

function setup(source, {rows = 220, limits, anchorHost, fetch, actor, transport, prepare} = {}) {
  const sample = makeScaleFixture({source, rows});
  for (const row of sample.events) {
    if (source === 'history') {
      row.aliases = [row.uuid]; // The archive retains the native ID separately from its positional names.
      row.uuid = row.recordRef = 'h_aaaaaaaaaaaa_' + row.seq;
    }
    row.rowId = row.uuid;
  }
  prepare?.(sample);
  const clock = makeClock();
  const server = transport || makeReader({fixtures:[sample], clock});
  const reader = createConversationReader({fetch: fetch ? (...args) => fetch(server, ...args) : server.actor('model', actor).fetch});
  const model = createConversation({reader, limits, anchorHost, clock, schedule:async () => {}});
  const patches = [];
  model.subscribe(patch => patches.push(patch));
  const {backend, sessionRef, scopeRef, key} = sample.descriptor;
  const binding = {backend, sessionRef, scopeRef, key};
  return {sample, server, model, patches, binding,
    open: (at = 0, options) => model.open({at, binding, viewId:sample.viewId, ...options}),
    positions: () => model.snapshot().order.map(id => model.lookupRow(id).seq),
    latestPage: () => server.requests.findLast(req => req.lane === 'read').reply};
}

const seqs = (lo, hi) => Array.from({length:hi-lo+1}, (_, i) => lo+i);
const deferred = () => { let release; const promise = new Promise(resolve => { release = resolve; }); return {promise, release}; };
const rowsPatch = f => f.patches.findLast(patch => patch.phase === 'rows');
const sized = row => 2 * bytes(row);
const run = (name, body) => { for (const source of SOURCES) test(name + ' · ' + source, () => body(source)); };

run('R1 held earlier page keeps the model run and reading point, with only one publishing job', async source => {
  const saved = {rowId:'anchor', part:'prose', offset:21};
  const f = setup(source, {anchorHost:{capture:()=>saved}});
  await f.open(100);
  f.model.rememberReading(saved);
  const before = f.model.snapshot(), hold = f.server.plan({lane:'read', hold:true});
  const earlier = f.model.pageEarlier();
  assert.equal(await f.model.readPage(before.next), null);
  assert.equal(f.server.requests.length, 2);
  assert.equal(f.model.snapshot().reading, saved);
  assert.equal(f.model.snapshot().order, before.order);
  assert.deepEqual(f.positions(), seqs(100,199));
  f.server.release(hold);
  assert.equal(await earlier, 100);
  assert.deepEqual(f.positions(), seqs(0,199));
  assert.equal(rowsPatch(f).anchorAction.anchor, saved);
});

run('R2 read failure publishes unavailable and retains the last good coverage, payload and cursor', async source => {
  const f = setup(source); await f.open();
  const before = f.model.snapshot(), row = f.model.lookupRow(f.sample.events[0].rowId);
  f.server.plan({lane:'read',status:502,error:'fixture read failed'});
  assert.equal(await f.model.pageLater(),0);
  const after = f.model.snapshot();
  assert.equal(after.status,'unavailable'); assert.equal(after.lastError.message,'fixture read failed');
  assert.equal(after.next,before.next); assert.deepEqual(after.coverage,before.coverage);
  assert.equal(f.model.lookupRow(row.key), row); assert.equal(f.patches.filter(p=>p.phase==='rows').length,1);
});

run('R3 short pages advance across the requested boundary without a fixed page count', async source => {
  const f=setup(source, {rows:125});
  f.server.plan({lane:'read',short:1});
  await f.open();
  for(let i=0;i<124;i++) f.server.plan({lane:'read',short:1});
  assert.equal(await f.model.pageLater({drain:true}),124);
  assert.deepEqual(f.positions(),seqs(0,124));
  assert.equal(f.model.snapshot().coverage.atEnd,true);
  assert.equal(f.server.requests.length,125);
  if(source==='history')assert.equal(f.model.snapshot().delta,null);
});

run('R3 earlier short pages reach the seam before extending the resident head', async source => {
  const f=setup(source,{rows:230}); await f.open(120);
  // A checkpoint starting at the seam cannot extend backwards. The position
  // read and its byte-short continuations walk up to the seam instead.
  for(let i=0;i<10;i++) f.server.plan({lane:'read',short:10});
  assert.equal(await f.model.pageEarlier(),10);
  assert.deepEqual(f.positions(),seqs(110,219));
  assert.equal(f.server.requests.length,11);
  assert.equal(f.model.snapshot().coverage.newerKnown,true);
});

run('R4 overlapping pages and duplicate aliases yield one contiguous run and one upsert', async source => {
  const f=setup(source); await f.open();
  const raw=f.latestPage(), overlap={...raw.events.at(-1),recordRef:'ref_overlap',aliases:[raw.events.at(-1).recordRef],text:'Exact revised text'};
  f.server.plan({lane:'read',reply:{...raw,events:[overlap,overlap,...f.sample.events.slice(100,110)],hasMore:false,nextCursor:null,rowsAhead:false}});
  await f.model.pageLater();
  assert.deepEqual(f.positions(),seqs(0,109));
  assert.equal(rowsPatch(f).append.length,10); assert.equal(rowsPatch(f).upsert.length,1);
  assert.equal(f.model.lookupRow('ref_overlap'),f.model.lookupRow(raw.events.at(-1).rowId));
  assert.equal(f.model.lookupItem(raw.events[0].star.key),f.model.lookupRow(raw.events[0].rowId));
});

run('R5 replacement-only envelopes patch resident facts without an off-window island', async source => {
  const f=setup(source); await f.open();
  const raw=f.latestPage(), fact={...raw.events[0],text:'Replaced in place'};
  f.server.plan({lane:'read',reply:{...raw,events:[],eventUpdates:[fact,f.sample.events.at(-1)],summaryUpdates:[f.sample.events.at(-1)]}});
  await f.model.readPage(f.model.snapshot().next,'delta'); // History lacks a delta cursor; positional reader envelope only.
  assert.deepEqual(f.positions(),seqs(0,99));
  assert.equal(f.model.lookupRow(fact.rowId).event.text,fact.text);
  assert.equal(f.model.lookupRow(f.sample.events.at(-1).rowId),undefined);
  assert.equal(rowsPatch(f).append.length,0); assert.equal(rowsPatch(f).upsert.length,1);
});

run('R6 two models with the same binding publish independently', async source => {
  const a=setup(source,{actor:'one'}), b=setup(source,{actor:'two',transport:a.server});
  await Promise.all([a.open(0),b.open(100)]);
  assert.notEqual(a.model.snapshot().modelId,b.model.snapshot().modelId);
  assert.notEqual(a.model.snapshot().rowsById,b.model.snapshot().rowsById);
  assert.deepEqual(a.positions(),seqs(0,99)); assert.deepEqual(b.positions(),seqs(100,199));
  assert.ok(a.patches.every(p=>p.modelId===a.model.snapshot().modelId && p.viewId===a.sample.viewId));
});

run('R7 close and reopen fence an old reply even if the transport ignores abort', async source => {
  const gate=deferred(); let held=false;
  const f=setup(source,{fetch:async (server,url,opts)=>{
    const response=await server.fetch(url,opts);
    return held?gate.promise.then(()=>response):response;
  }});
  await f.open(); held=true;
  const old=f.model.readPage(f.model.snapshot().next); await Promise.resolve();
  held=false;
  f.model.close(); await f.open(120,{navIntent:'new open'});
  const version=f.model.snapshot().version;
  gate.release(); await old;
  assert.deepEqual(f.positions(),seqs(120,219));
  assert.equal(f.model.snapshot().version,version);
  assert.equal(rowsPatch(f).navIntent,'new open');
  assert.equal(f.patches.find(p=>p.phase==='close').remove[0].reason,'close');
});

run('R8 stale epoch and stale binding responses cannot publish rows', async source => {
  const f=setup(source); await f.open();
  const raw=f.latestPage(), before=f.model.snapshot();
  for(const change of [{fileEpoch:'different_epoch'},{sessionRef:'different_session'}]) {
    f.server.plan({lane:'read',reply:{...raw,...change,events:f.sample.events.slice(100,200)}});
    await f.model.pageLater();
    assert.equal(f.model.snapshot().lastError.outcome,'changedBinding');
    assert.equal(f.model.snapshot().next,before.next);
    assert.deepEqual(f.positions(),seqs(0,99));
  }
});

test('R9 host generation observation is published without repairing or clearing the run', async () => {
  const f=setup('host-stored'); await f.open(0,{binding:{...f.binding,generation:1}});
  const raw=f.latestPage(), row=f.model.lookupRow(raw.events[0].rowId), revision=f.model.snapshot().bindingRevision;
  f.server.plan({lane:'read',reply:{...raw,generation:2,events:[],eventUpdates:[]}});
  await f.model.readPage(f.model.snapshot().delta,'delta');
  assert.equal(rowsPatch(f).observation.actualView.generation,2);
  assert.equal(f.model.snapshot().bindingRevision,revision);
  assert.equal(f.model.lookupRow(row.key),row); assert.deepEqual(f.positions(),seqs(0,99));
});

run('R10 background facts remain independent while a read is held; unpublished paint costs remain accounted', async source => {
  let holding=true;
  const f=setup(source,{anchorHost:{defer:()=>holding}}); await f.open();
  const raw=f.latestPage(), event=raw.events[0], row=f.model.lookupRow(event.rowId), target=f.model.snapshot().binding;
  const hold=f.server.plan({lane:'read',hold:true}), paging=f.model.pageLater();
  f.model.reconcile([{...event,text:'New saved factual observation'}],'summary',raw.fileEpoch);
  assert.equal(row.event.text,'New saved factual observation'); assert.equal(row.rendered.text,event.text);
  assert.equal(f.model.snapshot().binding,target); assert.deepEqual(f.positions(),seqs(0,99));
  assert.equal(f.model.snapshot().accounting.heldBytes,sized(event));
  holding=false;f.model.flushRepaints();
  f.server.release(hold); await paging;
  assert.deepEqual(f.positions(),seqs(0,199)); assert.equal(f.model.lookupRow(row.key),row);
});

run('R11 protected old payload is charged at the byte stop and release restores capacity', async source => {
  let protect=true;
  const f=setup(source,{rows:3,limits:{maxWindowBytes:3500},anchorHost:{capture:()=>({rowId:f.sample.events[0].rowId}),
    protected:key=>protect && key===f.sample.events[0].rowId, defer:key=>protect && key===f.sample.events[0].rowId}});
  f.model.setFollow(false,true); f.server.plan({lane:'read',short:1}); await f.open();
  const row=f.model.lookupRow(f.sample.events[0].rowId), prior=row.event, changed={...prior,text:'🌈'.repeat(95)};
  f.model.reconcile([changed],'summary');
  assert.equal(row.size,sized(prior)+sized(changed));
  const bytesBefore=f.model.snapshot().accounting.residentBytes;
  assert.throws(()=>f.model.reconcile([{...prior,text:'🌈'.repeat(350)}],'summary'),/last view retained/);
  assert.equal(f.model.snapshot().accounting.residentBytes,bytesBefore);
  assert.equal(row.event,changed); assert.equal(row.rendered,prior);
  protect=false; f.model.flushRepaints(); assert.equal(row.size,sized(changed)); assert.equal(row.rendered,changed);
});

run('R12 shipped Q1 retains 2,130 small rows including invisible boundaries', async source => {
  const f=setup(source,{rows:2130}); await f.open(); await f.model.pageLater({drain:true});
  assert.equal(f.model.snapshot().limits.maxResidentRows,null);
  assert.deepEqual(f.positions(),seqs(0,2129));
  assert.ok(f.model.lookupRow(f.sample.events[9].rowId));
  assert.ok(f.model.snapshot().accounting.residentBytes<DEFAULT_LIMITS.maxWindowBytes);
});

run('R13 injected row and byte bounds charge exact UTF-8 payloads and leave a reloadable far end', async source => {
  const f=setup(source,{rows:8,limits:{maxWindowBytes:5200,maxResidentRows:3}});
  f.server.plan({lane:'read',short:3}); await f.open(); const previous=f.model.snapshot().next;
  await f.model.pageLater({drain:true});
  const s=f.model.snapshot();
  assert.equal(s.accounting.residentBytes,[...s.rowsById.values()].reduce((sum,r)=>sum+sized(r.event),0));
  assert.ok(s.accounting.residentBytes<=5200); assert.ok(s.order.length<=3);
  assert.equal(s.coverage.hi,7); assert.ok(s.coverage.earlierKnown); assert.notEqual(previous,null);
  assert.deepEqual(f.positions(),seqs(s.coverage.lo,s.coverage.hi));
  assert.ok(f.patches.flatMap(p=>p.remove).some(r=>r.reason==='bound' && r.side==='head'));
  f.model.setFollow(false,true);
  await f.model.pageEarlier();
  assert.ok(f.model.snapshot().coverage.lo<s.coverage.lo);
  assert.ok(f.model.snapshot().coverage.newerKnown); assert.ok(f.model.snapshot().next);
});

run('R14 query aliases are the identical live objects and writes reach the model operation', async source => {
  const f=setup(source); await f.open();
  const {rowsById,order,pages}=f.model.snapshot(), row=f.model.lookupRow(order[0]);
  assert.equal(rowsById.get(row.key),row);
  const body={...row.event,text:'Updated through the model'};
  f.model.reconcile([body],'summary');
  assert.equal(f.model.snapshot().rowsById,rowsById); assert.equal(f.model.snapshot().order,order);
  assert.equal(f.model.snapshot().pages,pages); assert.equal(f.model.lookupRow(row.key),row); assert.equal(row.event,body);
});

test('CV-148 host newest row is resident while the metadata-only cursor is still pending', async () => {
  const f=setup('host-stored',{rows:6});
  await f.open();
  const raw=f.latestPage();
  f.server.plan({lane:'read',reply:{...raw,events:[],hasMore:true,rowsAhead:false,nextCursor:'metadata_tail'}});
  await f.model.readPage(raw.deltaCursor,'delta');
  assert.equal(f.model.snapshot().coverage.atEnd,true);
  assert.equal(f.model.snapshot().coverage.newerKnown,false);
  assert.equal(f.model.snapshot().next,'metadata_tail');
  assert.deepEqual(f.positions(),seqs(0,5));
});

run('U21 First bridges back, then Latest extends forward without replacing resident rows', async source => {
  const f=setup(source,{rows:305}); await f.open(110);
  const resident=f.model.lookupRow(f.sample.events[160].rowId);
  const first=await f.model.first();
  assert.equal(first.outcome,'landed');
  assert.equal(first.row.seq,0);
  assert.deepEqual(f.positions(),seqs(0,209));
  assert.equal(f.model.snapshot().follow.on,false);
  assert.equal((await f.model.latest()).outcome,'landed');
  assert.deepEqual(f.positions(),seqs(0,304));
  assert.equal(f.model.lookupRow(resident.key),resident);
  assert.equal(f.model.snapshot().follow.on,true);
  const reads=f.server.requests.length;
  assert.equal((await f.model.latest()).outcome,'landed');
  assert.equal((await f.model.first()).outcome,'landed');
  assert.equal(f.server.requests.length,reads);
});

test('U21 an exact miss never lands by sequence; a far key crosses several byte-short pages', async () => {
  const f=setup('history',{rows:135}); await f.open(0);
  const rows=f.sample.events, key=rows[125].star?.key || rows.slice(125).find(row=>row.star).star.key;
  for(let i=0;i<8;i++)f.server.plan({lane:'read',short:5});
  const r=await f.model.ensureRow({itemKey:key,seqHint:101});
  assert.equal(r.outcome,'landed');
  assert.equal(r.row,f.model.lookupItem(key));
  assert.ok(f.server.requests.length>5);
  assert.deepEqual(f.positions(),seqs(0,Math.min(134,104+5*Math.floor((r.row.seq-100)/5))));
  assert.equal((await f.model.ensureRow({rowId:'missing_uuid',seqHint:121})).outcome,'missing');
  assert.equal((await f.model.ensureRow({rowId:rows[121].rowId,seqHint:0})).row.seq,121);
});

test('CV-208 an item lookup keeps the oldest resident carrier through prepend and eviction', async () => {
  const key='shared message key';
  const f=setup('history',{rows:5,limits:{maxResidentRows:3},prepare:({events})=>{
    for(const row of events.slice(0,4))row.star={...row.star,key};
  }});
  await f.open(1);
  assert.equal(f.model.lookupItem(key).seq,2);
  await f.model.first();
  assert.equal(f.model.lookupItem(key).seq,0);
  await f.model.latest();
  assert.equal(f.model.lookupItem(key).seq,2);
  const reads=f.server.requests.length;
  assert.equal((await f.model.ensureRow({itemKey:key,seqHint:3})).row.seq,2);
  assert.equal(f.server.requests.length,reads);
});

test('U21 newer resident intent lands before the held older jump; the old read may still extend', async () => {
  const f=setup('history',{rows:240}); await f.open(0);
  const hold=f.server.plan({lane:'read',hold:true});
  const old=f.model.ensureRow({rowId:f.sample.events[224].rowId,seqHint:224});
  const fresh=await f.model.ensureRow({rowId:f.sample.events[41].rowId,seqHint:41});
  assert.equal(fresh.outcome,'landed');
  assert.equal(fresh.row.seq,41);
  f.server.release(hold);
  assert.equal((await old).outcome,'superseded');
  assert.deepEqual(f.positions(),seqs(0,199));
});

test('CV-219 an unrelated Earlier failure does not poison resident Latest; own failure or stall does', async () => {
  const point={rowId:'reading',part:'row',offset:9};
  const atEnd=setup('history',{rows:135}); await atEnd.open(100);
  atEnd.model.setFollow(false,true); atEnd.model.rememberReading(point);
  atEnd.server.plan({lane:'read',status:502,error:'Earlier failed'});
  await atEnd.model.pageEarlier();
  assert.ok(atEnd.model.snapshot().lastError);
  const reads=atEnd.server.requests.length;
  assert.equal((await atEnd.model.latest()).outcome,'landed');
  assert.equal(atEnd.server.requests.length,reads);
  assert.equal(atEnd.model.snapshot().follow.on,true);

  const f=setup('history',{rows:135}); await f.open(0);
  const page=f.latestPage();
  f.model.setFollow(false,true); f.model.rememberReading(point);
  f.server.plan({lane:'read',status:502,error:'Latest failed'});
  assert.equal((await f.model.latest()).outcome,'unavailable');
  assert.equal(f.model.snapshot().reading,point);
  f.server.plan({lane:'read',reply:{...page,events:[],hasMore:true,nextCursor:f.model.snapshot().next}});
  assert.equal((await f.model.latest()).outcome,'unavailable');
  assert.equal(f.model.snapshot().status,'partial');
  assert.equal(f.model.snapshot().reading,point);
  assert.equal(f.model.snapshot().follow.on,false);
  assert.deepEqual(f.positions(),seqs(0,99));
});

test('CV-211 an Earlier parked behind a read cannot start after its permission is withdrawn', async () => {
  const f=setup('history',{rows:240}); await f.open(100);
  const hold=f.server.plan({lane:'read',hold:true}), later=f.model.pageLater();
  let allowed=true;
  const earlier=f.model.pageEarlier({active:()=>allowed});
  allowed=false;
  f.server.release(hold);
  assert.equal(await later,40);
  assert.equal(await earlier,0);
  assert.equal(f.server.requests.length,2);
  assert.deepEqual(f.positions(),seqs(100,239));
});

test('CV-213 bound eviction uses the remembered point without geometry, then the deliberate destination', async () => {
  const f=setup('history',{rows:8,limits:{maxResidentRows:3},anchorHost:{capture:()=>null}});
  f.server.plan({lane:'read',short:3});await f.open(0);
  const row=f.model.lookupRow(f.sample.events[0].rowId);
  f.model.setFollow(false,true);
  f.model.rememberReading({rowId:row.key,offset:10});
  await f.model.pageLater();
  assert.equal(f.model.lookupRow(row.key),row,'without fresh geometry the reading row is retained');
  assert.deepEqual(f.positions(),seqs(0,2));
  assert.equal(f.model.snapshot().coverage.newerKnown,true);
  const landing=await f.model.ensureRow({rowId:f.sample.events[7].rowId,seqHint:7});
  assert.equal(landing.row?.seq,7);
  assert.deepEqual(f.positions(),seqs(5,7));
  assert.equal(f.model.snapshot().coverage.earlierKnown,true);
});

test('U21 a position-only turn is exact in its captured epoch, not a row in a replacement epoch', async () => {
  const f=setup('history',{rows:210});await f.open(0);
  const result=await f.model.ensureRow({rowId:{seq:143},seqHint:143,epoch:f.model.snapshot().epoch});
  assert.equal(result.outcome,'landed');assert.equal(result.row.seq,143);
  const before=f.server.requests.length;
  assert.equal((await f.model.ensureRow({rowId:{seq:143},seqHint:143,epoch:'retired_epoch'})).outcome,'unavailable');
  assert.equal(f.server.requests.length,before);
});

test('Chain 2 W1 split History turns stay distinct and reachable in both directions', async t => {
  for (const [route, first] of [['one forward page', 98], ['forward and pageLater across a seam', 99],
    ['Latest drain across a seam', 99], ['one newest page on open', 200], ['pageEarlier with the later part resident first', 199]]) {
    await t.test(route, async () => {
      const positions = [first, first + 1], texts = ['Before the tool result', 'After the tool result'];
      const f = setup('history', {rows:300, prepare:sample => {
        for (const [i, seq] of positions.entries()) Object.assign(sample.events[seq], {
          kind:'assistant', originKind:'assistant', isMeta:false, receipt:null,
          text:texts[i], textBytes:bytes(texts[i]), aliases:['msg_split_reply'],
          prose:{availability:'stored', hasProse:true}, semanticKind:'assistant',
        });
      }});
      const {model} = f, parts = positions.map(seq => f.sample.events[seq]);
      const byRef = () => parts.map(part => {
        const row = model.lookupRow(part.recordRef);
        return [row?.seq, row?.event.text];
      });
      if (route.startsWith('one newest') || route.startsWith('pageEarlier')) {
        await f.open('latest');
        assert.equal(model.lookupRow(parts[1].recordRef)?.event.text, texts[1], 'the newest page has the later part');
        if (first < 200) assert.equal(model.lookupRow(parts[0].recordRef), undefined, 'only the later part is resident yet');
        assert.equal(model.snapshot().coverage.hi, 299, 'newest-page open reaches the real tail');
        await model.pageEarlier();
        await model.pageEarlier();
      } else {
        await f.open();
        if (route.startsWith('Latest')) await model.pageLater({drain:true, mode:'latest'});
        else {
          await model.readPage(model.snapshot().next, 'forward');
          await model.pageLater();
        }
      }
      const {coverage, dropped, lastError} = model.snapshot();
      const stalled = f.patches.some(patch => patch.phase === 'stalled');
      assert.deepEqual({lo:coverage.lo, hi:coverage.hi, parts:byRef()},
        {lo:0, hi:299, parts:positions.map((seq, i) => [seq, texts[i]])},
        `History run: stalled=${stalled}, dropped=${dropped}, newerKnown=${coverage.newerKnown}`);
      assert.deepEqual(f.positions(), seqs(0, 299));
      assert.deepEqual(coverage, {lo:0, hi:299, atStart:true, atEnd:true, earlierKnown:false, newerKnown:false});
      assert.equal(dropped, false);
      assert.equal(stalled, false);
      assert.equal(lastError, null);
      assert.ok(f.patches.every(patch => patch.phase !== 'error'));
      for (const part of parts) {
        assert.equal(model.lookupRow(part.rowId), model.lookupRow(part.recordRef));
        assert.equal(model.lookupRow(part.rowId).event.rowId, part.rowId);
      }
    });
  }
  await t.test('a link to an established exact name still rekeys the same row', async () => {
    const {model, sample, open} = setup('history', {rows:2});
    await open();
    const original = sample.events[0], row = model.lookupRow(original.rowId);
    const rekey = {...original, uuid:'new_native', rowId:'new_row', recordRef:'new_ref', aliases:[original.recordRef]};
    model.reconcile([rekey], 'summary');
    assert.equal(model.lookupRow(rekey.rowId), row);
    assert.equal(model.lookupRow(rekey.recordRef), row);
    model.reconcile([{...original, uuid:'replayed_native', rowId:'replayed_row', text:'Updated by the original exact ref'}], 'summary');
    assert.equal(model.lookupRow(rekey.recordRef), row);
    assert.equal(row.event.text, 'Updated by the original exact ref');
    assert.equal(model.snapshot().order.length, 2);
  });
});

test('W1 stamped native task rows stay distinct and reachable through every host read path', async t => {
  for (const route of ['forward and pageLater', 'Latest drain', 'Following delta', 'pageEarlier']) {
    await t.test(route, async () => {
      const stamp = 'task:doorbell';
      const tasks = [98, 150].map((seq, i) => {
        const generation = i + 1;
        return {seq, kind:'task', scope:'main', generation, uuid:stamp, rowId:stamp,
          recordRef:'task_record_' + generation, status:'task_notification', calls:[], thinking:[],
          text:'Doorbell task observation in generation ' + generation, time:1731000000 + seq};
      });
      const f = setup('host-stored', {rows:300, prepare:sample => {
        for (const task of tasks) sample.events[task.seq] = task;
      }});
      const {model} = f;
      if (route === 'pageEarlier') {
        await f.open('latest');
        await model.pageEarlier();
        await model.pageEarlier();
      } else {
        await f.open();
        if (route === 'Latest drain') {
          await model.pageLater({drain:true, mode:'latest'});
        } else if (route === 'Following delta') {
          await model.readPage(model.snapshot().delta, 'delta');
          await model.readPage(model.snapshot().delta, 'delta');
        } else {
          await model.readPage(model.snapshot().next, 'forward');
          await model.pageLater();
        }
      }
      const {coverage, dropped, status, lastError, order} = model.snapshot();
      const residentTasks = order.map(key => model.lookupRow(key)).filter(row => row.event.kind === 'task');
      const stalled = f.patches.some(patch => patch.phase === 'stalled');
      assert.deepEqual({lo:coverage.lo, hi:coverage.hi, tasks:residentTasks.map(row => [row.seq, row.event.seq, row.event.text])},
        {lo:0, hi:299, tasks:tasks.map(task => [task.seq, task.seq, task.text])},
        `host run: stalled=${stalled}, dropped=${dropped}, newerKnown=${coverage.newerKnown}, status=${status}`);
      assert.deepEqual(f.positions(), seqs(0, 299));
      assert.deepEqual(coverage, {lo:0, hi:299, atStart:true, atEnd:true, earlierKnown:false, newerKnown:false});
      assert.equal(dropped, false);
      assert.equal(stalled, false);
      assert.equal(lastError, null);
      assert.equal(model.lookupRow(stamp), undefined, 'the shared wire stamp does not address either task');
      for (const [i, task] of tasks.entries()) {
        const row = residentTasks[i];
        assert.equal(model.lookupRow(task.recordRef), row);
        assert.equal(row.event.rowId, stamp, 'the event keeps its wire facts');
        const text = 'Updated ' + task.text;
        const recordRef = task.recordRef + '_rekeyed', alias = task.recordRef + '_alias';
        model.reconcile([], 'delta', undefined, {replacements:[{...task, text, recordRef, aliases:[alias, stamp]}]});
        assert.equal(model.lookupRow(task.recordRef), row);
        assert.equal(model.lookupRow(recordRef), row);
        assert.equal(model.lookupRow(alias), row);
        assert.equal(row.event.text, text);
        assert.equal(model.lookupRow(stamp), undefined, 'an alias cannot reintroduce the shared wire stamp');
      }
      assert.throws(() => model.reconcile([{...tasks[1], recordRef:tasks[0].recordRef}], 'delta'),
        {code:409, message:'conflicting event identity; reload/reselect'});
      assert.deepEqual(f.positions(), seqs(0, 299));
      assert.deepEqual(residentTasks.map(row => row.event.text), tasks.map(task => 'Updated ' + task.text));
    });
  }
});

test('desktop ownership: old paging, reconcile, placement and trim bodies and test source rewrites are unreachable', () => {
  const sessions=fs.readFileSync(path.join(__dirname,'../static/sessions.js'),'utf8');
  assert.doesNotMatch(sessions,/\b(?:firstCursor|function (?:placeNew|trim|pageWhenIdle|summaryUpdates|olderBySeq))\b/);
  for(const name of ['page','reconcile']){
    const body=sessions.split('function '+name+'(')[1]?.split('\n    }')[0];
    assert.match(body,/return .*model\.(?:readPage|reconcile)\(/,name);
    assert.doesNotMatch(body,/\b(?:await|for|while|fetch|setTimeout)\b/,name);
  }
  const names='rows|identities|order|used|pages|pageAt|delta|next|rowsAhead|indexingContinuation|epoch|tailEvicted|dropped';
  assert.doesNotMatch(sessions,new RegExp('state\\.(?:'+names+')\\s*(?:=(?!=)|[+-]{2}|[+-]=|\\.(?:set|add|delete|clear|splice|push|pop|shift|unshift)\\()'));
  for(const file of fs.readdirSync(__dirname).filter(file=>/\.(?:cjs|js|html)$/.test(file))){
    if(file==='conversation.test.cjs')continue;
    assert.doesNotMatch(fs.readFileSync(path.join(__dirname,file),'utf8'),/\.replace\([^;\n]*['"]WINDOW_EVENTS\s*=/,file);
  }
});
