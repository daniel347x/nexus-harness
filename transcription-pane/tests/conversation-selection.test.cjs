/* U23 acceptance for the actual selection owner. Product base: cf700978.
 * Missing-module assertions live inside each test, so the runner retains every
 * test name at the base. Dependency actors supply protocol replies, not policy.
 */
'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const H = require('./conversation-harness.cjs');

const MODULE = path.join(__dirname, '../static/conversation-selection.js');
const UUID_A = '11111111-1111-4111-8111-111111111111';
const UUID_B = '22222222-2222-4222-8222-222222222222';
const copy = value => JSON.parse(JSON.stringify(value));
const task = () => new Promise(resolve => setImmediate(resolve));
function actual() {
  assert.ok(fs.existsSync(MODULE),
    'U23 selection module is absent at the product base: conversation-selection.js');
  return require(MODULE);
}
function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return {promise, resolve, reject};
}
function target(which = 'A', {resident = true, role = 'Manager', scope = 'main'} = {}) {
  const uuid = which === 'A' ? UUID_A : UUID_B;
  const sessionKey = 'claude:cc-' + uuid;
  const session = {uuid, executionId:'cc-' + uuid, source:'host', role,
    roleSource:'host', title:'Conversation ' + which, program:which === 'A' ? 'AAAA11' : 'BBBB22'};
  return {projection:'host', sessionKey, scope, leaf:null,
    viewId:'host:' + sessionKey + ':' + scope + ':',
    ...(resident ? {session, facts:session} : {})};
}
function replyFor(t, extra = {}) {
  return {outcome:'ok', error:null,
    binding:{projection:t.projection, sessionKey:t.sessionKey, sessionRef:'fresh_' + t.sessionKey,
      scopeRef:'scope_' + t.scope, generation:2, fileEpoch:null, leaf:null},
    descriptor:{viewId:t.viewId, sessionKey:t.sessionKey,
      roleFacts:{role:'Manager', provenance:'host', isManager:true, isMain:t.scope === 'main'},
      program:'FRESH1', title:'Recorded conversation', label:'Recorded label', ...extra}};
}
function rig(overrides = {}) {
  const api = actual(), events = [];
  let now = 100;
  const owner = api.createConversationSelection({
    clock:{now:() => now},
    resolveBinding:async (identity, scope) => {
      events.push({type:'resolve', identity:copy(identity), scope:copy(scope)});
      return replyFor({...identity, ...scope, viewId:api.viewIdOf({...identity, ...scope})});
    },
    present:p => { events.push({type:'present', ...p}); return {outcome:'attached'}; },
    targetOwner:{
      choose:p => events.push({type:'choose', ...p}),
      settle:p => events.push({type:'settle', ...p}),
    },
    ...overrides,
  });
  return {api, owner, events, at:value => { now = value; }};
}

test('U23-P1 · identity grammar is the server descriptor grammar', () => {
  const {viewIdOf} = actual();
  for (const projection of ['host', 'native', 'opencode', 'history']) {
    const sessionKey = projection === 'opencode' ? 'opencode:ses_recorded0001' : 'claude:cc-' + UUID_A;
    assert.equal(viewIdOf({projection, sessionKey, scope:'named scope', leaf:'leaf-1'}),
      projection + ':' + sessionKey + ':named scope:leaf-1');
    assert.equal(viewIdOf({projection, sessionKey}), projection + ':' + sessionKey + '::');
  }
  for (const identity of [{}, {projection:'host'}, {projection:'', sessionKey:'x'},
    {projection:'host', sessionKey:''}, {projection:1, sessionKey:'x'},
    {projection:'host', sessionKey:null}]) assert.equal(viewIdOf(identity), null);
});

test('U23-P1 · recorded role precedence never consults labels or Send claims', () => {
  const {roleFactsOf} = actual();
  const cases = [
    [{roleFacts:{role:'worker', provenance:'binding', isMain:false}, role:'Manager'}, 'worker', 'binding', false, false],
    [{roleFacts:{role:'unknown'}, role:'Manager', roleSource:'host'}, 'Manager', 'host', true, true],
    [{role:'worker', displayRole:'manager', ocRole:'manager', kind:'manager'}, 'worker', 'role', false, true],
    [{role:'unknown', displayRole:'manager'}, 'manager', 'displayRole', true, true],
    [{role:'', displayRole:'unknown', ocRole:'MANAGER'}, 'MANAGER', 'ocRole', true, true],
    [{kind:'manager'}, 'manager', 'kind', true, true],
    [{role:'Manager', roleSource:'recorded registry'}, 'Manager', 'recorded registry', true, true],
    [{role:'Manager', agentId:'child', scopeLabel:'agent:child'}, 'subagent', 'role', false, false],
    [{role:'SUBAGENT', scopeLabel:'agent:child'}, 'subagent', 'role', false, false],
    [{role:'conductor', scopeLabel:'named'}, 'conductor', 'role', false, false],
    [{title:'Manager-Session-901', label:'Manager', sessionLabel:'Manager-Session-901',
      manager:true, managerClaim:'row', targetRef:'target', capabilities:{send:true},
      generation:17, className:'manager'}, 'unknown', null, false, true],
  ];
  for (const [facts, role, provenance, isManager, isMain] of cases) {
    const before = copy(facts);
    assert.deepEqual(roleFactsOf(facts), {role, provenance, isManager, isMain});
    assert.deepEqual(facts, before, 'Reading recorded facts does not rewrite its row');
  }
  for (const facts of [null, undefined, false, 0, 'Manager'])
    assert.deepEqual(roleFactsOf(facts),
      {role:'unknown', provenance:null, isManager:false, isMain:false});
});

test('U23-P1 · an explicit server isMain false survives describe', () => {
  const {roleFactsOf, describe} = actual();
  const descriptor = {viewId:'native:claude:cc-' + UUID_A + ':agent:x:',
    sessionKey:'claude:cc-' + UUID_A + '/agent-x',
    roleFacts:{role:'subagent', provenance:'host', isManager:true, isMain:false},
    program:'ABC123', title:'Recorded child', label:'Child'};
  assert.equal(roleFactsOf({roleFacts:descriptor.roleFacts}).isMain, false);
  const result = describe({descriptor}, target());
  assert.deepEqual(result, {...descriptor,
    roleFacts:{role:'subagent', provenance:'host', isManager:false, isMain:false}});
  assert.deepEqual(descriptor.roleFacts,
    {role:'subagent', provenance:'host', isManager:true, isMain:false});
});

test('U23-P1 · row descriptors carry program title and display-only label', () => {
  const {describe} = actual(), identity = target('A', {scope:'named'});
  const facts = {role:'Manager', roleSource:'host', program:'ABC123', title:'Recorded title', label:'Session'};
  assert.deepEqual(describe(facts, identity), {viewId:identity.viewId, sessionKey:identity.sessionKey,
    roleFacts:{role:'Manager', provenance:'host', isManager:true, isMain:true},
    program:'ABC123', title:'Recorded title', label:'Session'});
  for (const program of [null, '', 'abc123', 'ABC1234', 'program:ABC123'])
    assert.equal(describe({...facts, program}, identity).program, null);
  const unknown = describe({title:'Manager', label:'Manager'}, identity);
  assert.equal(unknown.roleFacts.isManager, false);
  assert.equal(unknown.title, 'Manager');
  assert.equal(unknown.label, 'Manager');
});

test('U23-P1 · informative renewal facts replace without erasing known facts', () => {
  const {mergeDescriptor} = actual(), t = target();
  const old = replyFor(t).descriptor;
  const fresh = {...old, roleFacts:{role:'worker', provenance:'host', isManager:false, isMain:true},
    program:'BBBB22', title:'Fresh recorded title', label:'Fresh label', viewId:t.viewId + 'fresh'};
  const before = copy(old), merged = mergeDescriptor(old, fresh);
  assert.deepEqual(merged, fresh);
  assert.notEqual(merged, old);
  assert.notEqual(merged, fresh);
  assert.deepEqual(old, before);
  const uninformative = {sessionKey:t.sessionKey, viewId:null,
    roleFacts:{role:'unknown', provenance:null, isManager:false, isMain:false},
    program:null, title:UUID_A, label:''};
  assert.deepEqual(mergeDescriptor(old, uninformative), old);
  const oc = {...old, sessionKey:'opencode:ses_recorded0001'};
  assert.equal(mergeDescriptor(oc, {...uninformative, sessionKey:oc.sessionKey,
    title:'recorded0001'}).title, old.title);
});

test('U23-P1 · descriptor merge handles labels identities and nulls explicitly', () => {
  const {mergeDescriptor} = actual(), old = replyFor(target()).descriptor;
  const fresh = replyFor(target('B'), {title:'Only B facts'}).descriptor;
  assert.deepEqual(mergeDescriptor(old, fresh), fresh);
  assert.notEqual(mergeDescriptor(old, fresh), fresh, 'A different identity returns a fresh copy');
  assert.equal(mergeDescriptor(old, {...old, label:'A new label'}).label, 'A new label');
  assert.equal(mergeDescriptor({...old, sessionKey:null}, {...old}).sessionKey, old.sessionKey);
  assert.deepEqual(mergeDescriptor(null, old), old);
  assert.deepEqual(mergeDescriptor(old, null), old);
  assert.notEqual(mergeDescriptor(null, old), old);
  assert.notEqual(mergeDescriptor(old, null), old);
  assert.equal(mergeDescriptor(null, null), null);
});

test('U23-P1 · browser and CommonJS exports are the same pure surface', () => {
  const api = actual(), context = {};
  for (const name of ['document', 'localStorage', 'sessionStorage', 'fetch', 'setTimeout'])
    Object.defineProperty(context, name, {get() { throw Error('Selection unexpectedly read ' + name); }});
  vm.runInNewContext(fs.readFileSync(MODULE, 'utf8'), context, {filename:MODULE});
  for (const name of ['viewIdOf', 'roleFactsOf', 'describe', 'mergeDescriptor']) {
    assert.equal(typeof api[name], 'function');
    assert.equal(typeof context.opcConversationSelection[name], 'function');
  }
  assert.equal(context.opcConversationSelection.viewIdOf(target()), target().viewId);
});

test('U23-P2 · begin is synchronous and object identity owns currentness', () => {
  const {owner, at} = rig(), a = target(), b = target('B');
  const first = owner.begin('view', a);
  assert.deepEqual(first, {id:1, kind:'view', viewId:a.viewId, at:100});
  at(101);
  const second = owner.begin('show', b);
  assert.deepEqual(second, {id:2, kind:'show', viewId:b.viewId, at:101});
  assert.equal(owner.current(first), false);
  assert.equal(owner.current(second), true);
  assert.equal(owner.current({...second}), false);
  const snap = owner.snapshot();
  assert.equal(snap.intent, second);
  assert.equal(snap.lastPressAt, 101);
  assert.equal(snap.selectionRevision, 0);
  assert.equal(snap.destination, null);
  assert.deepEqual(snap.attached, []);
});

test('U23-P2 · manager choice publishes in the press task after the open prefix', async () => {
  const hold = deferred(), calls = [], t = target();
  const {owner} = rig({
    present:p => { calls.push(['present', p]); return hold.promise; },
    targetOwner:{choose:p => calls.push(['choose', p]), settle:p => calls.push(['settle', p])},
  });
  const pending = owner.chooseManager(t);
  assert.deepEqual(calls.map(([kind]) => kind), ['present', 'choose']);
  assert.equal(calls[0][1].phase, 'open');
  assert.equal(calls[1][1].selectionRevision, 1);
  assert.equal(owner.snapshot().destination, t);
  assert.equal(owner.snapshot().selectionRevision, 1);
  hold.resolve({outcome:'attached'});
  assert.equal((await pending).outcome, 'attached');
  assert.deepEqual(calls.map(([kind]) => kind), ['present', 'choose', 'settle']);
});

test('U23-P2 · read-only view and Show never choose a destination or revision', async () => {
  const {owner, events} = rig(), a = target(), b = target('B');
  await owner.chooseManager(a);
  const destination = owner.snapshot().destination, revision = owner.snapshot().selectionRevision;
  const before = events.filter(event => event.type === 'choose').length;
  await owner.browseReadOnly(b);
  await owner.showItem({resident:() => ({key:'resident'}), land:() => true});
  assert.equal(owner.snapshot().destination, destination);
  assert.equal(owner.snapshot().selectionRevision, revision);
  assert.equal(events.filter(event => event.type === 'choose').length, before);
  assert.equal(events.filter(event => event.type === 'present').at(-1).readOnly, true);
});

test('U23-P2 · stale supplied intents stop before every entry side effect', async () => {
  const {owner, events} = rig(), a = target(), b = target('B');
  const old = owner.begin('view', a);
  await owner.chooseView(a, {intent:old});
  owner.attach(a.viewId, {model:'A'});
  owner.begin('view', b);
  const before = owner.snapshot(), count = events.length;
  assert.equal((await owner.chooseView(a, {intent:old})).outcome, 'superseded');
  assert.equal((await owner.chooseManager(a, {intent:old})).outcome, 'superseded');
  assert.equal((await owner.resolveExact(a, {intent:old})).outcome, 'superseded');
  assert.equal(events.length, count, 'No presenter, resolver or target owner was reached');
  assert.equal(owner.snapshot().selectionRevision, before.selectionRevision);
  assert.equal(owner.snapshot().destination, before.destination);
  assert.equal(owner.snapshot().descriptor, before.descriptor);
});

test('U23-P2 · same-view attachment keeps the presenter idle unless reload is explicit', async () => {
  const {owner, events} = rig(), a = target(), model = {};
  await owner.chooseView(a);
  owner.attach(a.viewId, model);
  assert.equal(owner.attached(a.viewId), model);
  const before = events.length;
  const result = await owner.chooseView(a);
  assert.equal(result.outcome, 'attached');
  assert.equal(result.same, true);
  assert.equal(events.length, before);
  await owner.chooseView(a, {reload:true});
  assert.equal(events.filter(event => event.type === 'present').length, 2);
  owner.detach(a.viewId);
  assert.notEqual(owner.attached(a.viewId), model);
  assert.deepEqual(owner.snapshot().attached, []);
});

test('U23-P2 · a resident unknown role opens before one fail-soft descriptor refresh', async () => {
  const hold = deferred(), order = [], a = target();
  delete a.session.role;
  delete a.session.roleSource;
  const {owner} = rig({
    present:p => { order.push(p); return {outcome:'attached'}; },
    resolveBinding:(identity, scope) => { order.push({phase:'read', identity, scope}); return hold.promise; },
  });
  const pending = owner.browseReadOnly(a);
  assert.equal(order[0].phase, 'open');
  assert.equal(order[0].descriptor.roleFacts.isManager, false);
  assert.equal(order.length, 1, 'The view prefix does not wait for the exact read');
  await task();
  assert.deepEqual(order[1].identity, {projection:'host', sessionKey:a.sessionKey});
  assert.deepEqual(order[1].scope, {scope:'main', leaf:null});
  hold.resolve(replyFor(a));
  await pending;
  assert.deepEqual(order.map(p => p.phase), ['open', 'read', 'descriptor']);
  assert.equal(owner.snapshot().descriptor.roleFacts.isManager, true);
  assert.equal(order[2].descriptor.program, 'FRESH1');
  const failed = rig({resolveBinding:async () => ({outcome:'unavailable', error:'Offline binding'})});
  const result = await failed.owner.browseReadOnly(a);
  assert.equal(result.outcome, 'attached');
  assert.equal(failed.events.filter(event => event.type === 'present').length, 1);
  assert.equal(failed.owner.snapshot().descriptor.roleFacts.isManager, false);
});

test('U23-P2 · an old resident descriptor refresh cannot alter the newer view', async () => {
  const hold = deferred(), a = target(), b = target('B');
  delete a.session.role;
  delete a.session.roleSource;
  const f = rig({resolveBinding:() => hold.promise});
  const pending = f.owner.chooseView(a);
  await task();
  await f.owner.chooseView(b);
  const chosen = f.owner.snapshot().descriptor;
  hold.resolve(replyFor(a, {program:'OLD111'}));
  assert.equal((await pending).outcome, 'superseded');
  assert.equal(f.owner.snapshot().descriptor, chosen);
  assert.equal(f.events.some(event => event.phase === 'descriptor'), false);
});

test('U23-P2 · reversed exact opens present only B after A was superseded', async () => {
  const hold = deferred(), a = target('A', {resident:false}), b = target('B');
  const f = rig({resolveBinding:() => hold.promise});
  const pending = f.owner.browseReadOnly(a);
  assert.equal(f.events.length, 0, 'A has not reached the presenter while its binding is held');
  await f.owner.chooseView(b);
  hold.resolve(replyFor(a));
  assert.equal((await pending).outcome, 'superseded');
  assert.equal(f.owner.snapshot().descriptor.sessionKey, b.sessionKey);
  assert.deepEqual(f.events.filter(event => event.type === 'present').map(event => event.target), [b]);
});

test('U23-P2 · failed exact acquisition leaves the descriptor binding and view intact', async () => {
  for (const outcome of ['missing', 'unavailable', 'changedBinding']) {
    const a = target(), b = target('B', {resident:false});
    const f = rig({resolveBinding:async () => ({outcome, error:'Fixture ' + outcome})});
    await f.owner.chooseView(a);
    const before = f.owner.snapshot(), count = f.events.length;
    const result = await f.owner.browseReadOnly(b);
    assert.equal(result.outcome, outcome === 'missing' ? 'missing' : 'unavailable');
    assert.equal(f.owner.snapshot().descriptor, before.descriptor);
    assert.equal(f.owner.snapshot().binding, before.binding);
    assert.equal(f.events.length, count, 'A failed binding does not publish an open');
  }
});

test('U23-P2 · a successful exact acquisition carries binding role program and semantic scope', async () => {
  const a = target('A', {resident:false, scope:'named scope'}), wire = replyFor(a);
  const seen = [];
  const f = rig({resolveBinding:async (identity, scope) => { seen.push({identity, scope}); return wire; }});
  const result = await f.owner.browseReadOnly(a);
  assert.equal(result.outcome, 'attached');
  assert.deepEqual(seen, [{identity:{projection:'host', sessionKey:a.sessionKey},
    scope:{scope:'named scope', leaf:null}}]);
  const opened = f.events.find(event => event.type === 'present');
  assert.equal(opened.binding, wire.binding);
  assert.equal(opened.descriptor.roleFacts.role, 'Manager');
  assert.equal(opened.descriptor.program, 'FRESH1');
  assert.equal(opened.descriptor.viewId, a.viewId);
});

test('U23-P2 · resident Show lands without locating or opening anything', async () => {
  const f = rig(), hit = {key:'exact item'}, calls = [];
  const result = await f.owner.showItem({
    resident:() => hit,
    locate:() => { assert.fail('A resident exact key needs no locate read'); },
    open:() => { assert.fail('A resident exact key needs no open'); },
    land:(found, intent) => { calls.push({found, intent}); return true; },
  });
  assert.equal(result.outcome, 'attached');
  assert.equal(calls[0].found, hit);
  assert.equal(f.owner.current(calls[0].intent), true);
  assert.equal(f.events.length, 0);
});

test('U23-P2 · reversed Show lookup cannot open or land the older item', async () => {
  const f = rig(), held = deferred(), calls = [];
  const a = f.owner.showItem({
    locate:() => held.promise,
    open:() => calls.push('open A'),
    land:() => { calls.push('land A'); return true; },
  });
  const b = await f.owner.showItem({resident:() => ({key:'B'}),
    land:() => { calls.push('land B'); return true; }});
  held.resolve({key:'A'});
  assert.equal((await a).outcome, 'superseded');
  assert.equal(b.outcome, 'attached');
  assert.deepEqual(calls, ['land B']);
});

for (const stage of ['open', 'land']) test('U23-P2 · newer choice supersedes Show after held ' + stage, async () => {
  const f = rig(), held = deferred(), calls = [];
  const a = f.owner.showItem({
    locate:async () => ({key:'A'}),
    open:() => { calls.push('open'); return stage === 'open' ? held.promise : undefined; },
    land:() => { calls.push('land'); return held.promise; },
  });
  await task();
  f.owner.begin('view', target('B'));
  held.resolve(true);
  assert.equal((await a).outcome, 'superseded');
  assert.deepEqual(calls, stage === 'open' ? ['open'] : ['open', 'land']);
});

test('U23-P2 · optional pressedAt fences only older finite browser presses', async () => {
  const f = rig(), called = [];
  f.at(200);
  const chosen = f.owner.begin('view', target());
  assert.equal((await f.owner.showItem({pressedAt:199, resident:() => {
    assert.fail('An older stamped Show cannot inspect residency');
  }, land:() => true})).outcome, 'superseded');
  assert.equal(f.owner.snapshot().intent, chosen);
  for (const pressedAt of [null, undefined, 200]) {
    const result = await f.owner.showItem({pressedAt, resident:() => ({}),
      land:() => { called.push(pressedAt); return true; }});
    assert.equal(result.outcome, 'attached');
  }
  assert.equal(called.length, 3, 'Unstamped server turns and equal-time presses remain admitted');
});

test('U23-P2 · obsolete Manager settlement cannot follow a newer choice', async () => {
  const hold = deferred(), settled = [];
  const f = rig({
    present:p => p.target.sessionKey === target().sessionKey ? hold.promise : {outcome:'attached'},
    targetOwner:{choose() {}, settle:p => settled.push(p.target.sessionKey)},
  });
  const old = f.owner.chooseManager(target());
  await f.owner.chooseManager(target('B'));
  hold.resolve({outcome:'attached'});
  assert.equal((await old).outcome, 'superseded');
  assert.deepEqual(settled, [target('B').sessionKey]);
  assert.equal(f.owner.snapshot().selectionRevision, 2);
});

test('U23-P2 · exact renewal merges current facts and never walks an inventory', async () => {
  const calls = [], a = target();
  const f = rig({resolveBinding:async (identity, scope) => {
    calls.push({identity, scope}); return replyFor(a, {program:'RENEW1', title:'Fresh A'});
  }});
  await f.owner.chooseView(a);
  const intent = f.owner.snapshot().intent;
  const result = await f.owner.renewCurrentBinding({projection:a.projection, sessionKey:a.sessionKey},
    {scope:'main'}, {intent});
  assert.equal(result.outcome, 'ok');
  assert.equal(f.owner.snapshot().descriptor.program, 'RENEW1');
  assert.equal(f.owner.snapshot().descriptor.title, 'Fresh A');
  assert.deepEqual(calls, [{identity:{projection:'host', sessionKey:a.sessionKey}, scope:{scope:'main'}}]);
  assert.equal(f.events.filter(event => event.type === 'present').length, 1,
    'Acquisition itself never browses, resets or targets');
});

test('U23-P2 · an A to B to A press fence prevents the old renewal descriptor merge', async () => {
  const held = deferred(), a = target(), f = rig({resolveBinding:() => held.promise});
  await f.owner.chooseView(a);
  const intent = f.owner.snapshot().intent;
  const old = f.owner.renewCurrentBinding({projection:a.projection, sessionKey:a.sessionKey},
    {scope:'main'}, {intent});
  await f.owner.chooseView(target('B'));
  const latestA = target();
  latestA.session.title = 'A chosen after B';
  latestA.session.program = 'NEWAAA';
  await f.owner.chooseView(latestA);
  const chosen = f.owner.snapshot().descriptor;
  held.resolve(replyFor(a, {program:'OLD111', title:'Obsolete A'}));
  assert.equal((await old).superseded, true);
  assert.equal(f.owner.snapshot().descriptor, chosen);
  assert.equal(chosen.program, 'NEWAAA');
});

test('U23-P2 · two page owners retain independent latest intents and destinations', async () => {
  const left = rig(), right = rig(), a = target(), b = target('B');
  await left.owner.chooseManager(a);
  const first = left.owner.snapshot().intent;
  await right.owner.chooseManager(b);
  assert.equal(left.owner.current(first), true);
  assert.equal(left.owner.snapshot().destination, a);
  assert.equal(right.owner.snapshot().destination, b);
  assert.equal(left.owner.snapshot().selectionRevision, 1);
  assert.equal(right.owner.snapshot().selectionRevision, 1);
  left.owner.begin('readOnly', b);
  assert.equal(right.owner.snapshot().descriptor.sessionKey, b.sessionKey);
});

test('U23-P8 · a target with no C1 key never attaches: a second keyless choice opens', async t => {
  const resolveBinding = () => assert.fail('A resident choice needs no binding read in this probe');
  const control = rig({resolveBinding}), keyed = target();
  await control.owner.chooseView(keyed);
  control.owner.attach(keyed.viewId, {});
  const before = control.events.length;
  const attached = await control.owner.chooseView(keyed);
  assert.equal(attached.outcome, 'attached');
  assert.equal(attached.same, true, 'A keyed reselect keeps its existing attachment');
  assert.equal(control.events.length, before, 'A keyed reselect does not open again');

  const f = rig({resolveBinding});
  await f.owner.chooseView({viewId:null, projection:'host', sessionKey:null,
    scope:'main', session:{id:'a'}});
  f.owner.attach(null, {});
  const second = await f.owner.chooseView({viewId:null, projection:'host', sessionKey:null,
    scope:'main', session:{id:'b'}});
  const opens = f.events.filter(event => event.type === 'present' && event.phase === 'open');
  t.diagnostic(JSON.stringify({same:second.same ?? false,
    openedSessions:opens.map(event => event.target.session.id)}));
  assert.notEqual(second.same, true, 'Two keyless targets have no identity that makes them the same view');
  assert.deepEqual(opens.map(event => event.target.session.id), ['a', 'b']);
});

test('U23-P12 · repeated actual desktop choices add no view-intent keys or damage recovery', async t => {
  // MN1 is a base-green guard: there is no legacy U23 persisted family to seed
  // or retire. The real desktop shell runs with or without the new asset.
  const {fixture, fresh, gap, complete} = require('./u23-desktop-fixture.cjs');
  const words = '  Protected unsent words 雪\nA complete second paragraph.  ';
  const slot = 'cc-' + UUID_A + '/7';
  const protectedEntries = {
    pane_draft_v1:words,
    pane_originals_v1:JSON.stringify([{text:words, at:1}]),
    pane_claude_send_v1:JSON.stringify({schemaVersion:2, slots:[slot]}),
    ['pane_claude_send_v1:' + slot]:JSON.stringify({schemaVersion:1, original:words, submitted:words.trim(),
      target:{executionId:'cc-' + UUID_A, generation:7}, messageUuid:UUID_B,
      acknowledged:false, handledAck:false, receipt:{durable:true, acknowledged:false}}),
    'opc_note_draft_v1:protected':'Unsaved note words remain whole.',
    'pane_m_v1:target:opencode:ses_protected0001':'Existing target witness is not owned by U23.',
  };
  const storage = H.makeStorage(protectedEntries);
  const f = await fixture(t, {rows:531, full:false});
  f.doc.defaultView.localStorage = storage;
  await f.api.browse(copy(f.peer.descriptor), null, null, {readOnly:true});
  await f.api.browse(copy(f.data.descriptor), null, null, {readOnly:true});
  const baseline = storage.snapshot();
  for (let cycle = 0; cycle < 4; cycle++) {
    await f.api.browse(copy(f.peer.descriptor), null, null, {readOnly:true});
    await f.api.browse(copy(f.data.descriptor), null, null, {readOnly:true});
    const row = f.model.lookupRow(f.model.snapshot().order.find(key => f.model.lookupRow(key).event.text));
    assert.ok(row, 'The storage probe reaches real resident content');
    await f.api.showTurn({session:{descriptor:{identity:f.api.identityOf(f.api.state.session),
      scopeLabel:f.api.state.scope.label}}, seq:row.seq, uuid:row.event.uuid, readOnly:true});
    fresh(f, null, {generation:cycle + 2});
    await gap(f);
    await complete(f);
  }
  const after = storage.snapshot();
  for (const [key, value] of Object.entries(protectedEntries))
    assert.equal(after.entries[key], value, 'Protected entry is intact: ' + key);
  const introduced = Object.keys(after.entries).filter(key => !Object.hasOwn(baseline.entries, key));
  assert.deepEqual(introduced, [], 'The viewer owner introduces no persisted view-intent key');
  assert.equal(after.keys, baseline.keys);
  assert.equal(after.serializedBytes, baseline.serializedBytes);
  t.diagnostic(JSON.stringify({before:{keys:baseline.keys, serializedBytes:baseline.serializedBytes},
    after:{keys:after.keys, serializedBytes:after.serializedBytes}, u23OwnedKeys:0,
    protectedEntries:Object.keys(protectedEntries).length, cycles:4}));
});
