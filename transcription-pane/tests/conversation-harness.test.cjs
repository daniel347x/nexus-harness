const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const {SOURCES,makeReader,makeClock,runTrace,observePresenter,makeScaleFixture,makeLibraryFixture,makeStorage,hashFixture,bytes} = require('./conversation-harness.cjs');
const manifest = require('./fixtures/conversation/manifest.json');
const traces = require('./fixtures/conversation/traces.json');

test('C13 deterministic clock orders held timers and microtasks without real waiting', async () => {
  const clock=makeClock({now:1000}),seen=[];
  const repeat=clock.setInterval(()=>seen.push(['interval',clock.now()]),10);
  clock.setTimeout(()=>{seen.push(['timeout',clock.now()]);queueMicrotask(()=>seen.push(['microtask',clock.now()]));},10);
  const cancelled=clock.setTimeout(()=>assert.fail('cancelled timer ran'),5);clock.clearTimeout(cancelled);
  await clock.advance(20);clock.clearInterval(repeat);
  assert.deepEqual(seen,[['interval',1010],['timeout',1010],['microtask',1010],['interval',1020]]);
  assert.equal(new clock.Date().getTime(),1020);assert.equal(clock.performance.now(),20);assert.equal(clock.pending().length,0);
  await assert.rejects(clock.advance(-1),/nonnegative/);
});

test('C13 all four fixture sources have distinct native identities and reproducible real-scale hashes/accounting', async () => {
  const hashes=new Set();
  for(const source of SOURCES)for(const scale of manifest.scales){
    const fixture=makeScaleFixture({source,...scale}),again=makeScaleFixture({source,...scale});
    const hash=await hashFixture(fixture);assert.equal(hash,await hashFixture(again));hashes.add(hash);
    assert.equal(fixture.events.length,scale.rows);
    assert.equal(fixture.accountedBytes,fixture.events.reduce((n,e)=>n+2*bytes(e),0));
    assert.ok(Math.abs(fixture.accountedBytes-scale.accountedBytes)<scale.rows*10,JSON.stringify({source,scale,actual:fixture.accountedBytes}));
    assert.equal(new Set(fixture.events.map(e=>e.uuid)).size,scale.rows);
    assert.ok(fixture.events.some(e=>e.calls.length));assert.ok(fixture.events.some(e=>e.thinking.length));
    assert.ok(fixture.events.some(e=>e.kind==='result'));assert.ok(fixture.events.some(e=>e.isMeta));
    assert.ok(fixture.events.filter(e=>e.star).every(e=>e.star.key.startsWith('item:'+fixture.sessionKey+'@')));
  }
  assert.equal(hashes.size,12);
});

test('C13 Library scale includes retained notes, long exact words and SHA-named evidence, never a real Library path', async () => {
  for(const count of manifest.libraryCounts){
    const library=await makeLibraryFixture({count});assert.equal(Object.keys(library.entries).length,count);
    assert.ok(Object.values(library.entries).some(e=>e.note.length>10000&&!e.starred));
    for(const [hash,body]of Object.entries(library.bodies))assert.equal(hash,await hashFixture(body));
  }
});

test('C13 held reads snapshot request-time bytes, release out of order, and errors never look like empty', async () => {
  const clock=makeClock(),fixture=makeScaleFixture({rows:12}),reader=makeReader({fixtures:[fixture],clock});
  const host=reader.actor('desktop','tab-A'),phone=reader.actor('phone','tab-B'),route='/api/claude/events?sessionRef='+fixture.descriptor.sessionRef;
  reader.plan({id:'old',lane:'read',hold:true});const old=host.fetch(route);
  reader.change(fixture.source,{finalize:[{uuid:fixture.events[1].uuid,text:'New exact words'}]});
  reader.plan({id:'new',lane:'read',hold:true});const fresh=phone.fetch(route);
  reader.release('new');assert.equal((await(await fresh).json()).events[1].text,'New exact words');
  reader.release('old');assert.equal((await(await old).json()).events[1].text,fixture.events[1].text);
  assert.deepEqual(reader.receipts.map(r=>r.request),['request_2','request_1']);
  reader.plan({lane:'read',error:'offline fixture'});const error=await host.fetch(route),body=await error.json();
  assert.equal(error.status,503);assert.equal(body.status,'unavailable');assert.equal(body.events,undefined);
  reader.plan({lane:'read',fail:'network loss'});await assert.rejects(phone.fetch(route),/network loss/);
});

test('C13 short/partial pages, epoch/generation, insertion/deletion/finalization are fixture data events only', async () => {
  const fixture=makeScaleFixture({rows:120}),reader=makeReader({fixtures:[fixture]}),route='/api/claude/events?sessionRef='+fixture.descriptor.sessionRef+'&fromSeq=0';
  reader.plan({lane:'read',short:7,partial:true});const page=await(await reader.fetch(route)).json();
  assert.equal(page.events.length,7);assert.equal(page.status,'indexing');assert.equal(page.hasMore,true);
  const renewed=reader.renew(fixture.source,{generation:2});assert.equal(renewed.generation,2);assert.notEqual(renewed.epoch,fixture.epoch);
  const stale=await reader.fetch(route+'&fileEpoch='+fixture.epoch);assert.equal(stale.status,409);
  const inserted={...fixture.events[0],uuid:'inserted_native',recordRef:'inserted_record'};
  reader.change(fixture.source,{insert:[{at:1,event:inserted}],remove:[fixture.events[2].uuid],finalize:[{uuid:fixture.events[3].uuid,text:'Final exact words',partial:true}]});
  const f=reader.datasets.get(fixture.source);assert.equal(f.events[1].uuid,'inserted_native');assert.equal(f.events[3].text,'Final exact words');assert.equal(f.events[3].partial,false);
  assert.equal(f.events.length,120);assert.deepEqual(f.events.map(e=>e.seq),Array.from({length:120},(_,i)=>i));
});

test('C13 native transcript default starts at zero, while an explicit position and opaque cursor keep their native meaning', async () => {
  // ClaudeReader.events starts at fromSeq or 0; host/OpenCode/History default tail reads are different.
  const fixture=makeScaleFixture({source:'host-replay',rows:531}),reader=makeReader({fixtures:[fixture]}),
    route='/api/claude/events?sessionRef='+fixture.descriptor.sessionRef+'&scopeRef='+fixture.descriptor.scopeRef;
  const first=await(await reader.fetch(route)).json();
  assert.deepEqual(first.events.map(e=>e.seq),Array.from({length:100},(_,i)=>i));
  const next=await(await reader.fetch(route+'&cursor='+first.nextCursor)).json();
  assert.equal(next.events[0].seq,100);
  const positioned=await(await reader.fetch(route+'&fromSeq=431')).json();
  assert.equal(positioned.events[0].seq,431);assert.equal(positioned.hasMore,false);
  for(const source of ['host-stored','opencode','history']){
    const f=makeScaleFixture({source,rows:531}),r=makeReader({fixtures:[f]});
    const url=source==='history'?'/api/history/events?key='+f.sessionKey:source==='opencode'?'/api/opencode/events?id='+f.descriptor.id:
      '/api/claude/events?sessionRef='+f.descriptor.sessionRef;
    assert.equal((await(await r.fetch(url)).json()).events[0].seq,431,source+' keeps its existing tail default');
  }
});

test('C13 ACK can be committed then lost; the next read sees exact captured-owner words', async () => {
  const fixture=makeScaleFixture(),library=await makeLibraryFixture({count:2,fixture}),reader=makeReader({fixtures:[fixture],library});
  const key=Object.keys(library.entries)[0];reader.plan({id:'lost',lane:'ack',hold:true});
  const pending=reader.actor('desktop','A').fetch('/api/item-stars',{method:'POST',body:JSON.stringify({key,note:'Exact submitted note'})});
  assert.equal(reader.library.entries[key].note,'Exact submitted note');assert.equal(reader.mutations[0].body.key,key);
  reader.release('lost',{fail:'lost ACK'});await assert.rejects(pending,/lost ACK/);
  assert.equal((await(await reader.actor('phone','B').fetch('/api/item-stars')).json()).entries[key].note,'Exact submitted note');
});

test('C13 item note applies exact text and refuses a non-string note body', async () => {
  const fixture=makeScaleFixture(),library=await makeLibraryFixture({count:2,fixture}),reader=makeReader({fixtures:[fixture],library});
  const key=Object.keys(library.entries)[0], other=Object.keys(library.entries)[1];
  const applied=await(await reader.fetch('/api/item-stars',{method:'POST',body:JSON.stringify({schemaVersion:1,key,text:'Exact modern words',base:'prior',operationId:'op-1'})})).json();
  assert.equal(applied.outcome,'applied');assert.equal(applied.current,'Exact modern words');
  assert.equal(reader.library.entries[key].note,'Exact modern words');
  assert.equal(reader.library.entries[other].note,library.entries[other].note);
  const refused=await reader.fetch('/api/item-stars',{method:'POST',body:JSON.stringify({key,text:12})});
  assert.equal(refused.status,400);assert.match((await refused.json()).error,/must be a string/);
  assert.equal(reader.library.entries[key].note,'Exact modern words');
  const cleared=await(await reader.fetch('/api/item-stars',{method:'POST',body:JSON.stringify({key,text:''})})).json();
  assert.equal(cleared.current,'');assert.equal(reader.library.entries[key].note,undefined);
});

test('C13 isolated origin and closed transport cannot reach live pane/provider or an unmodelled route', async () => {
  assert.throws(()=>makeReader({origin:'http://127.0.0.1:9911'}),/fixture origin/);
  const reader=makeReader();
  for(const route of ['http://127.0.0.1:9911/api/claude/events','http://127.0.0.1:9899/','https://provider.invalid/call','/api/not-modelled'])await assert.rejects(reader.fetch(route),/No live transport/);
});

test('C13 observer rejects a dropped row, changed conversation, changed words and false-empty error', () => {
  // These are corruption samples for the observer, not a replacement conversation presenter.
  const snapshot={viewId:'host-stored:A',rows:[{rowId:'native_1',sourceText:'Exact words',nodeId:'node_1'}],coverage:{lo:0,hi:0},status:'ok',error:null};
  const observe=value=>observePresenter({id:'corruption-sample',snapshot:()=>value},{viewId:snapshot.viewId,rowIds:['native_1'],words:{native_1:'Exact words'},coverage:{lo:0,hi:0}});
  assert.equal(observe(snapshot).passed,true);
  for(const corrupt of [{...snapshot,rows:[]},{...snapshot,viewId:'wrong:B'},
    {...snapshot,rows:[{...snapshot.rows[0],sourceText:'silently replaced'}]}, {...snapshot,status:'empty',error:'reader unavailable'}])assert.equal(observe(corrupt).passed,false);
});

test('C13 same driver sends identical actions to both device adapters and preserves concurrent actor order', async () => {
  const reader=makeReader(),clock=makeClock(),seen={desktop:[],phone:[]};
  const adapters=Object.keys(seen).map(id=>({id,dispatch:async action=>seen[id].push(action.type),snapshot:()=>({viewId:'fixture',rows:[],status:'ok'})}));
  const result=await runTrace({trace:[...traces.common,{type:'observe',expect:{all:{viewId:'fixture'}}}],presenters:adapters,reader,clock});
  assert.deepEqual(seen.desktop,seen.phone);assert.deepEqual(seen.desktop,traces.common.map(a=>a.type));assert.equal(result.passed,true);
  const calls=[];let resolve;
  const actor={id:'held',dispatch:action=>action.type==='open'?new Promise(r=>resolve=r):calls.push(action.type),snapshot:()=>({rows:[]})};
  await runTrace({trace:[{type:'open',await:false,id:'open'},{type:'draft'},{type:'release'}].slice(0,2),presenters:[actor],reader,clock});
  assert.deepEqual(calls,['draft']);resolve();
});

test('C13 storage quota failure preserves prior exact words and reports no successful write', () => {
  const store=makeStorage({draft:'Exact prior words'});store.fail();assert.throws(()=>store.setItem('draft','replacement'),/quota/);
  assert.equal(store.getItem('draft'),'Exact prior words');assert.equal(store.log.length,0);
  store.recover();store.setItem('draft','New owned words');assert.equal(store.snapshot().entries.draft,'New owned words');
});

test('C13 new path never source-rewrites production assets and leaves four legacy seams explicitly transitional', () => {
  const harness=fs.readFileSync(path.join(__dirname,'conversation-harness.cjs'),'utf8');
  assert.doesNotMatch(harness,/WINDOW_EVENTS\s*=|\.replace\([^\n]*(?:WINDOW_|phoneManager|createClaudeHistory)/);
  for(const name of ['claude-history-gap','claude-sessions','claude-live-sessions','opencode-conversations']){
    // U20 closes the four transitional row-limit seams; each former rewrite now injects the limit.
    const fixture=fs.readFileSync(path.join(__dirname,name+'.test.cjs'),'utf8');
    assert.doesNotMatch(fixture,/shipped\.replace\(|WINDOW_EVENTS\s*=/,name);
    assert.match(fixture,/opcClaudeHistory\.create\(doc,\{limits\}\)/,name);
  }
});
